"""Count the synapses onto each cell of a circuit from the indices of its edge files.

See docs/circuit-simulation-resources.md.
"""

import io
import logging
from collections import Counter
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Self

import h5py
import libsonata
import numpy as np
from pydantic import BaseModel, ConfigDict

from obi_one.scientific.library.circuit_constants import (
    TYPES_OF_BIOPHYS_NODES,
    TYPES_OF_CHEMICAL_SYNS,
)

L = logging.getLogger(__name__)

MAX_INDEX_BYTES = 32 * 1024 * 1024
INDEX_ROW_BYTES = 16
WORST_CASE_SUBSET_DENSITY_VS_AVERAGE = 2.5


def worst_case_share(part: float, whole: float) -> float:
    """Return the share of a whole's synapses (or weights) that a part of its members may hold.

    The part may be denser than average, up to ``WORST_CASE_SUBSET_DENSITY_VS_AVERAGE`` times;
    the share is capped at all of it, and is all of it for an empty whole.
    """
    if whole <= 0:
        return 1.0
    return min(1.0, WORST_CASE_SUBSET_DENSITY_VS_AVERAGE * part / whole)


def _exact_synapses_per_cell(group: h5py.Group, size: int, n_edges: int) -> np.ndarray | None:
    """Return the edges onto each node from the ``target_to_source`` index, or None if unusable."""
    if "indices/target_to_source" not in group:
        return None
    index = group["indices/target_to_source"]
    if "node_id_to_ranges" not in index or "range_to_edge_id" not in index:
        return None
    node_ranges_ds, ranges_ds = index["node_id_to_ranges"], index["range_to_edge_id"]
    if (
        min(node_ranges_ds.shape[0], size) + ranges_ds.shape[0]
    ) * INDEX_ROW_BYTES > MAX_INDEX_BYTES:
        return None
    first, last = node_ranges_ds[:size].astype(np.int64).reshape(-1, 2).T
    ranges = ranges_ds[:].astype(np.int64).reshape(-1, 2)
    edges_per_range = np.diff(ranges, axis=1).ravel()
    if (
        np.any(edges_per_range < 0)
        or np.any(last < first)
        or first.min(initial=0) < 0
        or last.max(initial=0) > len(ranges)
    ):
        return None
    cumulative = np.concatenate([[0], np.cumsum(edges_per_range)])
    counts = cumulative[last] - cumulative[first]
    counts = np.pad(counts, (0, size - len(counts)))
    if counts.sum() != n_edges:
        return None
    return counts


def _attribute(dataset: h5py.Dataset, name: str) -> str:
    value = dataset.attrs[name]
    return value.decode() if isinstance(value, bytes) else str(value)


def _biophysical_population_sizes(config: libsonata.CircuitConfig) -> dict[str, int]:
    return {
        name: size
        for name in config.node_populations
        if config.node_population_properties(name).type in TYPES_OF_BIOPHYS_NODES
        and (size := config.node_population(name).size)
    }


def _chemical_edge_populations_by_file(config: libsonata.CircuitConfig) -> dict[str, list[str]]:
    populations_by_file: dict[str, list[str]] = {}
    for name in config.edge_populations:
        properties = config.edge_population_properties(name)
        if properties.type in TYPES_OF_CHEMICAL_SYNS:
            populations_by_file.setdefault(properties.elements_path, []).append(name)
    return populations_by_file


