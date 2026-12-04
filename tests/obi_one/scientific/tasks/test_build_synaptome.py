import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, create_autospec

import bluepysnap
import h5py
import morphio
import numpy as np
import pandas as pd
import pytest
from entitysdk.types import (
    CircuitBuildCategory,
    DerivationType,
    TargetSimulator,
    TaskActivityType,
    TaskConfigType,
)

from obi_one.core.info import Info
from obi_one.db_sdk.registration import circuit as circuit_registration
from obi_one.scientific.blocks.distributions.constant import FloatConstantDistribution
from obi_one.scientific.blocks.distributions.normal import NormalDistribution
from obi_one.scientific.blocks.morphology_locations.base import MorphologyLocationsBlock
from obi_one.scientific.blocks.morphology_locations.path_distance import (
    PathDistanceMorphologyLocations,
)
from obi_one.scientific.blocks.morphology_locations.random import RandomMorphologyLocations
from obi_one.scientific.blocks.synaptic_models.tsodyks_markram.block import (
    ExcitatoryTsodyksMarkramSynapticModel,
    InhibitoryTsodyksMarkramSynapticModel,
)
from obi_one.scientific.from_id.circuit_from_id import MEModelWithSynapsesCircuitFromID
from obi_one.scientific.from_id.memodel_from_id import MEModelFromID
from obi_one.scientific.library.build_synaptome import (
    BuildSynaptomeError,
    BuildSynaptomeResult,
    _fold_staged_mechanisms_into,
    _generate_locations,
    _location_edge_properties,
    _sample_physiology,
    _target_population,
)
from obi_one.scientific.library.compartment_sets import sample_morphology_locations
from obi_one.scientific.library.map_em_synapses.write_sonata_edge_file import write_edges
from obi_one.scientific.library.map_em_synapses.write_sonata_nodes_file import (
    write_virtual_nodes,
)
from obi_one.scientific.library.memodel_circuit import MEModelCircuit, MEModelWithSynapsesCircuit
from obi_one.scientific.library.morphology_locations import _PRE_IDX
from obi_one.scientific.tasks.build_synaptome.blocks import SynapticModelPlacer
from obi_one.scientific.tasks.build_synaptome.config import (
    MEModelSynapticModelPlacementScanConfig,
    MEModelSynapticModelPlacementSingleConfig,
)
from obi_one.scientific.tasks.build_synaptome.task import (
    MEModelSynapticModelPlacementTask,
    build_synaptome,
)
from obi_one.scientific.unions_and_references.distributions import AllDistributionsReference
from obi_one.scientific.unions_and_references.morphology_locations import (
    MorphologyLocationsReference,
)
from obi_one.scientific.unions_and_references.synaptic_models import SynapticModelReference

_SWC_MORPHOLOGY = (
    "1 1 0 0 0 5 -1\n"
    "2 3 0 10 0 1 1\n"
    "3 3 0 30 0 1 2\n"
    "4 3 10 50 0 1 3\n"
    "5 4 -10 10 0 1 1\n"
    "6 4 -20 30 0 1 5\n"
)


def _write_staged_memodel(
    path: Path,
    *,
    include_morphology: bool = True,
    morphology_text: str = _SWC_MORPHOLOGY,
    staged_mechanisms: tuple[str, ...] = ("Ca_HVA.mod",),
) -> Path:
    path.mkdir()
    (path / "hoc").mkdir()
    (path / "morphologies").mkdir()
    (path / "target").mkdir()
    # The ME-model stager drops the neuron's biophysical mechanisms in a `mechanisms/` folder
    # that the config never declares - mirror that so the fold-into-`mod` path is exercised.
    mechanisms = path / "mechanisms"
    mechanisms.mkdir()
    for mod_name in staged_mechanisms:
        (mechanisms / mod_name).write_text(f"NEURON {{ SUFFIX {mod_name[:-4]} }}\n")
    if include_morphology:
        (path / "morphologies" / "cell.swc").write_text(morphology_text)
    with h5py.File(path / "target" / "nodes.h5", "w") as h5:
        population = h5.create_group("nodes/target")
        population.create_dataset("node_type_id", data=[-1])
        population.create_dataset("node_group_id", data=[0])
        population.create_dataset("node_group_index", data=[0])
        group = population.create_group("0")
        string_dtype = h5py.string_dtype()
        group.create_dataset("morphology", data=["cell"], dtype=string_dtype)
        group.create_dataset("model_type", data=["biophysical"], dtype=string_dtype)
        group.create_dataset("model_template", data=["hoc:Cell"], dtype=string_dtype)
    config = {
        "manifest": {"$BASE_DIR": "./"},
        "networks": {
            "nodes": [
                {
                    "nodes_file": "$BASE_DIR/target/nodes.h5",
                    "populations": {
                        "target": {
                            "type": "biophysical",
                            "morphologies_dir": "$BASE_DIR/morphologies",
                            "biophysical_neuron_models_dir": "$BASE_DIR/hoc",
                        }
                    },
                }
            ],
            "edges": [],
        },
    }
    config_path = path / "circuit_config.json"
    config_path.write_text(json.dumps(config))
    return config_path


@pytest.fixture
def stage_memodel(monkeypatch):
    def configure(
        *,
        include_morphology: bool = True,
        morphology_text: str = _SWC_MORPHOLOGY,
        failure: Exception | None = None,
    ):
        def stage(_self, *, db_client, dest_dir, entity_cache=False):  # ruff: ignore[unused-function-argument]
            if failure is not None:
                raise failure
            config_path = _write_staged_memodel(
                dest_dir,
                include_morphology=include_morphology,
                morphology_text=morphology_text,
            )
            return MEModelCircuit(name="single_cell", path=str(config_path))

        monkeypatch.setattr(MEModelFromID, "stage_circuit", stage)

    return configure


def _reference(name: str) -> SynapticModelReference:
    return SynapticModelReference(block_dict_name="synaptic_models", block_name=name)


def _placement_reference(name: str) -> MorphologyLocationsReference:
    return MorphologyLocationsReference(block_dict_name="morphology_locations", block_name=name)


