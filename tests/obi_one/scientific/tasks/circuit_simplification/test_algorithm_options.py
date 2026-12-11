"""Tests for algorithm options, neuron-set targeting, and provenance."""

import json
import sys
import typing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from obi_one.core.info import Info
from obi_one.scientific.blocks.neuron_sets.specific import AllBiophysicalNeurons
from obi_one.scientific.from_id.circuit_from_id import CircuitFromID
from obi_one.scientific.tasks.circuit_simplification.algorithms import metadata
from obi_one.scientific.tasks.circuit_simplification.algorithms.metadata import (
    ALGORITHM_EXPORT_DESCRIPTIONS,
    ALGORITHM_EXPORT_MAP,
    algorithm_supports_node_selection,
)
from obi_one.scientific.tasks.circuit_simplification.algorithms.models import (
    ALGORITHM_BLOCK_CLASSES,
    LifNestAlgorithm,
    NeatReductionAlgorithm,
    NeuronReduceAlgorithm,
    RossertDetailedAlgorithm,
    RossertGifAlgorithm,
    SingleCompartmentAlgorithm,
)
from obi_one.scientific.tasks.circuit_simplification.config import (
    CircuitSimplificationScanConfig,
)
from obi_one.scientific.tasks.circuit_simplification.task import (
    PROVENANCE_FILE_NAME,
    CircuitSimplificationTask,
)
from obi_one.scientific.unions_and_references.neuron_sets import BiophysicalNeuronSetReference

from .test_task import TestTaskExecution
from tests.utils import stage_circuit_with_etypes

TASK = "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask"

# Algorithms that compute Rössert synaptic correction filters and expose the filter options.
FILTER_ALGORITHM_CLASSES = [
    SingleCompartmentAlgorithm,
    RossertDetailedAlgorithm,
    RossertGifAlgorithm,
]
FAILURE_POLICIES = ("error", "etype_fallback", "report_only")


def _config_with_target_set(algorithm) -> CircuitSimplificationScanConfig:
    return CircuitSimplificationScanConfig(
        info=Info(campaign_name="test", campaign_description="test"),
        initialize=CircuitSimplificationScanConfig.Initialize(
            circuit=CircuitFromID(id_str="test-circuit-id"),
            target_neuron_set=BiophysicalNeuronSetReference(
                block_dict_name="neuron_sets", block_name="all_bio"
            ),
        ),
        neuron_sets={"all_bio": AllBiophysicalNeurons()},
        algorithm=algorithm,
    )


def _run(config, tmp_path: Path, mock_pipeline, *, target_set_name=None):
    task = CircuitSimplificationTask(config=config)
    mock_circuit = MagicMock(path=str(tmp_path / "input" / "circuit_config.json"))
    output = config.coordinate_output_root / config.algorithm.algorithm_name / "output"
    output.mkdir(parents=True, exist_ok=True)
    (output / "circuit_config.json").write_text("{}")
    with (
        patch(
            "obi_one.scientific.tasks.circuit_simplification.task.circuit_db_sdk.resolve_circuit",
            return_value=(mock_circuit, MagicMock()),
        ),
        patch(f"{TASK}._get_execution_activity", return_value=None),
        patch(f"{TASK}._resolve_target_neuron_set", return_value=target_set_name),
        patch(f"{TASK}._smoke_check_loadability"),
    ):
        task.execute(db_client=None)
    return mock_pipeline.call_args.kwargs