class CircuitSynapses(BaseModel):
    """Synapse counts onto the cells of the biophysical populations of a circuit.

    Attributes:
        population_sizes: Number of cells of each biophysical population.
        exact: Synapses per cell, by population and source population, from the edge
            populations whose index was read.
        estimated: Total synapses by population and source population, from the edge
            populations that could only be counted in total.
    """

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    population_sizes: dict[str, int] = {}
    exact: dict[str, dict[str, np.ndarray]] = {}
    estimated: dict[str, dict[str, int]] = {}

    @classmethod
    def from_circuit_config_file(
        cls,
        circuit_config_path: str | Path,
        open_edges_file: Callable[[str], io.IOBase] | None = None,
    ) -> Self:
        """Count the synapses of the circuit of a config file, see ``from_circuit_config``."""
        return cls.from_circuit_config(
            libsonata.CircuitConfig.from_file(str(circuit_config_path)), open_edges_file
        )

    @classmethod
    def from_circuit_config(
        cls,
        config: libsonata.CircuitConfig,
        open_edges_file: Callable[[str], io.IOBase] | None = None,
    ) -> Self:
        """Count the synapses onto each cell of every biophysical population of a circuit.

        An edges file that cannot be opened fails the count.

        Args:
            config: Config of a circuit whose node files are on disk.
            open_edges_file: Opens an edges file given its path in the config; opens the path
                itself by default.
        """
        sizes = _biophysical_population_sizes(config)
        exact: dict[str, dict[str, np.ndarray]] = {target: {} for target in sizes}
        estimated: dict[str, dict[str, int]] = {target: {} for target in sizes}
        for path, names in _chemical_edge_populations_by_file(config).items():
            opened = open_edges_file(path) if open_edges_file else nullcontext(path)
            with opened as edges_file, h5py.File(edges_file, "r") as f:
                for name in names:
                    try:
                        group = f["edges"][name]
                        target = _attribute(group["target_node_id"], "node_population")
                        source = _attribute(group["source_node_id"], "node_population")
                        n_edges = group["source_node_id"].shape[0]
                    except (KeyError, OSError, ValueError) as e:
                        L.warning("Edge population %s of %s is not counted: %s", name, path, e)
                        continue
                    if target not in sizes:
                        continue
                    counts = _exact_synapses_per_cell(group, sizes[target], n_edges)
                    if counts is None:
                        L.info(
                            "Edge population %s: %d synapses, not counted per cell", name, n_edges
                        )
                        estimated[target][source] = estimated[target].get(source, 0) + n_edges
                    else:
                        total = exact[target].get(source, 0)
                        exact[target][source] = (total + counts).astype(np.uint32)
        return cls(population_sizes=sizes, exact=exact, estimated=estimated)

    @classmethod
    def load(cls, path: Path) -> Self:
        """Load counts written by ``save``."""
        with np.load(path) as f:
            parts = [(tuple(key.split("/")), f[key]) for key in f.files]
        sizes = {key[1]: int(value) for key, value in parts if key[0] == "size"}
        return cls(
            population_sizes=sizes,
            exact={
                target: {k[2]: v for k, v in parts if k[:2] == ("exact", target)}
                for target in sizes
            },
            estimated={
                target: {k[2]: int(v) for k, v in parts if k[:2] == ("estimated", target)}
                for target in sizes
            },
        )

    def save(self, path: Path) -> None:
        """Write the counts to an ``.npz`` file."""
        arrays = {
            f"size/{target}": np.array(size) for target, size in self.population_sizes.items()
        }
        for target, by_source in self.exact.items():
            for source, counts in by_source.items():
                arrays[f"exact/{target}/{source}"] = counts
        for target, by_source in self.estimated.items():
            for source, total in by_source.items():
                arrays[f"estimated/{target}/{source}"] = np.array(total)
        np.savez(path, allow_pickle=False, **arrays)

    def count_by_source(self, node_ids: dict[str, list[int]]) -> dict[str, float]:
        """Return the number of synapses onto the given cells from each source population.

        Args:
            node_ids: The cells, by population. Ids outside a population, repeated, or of a
                population that is not biophysical are ignored.
        """
        counts: Counter[str] = Counter()
        for population, ids in node_ids.items():
            if population in self.population_sizes:
                counts.update(self._population_count_by_source(population, ids))
        return dict(counts)

    def count(self, node_ids: dict[str, list[int]]) -> int:
        """Return the number of synapses onto the given cells."""
        return round(sum(self.count_by_source(node_ids).values()))

    def _population_count_by_source(
        self, population: str, ids: list[int] | np.ndarray
    ) -> Counter[str]:
        size = self.population_sizes[population]
        ids = np.unique(np.asarray(ids, dtype=np.int64))
        ids = ids[(ids >= 0) & (ids < size)]
        counts: Counter[str] = Counter(
            {
                source: float(c[ids].sum(dtype=np.int64))
                for source, c in self.exact.get(population, {}).items()
            }
        )
        # Populations counted in total have no per-cell counts: the node set gets its worst-case
        # share of their total, so that the memory of the simulation is not underestimated.
        worst_case_fraction_of_total = worst_case_share(len(ids), size)
        counts.update(
            {
                source: synapses * worst_case_fraction_of_total
                for source, synapses in self.estimated.get(population, {}).items()
            }
        )
        return counts
