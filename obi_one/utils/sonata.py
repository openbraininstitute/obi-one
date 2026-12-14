import json
from collections.abc import Iterable
from pathlib import Path

import h5py
import libsonata
import numpy as np

# HDF5 chunk length of the spike datasets: 128 kB of float64 / uint64 values.
SPIKE_FILE_CHUNK_SIZE = 2**14


def write_simulation_config(config: dict, output_path: Path) -> None:
    """Write simulation config to file."""
    serialized_data = json.dumps(config, indent=2)

    # ensure config is compatible with libsonata
    libsonata.SimulationConfig(serialized_data, ".")

    output_path.write_text(serialized_data, encoding="utf-8")


def write_spike_chunks(
    gids_by_population: dict[str, list[int]],
    chunks: Iterable[tuple[np.ndarray, np.ndarray]],
    spike_file: Path,
) -> None:
    """Write time-sorted spike chunks to a SONATA spike file, appending one chunk at a time.

    Args:
        gids_by_population: Node IDs of the spike sources, per population. Source index ``i``
            is the ``i``-th node ID when the populations are concatenated in this order.
        chunks: Spike times in ms and source indices, sorted by time within and across chunks.
        spike_file: Output path. Spike file format specs:
            https://github.com/AllenInstitute/sonata/blob/master/docs/SONATA_DEVELOPER_GUIDE.md#spike-file
    """
    source_population = np.repeat(
        np.arange(len(gids_by_population)), [len(gids) for gids in gids_by_population.values()]
    )
    source_gid = np.concatenate(
        [np.asarray(gids, dtype=np.uint64) for gids in gids_by_population.values()]
    )
    spike_file.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(spike_file, "w") as f:
        datasets = []
        for population in gids_by_population:
            group = f.create_group(f"/spikes/{population}")
            timestamps = _create_appendable_dataset(group, "timestamps", np.float64)
            timestamps.attrs["units"] = "ms"
            datasets.append((timestamps, _create_appendable_dataset(group, "node_ids", np.uint64)))

        for times, sources in chunks:
            spike_population = source_population[sources]
            for population_index, (timestamps, node_ids) in enumerate(datasets):
                in_population = spike_population == population_index
                _append(timestamps, times[in_population])
                _append(node_ids, source_gid[sources[in_population]])


def _create_appendable_dataset(group: h5py.Group, name: str, dtype: type) -> h5py.Dataset:
    return group.create_dataset(
        name, shape=(0,), maxshape=(None,), dtype=dtype, chunks=(SPIKE_FILE_CHUNK_SIZE,)
    )


def _append(dataset: h5py.Dataset, values: np.ndarray) -> None:
    size = dataset.shape[0]
    dataset.resize((size + values.size,))
    dataset[size:] = values