class TestAlgorithmBlocks:
    def test_neuron_reduce_registered_without_exporter(self):
        assert ALGORITHM_EXPORT_MAP["neuron_reduce"] == ("neuron_reduce", None)
        assert ALGORITHM_BLOCK_CLASSES["neuron_reduce"] is NeuronReduceAlgorithm

    def test_neat_reduction_registered_without_exporter(self):
        assert ALGORITHM_EXPORT_MAP["neat_reduction"] == ("neat_reduction", None)
        assert ALGORITHM_BLOCK_CLASSES["neat_reduction"] is NeatReductionAlgorithm

    def test_neat_description_is_not_the_stale_placeholder(self):
        assert "not yet functional" not in ALGORITHM_EXPORT_DESCRIPTIONS["neat_reduction"]

    @pytest.mark.parametrize(
        ("algorithm_name", "algorithm_class"),
        [("rossert_detailed", RossertDetailedAlgorithm), ("rossert_gif", RossertGifAlgorithm)],
    )
    def test_rossert_algorithms_registered_without_exporter(self, algorithm_name, algorithm_class):
        assert ALGORITHM_EXPORT_MAP[algorithm_name] == (algorithm_name, None)
        assert ALGORITHM_BLOCK_CLASSES[algorithm_name] is algorithm_class
        assert algorithm_class.title.endswith("(NEURON)")

    @pytest.mark.parametrize("algorithm_class", FILTER_ALGORITHM_CLASSES)
    def test_filter_defaults(self, algorithm_class):
        assert algorithm_class().pipeline_kwargs() == {
            "filter_poles": 1,
            "filter_method": "timedomain",
            "strict_filters": True,
        }

    @pytest.mark.parametrize("algorithm_class", FILTER_ALGORITHM_CLASSES)
    @pytest.mark.parametrize("poles", [0, 2])
    def test_filter_poles_out_of_range_rejected(self, algorithm_class, poles):
        with pytest.raises(ValueError, match="filter_poles"):
            algorithm_class(filter_poles=poles)

    @pytest.mark.parametrize("algorithm_class", FILTER_ALGORITHM_CLASSES)
    @pytest.mark.parametrize("poles", [2, [1, 4]])
    def test_stored_multi_pole_configs_get_a_clear_error(self, algorithm_class, poles):
        """Configs stored with 2-4 poles, valid before, say why they no longer load."""
        with pytest.raises(ValueError, match=r"filter_poles=\d is not offered any more"):
            algorithm_class.model_validate({"filter_poles": poles})

    @pytest.mark.parametrize("algorithm_class", FILTER_ALGORITHM_CLASSES)
    def test_filter_poles_schema_offers_one_pole(self, algorithm_class):
        schema = algorithm_class.model_json_schema()["properties"]["filter_poles"]
        assert {"maximum": 1, "minimum": 1, "type": "integer"}.items() <= schema["anyOf"][0].items()

    @pytest.mark.parametrize("algorithm_class", FILTER_ALGORITHM_CLASSES)
    def test_unknown_filter_method_rejected(self, algorithm_class):
        with pytest.raises(ValueError, match="filter_method"):
            algorithm_class(filter_method="bogus")

    @pytest.mark.parametrize("algorithm_class", FILTER_ALGORITHM_CLASSES)
    def test_filter_poles_can_be_scanned(self, algorithm_class):
        assert algorithm_class(filter_poles=[1]).filter_poles == [1]

    def test_neat_runs_subprocess_with_task_interpreter(self):
        assert NeatReductionAlgorithm().pipeline_kwargs() == {
            "neat_config": {"python_executable": sys.executable}
        }

    def test_other_algorithms_use_pipeline_defaults(self):
        assert LifNestAlgorithm().pipeline_kwargs() == {}
        assert NeuronReduceAlgorithm().pipeline_kwargs() == {}

    def test_rossert_gif_failure_policy_defaults_to_error(self):
        assert RossertGifAlgorithm().failure_policy == "error"

    @pytest.mark.parametrize("failure_policy", FAILURE_POLICIES)
    def test_rossert_gif_failure_policy_is_a_recipe_param(self, failure_policy):
        block = RossertGifAlgorithm(failure_policy=failure_policy)
        assert block.recipe_params() == {"failure_policy": failure_policy}
        # The policy is a recipe-target param, not a SimplificationPipeline argument.
        assert "failure_policy" not in block.pipeline_kwargs()

    def test_rossert_gif_rejects_unknown_failure_policy(self):
        with pytest.raises(ValueError, match="failure_policy"):
            RossertGifAlgorithm(failure_policy="ignore")  # ty: ignore[invalid-argument-type]

    def test_rossert_detailed_has_no_failure_policy(self):
        with pytest.raises(ValueError, match="failure_policy"):
            RossertDetailedAlgorithm(failure_policy="error")  # ty: ignore[unknown-argument]

    @pytest.mark.parametrize(
        "algorithm_name", [name for name in ALGORITHM_BLOCK_CLASSES if name != "rossert_gif"]
    )
    def test_other_algorithms_have_no_recipe_params(self, algorithm_name):
        assert ALGORITHM_BLOCK_CLASSES[algorithm_name]().recipe_params() == {}

    def test_node_selection_support(self):
        assert algorithm_supports_node_selection("single_compartment")
        assert algorithm_supports_node_selection("rossert_detailed")
        assert algorithm_supports_node_selection("rossert_gif")
        assert not algorithm_supports_node_selection("lif_nest")
        assert not algorithm_supports_node_selection("neuron_reduce")
        assert not algorithm_supports_node_selection("neat_reduction")


