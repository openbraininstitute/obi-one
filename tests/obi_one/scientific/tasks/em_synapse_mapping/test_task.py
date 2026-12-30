import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pandas as pd
import pytest

from obi_one.scientific.from_id.cell_morphology_from_id import CellMorphologyFromID
from obi_one.scientific.from_id.memodel_from_id import MEModelFromID
from obi_one.scientific.from_id.named_tuple_from_id import EMSynapseMappingInputNamedTuple
from obi_one.scientific.library.map_em_synapses._defaults import sonata_config_for
from obi_one.scientific.tasks.em_synapse_mapping.task import EMSynapseMappingTask

_TASK_MODULE = "obi_one.scientific.tasks.em_synapse_mapping.task"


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


@pytest.fixture
def resolved_neuron():
    return SimpleNamespace(
        pt_root_id=42,
        morph_entity=SimpleNamespace(id=uuid4(), name="morph_A"),
        morph_from_id=Mock(),
        spiny_morph=SimpleNamespace(morphology=SimpleNamespace(name="morph_A")),
        smooth_morph=Mock(),
        source_mesh_entity=Mock(),
        source_dataset=SimpleNamespace(id=uuid4(), name="ds"),
        cave_version=3,
        use_me_model=False,
        phys_node_props={},
        name_in_circuit="1234",
        fn_morph_h5=Path("morph_A.h5"),
        fn_morph_swc=Path("morphologies/morphology/morph_A.swc"),
    )


@pytest.fixture
def resolved_em_dataset():
    """Stand-in for the ResolvedEMDataset returned by resolve_list_neurons."""
    em_dataset = Mock()
    em_dataset.entity.return_value = SimpleNamespace(
        id=uuid4(), name="source-ds", license=SimpleNamespace(id="lic")
    )
    return SimpleNamespace(dataset_from_id=em_dataset, cave_version=3)


@pytest.fixture
def synapses_df():
    return pd.DataFrame({"pre_pt_root_id": [100, 100, 200], "post_pt_root_id": [42, 42, 42]})


@pytest.fixture
def mapped_synapses_df():
    return pd.DataFrame({"distance": [0.1, 0.2, 0.3], "competing_distance": [0.5, 0.6, 0.7]})


def _make_task(
    tmp_path,
    *,
    custom_physical_edge_population_name="",
    custom_virtual_edge_population_name="",
    custom_biophysical_node_population="",
    custom_virtual_node_population="",
    neuron_input=None,
):
    """Build a single-neuron task using the unified config shape."""
    config = Mock()
    config.coordinate_output_root = tmp_path / "out"
    config.initialize.neurons = EMSynapseMappingInputNamedTuple(
        name="test", elements=(neuron_input or CellMorphologyFromID(id_str="test"),)
    )
    config.advanced_options.custom_physical_edge_population_name = (
        custom_physical_edge_population_name
    )
    config.advanced_options.custom_virtual_edge_population_name = (
        custom_virtual_edge_population_name
    )
    config.advanced_options.custom_biophysical_node_population = custom_biophysical_node_population
    config.advanced_options.custom_virtual_node_population = custom_virtual_node_population
    config.advanced_options.include_spiny_morphologies = False
    return EMSynapseMappingTask.model_construct(config=config)


