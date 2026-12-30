import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest

from obi_one.scientific.from_id.cell_morphology_from_id import CellMorphologyFromID
from obi_one.scientific.from_id.named_tuple_from_id import EMSynapseMappingInputNamedTuple
from obi_one.scientific.library.circuit import ensure_mechanisms_dir
from obi_one.scientific.library.map_em_synapses._defaults import sonata_config_for
from obi_one.scientific.tasks.em_synapse_mapping.task import (
    EMSynapseMappingTask,
)


class _FakeCollection:
    """Minimal stand-in for voxcell.CellCollection.

    Exposes a pandas-backed ``properties`` table (supporting item and ``.loc``
    assignment) and ``__len__`` reporting the node count, matching the subset of
    the CellCollection API used by EMSynapseMappingTask.
    """

    def __init__(self, n_nodes):
        self.properties = pd.DataFrame(index=range(n_nodes))
        self.orientations = None

    def __len__(self):
        return len(self.properties)


@pytest.fixture
def mock_db_client():
    return Mock()


def _resolved_neuron(pt_root_id, name, *, use_me_model=False):
    dataset_id = uuid4()
    return SimpleNamespace(
        pt_root_id=pt_root_id,
        morph_entity=SimpleNamespace(id=uuid4(), name=name),
        morph_from_id=Mock(),
        spiny_morph=Mock(),
        smooth_morph=Mock(),
        source_mesh_entity=Mock(),
        source_dataset=SimpleNamespace(id=dataset_id, name="ds"),
        cave_version=3,
        name_in_circuit="1234",
        use_me_model=use_me_model,
        phys_node_props={},
        fn_morph_h5=Path(f"morphologies/{name}.h5"),
        fn_morph_swc=Path(f"morphologies/morphology/{name}.swc"),
    )


def _make_resolved_pair():
    """Two resolved neurons sharing the same dataset id."""
    ds_id = uuid4()
    rn1 = _resolved_neuron(111, "neuron_A")
    rn2 = _resolved_neuron(222, "neuron_B")
    rn1.source_dataset = SimpleNamespace(id=ds_id, name="ds")
    rn2.source_dataset = SimpleNamespace(id=ds_id, name="ds")
    return [rn1, rn2]


def _resolved_em_dataset():
    """Stand-in for the ResolvedEMDataset returned by resolve_list_neurons."""
    em_dataset = Mock()
    em_dataset.entity.return_value = SimpleNamespace(
        id=uuid4(), name="source-ds", license=SimpleNamespace(id="lic")
    )
    return SimpleNamespace(dataset_from_id=em_dataset, cave_version=3)


def _synapses_df(pre_ids, post_id):
    return pd.DataFrame(
        {
            "pre_pt_root_id": pre_ids,
            "post_pt_root_id": [post_id] * len(pre_ids),
        }
    )


def _mapped_df(n):
    return pd.DataFrame(
        {
            "distance": np.random.default_rng(0).random(n),
            "competing_distance": np.random.default_rng(1).random(n),
        }
    )


def _make_task(
    tmp_path,
    *,
    custom_physical_edge_population_name="",
    custom_virtual_edge_population_name="",
    custom_biophysical_node_population="",
    custom_virtual_node_population="",
    include_spiny_morphologies=False,
):
    config = Mock()
    config.coordinate_output_root = tmp_path / "out"
    config.initialize.neurons = EMSynapseMappingInputNamedTuple(
        name="test",
        elements=(
            CellMorphologyFromID(id_str="test1"),
            CellMorphologyFromID(id_str="test2"),
        ),
    )
    config.advanced_options.custom_physical_edge_population_name = (
        custom_physical_edge_population_name
    )
    config.advanced_options.custom_virtual_edge_population_name = (
        custom_virtual_edge_population_name
    )
    config.advanced_options.custom_biophysical_node_population = custom_biophysical_node_population
    config.advanced_options.custom_virtual_node_population = custom_virtual_node_population
    config.advanced_options.include_spiny_morphologies = include_spiny_morphologies
    return EMSynapseMappingTask.model_construct(config=config)


_TASK_MODULE = "obi_one.scientific.tasks.em_synapse_mapping.task"


