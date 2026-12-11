import io
import json
import operator
import shutil
from pathlib import Path

import h5py
import libsonata
import numpy as np
import pytest
from pydantic import ValidationError

from obi_one.scientific.library import circuit_synapses as module
from obi_one.scientific.library.circuit_synapses import CircuitSynapses, worst_case_share

from tests.utils import CIRCUIT_DIR

CELLS = "S1nonbarrel_neurons"
VPM = "VPM__S1nonbarrel_neurons__chemical"
POM = "POm__S1nonbarrel_neurons__chemical"
N_CELLS = 10
N_SYNAPSES = 471 + 260 + 176


@pytest.fixture
def circuit(tmp_path):
    directory = tmp_path / "circuit"
    shutil.copytree(CIRCUIT_DIR / "N_10__top_nodes_dim6", directory)
    return directory / "circuit_config.json"


@pytest.fixture
def synapses(circuit):
    return CircuitSynapses.from_circuit_config_file(circuit)


def synapses_onto(circuit, cells):
    """Count the edges onto the cells with libsonata, over every edge population of the circuit."""
    config = libsonata.CircuitConfig.from_file(str(circuit))
    return sum(
        config.edge_population(name).afferent_edges(cells).flat_size
        for name in config.edge_populations
        if config.edge_population(name).target == CELLS
    )


def merge_pom_into_vpm_file(circuit):
    """Make one edges file hold two populations, VPM and POm."""
    directory = circuit.parent
    with (
        h5py.File(directory / POM / "edges.h5", "r") as source,
        h5py.File(directory / VPM / "edges.h5", "r+") as target,
    ):
        source.copy(source[f"edges/{POM}"], target["edges"], name=POM)
    (directory / POM / "edges.h5").unlink()
    config = json.loads(circuit.read_text())
    edges = config["networks"]["edges"]
    pom = next(e for e in edges if POM in e["populations"])
    next(e for e in edges if VPM in e["populations"])["populations"][POM] = pom["populations"][POM]
    edges.remove(pom)
    circuit.write_text(json.dumps(config))


def open_recording(opened):
    def open_edges_file(path):
        opened.append(path)
        return Path(path).open("rb")

    return open_edges_file


