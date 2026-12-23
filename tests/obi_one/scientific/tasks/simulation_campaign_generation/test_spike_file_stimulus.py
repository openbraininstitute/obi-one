"""Generation of a spike file stimulus: the replayed spikes, their checks and the circuit check."""

import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import h5py
import numpy as np
import pytest
from entitysdk.models import SpikeReportFile
from entitysdk.types import AssetLabel, AssetStatus

from obi_one.core.exception import ConfigValidationError, OBIONEError
from obi_one.scientific.blocks.neuron_sets.population import VirtualPopulationNeuronSet
from obi_one.scientific.blocks.stimuli.spike import spike_file as spike_file_module
from obi_one.scientific.blocks.stimuli.spike.spike_file import SpikeFileStimulus
from obi_one.scientific.blocks.timestamps.regular import RegularTimestamps
from obi_one.scientific.from_id.circuit_from_id import (
    CircuitFromID,
    MEModelWithSynapsesCircuitFromID,
)
from obi_one.scientific.from_id.spike_report_file_from_id import SpikeReportFileFromID
from obi_one.scientific.library import spike_files as spike_files_module
from obi_one.scientific.library.circuit import Circuit
from obi_one.scientific.tasks.generate_simulations.config.neuron.neuron_circuit import (
    CircuitSimulationSingleConfig,
)
from obi_one.scientific.tasks.generate_simulations.config.neuron.neuron_me_model_with_synapses import (  # ruff: ignore[line-too-long]
    MEModelWithSynapsesCircuitSimulationSingleConfig,
)
from obi_one.utils.sonata import write_spike_arrays

from tests.obi_one.scientific.tasks.simulation_campaign_generation.conftest import (
    DEFAULT_BIOPHYSICAL_NODE_SET,
    MULTI_POPULATION_CIRCUIT_PATH,
    VIRTUAL_POPULATION,
    FakeDBClient,
    RecordedCall,
    build_config,
    generate,
)
from tests.utils import CIRCUIT_DIR, stage_circuit_without_edges

CIRCUIT_ID = "11111111-2222-3333-4444-555555555555"
OTHER_CIRCUIT_ID = "66666666-7777-8888-9999-000000000000"
SPIKE_FILE_ID = "3c1d6a2e-5f0b-4f7e-9a51-7b8f0e2d4c19"
SPIKE_FILE = "Spikes_spikes.h5"


def _asset(status=AssetStatus.created, size=1000):
    return SimpleNamespace(label=AssetLabel.spike_report, status=status, size=size)


@dataclass
class _SpikeFileDBClient(FakeDBClient):
    """A recorder that also serves the spike file entity and its spike_report asset."""

    source: Path = Path()
    circuit_id: str = CIRCUIT_ID
    assets: list = field(default_factory=lambda: [_asset()])

    def get_entity(self, *, entity_id, entity_type):
        self.calls.append(
            RecordedCall(
                method="get_entity", kwargs={"entity_id": entity_id, "entity_type": entity_type}
            )
        )
        try:
            with h5py.File(self.source, "r") as f:
                times = np.concatenate([f[f"spikes/{pop}/timestamps"][:] for pop in f["spikes"]])
        except (OSError, KeyError, TypeError, ValueError):
            times = np.array([-1.0])  # unreadable: a start before 0 leaves the size check off
        return SimpleNamespace(
            id=UUID(str(entity_id)),
            circuit_id=UUID(self.circuit_id),
            t_start=float(times.min()),
            t_end=float(times.max()),
            number_spikes=len(times),
            assets=self.assets,
        )

    def fetch_assets(self, entity, *, selection, output_path, strategy):
        self.calls.append(
            RecordedCall(
                method="fetch_assets",
                kwargs={"entity": entity, "selection": selection, "strategy": strategy},
            )
        )
        path = Path(output_path) / "spikes.h5"
        shutil.copy(self.source, path)
        return SimpleNamespace(one=lambda: SimpleNamespace(path=path))