class TestEMSynapseMappingTask:
    def test_execute_requires_db_client(self, tmp_path):
        task = _make_task(tmp_path)
        with pytest.raises(ValueError, match="db_client"):
            task.execute(db_client=None)

    def test_execute_happy_path(self, tmp_path, mock_db_client):
        task = _make_task(tmp_path)
        resolved = _make_resolved_pair()
        coll_bio = _FakeCollection(len(resolved))

        # Neuron 0 (pt_root_id=111): 2 internal synapses from 222, 1 external from 999
        syns_0 = _synapses_df([222, 222, 999], 111)
        mapped_0 = _mapped_df(3)

        # Neuron 1 (pt_root_id=222): 1 internal from 111, 1 external from 888
        syns_1 = _synapses_df([111, 888], 222)
        mapped_1 = _mapped_df(2)

        # Synapses are now read directly via the EM dataset's synapse_info_df,
        # once per neuron, each returning (synapses_df, notice).
        em_ds = _resolved_em_dataset()
        em_ds.dataset_from_id.synapse_info_df.side_effect = [
            (syns_0, "notice-0"),
            (syns_1, "notice-1"),
        ]

        def fake_assemble(*_args, **_kwargs):
            mapping = _args[4] if len(_args) > 4 else _kwargs.get("mapping", [])
            return _FakeCollection(len(mapping)), []

        with (
            patch.dict(os.environ, {"CAVECLIENT_MICRONS_API_KEY": "fake-key"}),
            patch.object(EMSynapseMappingTask, "_get_execution_activity", return_value=None),
            patch(
                f"{_TASK_MODULE}.resolve_list_neurons",
                return_value=(resolved, em_ds, coll_bio, None),
            ),
            patch(f"{_TASK_MODULE}.merge_spiny_morphologies"),
            patch(
                f"{_TASK_MODULE}.map_afferents_to_spiny_morphology",
                side_effect=[(mapped_0, 0.5), (mapped_1, 0.5)],
            ),
            patch(
                f"{_TASK_MODULE}.plot_mapping_stats",
                return_value=Mock(savefig=Mock()),
            ),
            patch(f"{_TASK_MODULE}.plt"),
            patch(f"{_TASK_MODULE}.default_node_spec_for", return_value={}),
            patch(
                f"{_TASK_MODULE}.assemble_collection_from_specs",
                side_effect=fake_assemble,
            ),
            patch(f"{_TASK_MODULE}.write_nodes"),
            patch(f"{_TASK_MODULE}.write_edges"),
            patch(f"{_TASK_MODULE}.sonata_config_for", side_effect=sonata_config_for),
            patch(
                f"{_TASK_MODULE}.register_output",
                return_value="circuit-id",
            ) as mock_register,
            patch.object(EMSynapseMappingTask, "_update_execution_activity") as mock_update,
        ):
            task.execute(db_client=mock_db_client)

        mock_register.assert_called_once()
        mock_update.assert_called_once()

    def test_execute_with_me_model_props(self, tmp_path, mock_db_client):
        """Test that ME model properties are correctly merged into biophysical nodes."""
        task = _make_task(tmp_path)
        resolved = _make_resolved_pair()
        # Give the first neuron ME model properties
        resolved[0].use_me_model = True
        resolved[0].phys_node_props = {
            "model_template": np.array(["hoc:model"]),
            "@dynamics:threshold_current": np.array([0.5], dtype=np.float32),
        }
        coll_bio = _FakeCollection(len(resolved))

        syns = _synapses_df([999], 111)
        mapped = _mapped_df(1)

        em_ds = _resolved_em_dataset()
        em_ds.dataset_from_id.synapse_info_df.return_value = (syns, "notice")

        def fake_assemble(*_a, **_k):
            mapping = _a[4] if len(_a) > 4 else _k.get("mapping", [])
            return _FakeCollection(len(mapping)), []

        with (
            patch.dict(os.environ, {"CAVECLIENT_MICRONS_API_KEY": "fake-key"}),
            patch.object(EMSynapseMappingTask, "_get_execution_activity", return_value=None),
            patch(
                f"{_TASK_MODULE}.resolve_list_neurons",
                return_value=(resolved, em_ds, coll_bio, "mod"),
            ),
            patch(f"{_TASK_MODULE}.merge_spiny_morphologies"),
            patch(
                f"{_TASK_MODULE}.map_afferents_to_spiny_morphology",
                return_value=(mapped, 0.5),
            ),
            patch(
                f"{_TASK_MODULE}.plot_mapping_stats",
                return_value=Mock(savefig=Mock()),
            ),
            patch(f"{_TASK_MODULE}.plt"),
            patch(f"{_TASK_MODULE}.default_node_spec_for", return_value={}),
            patch(
                f"{_TASK_MODULE}.assemble_collection_from_specs",
                side_effect=fake_assemble,
            ),
            patch(f"{_TASK_MODULE}.write_nodes"),
            patch(f"{_TASK_MODULE}.write_edges"),
            patch(f"{_TASK_MODULE}.sonata_config_for", side_effect=sonata_config_for),
            patch(f"{_TASK_MODULE}.register_output", return_value="cid"),
            patch.object(EMSynapseMappingTask, "_update_execution_activity"),
        ):
            task.execute(db_client=mock_db_client)

        assert "model_template" in coll_bio.properties.columns
        assert "@dynamics:threshold_current" in coll_bio.properties.columns

    def test_execute_uses_custom_population_names(self, tmp_path, mock_db_client):
        """Custom population names propagate to writers and SONATA config (multi-neuron)."""
        task = _make_task(
            tmp_path,
            custom_physical_edge_population_name="my_physical_edges",
            custom_virtual_edge_population_name="my_virtual_edges",
            custom_biophysical_node_population="my_bio_nodes",
            custom_virtual_node_population="my_virt_nodes",
        )
        resolved = _make_resolved_pair()
        coll_bio = _FakeCollection(len(resolved))

        # Neuron 0 (pt_root_id=111): 2 internal from 222, 1 external from 999
        syns_0 = _synapses_df([222, 222, 999], 111)
        mapped_0 = _mapped_df(3)

        # Neuron 1 (pt_root_id=222): 1 internal from 111, 1 external from 888
        syns_1 = _synapses_df([111, 888], 222)
        mapped_1 = _mapped_df(2)

        em_ds = _resolved_em_dataset()
        em_ds.dataset_from_id.synapse_info_df.side_effect = [
            (syns_0, "notice-0"),
            (syns_1, "notice-1"),
        ]

        def fake_assemble(*_args, **_kwargs):
            mapping = _args[4] if len(_args) > 4 else _kwargs.get("mapping", [])
            return _FakeCollection(len(mapping)), []

        with (
            patch.dict(os.environ, {"CAVECLIENT_MICRONS_API_KEY": "fake-key"}),
            patch.object(EMSynapseMappingTask, "_get_execution_activity", return_value=None),
            patch(
                f"{_TASK_MODULE}.resolve_list_neurons",
                return_value=(resolved, em_ds, coll_bio, None),
            ),
            patch(f"{_TASK_MODULE}.merge_spiny_morphologies"),
            patch(
                f"{_TASK_MODULE}.map_afferents_to_spiny_morphology",
                side_effect=[(mapped_0, 0.5), (mapped_1, 0.5)],
            ),
            patch(
                f"{_TASK_MODULE}.plot_mapping_stats",
                return_value=Mock(savefig=Mock()),
            ),
            patch(f"{_TASK_MODULE}.plt"),
            patch(f"{_TASK_MODULE}.default_node_spec_for", return_value={}),
            patch(
                f"{_TASK_MODULE}.assemble_collection_from_specs",
                side_effect=fake_assemble,
            ),
            patch(f"{_TASK_MODULE}.write_nodes") as mock_write_nodes,
            patch(f"{_TASK_MODULE}.write_edges") as mock_write_edges,
            patch(
                f"{_TASK_MODULE}.sonata_config_for", side_effect=sonata_config_for
            ) as mock_sonata,
            patch(f"{_TASK_MODULE}.register_output", return_value="circuit-id"),
            patch.object(EMSynapseMappingTask, "_update_execution_activity"),
        ):
            task.execute(db_client=mock_db_client)

        # Node populations use the custom biophysical / virtual names.
        node_pop_names = [call.args[1] for call in mock_write_nodes.call_args_list]
        assert "my_bio_nodes" in node_pop_names
        assert "my_virt_nodes" in node_pop_names

        # Multi-neuron => both internal (physical) and external (virtual) edges are written.
        assert mock_write_edges.call_count == 2
        int_call, ext_call = mock_write_edges.call_args_list

        # Internal edges: physical population, biophysical -> biophysical.
        assert int_call.args[1] == "my_physical_edges"
        assert int_call.args[4] == "my_bio_nodes"
        assert int_call.args[5] == "my_bio_nodes"

        # External edges: virtual population, virtual -> biophysical.
        assert ext_call.args[1] == "my_virtual_edges"
        assert ext_call.args[4] == "my_virt_nodes"
        assert ext_call.args[5] == "my_bio_nodes"

        # The SONATA config is built with the custom names.
        sonata_kwargs = mock_sonata.call_args.kwargs
        assert sonata_kwargs["biophysical_population"] == "my_bio_nodes"
        assert sonata_kwargs["virtual_population"] == "my_virt_nodes"
        assert set(sonata_kwargs["edge_populations"]) == {"my_physical_edges", "my_virtual_edges"}

        # node_sets.json references the custom biophysical population.
        node_sets = json.loads((tmp_path / "out" / "SONATA" / "node_sets.json").read_text())
        assert node_sets["All"]["population"] == "my_bio_nodes"

    @pytest.mark.parametrize(
        ("pre_ids_per_neuron", "expected_edge_population"),
        [
            pytest.param(([222], [111]), "physical_connections", id="internal_only"),
            pytest.param(([], []), None, id="no_synapses"),
        ],
    )
    def test_execute_stages_mechanisms_without_external_edges(
        self, tmp_path, mock_db_client, pre_ids_per_neuron, expected_edge_population
    ):
        """Mechanisms are staged when there is no virtual-afferent edge population."""
        task = _make_task(tmp_path)
        resolved = _make_resolved_pair()
        coll_bio = _FakeCollection(len(resolved))

        em_ds = _resolved_em_dataset()
        em_ds.dataset_from_id.synapse_info_df.side_effect = [
            (_synapses_df(pre_ids, rn.pt_root_id), "notice")
            for pre_ids, rn in zip(pre_ids_per_neuron, resolved, strict=True)
        ]

        with (
            patch.dict(os.environ, {"CAVECLIENT_MICRONS_API_KEY": "fake-key"}),
            patch.object(EMSynapseMappingTask, "_get_execution_activity", return_value=None),
            patch(
                f"{_TASK_MODULE}.resolve_list_neurons",
                return_value=(resolved, em_ds, coll_bio, None),
            ),
            patch(f"{_TASK_MODULE}.merge_spiny_morphologies"),
            patch(
                f"{_TASK_MODULE}.map_afferents_to_spiny_morphology",
                side_effect=[(_mapped_df(len(pre_ids)), 0.5) for pre_ids in pre_ids_per_neuron],
            ),
            patch(f"{_TASK_MODULE}.plot_mapping_stats", return_value=Mock(savefig=Mock())),
            patch(f"{_TASK_MODULE}.plt"),
            patch(f"{_TASK_MODULE}.write_nodes"),
            patch(f"{_TASK_MODULE}.write_edges"),
            patch(
                f"{_TASK_MODULE}.ensure_mechanisms_dir", wraps=ensure_mechanisms_dir
            ) as mock_ensure_mechanisms_dir,
            patch(f"{_TASK_MODULE}.register_output", return_value="circuit-id"),
            patch.object(EMSynapseMappingTask, "_update_execution_activity"),
        ):
            task.execute(db_client=mock_db_client)

        config_path = tmp_path / "out" / "SONATA" / "circuit_config.json"
        mock_ensure_mechanisms_dir.assert_called_once_with(config_path, expected_edge_population)
        config = json.loads(config_path.read_text())
        assert config["components"]["mechanisms_dir"] == "$BASE_DIR/mod"
        assert {path.name for path in config_path.parent.joinpath("mod").glob("*.mod")} == {
            "ProbAMPANMDA_EMS.mod",
            "ProbGABAAB_EMS.mod",
        }