def _config(
    *,
    groups: dict[str, SynapticModelPlacer] | None = None,
    morphology_locations: dict[str, MorphologyLocationsBlock] | None = None,
    distributed: bool = False,
    source: MEModelFromID | MEModelWithSynapsesCircuitFromID | None = None,
) -> MEModelSynapticModelPlacementSingleConfig:
    distributions = {
        "exc_conductance": FloatConstantDistribution(value=0.4),
        "exc_delay": (
            NormalDistribution(
                mean=1.5,
                standard_deviation=0.2,
                min=0.1,
                random_seed=71,
            )
            if distributed
            else FloatConstantDistribution(value=1.5)
        ),
        "inh_conductance": FloatConstantDistribution(value=0.8),
    }
    models = {
        "exc": ExcitatoryTsodyksMarkramSynapticModel(
            conductance_distribution=AllDistributionsReference(
                block_dict_name="distributions", block_name="exc_conductance"
            ),
            delay_distribution=AllDistributionsReference(
                block_dict_name="distributions", block_name="exc_delay"
            ),
        ),
        "inh": InhibitoryTsodyksMarkramSynapticModel(
            conductance_distribution=AllDistributionsReference(
                block_dict_name="distributions", block_name="inh_conductance"
            )
        ),
    }
    if morphology_locations is None:
        morphology_locations = {
            "basal": RandomMorphologyLocations(
                number_of_locations=4, section_types=(3,), random_seed=11
            )
        }
    if groups is None:
        groups = {
            "basal": SynapticModelPlacer(
                synaptic_model=_reference("exc"),
                placement_strategy=_placement_reference("basal"),
            )
        }
    return MEModelSynapticModelPlacementSingleConfig(
        info=Info(campaign_name="test", campaign_description="test synaptome"),
        initialize=MEModelSynapticModelPlacementScanConfig.Initialize(
            me_model=source or MEModelFromID(id_str="test-me-model")
        ),
        distributions=distributions,
        synaptic_models=models,
        morphology_locations=morphology_locations,
        synapse_groups=groups,
    )


def _edge_frame(result, edge_name: str):
    circuit = bluepysnap.Circuit(result.circuit_config_path)
    edge = circuit.edges[edge_name]
    return edge.get(edge.ids(), properties=sorted(edge.property_names))


def test_location_edge_properties_rejects_soma_section_id():
    locations = pd.DataFrame({"section_id": [0]})

    with pytest.raises(
        BuildSynaptomeError,
        match=r"Invalid morphology location section=0; soma locations are not supported",
    ):
        _location_edge_properties(Mock(), locations)


def _group(model: str, placement: str, physiology_random_seed: int = 1) -> SynapticModelPlacer:
    return SynapticModelPlacer(
        synaptic_model=_reference(model),
        placement_strategy=_placement_reference(placement),
        physiology_random_seed=physiology_random_seed,
    )


_LOCATION_COLUMNS = ["afferent_section_id", "afferent_segment_id", "afferent_segment_offset"]


def _locations(result, group: str) -> pd.DataFrame:
    return _edge_frame(result, f"{group}_sources__target__chemical")[_LOCATION_COLUMNS]


def test_groups_sharing_a_placement_strategy_get_identical_locations(tmp_path, stage_memodel):
    stage_memodel()
    result = build_synaptome(
        _config(groups={"first": _group("exc", "basal"), "second": _group("inh", "basal")}),
        tmp_path / "artifact",
        db_client=Mock(),
    )
    pd.testing.assert_frame_equal(_locations(result, "first"), _locations(result, "second"))


def test_independent_strategies_respect_their_configured_seeds(tmp_path, stage_memodel):
    stage_memodel()
    morphology = morphio.Morphology(_SWC_MORPHOLOGY, "swc")
    morphology_locations: dict[str, MorphologyLocationsBlock] = {
        "a": RandomMorphologyLocations(number_of_locations=4, section_types=(3,), random_seed=5),
        "b": RandomMorphologyLocations(number_of_locations=4, section_types=(3,), random_seed=9),
    }
    result = build_synaptome(
        _config(
            groups={"first": _group("exc", "a"), "second": _group("inh", "b")},
            morphology_locations=morphology_locations,
        ),
        tmp_path / "artifact",
        db_client=Mock(),
    )
    for group, key in (("first", "a"), ("second", "b")):
        expected = morphology_locations[key].points_on(morphology)
        assert _locations(result, group)["afferent_segment_id"].tolist() == (
            expected["segment_id"].tolist()
        )
    assert not _locations(result, "first").equals(_locations(result, "second"))


def test_built_locations_match_the_preview(tmp_path, stage_memodel):
    stage_memodel()
    morphology = morphio.Morphology(_SWC_MORPHOLOGY, "swc")
    morphology_locations: dict[str, MorphologyLocationsBlock] = {
        "a": RandomMorphologyLocations(number_of_locations=4, section_types=(3,), random_seed=5),
        "b": RandomMorphologyLocations(number_of_locations=3, section_types=(3,), random_seed=9),
    }
    result = build_synaptome(
        _config(
            groups={"first": _group("exc", "a"), "second": _group("inh", "b")},
            morphology_locations=morphology_locations,
        ),
        tmp_path / "artifact",
        db_client=Mock(),
    )
    for group, key in (("first", "a"), ("second", "b")):
        preview = sample_morphology_locations(
            locations_block=morphology_locations[key], morphology=morphology
        )
        edges = _edge_frame(result, f"{group}_sources__target__chemical")
        built = list(zip(edges["afferent_section_id"], edges["afferent_section_pos"], strict=True))
        assert built == pytest.approx(preview)


def test_reordering_synapse_groups_does_not_change_locations(tmp_path, stage_memodel):
    stage_memodel()
    morphology_locations: dict[str, MorphologyLocationsBlock] = {
        "a": RandomMorphologyLocations(number_of_locations=4, section_types=(3,), random_seed=5),
        "b": RandomMorphologyLocations(number_of_locations=4, section_types=(3,), random_seed=9),
    }
    forward = {"first": _group("exc", "a"), "second": _group("inh", "b")}
    reverse = {"second": _group("inh", "b"), "first": _group("exc", "a")}
    results = [
        build_synaptome(
            _config(groups=groups, morphology_locations=morphology_locations),
            tmp_path / name,
            db_client=Mock(),
        )
        for name, groups in (("forward", forward), ("reverse", reverse))
    ]
    for group in ("first", "second"):
        pd.testing.assert_frame_equal(_locations(results[0], group), _locations(results[1], group))


def test_build_synaptome_config_provenance(monkeypatch):
    me_model = Mock()
    monkeypatch.setattr(MEModelFromID, "entity", Mock(return_value=me_model))
    config = _config()

    assert config.campaign_task_config_type is TaskConfigType.circuit_single_build__campaign
    assert (
        config.campaign_generation_task_activity_type
        is TaskActivityType.circuit_single_build__config_generation
    )
    assert config.single_task_config_type is TaskConfigType.circuit_single_build__config
    assert config.input_entities(db_client=Mock()) == [me_model]