class TestTargetNeuronSet:
    @pytest.mark.parametrize("algorithm_class", FILTER_ALGORITHM_CLASSES)
    def test_target_set_accepted_for_filter_algorithms(self, algorithm_class):
        config = _config_with_target_set(algorithm_class())
        assert config.initialize.target_neuron_set is not None
        assert config.initialize.target_neuron_set.block_name == "all_bio"

    def test_target_set_rejected_for_unsupported_algorithm(self):
        with pytest.raises(ValueError, match="not supported by: lif_nest"):
            _config_with_target_set(LifNestAlgorithm())

    def test_execute_passes_target_set_to_pipeline(
        self,
        mock_pipeline,
        tmp_path: Path,
    ):
        config = TestTaskExecution._make_config(tmp_path)
        config.initialize = CircuitSimplificationScanConfig.Initialize.model_construct(
            circuit=CircuitFromID(id_str="test-circuit-id"),
            target_neuron_set=MagicMock(),
        )
        kwargs = _run(config, tmp_path, mock_pipeline, target_set_name="MySet")
        sim_config = json.loads(Path(kwargs["simulation_config"]).read_text(encoding="utf-8"))
        assert sim_config["node_set"] == "MySet"
        assert sim_config["node_sets_file"].endswith("single_compartment/node_sets.json")