def _write_source(path: Path, spikes_by_population: dict[str, tuple[list, list]]) -> Path:
    write_spike_arrays(spikes_by_population, path)
    return path


def _read_replayed(directory: Path) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    with h5py.File(directory / SPIKE_FILE, "r") as f:
        return {
            population: (group["node_ids"][:], group["timestamps"][:])
            for population, group in f["spikes"].items()
        }


def _config(circuit, *, simulation_length=100.0, timestamps=None, **stimulus_kwargs):
    blocks = {}
    if timestamps is not None:
        blocks["Timestamps"] = timestamps

    def _stimulus():
        if timestamps is not None:
            stimulus_kwargs["timestamps"] = timestamps.ref
        return SpikeFileStimulus(
            spike_report_file=SpikeReportFileFromID(id_str=SPIKE_FILE_ID), **stimulus_kwargs
        )

    blocks["Spikes"] = _stimulus
    return build_config(
        CircuitSimulationSingleConfig,
        circuit=circuit,
        blocks=blocks,
        initialize={"simulation_length": simulation_length},
    )


@pytest.fixture
def source(tmp_path):
    """VPM spikes every 100 ms from 0 to 1000 ms, node id = time / 100."""
    times = np.arange(0.0, 1001.0, 100.0)
    return _write_source(
        tmp_path / "source.h5", {VIRTUAL_POPULATION: ((times / 100).astype(int), times)}
    )


class TestReplayedSpikes:
    @pytest.mark.parametrize("chunk_size", [3, spike_files_module.CHUNK_SIZE])
    def test_the_window_is_replayed_from_each_timestamp(
        self, circuit, source, tmp_path, monkeypatch, chunk_size
    ):
        """Window 400-800 ms, timestamps every 500 ms from 500 ms: 500-900 ms, 1000-1400 ms."""
        monkeypatch.setattr(spike_files_module, "CHUNK_SIZE", chunk_size)
        config = _config(
            circuit,
            simulation_length=2000.0,
            timestamps=RegularTimestamps(start_time=500.0, interval=500.0, number_of_repetitions=2),
            time_window_start=400.0,
            time_window_end=800.0,
        )

        result = generate(config, tmp_path / "out", db_client=_SpikeFileDBClient(source=source))

        node_ids, times = _read_replayed(result.directory)[VIRTUAL_POPULATION]
        np.testing.assert_array_equal(times, [500, 600, 700, 800, 1000, 1100, 1200, 1300])
        np.testing.assert_array_equal(node_ids, [4, 5, 6, 7, 4, 5, 6, 7])

    def test_connectivity_is_not_checked_without_the_edges(self, source, tmp_path):
        """Campaign generation stages full circuits without edges, which cannot be opened."""
        staged = stage_circuit_without_edges(
            CIRCUIT_DIR / "N_10__top_nodes_dim6", tmp_path / "staged"
        )
        circuit = Circuit(name="nodes_only", path=str(staged))

        result = generate(
            _config(circuit), tmp_path / "out", db_client=_SpikeFileDBClient(source=source)
        )

        assert result.inputs["Spikes"]["spike_file"] == SPIKE_FILE

    def test_every_population_of_the_file_is_replayed(self, circuit, tmp_path):
        source = _write_source(
            tmp_path / "source.h5", {"VPM": ([3, 1], [20.0, 10.0]), "POm": ([5], [15.0])}
        )
        config = _config(
            circuit,
            timestamps=RegularTimestamps(start_time=0.0, interval=50.0, number_of_repetitions=2),
        )

        result = generate(config, tmp_path / "out", db_client=_SpikeFileDBClient(source=source))

        replayed = _read_replayed(result.directory)
        np.testing.assert_array_equal(replayed["VPM"][1], [10, 20, 60, 70])
        np.testing.assert_array_equal(replayed["VPM"][0], [1, 3, 1, 3])
        np.testing.assert_array_equal(replayed["POm"][1], [15, 65])

    def test_an_unset_end_replays_up_to_the_last_spike(self, circuit, source, tmp_path):
        config = _config(circuit, simulation_length=2000.0, time_window_start=950.0)

        result = generate(config, tmp_path / "out", db_client=_SpikeFileDBClient(source=source))

        _, times = _read_replayed(result.directory)[VIRTUAL_POPULATION]
        np.testing.assert_array_equal(times, [50.0])

    def test_spikes_after_the_end_of_the_simulation_are_dropped(
        self, circuit, source, tmp_path, monkeypatch
    ):
        """Only replayed spikes count towards the limit: 6 here, of the file's 11 spikes."""
        monkeypatch.setattr(spike_file_module, "MAX_SPIKE_FILE_REPLAY_SPIKES", 6)
        config = _config(
            circuit,
            simulation_length=700.0,
            timestamps=RegularTimestamps(start_time=0.0, interval=500.0, number_of_repetitions=3),
            time_window_end=400.0,
        )

        result = generate(config, tmp_path / "out", db_client=_SpikeFileDBClient(source=source))

        _, times = _read_replayed(result.directory)[VIRTUAL_POPULATION]
        np.testing.assert_array_equal(times, [0, 100, 200, 300, 500, 600])

    def test_a_file_longer_than_the_simulation_is_not_refused_for_its_size(
        self, circuit, source, tmp_path, monkeypatch
    ):
        """The whole file has 11 spikes, over the limit, but only 3 fall in the simulation."""
        monkeypatch.setattr(spike_file_module, "MAX_SPIKE_FILE_REPLAY_SPIKES", 5)
        config = _config(circuit, simulation_length=250.0)

        result = generate(config, tmp_path / "out", db_client=_SpikeFileDBClient(source=source))

        _, times = _read_replayed(result.directory)[VIRTUAL_POPULATION]
        np.testing.assert_array_equal(times, [0, 100, 200])

    def test_the_input_replays_the_written_file_and_uploads_it(self, circuit, source, tmp_path):
        db_client = _SpikeFileDBClient(source=source)

        result = generate(_config(circuit), tmp_path / "out", db_client=db_client)

        assert result.inputs["Spikes"]["module"] == "synapse_replay"
        assert result.inputs["Spikes"]["node_set"] == DEFAULT_BIOPHYSICAL_NODE_SET
        assert result.inputs["Spikes"]["spike_file"] == SPIKE_FILE
        assert AssetLabel.replay_spikes in db_client.uploaded_labels()