def test_build_synaptome_task_registers_circuit_and_updates_activity(tmp_path, monkeypatch):
    config = _config()
    config.coordinate_output_root = tmp_path
    subject = Mock()
    brain_region = Mock()
    license_entity = Mock()
    emodel = SimpleNamespace(id="emodel-id")
    me_model = SimpleNamespace(
        id="me-model-id",
        morphology=SimpleNamespace(
            subject=subject,
            experiment_date="2026-08-05",
            license=None,
        ),
        brain_region=brain_region,
        license=license_entity,
        emodel=emodel,
    )
    monkeypatch.setattr(MEModelFromID, "entity", Mock(return_value=me_model))

    result = BuildSynaptomeResult(
        circuit_config_path=tmp_path / "SONATA" / "circuit_config.json",
        output_directory=tmp_path / "SONATA",
        generated_files=(),
        model_template="hoc:cADpyr_L5TPC",
    )
    build = Mock(return_value=result)
    circuit = SimpleNamespace(id="circuit-id")
    register = Mock(return_value=circuit)
    execution_activity = SimpleNamespace(id="activity-id")
    get_activity = Mock(return_value=execution_activity)
    update_activity = Mock()
    monkeypatch.setattr(
        "obi_one.scientific.tasks.build_synaptome.task.build_synaptome_artifact",
        build,
    )
    monkeypatch.setattr(
        "obi_one.scientific.tasks.build_synaptome.task.circuit_registration.register_circuit",
        register,
    )
    monkeypatch.setattr(MEModelSynapticModelPlacementTask, "_get_execution_activity", get_activity)
    monkeypatch.setattr(
        MEModelSynapticModelPlacementTask, "_update_execution_activity", update_activity
    )

    db_client = Mock()
    assert (
        MEModelSynapticModelPlacementTask(config=config).execute(
            db_client=db_client,
            execution_activity_id="activity-id",
        )
        == "circuit-id"
    )
    build.assert_called_once_with(config, tmp_path / "SONATA", db_client=db_client)
    register.assert_called_once_with(
        client=db_client,
        circuit_path=result.circuit_config_path,
        name="test",
        description="test synaptome",
        build_category=CircuitBuildCategory.computational_model,
        brain_region=brain_region,
        subject=subject,
        target_simulator=TargetSimulator.NEURON,
        experiment_date="2026-08-05",
        license=license_entity,
        derived_from_emodel=emodel,
        derivation_label="hoc:cADpyr_L5TPC",
    )
    update_activity.assert_called_once_with(
        db_client=db_client,
        execution_activity=execution_activity,
        generated=["circuit-id"],
    )


def test_build_minimal_synaptome_loads_with_bluepysnap(tmp_path, stage_memodel):
    stage_memodel()
    result = build_synaptome(_config(), tmp_path / "artifact", db_client=object())
    circuit = bluepysnap.Circuit(result.circuit_config_path)
    artifact = result.output_directory
    circuit_config = json.loads(result.circuit_config_path.read_text())

    assert (artifact / "target" / "nodes.h5").is_file()
    assert not (artifact / "network").exists()
    assert not (artifact / "synaptome").exists()
    assert (artifact / "basal_sources" / "nodes.h5").is_file()
    assert (artifact / "basal_sources__target__chemical" / "edges.h5").is_file()
    assert circuit_config["networks"]["nodes"][0]["nodes_file"] == ("$BASE_DIR/target/nodes.h5")
    assert circuit_config["networks"]["nodes"][1]["nodes_file"] == (
        "$BASE_DIR/basal_sources/nodes.h5"
    )
    assert circuit_config["networks"]["edges"][0]["edges_file"] == (
        "$BASE_DIR/basal_sources__target__chemical/edges.h5"
    )

    assert circuit.nodes["target"].size == 1
    assert circuit.nodes["basal_sources"].size == 1
    edge = circuit.edges["basal_sources__target__chemical"]
    assert edge.size == 4
    refs = edge.get(edge.ids(), properties=["@source_node", "@target_node"])
    np.testing.assert_array_equal(refs["@source_node"], np.zeros(4))
    np.testing.assert_array_equal(refs["@target_node"], np.zeros(4))
    assert {
        "afferent_section_id",
        "afferent_segment_id",
        "afferent_segment_offset",
        "afferent_section_pos",
        "conductance",
        "delay",
        "syn_type_id",
    }.issubset(edge.property_names)
    assert result.circuit_config_path in result.generated_files


def test_build_loads_morphology_from_staged_circuit(tmp_path, stage_memodel, monkeypatch):
    stage_memodel()
    direct_loader = Mock(side_effect=AssertionError("direct morphology loading is not allowed"))
    monkeypatch.setattr(MEModelFromID, "morphio_morphology", direct_loader)

    build_synaptome(_config(), tmp_path / "artifact", db_client=object())

    direct_loader.assert_not_called()


def test_build_densifies_sparse_source_ids(tmp_path, stage_memodel, monkeypatch):
    stage_memodel()
    sparse_locations = pd.DataFrame(
        {
            "section_id": [1, 1],
            "segment_id": [0, 0],
            "segment_offset": [1.0, 2.0],
            "normalized_section_offset": [0.05, 0.1],
            "section_type": [3, 3],
            _PRE_IDX: [0, 2],
        }
    )
    monkeypatch.setattr(
        "obi_one.scientific.library.build_synaptome._generate_locations",
        Mock(return_value=sparse_locations),
    )

    result = build_synaptome(_config(), tmp_path / "artifact", db_client=object())
    circuit = bluepysnap.Circuit(result.circuit_config_path)
    edge = circuit.edges["basal_sources__target__chemical"]
    refs = edge.get(edge.ids(), properties=["@source_node"])

    assert edge.source.size == 2
    np.testing.assert_array_equal(np.sort(refs["@source_node"]), np.array([0, 1]))


def test_multiple_groups_use_independent_placement_and_physiology(tmp_path, stage_memodel):
    stage_memodel()
    morphology_locations = {
        "basal": RandomMorphologyLocations(
            number_of_locations=3, section_types=(3,), random_seed=1
        ),
        "apical": PathDistanceMorphologyLocations(
            number_of_locations=2,
            section_types=(4,),
            path_dist_mean=20.0,
            path_dist_tolerance=30.0,
            random_seed=9,
        ),
    }
    groups = {
        "basal": SynapticModelPlacer(
            synaptic_model=_reference("exc"),
            placement_strategy=_placement_reference("basal"),
        ),
        "apical": SynapticModelPlacer(
            synaptic_model=_reference("inh"),
            placement_strategy=_placement_reference("apical"),
        ),
    }
    result = build_synaptome(
        _config(groups=groups, morphology_locations=morphology_locations),
        tmp_path / "artifact",
        db_client=object(),
    )
    circuit = bluepysnap.Circuit(result.circuit_config_path)
    # The reported model_template must match what the nodes actually carry, since the
    # emodel_circuit derivation is labelled with it and the consumer matches labels against
    # this exact value read back from the circuit.
    target = circuit.nodes["target"]
    assert result.model_template == str(target.get(0, properties="model_template"))

    basal = circuit.edges["basal_sources__target__chemical"]
    apical = circuit.edges["apical_sources__target__chemical"]

    assert basal.size == 3
    assert apical.size == 2
    assert basal.source.size == 1
    assert apical.source.size == 2
    assert set(basal.get(basal.ids(), properties="afferent_section_type")) == {3}
    assert set(apical.get(apical.ids(), properties="afferent_section_type")) == {4}
    assert set(basal.get(basal.ids(), properties="syn_type_id")) == {100}
    assert set(apical.get(apical.ids(), properties="syn_type_id")) == {0}
    assert set(basal.get(basal.ids(), properties="conductance")) == {0.4}
    assert set(apical.get(apical.ids(), properties="conductance")) == {0.8}

    # Every mechanism lands in one declared directory: each group's synaptic .mod file(s) plus
    # the ME-model's own biophysical .mod folded in from the staged `mechanisms/` folder, which
    # is itself removed so nothing is left outside the directory the config points at.
    mechanisms_dir = result.output_directory / "mod"
    assert (mechanisms_dir / "ProbAMPANMDA_EMS.mod").is_file()
    assert (mechanisms_dir / "ProbGABAAB_EMS.mod").is_file()
    assert (mechanisms_dir / "Ca_HVA.mod").is_file()
    assert not (result.output_directory / "mechanisms").exists()
    circuit_config = json.loads(result.circuit_config_path.read_text())
    assert circuit_config["components"]["mechanisms_dir"] == "$BASE_DIR/mod"


