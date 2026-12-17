import itertools
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar, Self

import entitysdk
import numpy as np
from entitysdk.models import SpikeReportFile
from entitysdk.types import AssetLabel, AssetStatus, EntityType
from pydantic import Field, NonNegativeFloat, model_validator

from obi_one.core.exception import ConfigValidationError, OBIONEError
from obi_one.core.schema import SchemaKey, UIElement
from obi_one.core.units import Units
from obi_one.db_sdk.db_sdk import fetch_asset_by_label
from obi_one.scientific.blocks.stimuli.spike.base import (
    synapse_replay_input,
    validate_populations_connect_to_target,
)
from obi_one.scientific.blocks.stimuli.stimulus import (
    TIMESTAMPS_OFFSET_FIELD,
    StimulusWithTimestamps,
)
from obi_one.scientific.from_id.spike_report_file_from_id import SpikeReportFileFromID
from obi_one.scientific.library import spike_files
from obi_one.scientific.library.circuit import Circuit
from obi_one.scientific.library.constants import (
    MAX_SPIKE_FILE_REPLAY_SPIKES,
    MAX_SPIKE_FILE_SIZE_BYTES,
)
from obi_one.scientific.library.spike_files import (
    iter_spike_chunks,
    open_spike_file,
    spike_populations,
)
from obi_one.scientific.unions_and_references.combined_neuron_sets import (
    ALL_NEURON_SETS_REFERENCE_UNION,
    NON_VIRTUAL_NEURON_SETS_REFERENCE_TYPES,
    NON_VIRTUAL_NEURON_SETS_REFERENCE_UNION,
    resolve_neuron_set_ref_to_neuron_set,
)
from obi_one.scientific.unions_and_references.timestamps import TimestampsReference
from obi_one.utils.sonata import write_spike_chunks

SpikeArrays = dict[str, tuple[np.ndarray, np.ndarray]]