class TestExecuteOptions:
    @pytest.mark.parametrize("algorithm_class", FILTER_ALGORITHM_CLASSES)
    def test_execute_forwards_filter_options(
        self,
        algorithm_class,
        mock_pipeline,
        tmp_path: Path,
    ):
        config = TestTaskExecution._make_config(tmp_path, algorithm=algorithm_class.algorithm_name)
        config.algorithm = algorithm_class(
            filter_poles=1, filter_method="impedance", strict_filters=False
        )
        kwargs = _run(config, tmp_path, mock_pipeline)
        assert kwargs["simplification_mode"] == algorithm_class.algorithm_name
        assert kwargs["filter_poles"] == 1
        assert kwargs["filter_method"] == "impedance"
        assert kwargs["strict_filters"] is False

    @pytest.mark.parametrize("failure_policy", FAILURE_POLICIES)
    def test_execute_passes_the_failure_policy_as_recipe_param(
        self,
        failure_policy,
        mock_pipeline,
        tmp_path: Path,
    ):
        config = TestTaskExecution._make_config(tmp_path, algorithm="rossert_gif")
        config.algorithm = RossertGifAlgorithm(failure_policy=failure_policy)
        kwargs = _run(config, tmp_path, mock_pipeline)

        assert kwargs["simplification_mode"] == "rossert_gif"
        assert "failure_policy" not in kwargs
        recipe_module = sys.modules["sonata_simplify.recipe"]
        recipe_module.Recipe.from_mode.assert_not_called()
        recipe_module.RecipeTarget.assert_called_once_with(
            name="rossert_gif",
            cell_reducer="rossert_gif",
            exporter=None,
            params={"failure_policy": failure_policy},
        )
        recipe_module.Recipe.assert_called_once_with(
            targets=[recipe_module.RecipeTarget.return_value]
        )
        mock_pipeline.return_value.run_recipe.assert_called_once_with(
            recipe_module.Recipe.return_value
        )

    @pytest.mark.parametrize("algorithm", ["single_compartment", "rossert_detailed"])
    def test_execute_builds_recipes_without_params_from_the_mode(
        self,
        algorithm,
        mock_pipeline,
        tmp_path: Path,
    ):
        config = TestTaskExecution._make_config(tmp_path, algorithm=algorithm)
        _run(config, tmp_path, mock_pipeline)

        recipe_module = sys.modules["sonata_simplify.recipe"]
        recipe_module.Recipe.from_mode.assert_called_once_with(algorithm, exporter=None)
        recipe_module.RecipeTarget.assert_not_called()
        recipe_module.Recipe.assert_not_called()

    def test_execute_writes_rossert_gif_options_to_provenance(
        self,
        mock_pipeline,
        tmp_path: Path,
    ):
        config = TestTaskExecution._make_config(tmp_path, algorithm="rossert_gif")
        config.algorithm = RossertGifAlgorithm(
            filter_method="impedance", failure_policy="etype_fallback"
        )
        _run(config, tmp_path, mock_pipeline)
        provenance_path = (
            config.coordinate_output_root / "rossert_gif" / "output" / PROVENANCE_FILE_NAME
        )
        provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
        assert provenance["algorithm"] == "rossert_gif"
        assert provenance["algorithm_parameters"] == {
            "filter_poles": 1,
            "filter_method": "impedance",
            "strict_filters": True,
            "failure_policy": "etype_fallback",
        }

    def test_execute_writes_provenance(self, mock_pipeline, tmp_path: Path):
        config = TestTaskExecution._make_config(tmp_path, algorithm="neat_reduction")
        kwargs = _run(config, tmp_path, mock_pipeline)
        assert kwargs["simplification_mode"] == "neat_reduction"
        provenance_path = (
            config.coordinate_output_root / "neat_reduction" / "output" / PROVENANCE_FILE_NAME
        )
        provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
        assert provenance["algorithm"] == "neat_reduction"
        assert set(provenance["package_versions"]) == {
            "obi-one",
            "sonata-simplify",
            "bluecellulab",
        }

    def test_package_versions_in_registered_description(self, tmp_path: Path):
        task = CircuitSimplificationTask(config=TestTaskExecution._make_config(tmp_path))
        task.config.info = Info(campaign_name="test", campaign_description="descr")
        task._circuit_entity = MagicMock()
        circuit_path = tmp_path / "circuit_config.json"
        circuit_path.write_text("{}")
        versions = {"obi-one": "0.0.0", "sonata-simplify": "0.0.0", "bluecellulab": "0.0.0"}
        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_registration.register_circuit",
            ) as register_circuit,
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.simplification_package_versions",
                return_value=versions,
            ),
        ):
            task._register_output(
                db_client=MagicMock(), circuit_path=circuit_path, algorithm_name="neat_reduction"
            )
        kwargs = register_circuit.call_args.kwargs
        assert f"sonata-simplify {versions['sonata-simplify']}" in kwargs["description"]
        assert f"bluecellulab {versions['bluecellulab']}" in kwargs["description"]
        # Reduced-morphology outputs have no exporter and default to NEURON.
        assert kwargs["target_simulator"].name == "NEURON"