def test_build_stages_intrinsic_mini_mechanisms_with_no_synapse_groups(tmp_path, stage_memodel):
    # A neuron carries intrinsic AMPA/GABA mini receptors regardless of which synapses are
    # placed, so both mechanisms must be staged even when no synapse groups are configured. With
    # no edge population, there is nothing for the configured-synapse path to copy, so a mini
    # `.mod` in the declared directory can only have come from the intrinsic-staging path.
    stage_memodel()
    result = build_synaptome(
        _config(groups={}, morphology_locations={}),
        tmp_path / "artifact",
        db_client=object(),
    )

    mechanisms_dir = result.output_directory / "mod"
    assert (mechanisms_dir / "ProbAMPANMDA_EMS.mod").is_file()
    assert (mechanisms_dir / "ProbGABAAB_EMS.mod").is_file()
    circuit_config = json.loads(result.circuit_config_path.read_text())
    assert circuit_config["components"]["mechanisms_dir"] == "$BASE_DIR/mod"


def test_both_mini_mechanisms_are_staged_when_only_excitatory_is_configured(
    tmp_path, stage_memodel
):
    # The minis are intrinsic to the neuron, not to a synapse group, so both must be staged even
    # when only one synapse type is placed. With a single excitatory group, the inhibitory mini
    # can only be present because ensure_mechanisms_dir stages it regardless of what is placed.
    stage_memodel()
    result = build_synaptome(_config(), tmp_path / "artifact", db_client=object())

    mechanisms_dir = result.output_directory / "mod"
    assert (mechanisms_dir / "ProbAMPANMDA_EMS.mod").is_file()
    assert (mechanisms_dir / "ProbGABAAB_EMS.mod").is_file()


def test_build_is_deterministic_for_equal_seeds(tmp_path, stage_memodel):
    stage_memodel()
    first = build_synaptome(_config(distributed=True), tmp_path / "first", db_client=object())
    second = build_synaptome(_config(distributed=True), tmp_path / "second", db_client=object())
    edge_name = "basal_sources__target__chemical"

    assert _edge_frame(first, edge_name).equals(_edge_frame(second, edge_name))


def test_different_placement_seed_changes_locations(tmp_path, stage_memodel):
    stage_memodel()
    first = build_synaptome(_config(), tmp_path / "first", db_client=object())
    morphology_locations = {
        "basal": RandomMorphologyLocations(
            number_of_locations=4, section_types=(3,), random_seed=12
        )
    }
    groups = {
        "basal": SynapticModelPlacer(
            synaptic_model=_reference("exc"),
            placement_strategy=_placement_reference("basal"),
        )
    }
    second = build_synaptome(
        _config(groups=groups, morphology_locations=morphology_locations),
        tmp_path / "second",
        db_client=object(),
    )
    edge_name = "basal_sources__target__chemical"
    columns = ["afferent_section_id", "afferent_segment_id", "afferent_segment_offset"]

    assert not _edge_frame(first, edge_name)[columns].equals(
        _edge_frame(second, edge_name)[columns]
    )


# Parameters drawn from built-in defaults in `_config`'s models; constants are left out.
_PHYSIOLOGY_COLUMNS = ["facilitation_time", "depression_time", "decay_time", "u_syn"]


def _physiology(result, group: str) -> pd.DataFrame:
    return _edge_frame(result, f"{group}_sources__target__chemical")[_PHYSIOLOGY_COLUMNS]


def test_groups_draw_the_same_physiology_only_when_they_share_a_physiology_seed(
    tmp_path, stage_memodel
):
    stage_memodel()
    groups = {
        "first": _group("exc", "basal", 1),
        "same_seed": _group("exc", "basal", 1),
        "other_seed": _group("exc", "basal", 2),
    }
    result = build_synaptome(_config(groups=groups), tmp_path / "artifact", db_client=Mock())

    pd.testing.assert_frame_equal(_physiology(result, "first"), _physiology(result, "same_seed"))
    assert not _physiology(result, "first").equals(_physiology(result, "other_seed"))


def test_reordering_synapse_groups_does_not_change_physiology(tmp_path, stage_memodel):
    stage_memodel()
    forward = {"first": _group("exc", "basal", 1), "second": _group("exc", "basal", 2)}
    reverse = {"second": _group("exc", "basal", 2), "first": _group("exc", "basal", 1)}
    results = [
        build_synaptome(_config(groups=groups), tmp_path / name, db_client=Mock())
        for name, groups in (("forward", forward), ("reverse", reverse))
    ]

    for group in ("first", "second"):
        pd.testing.assert_frame_equal(
            _physiology(results[0], group), _physiology(results[1], group)
        )


def test_physiology_seed_redraws_parameters_without_moving_synapses(tmp_path, stage_memodel):
    stage_memodel()
    first, second = (
        build_synaptome(
            _config(groups={"basal": _group("exc", "basal", seed)}),
            tmp_path / f"seed_{seed}",
            db_client=Mock(),
        )
        for seed in (1, 2)
    )

    pd.testing.assert_frame_equal(_locations(first, "basal"), _locations(second, "basal"))
    assert not _physiology(first, "basal").equals(_physiology(second, "basal"))


def test_placement_seed_moves_synapses_without_redrawing_parameters(tmp_path, stage_memodel):
    stage_memodel()
    first, second = (
        build_synaptome(
            _config(
                morphology_locations={
                    "basal": RandomMorphologyLocations(
                        number_of_locations=4, section_types=(3,), random_seed=seed
                    )
                }
            ),
            tmp_path / f"placement_{seed}",
            db_client=Mock(),
        )
        for seed in (11, 12)
    )

    assert not _locations(first, "basal").equals(_locations(second, "basal"))
    pd.testing.assert_frame_equal(_physiology(first, "basal"), _physiology(second, "basal"))