class TestFromCircuitConfigFile:
    def test_the_synapses_of_each_cell_are_those_of_all_its_edge_populations(
        self, circuit, synapses
    ):
        assert list(synapses.population_sizes) == [CELLS]
        assert estimated(synapses) == 0
        assert exact(synapses).tolist() == [synapses_onto(circuit, [i]) for i in range(N_CELLS)]

    def test_the_total_is_the_edges_onto_the_cells(self, synapses):
        assert exact(synapses).sum() == N_SYNAPSES

    def test_the_synapses_are_kept_by_source_population(self, circuit, synapses):
        assert sorted(synapses.exact[CELLS]) == sorted(["S1nonbarrel_neurons", "VPM", "POm"])
        by_source = synapses.count_by_source({CELLS: list(range(N_CELLS))})
        assert by_source["VPM"] == vpm_edges(circuit)
        assert sum(by_source.values()) == N_SYNAPSES

    def test_each_edges_file_is_opened_once(self, circuit):
        opened = []

        CircuitSynapses.from_circuit_config_file(circuit, open_recording(opened))

        config = libsonata.CircuitConfig.from_file(str(circuit))
        assert sorted(opened) == sorted(
            config.edge_population_properties(n).elements_path for n in config.edge_populations
        )

    def test_the_populations_of_one_edges_file_are_all_counted(self, circuit, synapses):
        merge_pom_into_vpm_file(circuit)
        opened = []

        merged = CircuitSynapses.from_circuit_config_file(circuit, open_recording(opened))

        assert len(opened) == 2
        assert np.array_equal(exact(merged), exact(synapses))

    def test_a_large_index_is_not_read_and_its_population_is_counted_in_total(
        self, circuit, monkeypatch
    ):
        monkeypatch.setattr(module, "MAX_INDEX_BYTES", 0)

        counted_in_total = CircuitSynapses.from_circuit_config_file(circuit)

        assert estimated(counted_in_total) == N_SYNAPSES
        assert exact(counted_in_total) is None

    def test_edges_onto_a_virtual_population_are_left_out(self, circuit):
        config = json.loads(circuit.read_text())
        for nodes in config["networks"]["nodes"]:
            for population in nodes["populations"].values():
                population["type"] = "virtual"
        circuit.write_text(json.dumps(config))

        assert CircuitSynapses.from_circuit_config_file(circuit).population_sizes == {}

    def test_electrical_synapses_are_left_out(self, circuit):
        circuit.write_text(circuit.read_text().replace('"chemical"', '"electrical"'))

        assert (
            count(CircuitSynapses.from_circuit_config_file(circuit), {CELLS: list(range(N_CELLS))})
            == 0
        )

    def test_an_edges_file_without_indices_is_counted_in_total(self, circuit):
        with h5py.File(circuit.parent / VPM / "edges.h5", "r+") as f:
            del f[f"edges/{VPM}/indices"]

        counted = CircuitSynapses.from_circuit_config_file(circuit)

        assert estimated(counted) == vpm_edges(circuit)
        assert exact(counted).sum() + estimated(counted) == N_SYNAPSES

    @pytest.mark.parametrize("dataset", ["node_id_to_ranges", "range_to_edge_id"])
    def test_an_index_missing_a_dataset_is_counted_in_total(self, circuit, dataset):
        with h5py.File(circuit.parent / VPM / "edges.h5", "r+") as f:
            del f[f"edges/{VPM}/indices/target_to_source/{dataset}"]

        assert CircuitSynapses.from_circuit_config_file(circuit).estimated[CELLS] == {
            "VPM": vpm_edges(circuit)
        }

    def test_an_index_without_its_last_cells_is_counted_in_total(self, circuit):
        """One synaptome writer leaves the last target cell out of the index."""
        rewrite_node_ranges(circuit, operator.itemgetter(slice(-1)))

        assert CircuitSynapses.from_circuit_config_file(circuit).estimated[CELLS] == {
            "VPM": vpm_edges(circuit)
        }

    def test_rows_of_an_index_beyond_the_population_are_ignored(self, circuit, synapses):
        """Another writer pads the index with empty rows beyond the population."""
        rewrite_node_ranges(
            circuit, lambda ranges: np.vstack([ranges, np.repeat(ranges[-1:, 1:], 2, axis=1)])
        )

        padded = CircuitSynapses.from_circuit_config_file(circuit)

        assert estimated(padded) == 0
        assert np.array_equal(exact(padded), exact(synapses))

    def test_an_index_pointing_past_its_ranges_is_counted_in_total(self, circuit):
        rewrite_node_ranges(circuit, lambda ranges: ranges + 1000)

        assert CircuitSynapses.from_circuit_config_file(circuit).estimated[CELLS] == {
            "VPM": vpm_edges(circuit)
        }

    def test_a_population_missing_from_its_file_is_left_out(self, circuit, caplog):
        missing = vpm_edges(circuit)
        with h5py.File(circuit.parent / VPM / "edges.h5", "r+") as f:
            f.move(f"edges/{VPM}", "edges/renamed")

        counted = CircuitSynapses.from_circuit_config_file(circuit)

        assert exact(counted).sum() == N_SYNAPSES - missing
        assert f"{VPM} of" in caplog.text

    def test_an_edges_file_that_cannot_be_opened_fails_the_count(self, circuit):
        def refuse(_path):
            msg = "Expected 206 for a range request, got 200"
            raise OSError(msg)

        with pytest.raises(OSError, match="206"):
            CircuitSynapses.from_circuit_config_file(circuit, refuse)

    def test_a_read_error_after_the_open_fails_the_count(self, circuit, monkeypatch):
        """A failed range request while reading a population is not a missing population."""

        class FailingAfterOpen(io.FileIO):
            opened = False

            def readinto(self, buffer):
                if self.opened:
                    msg = "Expected 206 for a range request, got 503"
                    raise OSError(msg)
                return super().readinto(buffer)

        class OpenedFile(h5py.File):
            def __init__(self, edges_file, *args, **kwargs):
                super().__init__(edges_file, *args, **kwargs)
                edges_file.opened = True

        monkeypatch.setattr(module.h5py, "File", OpenedFile)

        with pytest.raises(OSError, match="503"):
            CircuitSynapses.from_circuit_config_file(
                circuit, lambda path: FailingAfterOpen(path, "r")
            )


def count(synapses, node_ids):
    return round(sum(synapses.count_by_source(node_ids).values()))


def exact(synapses):
    """Return each cell's exact synapses, summed over the source populations, or None."""
    by_source = synapses.exact.get(CELLS, {})
    return sum(by_source.values()) if by_source else None


def estimated(synapses):
    return sum(synapses.estimated.get(CELLS, {}).values())


def vpm_edges(circuit):
    with h5py.File(circuit.parent / VPM / "edges.h5", "r") as f:
        return f[f"edges/{VPM}/source_node_id"].shape[0]


def rewrite_node_ranges(circuit, change):
    with h5py.File(circuit.parent / VPM / "edges.h5", "r+") as f:
        index = f[f"edges/{VPM}/indices/target_to_source"]
        ranges = change(index["node_id_to_ranges"][:])
        del index["node_id_to_ranges"]
        index["node_id_to_ranges"] = ranges