class TestEMSynapseMappingTask:
    def test_execute_requires_db_client(self, tmp_path):
        task = _make_task(tmp_path)
        with pytest.raises(ValueError, match="db_client"):
            task.execute(db_client=None)

    def test_execute_single_neuron_happy_path(
        self,
        tmp_path,
        mock_db_client,
        resolved_neuron,
        resolved_em_dataset,
        synapses_df,
        mapped_synapses_df,
    ):
        task = _make_task(tmp_path)
        coll_bio = _FakeCollection(1)
        # Synapse data is now read directly from the EM dataset's synapse_info_df.
        resolved_em_dataset.dataset_from_id.synapse_info_df.return_value = (synapses_df, "notice")

        def fake_assemble(*_args, **_kwargs):
            mapping = _args[4] if len(_args) > 4 else _kwargs.get("mapping", [])
            return _FakeCollection(len(mapping)), []

        with (
            patch.dict(os.environ, {"CAVECLIENT_MICRONS_API_KEY": "fake-key"}),
            patch.object(
                EMSynapseMappingTask,
                "_get_execution_activity",
                return_value=None,
            ),
            patch(
                f"{_TASK_MODULE}.resolve_list_neurons",
                return_value=([resolved_neuron], resolved_em_dataset, coll_bio, None),
            ) as mock_resolve,
            patch(
                f"{_TASK_MODULE}.map_afferents_to_spiny_morphology",
                return_value=(mapped_synapses_df, 0.5),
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
            patch(
                f"{_TASK_MODULE}.register_output",
                return_value="circuit-id-123",
            ) as mock_register,
            patch.object(EMSynapseMappingTask, "_update_execution_activity"),
        ):
            task.execute(db_client=mock_db_client)

        mock_resolve.assert_called_once()
        mock_register.assert_called_once()
        config_path = tmp_path / "out" / "SONATA" / "circuit_config.json"
        config = json.loads(config_path.read_text())
        assert config["components"]["mechanisms_dir"] == "$BASE_DIR/mod"
        assert {path.name for path in config_path.parent.joinpath("mod").glob("*.mod")} == {
            "ProbAMPANMDA_EMS.mod",
            "ProbGABAAB_EMS.mod",
        }

    def test_execute_stages_synaptic_and_intrinsic_mechanisms(
        self,
        tmp_path,
        mock_db_client,
        resolved_neuron,
        resolved_em_dataset,
        synapses_df,
        mapped_synapses_df,
    ):
        task = _make_task(tmp_path, neuron_input=MEModelFromID(id_str="me-model"))
        coll_bio = _FakeCollection(1)
        resolved_em_dataset.dataset_from_id.synapse_info_df.return_value = (synapses_df, "notice")

        def resolve(*_args, **_kwargs):
            mechanisms_dir = tmp_path / "out" / "SONATA" / "mod"
            mechanisms_dir.mkdir(parents=True)
            (mechanisms_dir / "Ca_HVA.mod").write_text("intrinsic")
            custom_mechanism = mechanisms_dir / "ProbAMPANMDA_EMS.mod"
            custom_mechanism.write_text("custom content")
            return [resolved_neuron], resolved_em_dataset, coll_bio, "mod"

        with (
            patch.dict(os.environ, {"CAVECLIENT_MICRONS_API_KEY": "fake-key"}),
            patch.object(EMSynapseMappingTask, "_get_execution_activity", return_value=None),
            patch(f"{_TASK_MODULE}.resolve_list_neurons", side_effect=resolve),
            patch(
                f"{_TASK_MODULE}.map_afferents_to_spiny_morphology",
                return_value=(mapped_synapses_df, 0.5),
            ),
            patch(f"{_TASK_MODULE}.plot_mapping_stats", return_value=Mock(savefig=Mock())),
            patch(f"{_TASK_MODULE}.plt"),
            patch(f"{_TASK_MODULE}.default_node_spec_for", return_value={}),
            patch(
                f"{_TASK_MODULE}.assemble_collection_from_specs",
                return_value=(_FakeCollection(2), []),
            ),
            patch(f"{_TASK_MODULE}.write_nodes"),
            patch(f"{_TASK_MODULE}.write_edges"),
            patch(f"{_TASK_MODULE}.register_output", return_value="circuit-id-123"),
            patch.object(EMSynapseMappingTask, "_update_execution_activity"),
        ):
            task.execute(db_client=mock_db_client)

        config_path = tmp_path / "out" / "SONATA" / "circuit_config.json"
        config = json.loads(config_path.read_text())
        assert config["components"]["mechanisms_dir"] == "$BASE_DIR/mod"
        assert {path.name for path in config_path.parent.joinpath("mod").glob("*.mod")} == {
            "Ca_HVA.mod",
            "ProbAMPANMDA_EMS.mod",
            "ProbGABAAB_EMS.mod",
        }
        assert (config_path.parent / "mod" / "ProbAMPANMDA_EMS.mod").read_text() == "custom content"

    def test_execute_uses_custom_population_names(
        self,
        tmp_path,
        mock_db_client,
        resolved_neuron,
        resolved_em_dataset,
        synapses_df,
        mapped_synapses_df,
    ):
        """Custom population names propagate to the SONATA writers and config."""
        task = _make_task(
            tmp_path,
            custom_physical_edge_population_name="my_physical_edges",
            custom_virtual_edge_population_name="my_virtual_edges",
            custom_biophysical_node_population="my_bio_nodes",
            custom_virtual_node_population="my_virt_nodes",
        )
        coll_bio = _FakeCollection(1)
        # Synapse data is now read directly from the EM dataset's synapse_info_df.
        resolved_em_dataset.dataset_from_id.synapse_info_df.return_value = (synapses_df, "notice")

        def fake_assemble(*_args, **_kwargs):
            mapping = _args[4] if len(_args) > 4 else _kwargs.get("mapping", [])
            return _FakeCollection(len(mapping)), []

        with (
            patch.dict(os.environ, {"CAVECLIENT_MICRONS_API_KEY": "fake-key"}),
            patch.object(
                EMSynapseMappingTask,
                "_get_execution_activity",
                return_value=None,
            ),
            patch(
                f"{_TASK_MODULE}.resolve_list_neurons",
                return_value=([resolved_neuron], resolved_em_dataset, coll_bio, None),
            ),
            patch(
                f"{_TASK_MODULE}.map_afferents_to_spiny_morphology",
                return_value=(mapped_synapses_df, 0.5),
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
                f"{_TASK_MODULE}.sonata_config_for",
                wraps=sonata_config_for,
            ) as mock_sonata,
            patch(
                f"{_TASK_MODULE}.register_output",
                return_value="circuit-id-123",
            ),
            patch.object(EMSynapseMappingTask, "_update_execution_activity"),
        ):
            task.execute(db_client=mock_db_client)

        # Node populations use the custom biophysical / virtual names.
        node_pop_names = [call.args[1] for call in mock_write_nodes.call_args_list]
        assert "my_bio_nodes" in node_pop_names
        assert "my_virt_nodes" in node_pop_names

        # Single neuron => only external (virtual) edges are written.
        assert mock_write_edges.call_count == 1
        ext_call = mock_write_edges.call_args_list[0]
        assert ext_call.args[1] == "my_virtual_edges"  # edge population name
        assert ext_call.args[4] == "my_virt_nodes"  # source (virtual) node population
        assert ext_call.args[5] == "my_bio_nodes"  # target (biophysical) node population

        # The SONATA config is built with the custom names.
        sonata_kwargs = mock_sonata.call_args.kwargs
        assert sonata_kwargs["biophysical_population"] == "my_bio_nodes"
        assert sonata_kwargs["virtual_population"] == "my_virt_nodes"
        assert set(sonata_kwargs["edge_populations"]) == {"my_virtual_edges"}

        config_path = tmp_path / "out" / "SONATA" / "circuit_config.json"
        config = json.loads(config_path.read_text())
        assert config["components"]["mechanisms_dir"] == "$BASE_DIR/mod"
        assert {path.name for path in config_path.parent.joinpath("mod").glob("*.mod")} == {
            "ProbAMPANMDA_EMS.mod",
            "ProbGABAAB_EMS.mod",
        }

        # node_sets.json references the custom biophysical population.
        node_sets = json.loads((tmp_path / "out" / "SONATA" / "node_sets.json").read_text())
        assert node_sets["All"]["population"] == "my_bio_nodes"