class TestRefusedSpikeFiles:
    @pytest.mark.parametrize(
        ("stimulus_kwargs", "match"),
        [
            ({"time_window_start": 2000.0}, "no spikes in the time window"),
        ],
    )
    def test_an_unusable_window_is_refused(self, circuit, source, tmp_path, stimulus_kwargs, match):
        config = _config(circuit, **stimulus_kwargs)

        with pytest.raises(ConfigValidationError, match=match):
            generate(config, tmp_path / "out", db_client=_SpikeFileDBClient(source=source))

    @pytest.mark.parametrize(
        "window",
        [
            {"time_window_start": 500.0, "time_window_end": 500.0},
            {"time_window_start": [100.0, 600.0], "time_window_end": 500.0},
        ],
    )
    def test_a_window_ending_before_its_start_is_refused_at_construction(self, window):
        with pytest.raises(ValueError, match="must be after its start"):
            SpikeFileStimulus(
                spike_report_file=SpikeReportFileFromID(id_str=SPIKE_FILE_ID), **window
            )

    @pytest.mark.parametrize(
        "timestamps",
        [
            RegularTimestamps(start_time=0.0, interval=10.0, number_of_repetitions=0),
            RegularTimestamps(start_time=100.0, interval=10.0, number_of_repetitions=2),
        ],
    )
    def test_no_timestamp_within_the_simulation_is_refused(
        self, circuit, source, tmp_path, timestamps
    ):
        db_client = _SpikeFileDBClient(source=source)

        with pytest.raises(ConfigValidationError, match="No timestamp falls within the simulation"):
            generate(_config(circuit, timestamps=timestamps), tmp_path / "out", db_client=db_client)

        assert db_client.calls_to("fetch_assets") == []

    def test_a_missing_db_client_is_refused(self, circuit, tmp_path):
        """A local circuit needs no db_client to stage, but the spike file does."""
        with pytest.raises(OBIONEError, match="needs a db_client"):
            generate(_config(circuit), tmp_path / "out", db_client=None)

    def test_a_virtual_target_is_refused(self, circuit, source, tmp_path):
        """Spikes are replayed onto real synapses, so the target cannot itself be virtual."""
        virtual = VirtualPopulationNeuronSet(population=VIRTUAL_POPULATION)
        config = build_config(
            CircuitSimulationSingleConfig,
            circuit=circuit,
            blocks={
                "Virtual": virtual,
                "Spikes": lambda: SpikeFileStimulus(
                    spike_report_file=SpikeReportFileFromID(id_str=SPIKE_FILE_ID)
                ),
            },
        )
        # Point the target at the virtual set, which the field type doesn't offer.
        config.stimuli["Spikes"].targeted_neuron_set = config.neuron_sets["Virtual"].ref

        with pytest.raises(ConfigValidationError, match="must be biophysical or point"):
            generate(config, tmp_path / "out", db_client=_SpikeFileDBClient(source=source))

    def test_overlapping_repeats_are_refused(self, circuit, source, tmp_path):
        config = _config(
            circuit,
            simulation_length=2000.0,
            timestamps=RegularTimestamps(start_time=0.0, interval=300.0, number_of_repetitions=2),
            time_window_end=500.0,
        )

        with pytest.raises(ConfigValidationError, match="reach the next timestamp"):
            generate(config, tmp_path / "out", db_client=_SpikeFileDBClient(source=source))

    @pytest.mark.parametrize(("interval", "refused"), [(400.0, True), (401.0, False)])
    def test_repeats_may_not_touch_the_next_timestamp(
        self, circuit, source, tmp_path, interval, refused
    ):
        """The window 0-500 ms has spikes up to 400 ms, so the repeats last 400 ms."""
        config = _config(
            circuit,
            simulation_length=2000.0,
            timestamps=RegularTimestamps(
                start_time=0.0, interval=interval, number_of_repetitions=2
            ),
            time_window_end=500.0,
        )
        db_client = _SpikeFileDBClient(source=source)
        if refused:
            with pytest.raises(ConfigValidationError, match="reach the next timestamp"):
                generate(config, tmp_path / "out", db_client=db_client)
        else:
            generate(config, tmp_path / "out", db_client=db_client)

    def test_a_population_without_edges_to_the_target_is_refused(self, source, tmp_path):
        circuit_dir = tmp_path / "circuit"
        shutil.copytree(CIRCUIT_DIR / "N_10__top_nodes_dim6", circuit_dir)
        config_path = circuit_dir / "circuit_config.json"
        circuit_config = json.loads(config_path.read_text())
        edges = circuit_config["networks"]["edges"]
        circuit_config["networks"]["edges"] = [
            edge for edge in edges if f"{VIRTUAL_POPULATION}__" not in edge["edges_file"]
        ]
        assert len(circuit_config["networks"]["edges"]) < len(edges)
        config_path.write_text(json.dumps(circuit_config))
        circuit = Circuit(name="no_vpm_edges", path=str(config_path))
        with pytest.raises(ConfigValidationError, match="have no edges to the target"):
            generate(
                _config(circuit), tmp_path / "out", db_client=_SpikeFileDBClient(source=source)
            )

    @pytest.mark.parametrize(
        ("spikes", "match"),
        [
            ({"unknown": ([0], [1.0])}, "is not a node population"),
            ({VIRTUAL_POPULATION: ([198], [1.0])}, "outside its 198 nodes"),
        ],
    )
    def test_spikes_that_do_not_fit_the_circuit_are_refused(self, circuit, tmp_path, spikes, match):
        source = _write_source(tmp_path / "source.h5", spikes)

        with pytest.raises(ConfigValidationError, match=match):
            generate(
                _config(circuit), tmp_path / "out", db_client=_SpikeFileDBClient(source=source)
            )

    def test_more_spikes_than_the_limit_are_refused_before_download(
        self, circuit, source, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(spike_file_module, "MAX_SPIKE_FILE_REPLAY_SPIKES", 5)
        db_client = _SpikeFileDBClient(source=source)

        with pytest.raises(ConfigValidationError, match="more than the maximum of 5 spikes"):
            generate(
                _config(circuit, simulation_length=2000.0), tmp_path / "out", db_client=db_client
            )

        assert db_client.calls_to("fetch_assets") == []

    def test_more_spikes_than_the_limit_after_the_repeats_are_refused(
        self, circuit, source, tmp_path, monkeypatch
    ):
        """The window keeps 4 spikes, under the limit, but the 2 repeats replay 8."""
        monkeypatch.setattr(spike_file_module, "MAX_SPIKE_FILE_REPLAY_SPIKES", 5)
        config = _config(
            circuit,
            simulation_length=2000.0,
            timestamps=RegularTimestamps(start_time=0.0, interval=500.0, number_of_repetitions=2),
            time_window_end=400.0,
        )

        with pytest.raises(ConfigValidationError, match="more than the maximum of 5 spikes"):
            generate(config, tmp_path / "out", db_client=_SpikeFileDBClient(source=source))

    def test_a_file_larger_than_the_maximum_size_is_refused_before_download(
        self, circuit, source, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(spike_file_module, "MAX_SPIKE_FILE_SIZE_BYTES", 999)
        db_client = _SpikeFileDBClient(source=source)
        with pytest.raises(ConfigValidationError, match="more than the maximum of 999 bytes"):
            generate(_config(circuit), tmp_path / "out", db_client=db_client)
        assert db_client.calls_to("fetch_assets") == []

    def test_a_file_declaring_more_rows_than_the_maximum_is_refused(
        self, circuit, source, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(spike_files_module, "MAX_SPIKE_FILE_ROWS", 5)
        with pytest.raises(
            ConfigValidationError, match="declares 11 spikes, more than the maximum of 5"
        ):
            generate(
                _config(circuit), tmp_path / "out", db_client=_SpikeFileDBClient(source=source)
            )

    def test_the_spike_limit_stops_the_reading_at_the_first_chunk_over_it(
        self, circuit, source, tmp_path, monkeypatch
    ):
        """The window ends before the last spike, so the entity metadata cannot refuse it."""
        monkeypatch.setattr(spike_file_module, "MAX_SPIKE_FILE_REPLAY_SPIKES", 5)
        monkeypatch.setattr(spike_files_module, "CHUNK_SIZE", 3)
        chunks_read = []
        original = spike_file_module.iter_spike_chunks

        def counting(*args, **kwargs):
            for chunk in original(*args, **kwargs):
                chunks_read.append(chunk)
                yield chunk

        monkeypatch.setattr(spike_file_module, "iter_spike_chunks", counting)
        with pytest.raises(ConfigValidationError, match="more than the maximum of 5 spikes"):
            generate(
                _config(circuit, simulation_length=2000.0, time_window_end=950.0),
                tmp_path / "out",
                db_client=_SpikeFileDBClient(source=source),
            )
        assert len(chunks_read) == 2

    @pytest.mark.parametrize(
        ("assets", "match"),
        [
            ([], r"it has 0\.$"),
            (
                [_asset(status=AssetStatus.uploading)],
                r"it has 1 \(still uploading\)\.$",
            ),
            (
                [_asset(), _asset()],
                r"it has 2\.$",
            ),
        ],
    )
    def test_a_spike_file_needs_exactly_one_uploaded_file(
        self, circuit, source, tmp_path, assets, match
    ):
        db_client = _SpikeFileDBClient(source=source, assets=assets)

        with pytest.raises(
            ConfigValidationError, match="exactly one uploaded spike_report"
        ) as error:
            generate(_config(circuit), tmp_path / "out", db_client=db_client)
        assert re.search(match, str(error.value))


def _not_hdf5(path, _):
    path.write_bytes(b"spikes")


def _no_spikes_group(path, _):
    with h5py.File(path, "w") as f:
        f.create_dataset("spikes", data=[1.0])


def _population(path, _, *, node_ids=(0,), timestamps=(1.0,), units="ms"):
    with h5py.File(path, "w") as f:
        group = f.create_group(f"spikes/{VIRTUAL_POPULATION}")
        group.create_dataset("node_ids", data=np.asarray(node_ids))
        group.create_dataset("timestamps", data=np.asarray(timestamps)).attrs["units"] = units


def _external_link(path, other):
    with h5py.File(other, "w") as f:
        f.create_dataset("times", data=[1.0])
    with h5py.File(path, "w") as f:
        group = f.create_group(f"spikes/{VIRTUAL_POPULATION}")
        group.create_dataset("node_ids", data=[0])
        group["timestamps"] = h5py.ExternalLink(str(other), "/times")


def _virtual_dataset(path, other):
    with h5py.File(other, "w") as f:
        f.create_dataset("times", data=[1.0])
    layout = h5py.VirtualLayout(shape=(1,), dtype="f8")
    layout[:] = h5py.VirtualSource(str(other), "times", shape=(1,))
    with h5py.File(path, "w") as f:
        group = f.create_group(f"spikes/{VIRTUAL_POPULATION}")
        group.create_dataset("node_ids", data=[0])
        group.create_virtual_dataset("timestamps", layout)


def _external_storage(path, other):
    other.write_bytes(np.array([1.0]).tobytes())
    with h5py.File(path, "w") as f:
        group = f.create_group(f"spikes/{VIRTUAL_POPULATION}")
        group.create_dataset("node_ids", data=[0])
        group.create_dataset("timestamps", shape=(1,), dtype="f8", external=[(str(other), 0, 8)])


class TestUntrustedSpikeFiles:
    """Entitycore only checks the label and type of the uploaded file, so its content is checked."""

    @pytest.mark.parametrize(
        ("write", "match"),
        [
            (_not_hdf5, "not an HDF5 file"),
            (_no_spikes_group, "no 'spikes' group"),
            (lambda path, other: _population(path, other, node_ids=(0, 1)), "same length"),
            (lambda path, other: _population(path, other, node_ids=(0.5,)), "integer node ids"),
            (lambda path, other: _population(path, other, timestamps=[[1.0]]), "float times"),
            (lambda path, other: _population(path, other, timestamps=(1,)), "float times"),
            (lambda path, other: _population(path, other, timestamps=(np.nan,)), "non-finite"),
            (lambda path, other: _population(path, other, node_ids=(-1,)), "range from -1"),
            (lambda path, other: _population(path, other, units="s"), "times in 's'"),
            (_external_link, "must have 'node_ids' and 'timestamps'"),
            (_virtual_dataset, "must have 'node_ids' and 'timestamps'"),
            (_external_storage, "must have 'node_ids' and 'timestamps'"),
        ],
    )
    def test_a_file_that_is_not_a_plain_spike_file_is_refused(
        self, circuit, tmp_path, write, match
    ):
        source = tmp_path / "source.h5"
        write(source, tmp_path / "other")

        with pytest.raises(ConfigValidationError, match=match):
            generate(
                _config(circuit), tmp_path / "out", db_client=_SpikeFileDBClient(source=source)
            )

    def test_a_file_sorted_by_node_id_is_cut_at_the_end_of_the_simulation(self, circuit, tmp_path):
        """SONATA files may be sorted by node id rather than by time."""
        source = tmp_path / "source.h5"
        _population(source, None, node_ids=(0, 1, 2), timestamps=(300.0, 100.0, 200.0))
        config = _config(
            circuit,
            simulation_length=650.0,
            timestamps=RegularTimestamps(start_time=0.0, interval=400.0, number_of_repetitions=2),
        )

        result = generate(config, tmp_path / "out", db_client=_SpikeFileDBClient(source=source))

        node_ids, times = _read_replayed(result.directory)[VIRTUAL_POPULATION]
        np.testing.assert_array_equal(times, [100, 200, 300, 500, 600])
        np.testing.assert_array_equal(node_ids, [1, 2, 0, 1, 2])

    def test_float32_times_are_replayed_exactly_at_a_late_offset(self, circuit, tmp_path):
        source = tmp_path / "source.h5"
        _population(source, None, timestamps=np.array([0.1], dtype="f4"))
        config = _config(
            circuit,
            simulation_length=12000.0,
            timestamps=RegularTimestamps(start_time=10000.0, interval=1.0, number_of_repetitions=1),
        )
        result = generate(config, tmp_path / "out", db_client=_SpikeFileDBClient(source=source))
        times = _read_replayed(result.directory)[VIRTUAL_POPULATION][1]
        np.testing.assert_array_equal(times, [10000.0 + float(np.float32(0.1))])

    def test_times_without_units_are_read_as_milliseconds(self, circuit, tmp_path):
        source = tmp_path / "source.h5"
        _population(source, None, timestamps=(5.0,))
        with h5py.File(source, "a") as f:
            del f[f"spikes/{VIRTUAL_POPULATION}/timestamps"].attrs["units"]

        result = generate(
            _config(circuit), tmp_path / "out", db_client=_SpikeFileDBClient(source=source)
        )

        np.testing.assert_array_equal(
            _read_replayed(result.directory)[VIRTUAL_POPULATION][1], [5.0]
        )


def test_the_entitysdk_spike_report_file_has_the_fields_the_block_reads():
    """The tests serve a stand-in entity, so the real model's contract is pinned here."""
    fields = SpikeReportFile.model_fields
    for name in ("circuit_id", "t_start", "t_end", "number_spikes", "node_populations"):
        assert fields[name].is_required(), name
    assert "assets" in fields


@pytest.fixture
def stage_locally(monkeypatch):
    """Stage a circuit from entitycore as the local test circuit."""
    monkeypatch.setattr(
        CircuitFromID,
        "stage_circuit",
        lambda *_, **__: Circuit(name="circuit", path=str(MULTI_POPULATION_CIRCUIT_PATH)),
    )


@pytest.mark.usefixtures("stage_locally")
class TestSpikeFileCircuit:
    def test_a_spike_file_of_the_simulated_circuit_is_accepted(self, source, tmp_path):
        config = _config(CircuitFromID(id_str=CIRCUIT_ID))

        result = generate(config, tmp_path / "out", db_client=_SpikeFileDBClient(source=source))

        assert result.inputs["Spikes"]["spike_file"] == SPIKE_FILE

    def test_a_spike_file_of_another_circuit_is_refused(self, source, tmp_path):
        config = _config(CircuitFromID(id_str=CIRCUIT_ID))
        db_client = _SpikeFileDBClient(source=source, circuit_id=OTHER_CIRCUIT_ID)

        with pytest.raises(
            ConfigValidationError, match=f"uploaded for circuit '{OTHER_CIRCUIT_ID}'"
        ):
            generate(config, tmp_path / "out", db_client=db_client)

        assert db_client.calls_to("fetch_assets") == []

    def test_a_spike_file_of_another_circuit_is_refused_for_a_synaptome(self, source, tmp_path):
        config = build_config(
            MEModelWithSynapsesCircuitSimulationSingleConfig,
            circuit=MEModelWithSynapsesCircuitFromID(id_str=CIRCUIT_ID),
            blocks={
                "Spikes": lambda: SpikeFileStimulus(
                    spike_report_file=SpikeReportFileFromID(id_str=SPIKE_FILE_ID)
                )
            },
        )
        db_client = _SpikeFileDBClient(source=source, circuit_id=OTHER_CIRCUIT_ID)
        with pytest.raises(
            ConfigValidationError, match=f"uploaded for circuit '{OTHER_CIRCUIT_ID}'"
        ):
            generate(config, tmp_path / "out", db_client=db_client)