def test_placement_does_not_mutate_global_numpy_rng(tmp_path, stage_memodel):
    stage_memodel()
    np.random.seed(123)  # ruff: ignore[numpy-legacy-random] - verifies isolation from the legacy placer RNG
    expected = np.random.random(3)  # ruff: ignore[numpy-legacy-random]
    np.random.seed(123)  # ruff: ignore[numpy-legacy-random]
    build_synaptome(_config(), tmp_path / "artifact", db_client=object())

    np.testing.assert_array_equal(np.random.random(3), expected)  # ruff: ignore[numpy-legacy-random]


def test_impossible_section_constraint_identifies_group(tmp_path, stage_memodel):
    # Use a morphology with only basal dendrites (type 3), then request apical (type 4)
    basal_only_swc = "1 1 0 0 0 5 -1\n2 3 0 10 0 1 1\n3 3 0 30 0 1 2\n"
    stage_memodel(morphology_text=basal_only_swc)
    morphology_locations = {
        "apical-only": RandomMorphologyLocations(
            number_of_locations=2, section_types=(4,), random_seed=1
        )
    }
    groups = {
        "apical-only": SynapticModelPlacer(
            synaptic_model=_reference("exc"),
            placement_strategy=_placement_reference("apical-only"),
        )
    }

    with pytest.raises(BuildSynaptomeError, match=r"apical-only.*could not generate locations"):
        build_synaptome(
            _config(groups=groups, morphology_locations=morphology_locations),
            tmp_path / "artifact",
            db_client=object(),
        )


def test_unresolved_placement_strategy_identifies_group(tmp_path, stage_memodel):
    stage_memodel()
    config = _config()
    config.synapse_groups["basal"].placement_strategy._block = None

    with pytest.raises(BuildSynaptomeError, match=r"basal.*unresolved placement strategy"):
        build_synaptome(config, tmp_path / "artifact", db_client=object())


def test_unsupported_placement_strategy_identifies_group(tmp_path, stage_memodel):
    stage_memodel()
    config = _config()
    config.synapse_groups["basal"].placement_strategy.block = object()

    with pytest.raises(BuildSynaptomeError, match=r"basal.*unsupported placement strategy"):
        build_synaptome(config, tmp_path / "artifact", db_client=object())


def test_missing_morphology_is_reported(tmp_path, stage_memodel):
    stage_memodel(include_morphology=False)

    with pytest.raises(BuildSynaptomeError, match="Unable to load morphology from staged ME-model"):
        build_synaptome(_config(), tmp_path / "artifact", db_client=object())


def test_unresolved_memodel_is_reported(tmp_path, stage_memodel):
    stage_memodel(failure=LookupError("not found"))

    with pytest.raises(
        BuildSynaptomeError, match=r"Unable to resolve or stage ME-model.*not found"
    ):
        build_synaptome(_config(), tmp_path / "artifact", db_client=object())


def test_requires_db_client(tmp_path):
    with pytest.raises(BuildSynaptomeError, match="requires a db_client"):
        build_synaptome(_config(), tmp_path / "artifact", db_client=None)


def test_output_directory_must_not_exist(tmp_path):
    output = tmp_path / "artifact"
    output.mkdir()

    with pytest.raises(FileExistsError, match="already exists"):
        build_synaptome(_config(), output, db_client=object())


@pytest.mark.parametrize(
    ("population_names", "population", "message"),
    [
        (["virtual"], SimpleNamespace(type="virtual"), "exactly one biophysical"),
        (
            ["target-a", "target-b"],
            SimpleNamespace(type="biophysical", size=1),
            "exactly one biophysical",
        ),
        (["target"], SimpleNamespace(type="biophysical", size=2), "exactly one target neuron"),
    ],
)
def test_target_population_rejects_invalid_circuits(population_names, population, message):
    nodes = MagicMock()
    nodes.population_names = population_names
    nodes.__getitem__.return_value = population

    with pytest.raises(BuildSynaptomeError, match=message):
        _target_population(SimpleNamespace(nodes=nodes))


@pytest.mark.parametrize("count", [0, -1])
def test_generate_locations_rejects_invalid_count(count):
    placement = SimpleNamespace(output_location_count=Mock(return_value=count))

    with pytest.raises(BuildSynaptomeError, match=r"basal.*invalid location count"):
        _generate_locations(object(), placement, group_name="basal")


def test_generate_locations_rejects_wrong_result_size():
    placement = SimpleNamespace(
        output_location_count=Mock(return_value=2),
        points_on=Mock(return_value=pd.DataFrame({"location": [1]})),
    )

    with pytest.raises(BuildSynaptomeError, match=r"basal.*generated 1 locations"):
        _generate_locations(object(), placement, group_name="basal")


def test_sample_physiology_wraps_sampling_error():
    model = SimpleNamespace(sample=Mock(side_effect=ValueError("bad distribution")))

    with pytest.raises(BuildSynaptomeError, match=r"basal.*could not sample physiology"):
        _sample_physiology(
            model, pd.DataFrame(index=[0]), group_name="basal", physiology_random_seed=1
        )


def test_sample_physiology_rejects_invalid_result():
    model = SimpleNamespace(
        sample=Mock(return_value=pd.DataFrame({"delay": [1.0]})),
        parameter_names=Mock(return_value=["delay", "conductance"]),
    )

    with pytest.raises(BuildSynaptomeError, match=r"basal.*invalid physiology data"):
        _sample_physiology(
            model, pd.DataFrame(index=[0]), group_name="basal", physiology_random_seed=1
        )


def test_sample_physiology_rejects_wrong_row_count():
    model = SimpleNamespace(
        sample=Mock(return_value=pd.DataFrame({"delay": [1.0, 1.5], "conductance": [0.4, 0.5]})),
        parameter_names=Mock(return_value=["delay", "conductance"]),
    )

    with pytest.raises(BuildSynaptomeError, match=r"basal.*invalid physiology data"):
        _sample_physiology(
            model, pd.DataFrame(index=[0]), group_name="basal", physiology_random_seed=1
        )


def test_write_virtual_nodes_rejects_non_positive_count(tmp_path):
    with pytest.raises(ValueError, match="must be positive"):
        write_virtual_nodes(tmp_path / "nodes.h5", "sources", 0)


def test_build_wraps_virtual_node_writer_failure(tmp_path, stage_memodel, monkeypatch):
    stage_memodel()

    def reject_virtual_nodes(*_args, **_kwargs):
        write_virtual_nodes(tmp_path / "invalid-nodes.h5", "sources", 0)

    monkeypatch.setattr(
        "obi_one.scientific.library.build_synaptome.write_virtual_nodes",
        reject_virtual_nodes,
    )

    with pytest.raises(BuildSynaptomeError, match="Failed to write a valid SONATA artifact") as exc:
        build_synaptome(_config(), tmp_path / "artifact", db_client=object())

    assert isinstance(exc.value.__cause__, ValueError)