class TestSaveAndLoad:
    @pytest.mark.parametrize("max_index_bytes", [module.MAX_INDEX_BYTES, 0])
    def test_the_file_holds_the_counts_per_cell_and_in_total(
        self, circuit, tmp_path, monkeypatch, max_index_bytes
    ):
        monkeypatch.setattr(module, "MAX_INDEX_BYTES", max_index_bytes)
        synapses = CircuitSynapses.from_circuit_config_file(circuit)
        path = tmp_path / "synapses.npz"

        synapses.save(path)
        loaded = CircuitSynapses.load(path)

        assert loaded.population_sizes == synapses.population_sizes
        assert loaded.estimated == synapses.estimated
        assert loaded.exact.keys() == synapses.exact.keys()
        for population, by_source in synapses.exact.items():
            assert loaded.exact[population].keys() == by_source.keys()
            for source, counts in by_source.items():
                assert np.array_equal(loaded.exact[population][source], counts)

    def test_a_circuit_without_synapses_saves_and_loads(self, tmp_path):
        path = tmp_path / "synapses.npz"

        CircuitSynapses().save(path)

        assert CircuitSynapses.load(path).population_sizes == {}


class TestCountSynapses:
    def test_all_the_cells(self, synapses):
        assert count(synapses, {CELLS: list(range(N_CELLS))}) == N_SYNAPSES

    @pytest.mark.parametrize("seed", range(10))
    def test_any_subset_of_the_cells_has_the_edges_onto_it(self, circuit, synapses, seed):
        rng = np.random.default_rng(seed)
        cells = sorted(rng.choice(N_CELLS, int(rng.integers(1, N_CELLS)), replace=False).tolist())

        assert count(synapses, {CELLS: cells}) == synapses_onto(circuit, cells)

    def test_no_cells_count_no_synapses(self, synapses):
        assert count(synapses, {CELLS: []}) == 0
        assert count(synapses, {}) == 0

    def test_a_population_without_synapses_counts_nothing(self, synapses):
        assert count(synapses, {"VPM": [0, 1], CELLS: [0]}) == count(synapses, {CELLS: [0]})

    def test_the_estimate_is_rounded_to_an_integer(self):
        synapses = CircuitSynapses(
            population_sizes={"cells": 10}, estimated={"cells": {"virtual": 7}}
        )

        assert count(synapses, {"cells": [0]}) == 2

    def test_ids_outside_the_population_or_repeated_are_ignored(self, synapses):
        assert count(synapses, {CELLS: [0, 0, N_CELLS, -1]}) == count(synapses, {CELLS: [0]})


class TestWorstCaseShare:
    def test_a_part_gets_its_share_times_the_factor(self):
        assert worst_case_share(1, 10) == pytest.approx(
            module.WORST_CASE_SUBSET_DENSITY_VS_AVERAGE / 10
        )

    def test_the_share_is_capped_at_the_whole(self):
        assert worst_case_share(5, 10) == pytest.approx(1.0)

    def test_an_empty_whole_is_all_of_it(self):
        assert worst_case_share(3, 0) == pytest.approx(1.0)


class TestEstimatedSynapses:
    """A node set gets its share of a population counted in total, times a margin."""

    SYNAPSES = CircuitSynapses(
        population_sizes={"cells": 4},
        exact={"cells": {"cells": np.array([1, 2, 3, 4], dtype=np.uint32)}},
        estimated={"cells": {"virtual": 1000}},
    )

    def test_all_the_cells_get_the_total(self):
        assert count(self.SYNAPSES, {"cells": [0, 1, 2, 3]}) == 1010

    def test_a_subset_gets_its_share_times_the_margin(self):
        assert count(self.SYNAPSES, {"cells": [0]}) == round(
            1 + 1000 * module.WORST_CASE_SUBSET_DENSITY_VS_AVERAGE / 4
        )

    def test_the_share_is_capped_at_the_total(self):
        assert count(self.SYNAPSES, {"cells": [0, 1]}) == 3 + 1000

    def test_each_source_keeps_its_own_count(self):
        assert self.SYNAPSES.count_by_source({"cells": [0]}) == {
            "cells": 1,
            "virtual": 1000 * module.WORST_CASE_SUBSET_DENSITY_VS_AVERAGE / 4,
        }


class TestCircuitSynapsesAreFrozen:
    """They are read once and not changed."""

    def test_the_fields_cannot_be_replaced(self, synapses):
        with pytest.raises(ValidationError, match="frozen"):
            synapses.population_sizes = {}