class SpikeFileStimulus(StimulusWithTimestamps):
    """Replays the spikes of an uploaded SONATA spike file onto a target neuron set.

    The spikes in the time window are shifted to start at each timestamp, so the window is replayed
    once per timestamp. The populations of the file are the source.
    """

    title: ClassVar[str] = "Spike file replay (efferent)"

    spike_report_file: SpikeReportFileFromID = Field(
        title="Spike file",
        description=(
            "SONATA spike file to replay. Must have been uploaded for the circuit being simulated."
        ),
        json_schema_extra={
            SchemaKey.PARAMETER_ORDER_PRIORITY: 100,
            SchemaKey.UI_ELEMENT: UIElement.MODEL_SELECTOR_SINGLE,
            SchemaKey.ENTITY_QUERY: {
                "type": EntityType.spike_report_file,
                SchemaKey.FILTERS: {
                    # A list, not a value: the frontend fills it with the id from VALUE_FROM.
                    "circuit_id": ["circuit_id"],
                },
                SchemaKey.VALUE_FROM: "initialize.circuit",
            },
        },
    )
    targeted_neuron_set: NON_VIRTUAL_NEURON_SETS_REFERENCE_UNION | None = Field(  # ty:ignore[no-matching-overload]
        default=None,
        title="Neuron set (target)",
        description="Target neuron set to simulate",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
            SchemaKey.REFERENCE_TYPES: NON_VIRTUAL_NEURON_SETS_REFERENCE_TYPES,
            SchemaKey.PARAMETER_ORDER_PRIORITY: 99,
        },
    )
    time_window_start: NonNegativeFloat | list[NonNegativeFloat] = Field(
        default=0.0,
        title="Time window start",
        description=(
            "Time in the file, in milliseconds (ms), from which spikes are replayed. It is shifted "
            "to each timestamp."
        ),
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )
    time_window_end: NonNegativeFloat | None = Field(
        default=None,
        title="Time window end",
        description=(
            "Time in the file, in milliseconds (ms), before which spikes are replayed. Unset "
            "replays up to the last spike."
        ),
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_OPTIONAL,
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )
    timestamp_offset: float | list[float] = TIMESTAMPS_OFFSET_FIELD

    @model_validator(mode="after")
    def check_time_window(self) -> Self:
        """Refuses an empty time window, whichever value a sweep takes for its start."""
        if self.time_window_end is not None:
            starts = self.time_window_start
            for start in starts if isinstance(starts, list) else [starts]:
                if self.time_window_end <= start:
                    msg = (
                        f"Spike file time window end ({self.time_window_end} ms) must be after "
                        f"its start ({start} ms)."
                    )
                    raise ValueError(msg)
        return self

    def config(
        self,
        circuit: Circuit,
        sonata_simulation_config_directory: Path,
        simulation_length: NonNegativeFloat,
        db_client: entitysdk.client.Client | None,
        default_timestamps: TimestampsReference,
        default_target_neuron_set_reference: ALL_NEURON_SETS_REFERENCE_UNION | None = None,
    ) -> dict:
        if db_client is None:
            msg = "A spike file stimulus needs a db_client to download its spike file."
            raise OBIONEError(msg)
        self._default_timestamps = default_timestamps
        target_neuron_set = resolve_neuron_set_ref_to_neuron_set(
            self.targeted_neuron_set, default_target_neuron_set_reference
        )
        if (
            not target_neuron_set.has_biophysical_neurons(circuit)  # ty:ignore[unresolved-attribute]
            and not target_neuron_set.has_point_neurons(circuit)  # ty:ignore[unresolved-attribute]
        ):
            msg = "Target Neuron Set of Spike Stimulus must be biophysical or point."
            raise ConfigValidationError(msg)

        start, end = self.time_window_start, self.time_window_end
        offsets = [offset for offset in self._offset_timestamps() if offset < simulation_length]
        if not offsets:
            msg = "No timestamp falls within the simulation, so the spike file is never replayed."
            raise ConfigValidationError(msg)
        # Spikes the first repeat replays after the end of the simulation are never replayed.
        end = min(start + simulation_length - min(offsets), np.inf if end is None else end)  # ty:ignore[unsupported-operator]

        entity = self.spike_report_file.entity(db_client=db_client)
        # The first repeat replays every spike of the window: when it keeps the whole file, the
        # stored count is replayed at least once, so a file over the limit is refused unread.
        if start <= entity.t_start and end > entity.t_end:  # ty:ignore[unsupported-operator]
            _check_spike_limit(entity.number_spikes)
        spikes = self._download_spikes_in_window(entity, db_client, start, end)  # ty:ignore[invalid-argument-type]

        self._validate_spikes(spikes, circuit, offsets)
        if circuit.has_staged_edges:
            validate_populations_connect_to_target(circuit, list(spikes), target_neuron_set)  # ty:ignore[invalid-argument-type]

        spike_file_relative_path = Path(f"{self.block_name}_spikes.h5")
        _write_replay(
            spikes,
            offsets,
            simulation_length,
            sonata_simulation_config_directory / spike_file_relative_path,
        )
        return {
            self.block_name: synapse_replay_input(
                spike_file_relative_path,
                simulation_length,
                target_neuron_set,  # ty:ignore[invalid-argument-type]
            )
        }

    def _download_spikes_in_window(
        self,
        entity: SpikeReportFile,
        db_client: entitysdk.client.Client,
        start: float,
        end: float,
    ) -> SpikeArrays:
        """Returns `(node_ids, times)` of each population with spikes in the window.

        The times are shifted so that the window starts at 0.
        """
        assets = [asset for asset in entity.assets if asset.label == AssetLabel.spike_report]
        if len(assets) != 1 or assets[0].status != AssetStatus.created:
            uploading = len(assets) == 1
            msg = (
                f"Spike file '{entity.id}' must have exactly one uploaded spike_report asset, "
                f"it has {len(assets)}{' (still uploading)' if uploading else ''}."
            )
            raise ConfigValidationError(msg)
        if assets[0].size > MAX_SPIKE_FILE_SIZE_BYTES:
            msg = (
                f"Spike file '{entity.id}' is {assets[0].size} bytes, more than the maximum of "
                f"{MAX_SPIKE_FILE_SIZE_BYTES} bytes."
            )
            raise ConfigValidationError(msg)
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = fetch_asset_by_label(
                client=db_client,
                entity=entity,
                asset_label=AssetLabel.spike_report,
                output_path=Path(tmp_dir),
            )
            return self._read_spikes_in_window(path, start, end)

    @staticmethod
    def _read_spikes_in_window(path: Path, start: float, end: float) -> SpikeArrays:
        spikes: SpikeArrays = {}
        number_kept = 0
        with open_spike_file(path) as f:
            for population, node_ids, timestamps in spike_populations(f):
                kept_ids, kept_times = [], []
                for ids, times in iter_spike_chunks(population, node_ids, timestamps):
                    in_window = (times >= start) & (times < end)
                    kept_ids.append(ids[in_window])
                    kept_times.append(times[in_window] - start)
                    number_kept += int(in_window.sum())
                    _check_spike_limit(number_kept)
                if any(len(ids) for ids in kept_ids):
                    spikes[population] = (np.concatenate(kept_ids), np.concatenate(kept_times))
        return spikes

    @staticmethod
    def _validate_spikes(spikes: SpikeArrays, circuit: Circuit, offsets: list[float]) -> None:
        if not spikes:
            msg = (
                "The spike file has no spikes in the time window before the end of the simulation."
            )
            raise ConfigValidationError(msg)
        nodes = circuit.sonata_circuit.nodes
        for population, (node_ids, _) in spikes.items():
            if population not in nodes.population_names:
                msg = (
                    f"Spike file population '{population}' is not a node population of the "
                    f"circuit ({sorted(nodes.population_names)})."
                )
                raise ConfigValidationError(msg)
            if node_ids.min() < 0 or node_ids.max() >= nodes[population].size:
                msg = (
                    f"Spike file node ids of population '{population}' range from "
                    f"{node_ids.min()} to {node_ids.max()}, outside its {nodes[population].size} "
                    "nodes."
                )
                raise ConfigValidationError(msg)

        span = max(times.max() for _, times in spikes.values())
        if any(later - earlier <= span for earlier, later in itertools.pairwise(sorted(offsets))):
            msg = (
                f"The spikes of the time window last {span} ms and reach the next timestamp: "
                "space the timestamps further apart or use a shorter time window."
            )
            raise ConfigValidationError(msg)