def test_build_synaptome_task_rejects_me_model_without_subject(monkeypatch):
    config = _config()
    me_model = SimpleNamespace(
        id="me-model-id",
        morphology=SimpleNamespace(subject=None),
    )
    monkeypatch.setattr(MEModelFromID, "entity", Mock(return_value=me_model))
    get_activity = Mock()
    monkeypatch.setattr(MEModelSynapticModelPlacementTask, "_get_execution_activity", get_activity)

    db_client = Mock()
    with pytest.raises(ValueError, match="has no subject for Circuit registration"):
        MEModelSynapticModelPlacementTask(config=config).execute(db_client=db_client)

    get_activity.assert_called_once_with(db_client=db_client, execution_activity_id=None)


def test_build_synaptome_task_rejects_missing_registered_circuit(tmp_path, monkeypatch):
    config = _config()
    config.coordinate_output_root = tmp_path
    subject = Mock()
    morphology = SimpleNamespace(
        subject=subject,
        experiment_date="2026-08-05",
        license=None,
    )
    me_model = SimpleNamespace(
        id="me-model-id",
        morphology=morphology,
        brain_region=Mock(),
        license=Mock(),
        emodel=SimpleNamespace(id="emodel-id"),
    )
    monkeypatch.setattr(MEModelFromID, "entity", Mock(return_value=me_model))
    monkeypatch.setattr(
        MEModelSynapticModelPlacementTask,
        "_get_execution_activity",
        Mock(return_value=SimpleNamespace(id="activity-id")),
    )
    monkeypatch.setattr(
        "obi_one.scientific.tasks.build_synaptome.task.build_synaptome_artifact",
        Mock(
            return_value=BuildSynaptomeResult(
                circuit_config_path=tmp_path / "SONATA" / "circuit_config.json",
                output_directory=tmp_path / "SONATA",
                generated_files=(),
                model_template="hoc:cADpyr_L5TPC",
            )
        ),
    )
    register = Mock(return_value=None)
    monkeypatch.setattr(
        "obi_one.scientific.tasks.build_synaptome.task.circuit_registration.register_circuit",
        register,
    )

    with pytest.raises(RuntimeError, match="did not return a Circuit"):
        MEModelSynapticModelPlacementTask(config=config).execute(db_client=Mock())

    register.assert_called_once()


def test_fold_staged_mechanisms_moves_biophysical_mods_and_removes_the_folder(tmp_path):
    mechanisms_dir = tmp_path / "mod"
    mechanisms_dir.mkdir()
    staged = tmp_path / "mechanisms"
    staged.mkdir()
    (staged / "Ca_HVA.mod").write_text("biophysical")

    _fold_staged_mechanisms_into(mechanisms_dir, tmp_path)

    assert (mechanisms_dir / "Ca_HVA.mod").read_text() == "biophysical"
    assert not staged.exists()


def test_fold_staged_mechanisms_keeps_the_existing_destination_copy(tmp_path):
    # A same-named file already in the destination is the circuit's own copy and wins; the
    # staged duplicate is dropped rather than overwriting it.
    mechanisms_dir = tmp_path / "mod"
    mechanisms_dir.mkdir()
    (mechanisms_dir / "Ca_HVA.mod").write_text("circuit specific")
    staged = tmp_path / "mechanisms"
    staged.mkdir()
    (staged / "Ca_HVA.mod").write_text("staged generic")

    _fold_staged_mechanisms_into(mechanisms_dir, tmp_path)

    assert (mechanisms_dir / "Ca_HVA.mod").read_text() == "circuit specific"
    assert not staged.exists()


def test_fold_staged_mechanisms_is_a_noop_without_a_staged_folder(tmp_path):
    mechanisms_dir = tmp_path / "mod"
    mechanisms_dir.mkdir()

    _fold_staged_mechanisms_into(mechanisms_dir, tmp_path)

    assert list(mechanisms_dir.iterdir()) == []


def test_fold_staged_mechanisms_is_a_noop_when_it_is_already_the_destination(tmp_path):
    # A circuit that already declares `mechanisms/` as its mechanisms dir must not have its
    # files moved onto themselves (and the folder must survive).
    staged = tmp_path / "mechanisms"
    staged.mkdir()
    (staged / "Ca_HVA.mod").write_text("biophysical")

    _fold_staged_mechanisms_into(staged, tmp_path)

    assert (staged / "Ca_HVA.mod").read_text() == "biophysical"


def test_fold_staged_mechanisms_leaves_a_non_empty_staged_folder_in_place(tmp_path):
    # Only `.mod` files are folded in; a staged folder that still holds something else is not
    # removed, so nothing unrelated is lost.
    mechanisms_dir = tmp_path / "mod"
    mechanisms_dir.mkdir()
    staged = tmp_path / "mechanisms"
    staged.mkdir()
    (staged / "Ca_HVA.mod").write_text("biophysical")
    (staged / "README.txt").write_text("not a mod file")

    _fold_staged_mechanisms_into(mechanisms_dir, tmp_path)

    assert (mechanisms_dir / "Ca_HVA.mod").read_text() == "biophysical"
    assert (staged / "README.txt").read_text() == "not a mod file"
    assert not (staged / "Ca_HVA.mod").exists()


# ---------------------------------------------------------------------------------------------
# Building on an existing synaptome
# ---------------------------------------------------------------------------------------------

_EXISTING_EDGES = "synaptome_afferents"
_EXISTING_SOURCES = "synaptome_afferent_neurons"
_EXISTING_SYNAPSE_COUNT = 5
_EXISTING_SOURCE_COUNT = 3


