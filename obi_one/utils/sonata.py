import itertools
import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path

import h5py
import libsonata
import numpy as np
from numpy.typing import ArrayLike

# HDF5 chunk length of the spike datasets: 128 kB of float64 / uint64 values.
SPIKE_FILE_CHUNK_SIZE = 2**14


def write_simulation_config(config: dict, output_path: Path) -> None:
    """Write simulation config to file."""
    serialized_data = json.dumps(config, indent=2)

    # ensure config is compatible with libsonata
    libsonata.SimulationConfig(serialized_data, ".")

    output_path.write_text(serialized_data, encoding="utf-8")


def write_spike_chunks(
    gids_by_population: Mapping[str, Sequence[int] | np.ndarray],
    chunks: Iterable[tuple[np.ndarray, np.ndarray]],
    spike_file: Path,
) -> None:
    """Write time-sorted spike chunks to a SONATA spike file, appending one chunk at a time.

    Spikes go to resizable datasets in HDF5 chunks of ``SPIKE_FILE_CHUNK_SIZE`` values, except when
    they all come in one chunk smaller than that: then fixed-size datasets are written, so a small
    file isn't padded to whole HDF5 chunks.

    Args:
        gids_by_population: Node IDs of the spike sources, per population. Source index ``i``
            is the ``i``-th node ID when the populations are concatenated in this order.
        chunks: Spike times in ms and source indices, sorted by time within and across chunks.
        spike_file: Output path. Spike file format specs:
            https://github.com/AllenInstitute/sonata/blob/master/docs/SONATA_DEVELOPER_GUIDE.md#spike-file
    """
    sizes = [len(gids) for gids in gids_by_population.values()]
    source_ranges = list(itertools.pairwise(np.cumsum([0, *sizes])))
    source_gid = np.concatenate(
        [np.asarray(gids, dtype=np.uint64) for gids in gids_by_population.values()]
    )

    def by_population(
        times: np.ndarray, sources: np.ndarray
    ) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        for first, last in source_ranges:
            in_population = (sources >= first) & (sources < last)
            yield times[in_population], source_gid[sources[in_population]]

    spike_file.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(spike_file, "w") as f:
        chunks = iter(chunks)
        first_chunk = next(chunks, (np.empty(0), np.empty(0, dtype=int)))
        is_small = first_chunk[0].size < SPIKE_FILE_CHUNK_SIZE
        # Only a first chunk smaller than one HDF5 chunk is held while the next one is drawn
        next_chunks = list(itertools.islice(chunks, 1)) if is_small else []
        resizable = not is_small or bool(next_chunks)
        datasets = _create_spike_datasets(
            f, list(gids_by_population), by_population(*first_chunk), resizable=resizable
        )
        for chunk in itertools.chain(next_chunks, chunks):
            _append_spikes(datasets, by_population(*chunk))


def _create_spike_datasets(
    f: h5py.File,
    populations: list[str],
    first_spikes: Iterable[tuple[np.ndarray, np.ndarray]],
    *,
    resizable: bool,
) -> list[tuple[h5py.Dataset, h5py.Dataset]]:
    options = {"maxshape": (None,), "chunks": (SPIKE_FILE_CHUNK_SIZE,)} if resizable else {}
    datasets = []
    for population, (times, node_ids) in zip(populations, first_spikes, strict=True):
        group = f.create_group(f"/spikes/{population}")
        timestamps_dataset = group.create_dataset("timestamps", data=times, **options)
        timestamps_dataset.attrs["units"] = "ms"
        datasets.append(
            (timestamps_dataset, group.create_dataset("node_ids", data=node_ids, **options))
        )
    return datasets


def _append_spikes(
    datasets: list[tuple[h5py.Dataset, h5py.Dataset]],
    spikes: Iterable[tuple[np.ndarray, np.ndarray]],
) -> None:
    # A function, so the per-population copies are freed before the next chunk is drawn
    for (timestamps_dataset, node_ids_dataset), (times, node_ids) in zip(
        datasets, spikes, strict=True
    ):
        _append(timestamps_dataset, times)
        _append(node_ids_dataset, node_ids)


def _append(dataset: h5py.Dataset, values: np.ndarray) -> None:
    size = dataset.shape[0]
    dataset.resize((size + values.size,))
    dataset[size:] = values


def write_spike_arrays(
    spike_arrays_by_population: Mapping[str, tuple[ArrayLike, ArrayLike]],
    spike_file: Path,
) -> None:
    """Writes `(node_ids, timestamps)` of each population to a SONATA spike file, sorted by time."""
    Path(spike_file).parent.mkdir(parents=True, exist_ok=True)

    with h5py.File(spike_file, "w") as f:
        for population, (node_ids, times) in spike_arrays_by_population.items():
            sort_idx = np.argsort(times, kind="stable")
            sorted_times = np.asarray(times, dtype=np.float64)[sort_idx]
            sorted_gids = np.asarray(node_ids, dtype=np.uint64)[sort_idx]

            pop = f.create_group(f"/spikes/{population}")
            ts = pop.create_dataset("timestamps", data=sorted_times)
            pop.create_dataset("node_ids", data=sorted_gids)
            ts.attrs["units"] = "ms"
