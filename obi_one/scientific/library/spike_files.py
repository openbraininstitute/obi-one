"""Read SONATA spike files uploaded by users, which can't be trusted to be well-formed."""

from collections.abc import Iterator
from pathlib import Path
from typing import TypedDict

import h5py
import numpy as np
from entitysdk.models import NodePopulationSpikes

from obi_one.core.exception import ConfigValidationError
from obi_one.scientific.library.constants import MAX_SPIKE_FILE_ROWS

CHUNK_SIZE = 1_000_000


class SpikeReportMetadata(TypedDict):
    """The metadata of a `SpikeReportFile`, as `register_spike_report_file` takes it."""

    node_populations: list[NodePopulationSpikes]
    t_start: float
    t_end: float
    number_spikes: int


def open_spike_file(path: Path) -> h5py.File:
    try:
        return h5py.File(path, "r")
    except OSError as error:
        msg = "The spike file is not an HDF5 file."
        raise ConfigValidationError(msg) from error


def spike_populations(
    spike_file: h5py.File,
) -> list[tuple[str, h5py.Dataset, h5py.Dataset]]:
    """Returns the name, `node_ids` and `timestamps` of each population of a SONATA spike file.

    The rows a file declares are counted before any is read: HDF5 stores empty data cheaply, so a
    small file can declare far more rows than it could be worth reading.
    """
    group = get_local_member(
        spike_file, "spikes", h5py.Group, "The spike file has no 'spikes' group"
    )
    populations = [(name, *spike_datasets(group, name)) for name in group]
    declared_rows = sum(len(timestamps) for _, _, timestamps in populations)
    if declared_rows > MAX_SPIKE_FILE_ROWS:
        msg = (
            f"The spike file declares {declared_rows} spikes, more than the maximum of "
            f"{MAX_SPIKE_FILE_ROWS}."
        )
        raise ConfigValidationError(msg)
    return populations


def iter_spike_chunks(
    population: str, node_ids: h5py.Dataset, timestamps: h5py.Dataset
) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    """Yields the node ids and times (float64, ms) of a population, `CHUNK_SIZE` spikes at a time.

    Times are cast before anything is shifted, so float32 files lose no precision to the shift.
    """
    for first in range(0, len(timestamps), CHUNK_SIZE):
        try:
            times = timestamps[first : first + CHUNK_SIZE].astype(np.float64, copy=False)
            ids = node_ids[first : first + CHUNK_SIZE]
        except OSError as error:
            msg = f"Spike file population '{population}' can't be read: {error}"
            raise ConfigValidationError(msg) from error
        if not np.isfinite(times).all():
            msg = f"Spike file population '{population}' has non-finite spike times."
            raise ConfigValidationError(msg)
        yield ids, times


def get_local_member[T: (h5py.Group, h5py.Dataset)](
    parent: h5py.Group, name: str, kind: type[T], error: str
) -> T:
    """Returns a group or dataset stored in the file itself, as an uploaded file is untrusted.

    External links, virtual datasets and external raw storage could make h5py read other files
    of the host, so they are refused. The link is read first: resolving an external link opens
    the file it points to.
    """
    if not isinstance(parent.get(name, getlink=True), h5py.HardLink):
        msg = f"{error}: it is not a SONATA spike file."
        raise ConfigValidationError(msg)
    member = parent.get(name)
    if not isinstance(member, kind) or (
        isinstance(member, h5py.Dataset) and (member.is_virtual or member.external)
    ):
        msg = f"{error}: it is not a SONATA spike file."
        raise ConfigValidationError(msg)
    return member


def read_units(population: str, timestamps: h5py.Dataset) -> str:
    """Returns the `units` attribute of the times, `ms` when it is missing."""
    try:
        units = timestamps.attrs.get("units", "ms")
        if isinstance(units, bytes):
            units = units.decode()
    except (TypeError, ValueError, OSError) as error:
        msg = f"Spike file population '{population}' has an unreadable 'units' attribute."
        raise ConfigValidationError(msg) from error
    if not isinstance(units, str):
        msg = f"Spike file population '{population}' has a 'units' attribute that isn't a string."
        raise ConfigValidationError(msg)
    return units


def spike_datasets(group: h5py.Group, population: str) -> tuple[h5py.Dataset, h5py.Dataset]:
    """Returns the `node_ids` and `timestamps` of a population, checked as SONATA requires."""
    error = f"Spike file population '{population}' must have 'node_ids' and 'timestamps' datasets"
    population_group = get_local_member(group, population, h5py.Group, error)
    node_ids = get_local_member(population_group, "node_ids", h5py.Dataset, error)
    timestamps = get_local_member(population_group, "timestamps", h5py.Dataset, error)
    if (
        node_ids.ndim != 1
        or timestamps.ndim != 1
        or len(node_ids) != len(timestamps)
        or not np.issubdtype(node_ids.dtype, np.integer)
        or not np.issubdtype(timestamps.dtype, np.floating)
    ):
        msg = f"{error} of integer node ids and float times, of the same length."
        raise ConfigValidationError(msg)
    if (units := read_units(population, timestamps)) != "ms":
        msg = f"Spike file population '{population}' has times in '{units}', not in 'ms'."
        raise ConfigValidationError(msg)
    return node_ids, timestamps


def read_spike_report_metadata(path: Path) -> SpikeReportMetadata:
    """Reads the metadata of a SONATA spike file, in one pass over it in chunks.

    The result can be passed to entitysdk's `register_spike_report_file`.
    """
    node_populations: list[NodePopulationSpikes] = []
    t_start, t_end = np.inf, -np.inf
    with open_spike_file(path) as f:
        for population, node_ids, timestamps in spike_populations(f):
            spiking_nodes = np.empty(0, dtype=node_ids.dtype)
            for ids, times in iter_spike_chunks(population, node_ids, timestamps):
                t_start, t_end = min(t_start, times.min()), max(t_end, times.max())
                spiking_nodes = np.union1d(spiking_nodes, ids)
            node_populations.append(
                NodePopulationSpikes(
                    name=population,
                    number_spikes=len(timestamps),
                    number_spiking_nodes=len(spiking_nodes),
                )
            )
    number_spikes = sum(population["number_spikes"] for population in node_populations)
    if number_spikes == 0:
        msg = "The spike file has no spikes."
        raise ConfigValidationError(msg)
    return SpikeReportMetadata(
        node_populations=node_populations,
        t_start=float(t_start),
        t_end=float(t_end),
        number_spikes=number_spikes,
    )