def _write_staged_synaptome(
    path: Path,
    *,
    edge_population: str = _EXISTING_EDGES,
    source_population: str = _EXISTING_SOURCES,
    mechanisms_dir: str | None = None,
    model_template: bool = True,
    afferent_group_ids: tuple[int, ...] = (),
) -> Path:
    """Write a single-cell circuit that has synapses and was not made by Build Synaptome.

    Its edges carry anatomical columns only (no conductance or delay) and its mechanisms are not
    in the ME-model stager's folder, as for a cell extracted from a circuit.
    """
    config_path = _write_staged_memodel(path, staged_mechanisms=())
    shutil.rmtree(path / "mechanisms")
    if not model_template:
        with h5py.File(path / "target" / "nodes.h5", "a") as h5:
            del h5["nodes/target/0/model_template"]

    pre_post = pd.DataFrame(
        {
            "pre_node_id": np.arange(_EXISTING_SYNAPSE_COUNT) % _EXISTING_SOURCE_COUNT,
            "post_node_id": np.zeros(_EXISTING_SYNAPSE_COUNT, dtype=np.int64),
        }
    )
    columns = pd.DataFrame(
        {
            "afferent_section_id": np.ones(_EXISTING_SYNAPSE_COUNT, dtype=np.int64),
            "afferent_segment_id": np.zeros(_EXISTING_SYNAPSE_COUNT, dtype=np.int64),
            "afferent_segment_offset": np.linspace(0.5, 2.5, _EXISTING_SYNAPSE_COUNT),
            "spine_id": np.arange(_EXISTING_SYNAPSE_COUNT, dtype=np.int64) * 7,
        }
    )
    if afferent_group_ids:
        columns["afferent_group_id"] = np.resize(
            np.array(afferent_group_ids, dtype=np.int32), _EXISTING_SYNAPSE_COUNT
        )
    write_virtual_nodes(path / source_population / "nodes.h5", source_population, 3)
    edges_path = path / edge_population / "edges.h5"
    edges_path.parent.mkdir(parents=True, exist_ok=True)
    write_edges(
        edges_path,
        edge_population,
        pre_post,
        columns,
        source_population,
        "target",
        n_src=_EXISTING_SOURCE_COUNT,
        n_tgt=1,
    )

    config = json.loads(config_path.read_text())
    config["networks"]["nodes"].append(
        {
            "nodes_file": f"$BASE_DIR/{source_population}/nodes.h5",
            "populations": {source_population: {"type": "virtual"}},
        }
    )
    config["networks"]["edges"].append(
        {
            "edges_file": f"$BASE_DIR/{edge_population}/edges.h5",
            "populations": {edge_population: {"type": "chemical"}},
        }
    )
    if mechanisms_dir is not None:
        config["components"] = {"mechanisms_dir": f"$BASE_DIR/{mechanisms_dir}"}
        (path / mechanisms_dir).mkdir()
        (path / mechanisms_dir / "Existing.mod").write_text("NEURON { SUFFIX Existing }\n")
    config_path.write_text(json.dumps(config))
    return config_path


