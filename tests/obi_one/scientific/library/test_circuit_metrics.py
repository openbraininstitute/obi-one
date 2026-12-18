"""Tests for circuit_metrics fetch_file integration with example circuit data."""

import shutil
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from entitysdk.exception import EntitySDKError
from entitysdk.types import FetchFileStrategy

from obi_one.scientific.library.circuit_constants import (
    MAX_UNIQUE_VALUES,
    CircuitStatsLevelOfDetail,
    EdgePopulationType,
    NodePopulationType,
)
from obi_one.scientific.library.circuit_metrics import (
    TemporaryAsset,
    _build_edge_populations,
    _build_node_populations,
    get_circuit_metrics,
    number_of_nodes_per_unique_value_from_population,
    unique_node_property_values_from_population,
)

TINY_CIRCUIT_DIR = Path("examples/data/tiny_circuits/N_10__top_nodes_dim6")

_NODE_PROPS = {
    "pop_a": {
        "population_length": 10,
        "property_list": ["mtype"],
        "property_unique_values": {"mtype": ["L5_TPC"]},
        "property_value_counts": {"mtype": {"L5_TPC": 10}},
        "dynamics_param_names": ["gNa"],
    }
}

_EDGE_PROPS = {
    "edge_a": {
        "number_of_edges": 5,
        "source_name": "src",
        "target_name": "tgt",
        "property_list": ["delay"],
        "property_stats": {"delay": {"mean": 1.0}},
        "degrees": None,
    }
}


def _make_fetch_file_side_effect(circuit_dir: Path):
    """Return a side effect that copies files from circuit_dir to output_path."""

    def _fetch_file(*, output_path, asset_path, **_kwargs):
        src = circuit_dir / asset_path
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, output_path)

    return _fetch_file


@pytest.fixture
def db_client():
    client = MagicMock()
    asset = MagicMock()
    asset.is_directory = True
    asset.label.value = "sonata_circuit"
    asset.id = uuid4()
    entity = MagicMock()
    entity.assets = [asset]
    client.get_entity.return_value = entity
    client.fetch_file.side_effect = _make_fetch_file_side_effect(TINY_CIRCUIT_DIR)
    return client


def test_get_circuit_metrics_basic(db_client):
    """Test get_circuit_metrics with real circuit data at basic level of detail."""
    result = get_circuit_metrics(
        circuit_id=str(uuid4()),
        db_client=db_client,
        level_of_detail_nodes={"_ALL_": CircuitStatsLevelOfDetail.basic},
        level_of_detail_edges={"_ALL_": CircuitStatsLevelOfDetail.basic},
    )

    assert result.number_of_biophys_node_populations == 1
    assert result.number_of_virtual_node_populations == 2
    assert result.number_of_chemical_edge_populations == 3
    assert result.number_of_electrical_edge_populations == 0
    assert "S1nonbarrel_neurons" in result.names_of_biophys_node_populations
    assert len(result.names_of_nodesets) > 0

    # Verify fetch_file was called with the correct strategy
    for call in db_client.fetch_file.call_args_list:
        assert call.kwargs["strategy"] == FetchFileStrategy.link_or_download


class TestBuildNodePopulations:
    def test_missing_name_yields_none_slot(self):
        result = _build_node_populations(
            ["pop_a", "missing"],
            _NODE_PROPS,
            NodePopulationType.biophysical,
            include_dynamics_params=True,
        )
        assert result[0] is not None
        assert result[0].dynamics_param_names == ["gNa"]
        assert result[1] is None

    def test_dynamics_params_omitted_when_flag_false(self):
        result = _build_node_populations(
            ["pop_a"],
            _NODE_PROPS,
            NodePopulationType.virtual,
            include_dynamics_params=False,
        )
        assert result[0] is not None
        assert result[0].dynamics_param_names is None
        assert result[0].population_type == NodePopulationType.virtual


class TestBuildEdgePopulations:
    def test_missing_name_yields_none_slot(self):
        result = _build_edge_populations(
            ["edge_a", "missing"],
            _EDGE_PROPS,
            EdgePopulationType.chemical,
        )
        assert result[0] is not None
        assert result[0].number_of_edges == 5
        assert result[0].source_name == "src"
        assert result[1] is None

    def test_electrical_population_type(self):
        result = _build_edge_populations(
            ["edge_a"],
            _EDGE_PROPS,
            EdgePopulationType.electrical,
        )
        assert result[0] is not None
        assert result[0].population_type == EdgePopulationType.electrical


def test_temporary_asset_cleans_up_when_fetch_fails():
    """A failed download removes the temporary folder and re-raises the entitysdk error."""
    client = MagicMock()
    client.fetch_file.side_effect = EntitySDKError("download failed")
    temporary_asset = TemporaryAsset(
        Path("circuit_config.json"), client, str(uuid4()), str(uuid4())
    )

    with pytest.raises(EntitySDKError, match="download failed"), temporary_asset:
        pass

    assert not Path(temporary_asset.temp_dir.name).exists()


class TestUniqueValueLimit:
    @staticmethod
    def _population(sizes: dict[str, int]):
        pop = MagicMock()
        pop.enumeration_names = set(sizes)
        pop.enumeration_values.side_effect = lambda name: [
            f"{name}_{i}" for i in range(sizes[name])
        ]
        pop.get_enumeration.side_effect = lambda name, _selection: list(range(sizes[name]))
        return pop

    def test_limit_does_not_depend_on_level_of_detail(self):
        assert isinstance(MAX_UNIQUE_VALUES, int)
        assert MAX_UNIQUE_VALUES >= 238  # subregion of the circuit that hit the old limit of 25

    def test_properties_up_to_the_limit_are_kept(self):
        pop = self._population({"subregion": 238, "mtype": 60})
        values = unique_node_property_values_from_population(pop, MAX_UNIQUE_VALUES)
        counts = number_of_nodes_per_unique_value_from_population(pop, MAX_UNIQUE_VALUES)
        assert {name: len(v) for name, v in values.items()} == {"subregion": 238, "mtype": 60}
        assert set(counts) == {"subregion", "mtype"}
        assert set(counts["mtype"].values()) == {1}

    def test_properties_above_the_limit_are_left_out(self):
        pop = self._population({"morphology": MAX_UNIQUE_VALUES + 1, "mtype": 60})
        values = unique_node_property_values_from_population(pop, MAX_UNIQUE_VALUES)
        counts = number_of_nodes_per_unique_value_from_population(pop, MAX_UNIQUE_VALUES)
        assert set(values) == set(counts) == {"mtype"}