def test_metadata_matches_sonata_simplify():
    """The static algorithm metadata matches the installed sonata-simplify."""
    algorithms = pytest.importorskip("sonata_simplify.algorithms")

    for base in {base for base, _ in metadata.ALGORITHM_EXPORT_MAP.values()}:
        assert metadata.BASE_ALGORITHM_TITLES[base] == algorithms.ALGORITHM_TITLES[base]
        assert metadata.BASE_ALGORITHM_DESCRIPTIONS[base] == algorithms.ALGORITHM_DESCRIPTIONS[base]
        capabilities = algorithms.get_algorithm_spec(base).capabilities
        assert (base in metadata.NODE_SELECTION_ALGORITHMS) == capabilities.supports_node_selection
        needs_models = capabilities.needs_simplified_params
        assert (base in metadata.SIMPLIFIED_MODEL_ALGORITHMS) == needs_models


def test_simplified_model_etypes_match_sonata_simplify():
    """The static e-type list matches the simplified models bundled with sonata-simplify."""
    sonata_simplify = pytest.importorskip("sonata_simplify")
    config = pytest.importorskip("sonata_simplify.config")
    izhikevich = pytest.importorskip("sonata_simplify.algorithms.izhikevich")

    bundled = config.SimplifiedParameters.from_json(sonata_simplify.default_params_path())
    assert set(bundled.etypes) == metadata.SIMPLIFIED_MODEL_ETYPES
    # A fallback model would accept every e-type, and the check would refuse circuits it can run.
    assert bundled.default_etype is None
    # Izhikevich also maps each e-type to a firing preset.
    assert set(izhikevich.ETYPE_TO_IZHIKEVICH_PRESET) >= metadata.SIMPLIFIED_MODEL_ETYPES


def test_sonata_simplify_needs_models_only_for_selected_neurons(tmp_path):
    """Only the selected neurons need a simplified model (sonata-simplify#41).

    That is why CircuitSimplificationScanConfig.validate_circuit checks only the target neuron set.
    """
    sonata_simplify = pytest.importorskip("sonata_simplify")
    config = pytest.importorskip("sonata_simplify.config")
    single_compartment = pytest.importorskip("sonata_simplify.algorithms.single_compartment")

    stage_circuit_with_etypes(tmp_path / "circuit", ["dAD_ltb"] + ["cADpyr"] * 9)
    bundled = config.SimplifiedParameters.from_json(sonata_simplify.default_params_path())
    nodes_file = tmp_path / "circuit" / "S1nonbarrel_neurons" / "nodes.h5"

    def reduce(name, node_ids):
        output_dir = tmp_path / name
        output_dir.mkdir()
        single_compartment.SingleCompartmentReducer().reduce_nodes(
            SimpleNamespace(simplified_params=bundled),
            nodes_file,
            output_dir,
            "S1nonbarrel_neurons",
            node_ids=node_ids,
        )

    reduce("without_dad", [1, 2, 3])
    with pytest.raises(ValueError, match=r"No simplified model registered for etype\(s\)"):
        reduce("with_dad", [0, 1])


def test_filter_algorithms_match_sonata_simplify():
    """The blocks with filter options are the algorithms that compute filters in sonata-simplify."""
    algorithms = pytest.importorskip("sonata_simplify.algorithms")

    for name, algorithm_class in ALGORITHM_BLOCK_CLASSES.items():
        base, _ = ALGORITHM_EXPORT_MAP[name]
        capabilities = algorithms.get_algorithm_spec(base).capabilities
        assert (algorithm_class in FILTER_ALGORITHM_CLASSES) == (
            capabilities.needs_filter_computation
        ), name


def test_rossert_gif_failure_policies_match_sonata_simplify():
    """The failure policies offered for rossert_gif are the ones its params model accepts."""
    algorithms = pytest.importorskip("sonata_simplify.algorithms")

    params_field = algorithms.get_algorithm_spec("rossert_gif").params_model.model_fields[
        "failure_policy"
    ]
    block_field = RossertGifAlgorithm.model_fields["failure_policy"]
    assert typing.get_args(block_field.annotation) == typing.get_args(params_field.annotation)
    assert block_field.default == params_field.default