def _check_spike_limit(number_spikes: int) -> None:
    if number_spikes > MAX_SPIKE_FILE_REPLAY_SPIKES:
        msg = (
            "The spike file replays more than the maximum of "
            f"{MAX_SPIKE_FILE_REPLAY_SPIKES} spikes. Use a shorter time window or fewer timestamps."
        )
        raise ConfigValidationError(msg)


def _write_replay(
    spikes: SpikeArrays, offsets: list[float], simulation_length: float, spike_file: Path
) -> None:
    """Writes the spikes shifted to each offset, keeping those before the end of the simulation.

    The spikes are counted before any is written, so a replay over the limit writes nothing. They
    are then written one offset and `CHUNK_SIZE` spikes at a time.
    """
    offsets = sorted(offsets)
    node_ids: dict[str, np.ndarray] = {}
    times: dict[str, np.ndarray] = {}
    counts: dict[str, list[int]] = {}
    for population, (population_ids, population_times) in spikes.items():
        order = np.argsort(population_times, kind="stable")
        node_ids[population] = population_ids[order]
        times[population] = population_times[order]
        counts[population] = [
            int(np.searchsorted(times[population], simulation_length - offset))
            for offset in offsets
        ]
    _check_spike_limit(sum(sum(population_counts) for population_counts in counts.values()))

    first_source = dict(
        zip(spikes, np.cumsum([0, *[len(ids) for ids in node_ids.values()][:-1]]), strict=True)
    )

    def chunks() -> Iterator[tuple[np.ndarray, np.ndarray]]:
        for index, offset in enumerate(offsets):
            for population, population_times in times.items():
                for first in range(0, counts[population][index], spike_files.CHUNK_SIZE):
                    last = min(first + spike_files.CHUNK_SIZE, counts[population][index])
                    yield (
                        population_times[first:last] + offset,
                        np.arange(first, last) + first_source[population],
                    )

    write_spike_chunks(node_ids, chunks(), spike_file)