def _digests(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.fixture
def stage_synaptome_input(monkeypatch, tmp_path):
    """Make the synaptome input stage a circuit, and return the circuit it was staged from.

    With `link`, every staged file is a symbolic link into that circuit, as when a circuit is
    staged from mounted storage.
    """

    def configure(*, link: bool = False, failure: Exception | None = None, **options) -> Path:
        original = tmp_path / "original_circuit"
        _write_staged_synaptome(original, **options)

        def stage(_self, *, dest_dir, db_client, entity_cache=False):  # ruff: ignore[unused-function-argument]
            if failure is not None:
                raise failure
            if link:
                for source in original.rglob("*"):
                    target = dest_dir / source.relative_to(original)
                    if source.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.symlink_to(source)
            else:
                shutil.copytree(original, dest_dir)
            return MEModelWithSynapsesCircuit(
                name="circuit", path=str(dest_dir / "circuit_config.json")
            )

        monkeypatch.setattr(MEModelWithSynapsesCircuitFromID, "stage_circuit", stage)
        return original

    return configure


def _synaptome_source() -> MEModelWithSynapsesCircuitFromID:
    return MEModelWithSynapsesCircuitFromID(id_str="test-circuit")


class TestBuildOnASynaptome:
    def test_a_new_group_is_added_and_the_existing_synapses_are_carried_over_unchanged(
        self, tmp_path, stage_synaptome_input
    ):
        original = stage_synaptome_input()
        before = _digests(original)

        result = build_synaptome(
            _config(source=_synaptome_source()), tmp_path / "artifact", db_client=object()
        )

        after = _digests(result.output_directory)
        unchanged = {name for name in before if name != "circuit_config.json"}
        assert unchanged, "the original circuit should have files other than its config"
        for name in unchanged:
            assert after[name] == before[name], f"{name} was changed"
        circuit = bluepysnap.Circuit(result.circuit_config_path)
        assert set(circuit.edges.population_names) == {
            _EXISTING_EDGES,
            "basal_sources__target__chemical",
        }
        assert set(circuit.nodes.population_names) == {
            "target",
            _EXISTING_SOURCES,
            "basal_sources",
        }
        assert circuit.edges[_EXISTING_EDGES].size == _EXISTING_SYNAPSE_COUNT
        assert circuit.edges["basal_sources__target__chemical"].size == 4

    def test_the_new_group_is_fully_described_while_the_existing_ones_keep_their_own_columns(
        self, tmp_path, stage_synaptome_input
    ):
        stage_synaptome_input()

        result = build_synaptome(
            _config(source=_synaptome_source()), tmp_path / "artifact", db_client=object()
        )

        circuit = bluepysnap.Circuit(result.circuit_config_path)
        existing = circuit.edges[_EXISTING_EDGES].property_names
        new = circuit.edges["basal_sources__target__chemical"].property_names
        assert "spine_id" in existing
        assert "conductance" not in existing
        assert {"conductance", "delay", "syn_type_id"}.issubset(new)

    def test_nothing_in_the_original_changes_when_its_files_are_staged_as_links(
        self, tmp_path, stage_synaptome_input
    ):
        original = stage_synaptome_input(link=True)
        before = _digests(original)

        result = build_synaptome(
            _config(source=_synaptome_source()), tmp_path / "artifact", db_client=object()
        )

        assert _digests(original) == before
        assert not any(path.is_symlink() for path in result.output_directory.rglob("*"))
        declared = json.loads(result.circuit_config_path.read_text())["networks"]["edges"]
        assert len(declared) == 2

    def test_a_read_only_original_can_still_be_built_on(self, tmp_path, stage_synaptome_input):
        original = stage_synaptome_input(link=True, mechanisms_dir="custom_mod")
        paths = [original, *original.rglob("*")]
        for path in paths:
            path.chmod(0o555 if path.is_dir() else 0o444)
        try:
            result = build_synaptome(
                _config(source=_synaptome_source()), tmp_path / "artifact", db_client=object()
            )
        finally:
            for path in paths:
                path.chmod(0o755 if path.is_dir() else 0o644)

        assert (result.output_directory / "custom_mod" / "ProbAMPANMDA_EMS.mod").is_file()

    def test_no_staged_data_is_left_beside_the_output(self, tmp_path, stage_synaptome_input):
        stage_synaptome_input()

        build_synaptome(
            _config(source=_synaptome_source()), tmp_path / "artifact", db_client=object()
        )

        assert sorted(path.name for path in tmp_path.iterdir()) == ["artifact", "original_circuit"]

    def test_the_neurons_model_template_is_reported(self, tmp_path, stage_synaptome_input):
        stage_synaptome_input()

        result = build_synaptome(
            _config(source=_synaptome_source()), tmp_path / "artifact", db_client=object()
        )

        assert result.model_template == "hoc:Cell"

    def test_a_synaptome_whose_neuron_has_no_model_template_is_rejected(
        self, tmp_path, stage_synaptome_input
    ):
        stage_synaptome_input(model_template=False)

        with pytest.raises(BuildSynaptomeError, match="Unable to load staged synaptome"):
            build_synaptome(
                _config(source=_synaptome_source()), tmp_path / "artifact", db_client=object()
            )

    @pytest.mark.parametrize(
        ("existing_ids", "expected_id"),
        [((), 0), ((0, 1), 2)],
        ids=["input without group ids", "input with group ids"],
    )
    def test_new_groups_continue_the_input_group_ids(
        self, tmp_path, stage_synaptome_input, existing_ids, expected_id
    ):
        stage_synaptome_input(afferent_group_ids=existing_ids)

        result = build_synaptome(
            _config(source=_synaptome_source()), tmp_path / "artifact", db_client=object()
        )

        edges = bluepysnap.Circuit(result.circuit_config_path).edges[
            "basal_sources__target__chemical"
        ]
        group_ids = edges.get(edges.ids(), properties="afferent_group_id")
        assert set(group_ids) == {expected_id}

    def test_a_synaptome_needs_at_least_one_new_group(self, tmp_path, stage_synaptome_input):
        stage_synaptome_input()

        with pytest.raises(BuildSynaptomeError, match="at least one synapse group"):
            build_synaptome(
                _config(groups={}, morphology_locations={}, source=_synaptome_source()),
                tmp_path / "artifact",
                db_client=object(),
            )

    @pytest.mark.parametrize(
        "options",
        [
            {"source_population": "basal_sources"},
            {"edge_population": "basal_sources__target__chemical"},
        ],
        ids=["node population", "edge population"],
    )
    def test_a_group_may_not_reuse_the_name_of_an_existing_population(
        self, tmp_path, stage_synaptome_input, options
    ):
        stage_synaptome_input(**options)

        clash = next(iter(options.values()))
        with pytest.raises(
            BuildSynaptomeError,
            match=f"'basal' would create population '{clash}', which already exists in the input "
            "synaptome. Rename the group.",
        ):
            build_synaptome(
                _config(source=_synaptome_source()), tmp_path / "artifact", db_client=object()
            )

    def test_a_declared_mechanisms_directory_is_kept_and_used(
        self, tmp_path, stage_synaptome_input
    ):
        stage_synaptome_input(mechanisms_dir="custom_mod")

        result = build_synaptome(
            _config(source=_synaptome_source()), tmp_path / "artifact", db_client=object()
        )

        directory = result.output_directory
        assert (directory / "custom_mod" / "Existing.mod").is_file()
        assert (directory / "custom_mod" / "ProbAMPANMDA_EMS.mod").is_file()
        assert not (directory / "mod").exists()
        config = json.loads(result.circuit_config_path.read_text())
        assert config["components"]["mechanisms_dir"] == "$BASE_DIR/custom_mod"

    def test_a_synaptome_without_a_mechanisms_directory_gets_the_default_one(
        self, tmp_path, stage_synaptome_input
    ):
        stage_synaptome_input()

        result = build_synaptome(
            _config(source=_synaptome_source()), tmp_path / "artifact", db_client=object()
        )

        assert (result.output_directory / "mod" / "ProbAMPANMDA_EMS.mod").is_file()
        config = json.loads(result.circuit_config_path.read_text())
        assert config["components"]["mechanisms_dir"] == "$BASE_DIR/mod"

    def test_a_failure_to_stage_the_synaptome_names_it(self, tmp_path, stage_synaptome_input):
        stage_synaptome_input(failure=RuntimeError("asset not found"))

        with pytest.raises(
            BuildSynaptomeError,
            match=r"Unable to resolve or stage synaptome 'test-circuit'.*asset",
        ):
            build_synaptome(
                _config(source=_synaptome_source()), tmp_path / "artifact", db_client=object()
            )


def _synaptome_entity(**overrides):
    values = {
        "id": "parent-id",
        "subject": Mock(),
        "brain_region": Mock(),
        "build_category": CircuitBuildCategory.em_reconstruction,
        "experiment_date": "2026-01-02",
        "license": Mock(),
    }
    return SimpleNamespace(**{**values, **overrides})


class TestRegisteringASynaptomeInput:
    @staticmethod
    def _run(monkeypatch, tmp_path, entity):
        config = _config(source=_synaptome_source())
        config.coordinate_output_root = tmp_path
        monkeypatch.setattr(MEModelWithSynapsesCircuitFromID, "entity", Mock(return_value=entity))
        result = BuildSynaptomeResult(
            circuit_config_path=tmp_path / "SONATA" / "circuit_config.json",
            output_directory=tmp_path / "SONATA",
            generated_files=(),
            model_template="hoc:Cell",
        )
        build = Mock(return_value=result)
        register = create_autospec(
            circuit_registration.register_circuit, return_value=SimpleNamespace(id="circuit-id")
        )
        update_activity = Mock()
        monkeypatch.setattr(
            "obi_one.scientific.tasks.build_synaptome.task.build_synaptome_artifact", build
        )
        monkeypatch.setattr(
            "obi_one.scientific.tasks.build_synaptome.task.circuit_registration.register_circuit",
            register,
        )
        monkeypatch.setattr(
            MEModelSynapticModelPlacementTask,
            "_get_execution_activity",
            Mock(return_value=SimpleNamespace(id="activity-id")),
        )
        monkeypatch.setattr(
            MEModelSynapticModelPlacementTask, "_update_execution_activity", update_activity
        )
        task = MEModelSynapticModelPlacementTask(config=config)
        return task, build, register, update_activity, result

    def test_the_new_circuit_is_registered_as_a_child_of_the_input(self, monkeypatch, tmp_path):
        entity = _synaptome_entity()
        task, build, register, update_activity, result = self._run(monkeypatch, tmp_path, entity)
        db_client = Mock()

        assert (
            task.execute(db_client=db_client, execution_activity_id="activity-id") == "circuit-id"
        )

        build.assert_called_once()
        register.assert_called_once_with(
            client=db_client,
            circuit_path=result.circuit_config_path,
            name="test",
            description="test synaptome",
            build_category=CircuitBuildCategory.em_reconstruction,
            brain_region=entity.brain_region,
            subject=entity.subject,
            target_simulator=TargetSimulator.NEURON,
            experiment_date="2026-01-02",
            license=entity.license,
            parent=entity,
            derivation_type=DerivationType.circuit_rewiring,
        )
        update_activity.assert_called_once()
        assert update_activity.call_args.kwargs["generated"] == ["circuit-id"]

    @pytest.mark.parametrize(
        ("missing", "message"),
        [("subject", "has no subject"), ("brain_region", "has no brain region")],
    )
    def test_a_synaptome_without_what_registration_needs_fails_before_the_build(
        self, monkeypatch, tmp_path, missing, message
    ):
        task, build, register, _, _ = self._run(
            monkeypatch, tmp_path, _synaptome_entity(**{missing: None})
        )

        with pytest.raises(ValueError, match=message):
            task.execute(db_client=Mock())

        build.assert_not_called()
        register.assert_not_called()
