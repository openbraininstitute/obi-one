"""Read SONATA spike files uploaded by users, which can't be trusted to be well-formed."""

from collections.abc import Iterator
from pathlib import Path
from typing import TypedDict

import h5py
import numpy as np
from entitysdk.models import NodePopulationSpikes

from obi_one.core.exception import ConfigValidationError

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


def spike_populations(spike_file: h5py.File) -> Iterator[tuple[str, h5py.Dataset, h5py.Dataset]]:
    """Yields the name, `node_ids` and `timestamps` of each population of a SONATA spike file."""
    group = get_local_member(
        spike_file, "spikes", h5py.Group, "The spike file has no 'spikes' group"
    )
    for population in group:
        yield population, *spike_datasets(group, population)


def check_finite_times(population: str, times: np.ndarray) -> None:
    if not np.isfinite(times).all():
        msg = f"Spike file population '{population}' has non-finite spike times."
        raise ConfigValidationError(msg)


def get_local_member[T: (h5py.Group, h5py.Dataset)](
    parent: h5py.Group, name: str, kind: type[T], error: str
) -> T:
    """Returns a group or dataset stored in the file itself, as an uploaded file is untrusted.

    External links, virtual datasets and external raw storage could make h5py read other files
    of the host, so they are refused.
    """
    member = parent.get(name)
    if (
        not isinstance(parent.get(name, getlink=True), h5py.HardLink)
        or not isinstance(member, kind)
        or (isinstance(member, h5py.Dataset) and (member.is_virtual or member.external))
    ):
        msg = f"{error}: it is not a SONATA spike file."
        raise ConfigValidationError(msg)
    return member


def spike_datasets(group: h5py.Group, population: str) -> tuple[h5py.Dataset, h5py.Dataset]:
    """Returns the `node_ids` and `timestamps` of a population, checked as SONATA requires."""
    error = f"Spike file population '{population}' must have 'node_ids' and 'timestamps' datasets"
    population_group = get_local_member(group, population, h5py.Group, error)
    node_ids = get_local_member(population_group, "node_ids", h5py.Dataset, error)
    timestamps = get_local_member(population_group, "timestamps", h5py.Dataset, error)
    units = timestamps.attrs.get("units", "ms")
    if isinstance(units, bytes):
        units = units.decode()
    if (
        node_ids.ndim != 1
        or timestamps.ndim != 1
        or len(node_ids) != len(timestamps)
        or not np.issubdtype(node_ids.dtype, np.integer)
        or not np.issubdtype(timestamps.dtype, np.floating)
    ):
        msg = f"{error} of integer node ids and float times, of the same length."
        raise ConfigValidationError(msg)
    if units != "ms":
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
            for chunk in range(0, len(timestamps), CHUNK_SIZE):
                times = timestamps[chunk : chunk + CHUNK_SIZE]
                check_finite_times(population, times)
                t_start, t_end = min(t_start, times.min()), max(t_end, times.max())
                spiking_nodes = np.union1d(spiking_nodes, node_ids[chunk : chunk + CHUNK_SIZE])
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
