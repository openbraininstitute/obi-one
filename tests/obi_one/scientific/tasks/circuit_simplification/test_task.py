"""Task execution tests for circuit simplification.

Tests use mocked SimplificationPipeline (autospec=True) to avoid
heavy NEURON dependencies and verify the task's orchestration logic.
"""

import inspect
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from entitysdk.models import ScientificArtifactPublicationLink
from entitysdk.types import DerivationType, PublicationType, TargetSimulator

from obi_one.core.info import Info
from obi_one.scientific.from_id.circuit_from_id import CircuitFromID
from obi_one.scientific.tasks.circuit_simplification.algorithms.metadata import (
    ALGORITHM_EXPORT_MAP,
)
from obi_one.scientific.tasks.circuit_simplification.algorithms.models import (
    ALGORITHM_BLOCK_CLASSES,
    SingleCompartmentAlgorithm,
)
from obi_one.scientific.tasks.circuit_simplification.config import (
    CircuitSimplificationScanConfig,
    CircuitSimplificationSingleConfig,
)
from obi_one.scientific.tasks.circuit_simplification.task import (
    CircuitSimplificationTask,
    exporter_kwargs,
    simplification_recipe,
)


class TestInputEntities:
    """Tests for resolving input circuit entities."""

    def test_input_entities_from_circuit_id(self):
        """A CircuitFromID input should resolve to one entity."""
        circuit_ref = CircuitFromID(id_str="test-circuit-id")
        config = CircuitSimplificationScanConfig.model_construct(
            initialize=CircuitSimplificationScanConfig.Initialize.model_construct(
                circuit=circuit_ref,
            )
        )
        entity = MagicMock()

        with patch.object(CircuitFromID, "entity", return_value=entity) as entity_mock:
            result = config.input_entities(db_client=MagicMock())

        assert result == [entity]
        entity_mock.assert_called_once()

    def test_input_entities_from_circuit_id_list(self):
        """A list of CircuitFromID inputs should resolve every entity."""
        circuit_refs = [
            CircuitFromID(id_str="first-circuit-id"),
            CircuitFromID(id_str="second-circuit-id"),
        ]
        config = CircuitSimplificationScanConfig.model_construct(
            initialize=CircuitSimplificationScanConfig.Initialize.model_construct(
                circuit=circuit_refs,
            )
        )
        entities = [MagicMock(), MagicMock()]

        with patch.object(CircuitFromID, "entity", side_effect=entities) as entity_mock:
            result = config.input_entities(db_client=MagicMock())

        assert result == entities
        assert entity_mock.call_count == 2


class TestSimplificationBlock:
    """Tests for the circuit simplification algorithm block."""

    def test_algorithm_field_exists(self):
        """The scan config should expose a single algorithm block and no dictionary."""
        fields = CircuitSimplificationScanConfig.model_fields
        assert "algorithm" in fields
        assert "algorithms" not in fields

    def test_algorithm_defaults_to_single_compartment(self):
        """The default algorithm selection should be single_compartment."""
        config = CircuitSimplificationScanConfig.empty_config()
        assert isinstance(config.algorithm, SingleCompartmentAlgorithm)

    def test_algorithm_field_is_a_block_union(self):
        """The algorithm field should use the block_union UI element."""
        field = CircuitSimplificationScanConfig.model_fields["algorithm"]
        assert field.json_schema_extra["ui_element"] == "block_union"


class TestApiCompatibility:
    """Verify sonata_simplify API compatibility (autospec guard)."""

    def test_pipeline_accepts_simulation_config(self):
        """SimplificationPipeline should accept simulation_config kwarg."""
        pipeline_mod = pytest.importorskip("sonata_simplify.pipeline")
        sig = inspect.signature(pipeline_mod.SimplificationPipeline.__init__)
        assert "simulation_config" in sig.parameters
        assert "simplification_mode" in sig.parameters

    def test_recipe_accepts_nest_format(self):
        """Recipe.from_mode should accept the NEST output format the task requests."""
        recipe_mod = pytest.importorskip("sonata_simplify.recipe")
        _, exporter = ALGORITHM_EXPORT_MAP["lif_nest"]
        recipe = recipe_mod.Recipe.from_mode("lif", exporter=exporter, **exporter_kwargs(exporter))
        assert recipe.targets[0].nest_format == "sonata-extension"

    def test_export_map_exporters_are_registered(self):
        """Every exporter in ALGORITHM_EXPORT_MAP exists in the installed sonata-simplify."""
        exporters = pytest.importorskip("sonata_simplify.exporters")
        registered = set(exporters.list_exporters())
        for name, (_, exporter) in ALGORITHM_EXPORT_MAP.items():
            if exporter is not None:
                assert exporter in registered, f"{name} → {exporter}"

    def test_recipe_carries_algorithm_params(self):
        """A recipe with algorithm params passes the params model sonata-simplify checks."""
        algorithms = pytest.importorskip("sonata_simplify.algorithms")
        recipe = simplification_recipe("rossert_gif", None, {"failure_policy": "report_only"})
        (target,) = recipe.targets
        assert (target.name, target.cell_reducer, target.exporter) == (
            "rossert_gif",
            "rossert_gif",
            None,
        )
        assert target.params == {"failure_policy": "report_only"}
        algorithms.get_algorithm_spec("rossert_gif").validate_params(target.params)

    def test_recipe_without_params_comes_from_the_mode(self):
        """Without algorithm params the recipe is the one Recipe.from_mode builds."""
        recipe_mod = pytest.importorskip("sonata_simplify.recipe")
        assert simplification_recipe("rossert_detailed", None, {}) == (
            recipe_mod.Recipe.from_mode("rossert_detailed")
        )
        assert simplification_recipe("lif", "nest:iaf_psc_alpha", {}) == (
            recipe_mod.Recipe.from_mode(
                "lif", exporter="nest:iaf_psc_alpha", nest_format="sonata-extension"
            )
        )

    def test_build_simulation_config_exists(self):
        """CircuitSimplificationTask should have _build_simulation_config."""
        assert hasattr(CircuitSimplificationTask, "_build_simulation_config")

    def test_algorithm_export_map_single_compartment_no_export(self):
        """single_compartment should map to no exporter (SONATA/NEURON only)."""
        base, exporter = ALGORITHM_EXPORT_MAP["single_compartment"]
        assert base == "single_compartment"
        assert exporter is None

    def test_algorithm_export_map_nest_algorithms(self):
        """Point-neuron algorithms with _nest suffix map to NEST exporters."""
        for name, (base, exporter) in ALGORITHM_EXPORT_MAP.items():
            if name.endswith("_nest"):
                assert exporter is not None
                assert exporter.startswith("nest:"), f"{name} → {exporter}"
                assert base in name

    def test_algorithm_export_map_brian2_only_adex(self):
        """Brian2 export should only be available for AdEx."""
        brian2_entries = {k for k, v in ALGORITHM_EXPORT_MAP.items() if v[1] and "brian2" in v[1]}
        assert brian2_entries == {"adex_brian2"}

    def test_algorithm_export_map_neuron_reduce_no_export(self):
        """neuron_reduce produces a NEURON SONATA circuit (no exporter)."""
        base, exporter = ALGORITHM_EXPORT_MAP["neuron_reduce"]
        assert base == "neuron_reduce"
        assert exporter is None

    def test_neuron_reduce_block_registered(self):
        """ALGORITHM_BLOCK_CLASSES should expose the neuron_reduce block."""
        block = ALGORITHM_BLOCK_CLASSES["neuron_reduce"]()
        assert block.algorithm_name == "neuron_reduce"


class TestTargetNeuronSetField:
    """Tests for the target_neuron_set field in Initialize."""

    def test_target_neuron_set_field_exists(self):
        """Initialize block should have a target_neuron_set field."""
        fields = CircuitSimplificationScanConfig.Initialize.model_fields
        assert "target_neuron_set" in fields

    def test_target_neuron_set_defaults_to_none(self):
        """target_neuron_set should default to None (AllBiophysicalNeurons at execution)."""
        init = CircuitSimplificationScanConfig.Initialize(
            circuit=CircuitFromID(id_str="test-circuit-id"),
        )
        assert init.target_neuron_set is None

    def test_default_neuron_set_reference(self):
        """default_neuron_set_reference should return AllBiophysicalNeurons."""
        config = CircuitSimplificationScanConfig(
            info={"campaign_name": "test", "campaign_description": "test"},
            initialize=CircuitSimplificationScanConfig.Initialize(
                circuit=CircuitFromID(id_str="test-circuit-id"),
            ),
            algorithm=ALGORITHM_BLOCK_CLASSES["single_compartment"](),
        )
        ref = config.default_neuron_set_reference
        assert ref is not None
        assert ref.block_name == config.default_target_neuron_set_name

    def test_default_target_neuron_set_name(self):
        """default_target_neuron_set_name should be 'Default: All Biophysical Neurons'."""
        assert (
            CircuitSimplificationScanConfig.default_target_neuron_set_name
            == "Default: All Biophysical Neurons"
        )

    def test_build_simulation_config_includes_node_set(self, tmp_path):
        """_build_simulation_config should include node_set and node_sets_file when provided."""
        output_dir = tmp_path / "output"
        output_dir.mkdir()
        sim_config_path = CircuitSimplificationTask._build_simulation_config(
            "some/circuit_config.json",
            output_dir,
            target_neuron_set_name="MyNodeSet",
            node_sets_file="node_sets.json",
        )
        with Path(sim_config_path).open(encoding="utf-8") as f:
            sim_config = json.load(f)
        assert sim_config["node_set"] == "MyNodeSet"
        assert sim_config["node_sets_file"] == "node_sets.json"

    def test_build_simulation_config_without_node_set(self, tmp_path):
        """_build_simulation_config should not include node_set when None."""
        output_dir = tmp_path / "output"
        output_dir.mkdir()
        sim_config_path = CircuitSimplificationTask._build_simulation_config(
            "some/circuit_config.json",
            output_dir,
        )
        with Path(sim_config_path).open(encoding="utf-8") as f:
            sim_config = json.load(f)
        assert "node_set" not in sim_config
        assert "node_sets_file" not in sim_config


class TestTaskExecution:
    """F7: Tests that exercise CircuitSimplificationTask.execute() using mock fixtures."""

    @staticmethod
    def _make_config(tmp_path: Path, algorithm: str = "single_compartment"):
        """Build a CircuitSimplificationSingleConfig with the algorithm block."""
        algorithm_block = ALGORITHM_BLOCK_CLASSES[algorithm]()
        config = CircuitSimplificationSingleConfig.model_construct(
            info={"campaign_name": "test", "campaign_description": "test"},
            initialize=CircuitSimplificationScanConfig.Initialize(
                circuit=CircuitFromID(id_str="test-circuit-id"),
            ),
            algorithm=algorithm_block,
        )
        config.scan_output_root = tmp_path / "scan_output"
        config.coordinate_output_root = tmp_path / "coord_output"
        config.coordinate_output_root.mkdir(parents=True, exist_ok=True)
        return config

    def test_execute_calls_pipeline_run(
        self,
        fake_simplified_circuit: Path,
        mock_pipeline,
        tmp_path: Path,
        monkeypatch,
    ):
        """execute() should construct and run SimplificationPipeline for the algorithm."""
        monkeypatch.delenv("JOB_CPUS", raising=False)

        # Build a single config
        config = self._make_config(tmp_path)

        task = CircuitSimplificationTask(config=config)

        # Mock resolve_circuit to return a fake circuit + entity
        mock_circuit = MagicMock()
        mock_circuit.path = str(fake_simplified_circuit / "circuit_config.json")
        mock_circuit.sonata_circuit = MagicMock()
        mock_entity = MagicMock()
        mock_entity.name = "TestCircuit"
        mock_entity.build_category = "test"
        mock_entity.brain_region = None
        mock_entity.subject = None
        mock_entity.target_simulator = "NEURON"
        mock_entity.experiment_date = None
        mock_entity.license = None
        mock_entity.root_circuit_id = None
        mock_entity.id = "parent-id"

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_db_sdk.resolve_circuit",
                return_value=(mock_circuit, mock_entity),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._get_execution_activity",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._update_execution_activity",
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._register_output",
                return_value=MagicMock(id="new-circuit-id"),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._smoke_check_loadability",
            ),
        ):
            # The task looks for the simplified circuit_config.json in
            # output_dir/algorithm_name/output/circuit_config.json
            # (the sim config sets output_dir to output_dir / "output")
            algo_dir = config.coordinate_output_root / "single_compartment" / "output"
            algo_dir.mkdir(parents=True, exist_ok=True)
            (algo_dir / "circuit_config.json").write_text("{}")

            task.execute(db_client=MagicMock())

        # Pipeline should have been constructed and run_recipe called
        mock_pipeline.assert_called_once()
        mock_pipeline.return_value.run_recipe.assert_called_once()
        assert mock_pipeline.call_args.kwargs["n_processes"] == 1
        sim_config_path = Path(mock_pipeline.call_args.kwargs["simulation_config"])
        sim_config = json.loads(sim_config_path.read_text(encoding="utf-8"))
        assert "node_set" not in sim_config
        assert "node_sets_file" not in sim_config

    def test_execute_uses_allocated_cpus_as_workers(
        self,
        fake_simplified_circuit: Path,
        simplified_output,
        tmp_path: Path,
        monkeypatch,
    ):
        """execute() should run one pipeline worker per CPU in JOB_CPUS."""
        monkeypatch.setenv("JOB_CPUS", "4")
        task = CircuitSimplificationTask(config=self._make_config(tmp_path))

        mock_circuit = MagicMock()
        mock_circuit.path = str(fake_simplified_circuit / "circuit_config.json")
        mock_circuit.sonata_circuit = MagicMock()
        mock_entity = MagicMock()

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_db_sdk.resolve_circuit",
                return_value=(mock_circuit, mock_entity),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._get_execution_activity",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._resolve_target_neuron_set",
                return_value=None,
            ),
        ):
            task.execute(db_client=None)

        simplified_output.assert_called_once()
        assert simplified_output.call_args.kwargs["n_processes"] == 4

    def test_execute_registers_only_exported_circuit(
        self,
        mock_pipeline,  # ruff: ignore[unused-method-argument]
        tmp_path: Path,
    ):
        """An exporter algorithm registers only its simulator-specific output."""
        config = self._make_config(tmp_path, algorithm="adex_brian2")
        task = CircuitSimplificationTask(config=config)

        mock_circuit = MagicMock()
        mock_circuit.path = str(tmp_path / "input" / "circuit_config.json")
        mock_entity = MagicMock()
        sonata_output = config.coordinate_output_root / "adex_brian2" / "output"
        sonata_output.mkdir(parents=True, exist_ok=True)
        (sonata_output / "circuit_config.json").write_text("{}")
        export_output = sonata_output.parent / "output_brian2_adex"
        export_output.mkdir()
        export_config = export_output / "circuit_config.json"
        export_config.write_text("{}")
        registered_export = MagicMock(id="brian2-id")
        execution_activity = MagicMock()

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_db_sdk.resolve_circuit",
                return_value=(mock_circuit, mock_entity),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._get_execution_activity",
                return_value=execution_activity,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._update_execution_activity",
            ) as update_activity,
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._register_output",
                return_value=registered_export,
            ) as register_output,
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._resolve_target_neuron_set",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._smoke_check_loadability",
            ),
        ):
            result = task.execute(db_client=MagicMock())

        assert result == "brian2-id"
        register_output.assert_called_once_with(
            db_client=register_output.call_args.kwargs["db_client"],
            circuit_path=export_config,
            algorithm_name="adex_brian2",
            export_suffix="_brian2_adex",
        )
        update_activity.assert_called_once()
        assert update_activity.call_args.kwargs["generated"] == ["brian2-id"]

    def test_execute_returns_none_when_nothing_is_registered(
        self,
        mock_pipeline,  # ruff: ignore[unused-method-argument]
        tmp_path: Path,
    ):
        """No registered entity means no output ID and no execution activity update."""
        config = self._make_config(tmp_path, algorithm="single_compartment")
        task = CircuitSimplificationTask(config=config)

        mock_circuit = MagicMock()
        mock_circuit.path = str(tmp_path / "input" / "circuit_config.json")
        output = config.coordinate_output_root / "single_compartment" / "output"
        output.mkdir(parents=True, exist_ok=True)
        (output / "circuit_config.json").write_text("{}")

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_db_sdk.resolve_circuit",
                return_value=(mock_circuit, MagicMock()),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._get_execution_activity",
                return_value=MagicMock(),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._update_execution_activity",
            ) as update_activity,
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._register_output",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._resolve_target_neuron_set",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._smoke_check_loadability",
            ),
        ):
            result = task.execute(db_client=MagicMock())

        assert result is None
        update_activity.assert_not_called()

    def test_execute_fails_when_required_export_output_is_missing(
        self,
        mock_pipeline,  # ruff: ignore[unused-method-argument]
        tmp_path: Path,
        caplog,
    ):
        """An exporter algorithm must not fall back to its intermediate output."""
        config = self._make_config(tmp_path, algorithm="adex_brian2")
        task = CircuitSimplificationTask(config=config)
        mock_circuit = MagicMock()
        mock_circuit.path = str(tmp_path / "input" / "circuit_config.json")
        mock_entity = MagicMock()
        sonata_output = config.coordinate_output_root / "adex_brian2" / "output"
        sonata_output.mkdir(parents=True, exist_ok=True)
        (sonata_output / "circuit_config.json").write_text("{}")

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_db_sdk.resolve_circuit",
                return_value=(mock_circuit, mock_entity),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._get_execution_activity",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._register_output",
            ) as register_output,
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._resolve_target_neuron_set",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._smoke_check_loadability",
            ),
            pytest.raises(RuntimeError, match="Expected brian2:adex export"),
        ):
            task.execute(db_client=MagicMock())

        register_output.assert_not_called()
        assert "Expected brian2:adex export" in caplog.text

    def test_execute_fails_on_missing_output(
        self,
        mock_pipeline,  # ruff: ignore[unused-method-argument]
        tmp_path: Path,
    ):
        """execute() should fail when the pipeline wrote no circuit_config.json."""

        config = self._make_config(tmp_path)

        task = CircuitSimplificationTask(config=config)

        mock_circuit = MagicMock()
        mock_circuit.path = str(tmp_path / "circuit_config.json")
        mock_circuit.sonata_circuit = MagicMock()
        mock_entity = MagicMock()

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_db_sdk.resolve_circuit",
                return_value=(mock_circuit, mock_entity),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._get_execution_activity",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._resolve_target_neuron_set",
                return_value=None,
            ),
            pytest.raises(RuntimeError, match="not found"),
        ):
            task.execute(db_client=MagicMock())

    def test_execute_passes_algorithm_to_pipeline(
        self,
        fake_simplified_circuit: Path,
        simplified_output,
        tmp_path: Path,
    ):
        """execute() should pass the base algorithm as simplification_mode to the pipeline."""

        config = self._make_config(tmp_path, algorithm="lif_nest")

        task = CircuitSimplificationTask(config=config)

        mock_circuit = MagicMock()
        mock_circuit.path = str(fake_simplified_circuit / "circuit_config.json")
        mock_circuit.sonata_circuit = MagicMock()
        mock_entity = MagicMock()

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_db_sdk.resolve_circuit",
                return_value=(mock_circuit, mock_entity),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._get_execution_activity",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._resolve_target_neuron_set",
                return_value="Default: All Biophysical Neurons",
            ),
        ):
            task.execute(db_client=None)

        # Check that the BASE algorithm was passed as simplification_mode
        # (compound name "lif_nest" → base "lif")
        call_kwargs = simplified_output.call_args
        assert call_kwargs.kwargs.get("simplification_mode") == "lif"

        # The implicit all-biophysical selection must not be passed to point-
        # neuron modes because sonata_simplify rejects node_set/node_ids there.
        sim_config_path = Path(call_kwargs.kwargs["simulation_config"])
        sim_config = json.loads(sim_config_path.read_text(encoding="utf-8"))
        assert "node_set" not in sim_config
        assert "node_sets_file" not in sim_config

    def test_execute_omits_target_set_for_single_compartment(
        self,
        fake_simplified_circuit: Path,
        simplified_output,
        tmp_path: Path,
    ):
        """All algorithms currently omit target node-set selection."""
        config = self._make_config(tmp_path, algorithm="single_compartment")
        task = CircuitSimplificationTask(config=config)

        mock_circuit = MagicMock()
        mock_circuit.path = str(fake_simplified_circuit / "circuit_config.json")
        mock_circuit.sonata_circuit = MagicMock()
        mock_entity = MagicMock()

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_db_sdk.resolve_circuit",
                return_value=(mock_circuit, mock_entity),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._get_execution_activity",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._resolve_target_neuron_set",
                return_value="Default: All Biophysical Neurons",
            ),
        ):
            task.execute(db_client=None)

        sim_config = json.loads(
            Path(simplified_output.call_args.kwargs["simulation_config"]).read_text(
                encoding="utf-8"
            )
        )
        assert "node_set" not in sim_config
        assert "node_sets_file" not in sim_config

    @pytest.mark.parametrize("algorithm", list(ALGORITHM_BLOCK_CLASSES))
    def test_execute_runs_the_selected_algorithm_once(
        self,
        algorithm: str,
        fake_simplified_circuit: Path,
        mock_pipeline,
        tmp_path: Path,
    ):
        """execute() should run the pipeline once, with the base algorithm of the block."""
        config = self._make_config(tmp_path, algorithm=algorithm)
        task = CircuitSimplificationTask(config=config)

        mock_circuit = MagicMock()
        mock_circuit.path = str(fake_simplified_circuit / "circuit_config.json")
        mock_circuit.sonata_circuit = MagicMock()
        mock_entity = MagicMock()

        output = config.coordinate_output_root / algorithm / "output"
        output.mkdir(parents=True, exist_ok=True)
        (output / "circuit_config.json").write_text("{}")
        base_algorithm, exporter_name = ALGORITHM_EXPORT_MAP[algorithm]
        if exporter_name:
            export_suffix = exporter_name.replace(":", "_")
            export_config = output.parent / f"{output.name}_{export_suffix}" / "circuit_config.json"
            export_config.parent.mkdir(parents=True, exist_ok=True)
            export_config.write_text("{}")

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_db_sdk.resolve_circuit",
                return_value=(mock_circuit, mock_entity),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._get_execution_activity",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._resolve_target_neuron_set",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._smoke_check_loadability",
            ),
        ):
            task.execute(db_client=None)

        mock_pipeline.assert_called_once()
        call = mock_pipeline.call_args
        assert call.kwargs["simplification_mode"] == base_algorithm
        sim_config = json.loads(Path(call.kwargs["simulation_config"]).read_text(encoding="utf-8"))
        assert "node_set" not in sim_config
        assert "node_sets_file" not in sim_config
        assert [p.name for p in config.coordinate_output_root.iterdir()] == [algorithm]

    def test_execute_cleans_up_temp_dir(
        self,
        simplified_output,  # ruff: ignore[unused-method-argument]
        tmp_path: Path,
    ):
        """execute() should clean up the temp directory after completion."""

        config = self._make_config(tmp_path)

        task = CircuitSimplificationTask(config=config)

        mock_circuit = MagicMock()
        mock_circuit.path = str(tmp_path / "circuit_config.json")
        mock_circuit.sonata_circuit = MagicMock()
        mock_entity = MagicMock()

        # Track the temp directory created by tempfile.TemporaryDirectory
        created_dirs: list[Path] = []

        original_temp_dir = tempfile.TemporaryDirectory

        class TrackingTempDir:
            """Wraps tempfile.TemporaryDirectory to capture the directory path."""

            def __init__(self, *args, **kwargs):
                self._inner = original_temp_dir(*args, **kwargs)

            def __enter__(self):
                path = self._inner.__enter__()
                created_dirs.append(Path(path))
                return path

            def __exit__(self, *args):
                return self._inner.__exit__(*args)

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.tempfile.TemporaryDirectory",
                TrackingTempDir,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_db_sdk.resolve_circuit",
                return_value=(mock_circuit, mock_entity),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._get_execution_activity",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._resolve_target_neuron_set",
                return_value=None,
            ),
        ):
            task.execute(db_client=None)

        # Temp dir should be cleaned up (the context manager exited)
        assert len(created_dirs) == 1, "Expected exactly one temp directory to be created"
        assert not created_dirs[0].exists(), f"Temp dir {created_dirs[0]} should be cleaned up"


class TestTaskInternals:
    """Tests for task internals not exercised by the orchestration mocks."""

    @staticmethod
    def _make_task(tmp_path: Path) -> CircuitSimplificationTask:
        config = TestTaskExecution._make_config(tmp_path)
        return CircuitSimplificationTask(config=config)

    def test_resolve_target_neuron_set_writes_generated_file(self, tmp_path: Path):
        """A default neuron-set reference should be materialized and written."""
        task = self._make_task(tmp_path)
        task._circuit = MagicMock()
        block = MagicMock()
        block.has_block_name.return_value = False
        block.block_name = "TestNodeSet"
        target_neuron_set_ref = MagicMock(block=block, block_name="TestNodeSet")

        with (
            patch.object(
                CircuitSimplificationScanConfig,
                "default_neuron_set_reference",
                new_callable=PropertyMock,
                return_value=target_neuron_set_ref,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.write_circuit_node_set_file"
            ) as write_node_sets,
        ):
            result = task._resolve_target_neuron_set(tmp_path)

        assert result == "TestNodeSet"
        block.set_block_name.assert_called_once_with("TestNodeSet")
        block.add_node_set_definition_to_sonata_circuit.assert_called_once_with(
            task._circuit,
            task._circuit.sonata_circuit,
            force_resolve_ids=True,
        )
        write_node_sets.assert_called_once_with(
            task._circuit.sonata_circuit,
            str(tmp_path),
            file_name="node_sets.json",
            overwrite_if_exists=True,
        )

    def test_resolve_target_neuron_set_returns_none_without_reference(self, tmp_path: Path):
        """A missing configured and default reference should be handled."""
        task = self._make_task(tmp_path)

        with patch.object(
            CircuitSimplificationScanConfig,
            "default_neuron_set_reference",
            new_callable=PropertyMock,
            return_value=None,
        ):
            assert task._resolve_target_neuron_set(tmp_path) is None

    def test_read_target_simulator_from_config(self, tmp_path: Path):
        """Known target-simulator values should be returned from the config."""
        config_path = tmp_path / "circuit_config.json"
        config_path.write_text(json.dumps({"target_simulator": "Brian2"}))

        result = CircuitSimplificationTask._read_target_simulator(config_path)

        assert result.name == "Brian2"

    def test_read_target_simulator_defaults_when_missing(self, tmp_path: Path):
        """A missing target simulator should default to NEURON."""
        config_path = tmp_path / "circuit_config.json"
        config_path.write_text("{}")

        result = CircuitSimplificationTask._read_target_simulator(config_path)

        assert result.name == "NEURON"

    def test_read_target_simulator_defaults_when_invalid(self, tmp_path: Path):
        """An invalid target simulator should warn and default to NEURON."""
        config_path = tmp_path / "circuit_config.json"
        config_path.write_text(json.dumps({"target_simulator": "Unknown"}))

        result = CircuitSimplificationTask._read_target_simulator(config_path)

        assert result.name == "NEURON"

    def test_register_output_passes_metadata_to_registration(self, tmp_path: Path):
        """Output registration should pass the exporter simulator and provenance."""
        task = self._make_task(tmp_path)
        task.config.info = Info(
            campaign_name="test",
            campaign_description="test description",
        )
        parent = MagicMock()
        parent.name = "ParentCircuit"
        parent.build_category = "test"
        parent.brain_region = None
        parent.subject = None
        parent.experiment_date = None
        parent.license = None
        parent.root_circuit_id = None
        parent.id = "parent-id"
        task._circuit_entity = parent

        circuit_path = tmp_path / "circuit_config.json"
        circuit_path.write_text(json.dumps({"target_simulator": "Brian2"}))
        registered = MagicMock(id="registered-id")

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_registration.register_circuit",
                return_value=registered,
            ) as register_circuit,
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.simplification_package_versions",
                return_value={
                    "obi-one": "0.0.0",
                    "sonata-simplify": "0.0.0",
                    "bluecellulab": "0.0.0",
                },
            ),
        ):
            result = task._register_output(
                db_client=MagicMock(),
                circuit_path=circuit_path,
                algorithm_name="adex_brian2",
                export_suffix="_brian2_adex",
            )

        assert result is registered
        kwargs = register_circuit.call_args.kwargs
        assert kwargs["name"] == "ParentCircuit__test__adex_brian2_brian2_adex"
        assert kwargs["target_simulator"].name == "Brian2"
        assert kwargs["parent"] is parent
        assert kwargs["derivation_type"] == DerivationType.circuit_simplification

    @pytest.mark.parametrize(
        ("target_simulator", "skipped", "skip_validation"),
        [
            ("NEST", None, False),
            ("Brian2", None, False),
            ("NEURON", None, False),
            ("NEST", frozenset({TargetSimulator.NEST}), True),
        ],
    )
    def test_register_output_validates_unless_the_simulator_is_skipped(
        self, tmp_path: Path, target_simulator, skipped, skip_validation, monkeypatch
    ):
        """Outputs are validated unless SIMULATORS_WITHOUT_SONATA_VALIDATION has their simulator.

        ``skipped=None`` keeps the shipped set: NEST, Brian2 and NEURON outputs must be validated.
        """
        if skipped is not None:
            monkeypatch.setattr(
                "obi_one.scientific.tasks.circuit_simplification.task.SIMULATORS_WITHOUT_SONATA_VALIDATION",
                skipped,
            )
        task = self._make_task(tmp_path)
        task.config.info = Info(campaign_name="test", campaign_description="test description")
        task._circuit_entity = MagicMock()

        circuit_path = tmp_path / "circuit_config.json"
        circuit_path.write_text(json.dumps({"target_simulator": target_simulator}))

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_registration.register_circuit",
            ) as register_circuit,
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.simplification_package_versions",
                return_value={"obi-one": "0.0.0", "sonata-simplify": "0.0.0"},
            ),
        ):
            task._register_output(
                db_client=MagicMock(),
                circuit_path=circuit_path,
                algorithm_name="lif_nest",
                export_suffix="_nest_iaf_cond_alpha",
            )

        kwargs = register_circuit.call_args.kwargs
        assert kwargs["target_simulator"].name == target_simulator
        assert kwargs["skip_validation"] is skip_validation

    def test_register_output_links_the_parent_publications(self, tmp_path: Path):
        """The simplified circuit is linked to the parent's publications as component sources."""
        task = self._make_task(tmp_path)
        task.config.info = Info(campaign_name="test", campaign_description="test description")
        task._circuit_entity = MagicMock(id="parent-id")

        circuit_path = tmp_path / "circuit_config.json"
        circuit_path.write_text(json.dumps({"target_simulator": "NEST"}))
        publication = SimpleNamespace(id="publication-id", DOI="10.1234/parent")
        db_client = MagicMock()
        db_client.search_entity.return_value.all.return_value = [
            SimpleNamespace(publication=publication, publication_type=PublicationType.entity_source)
        ]

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_registration.register_circuit",
            ) as register_circuit,
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.simplification_package_versions",
                return_value={"obi-one": "0.0.0", "sonata-simplify": "0.0.0"},
            ),
        ):
            task._register_output(
                db_client=db_client,
                circuit_path=circuit_path,
                algorithm_name="lif_nest",
                export_suffix="_nest_iaf_psc_alpha",
            )

        assert register_circuit.call_args.kwargs["publications"] == {
            "10.1234/parent": {"entity": publication, "type": PublicationType.component_source}
        }
        db_client.search_entity.assert_called_once_with(
            entity_type=ScientificArtifactPublicationLink,
            query={"scientific_artifact__id": "parent-id"},
        )


class TestExporterKwargs:
    """The NEST exporters are asked for the SONATA-extension format."""

    @pytest.mark.parametrize(
        ("exporter_name", "expected"),
        [
            ("nest:iaf_psc_alpha", {"nest_format": "sonata-extension"}),
            ("nest:aeif_cond_alpha", {"nest_format": "sonata-extension"}),
            ("brian2:adex", {}),
            (None, {}),
        ],
    )
    def test_exporter_kwargs(self, exporter_name, expected):
        assert exporter_kwargs(exporter_name) == expected

    def test_every_nest_algorithm_requests_the_extension_format(self):
        for name, (_, exporter_name) in ALGORITHM_EXPORT_MAP.items():
            is_nest = name.endswith("_nest")
            assert (exporter_kwargs(exporter_name) != {}) == is_nest, name

    @pytest.mark.parametrize(
        ("algorithm", "expected_kwargs"),
        [
            ("lif_nest", {"exporter": "nest:iaf_cond_alpha", "nest_format": "sonata-extension"}),
            ("adex_brian2", {"exporter": "brian2:adex"}),
        ],
    )
    def test_execute_builds_the_recipe_with_the_nest_format(
        self,
        algorithm,
        expected_kwargs,
        fake_simplified_circuit: Path,
        simplified_output,  # ruff: ignore[unused-method-argument]
        tmp_path: Path,
    ):
        task = CircuitSimplificationTask(
            config=TestTaskExecution._make_config(tmp_path, algorithm=algorithm)
        )
        mock_circuit = MagicMock()
        mock_circuit.path = str(fake_simplified_circuit / "circuit_config.json")

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_db_sdk.resolve_circuit",
                return_value=(mock_circuit, MagicMock()),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._get_execution_activity",
                return_value=None,
            ),
        ):
            task.execute(db_client=None)

        from_mode = sys.modules["sonata_simplify.recipe"].Recipe.from_mode
        from_mode.assert_called_once_with(ALGORITHM_EXPORT_MAP[algorithm][0], **expected_kwargs)


class TestMechanismCompilation:
    """sonata-simplify compiles the mechanisms itself, with BlueCelluLab's bundled ones.

    The bundled files are ConductanceSource, InhPoissonStim, MembraneCurrentSource,
    TTXDynamicsSwitch and vecevent: https://github.com/openbraininstitute/BlueCelluLab/tree/2.6.112/bluecellulab/data/mod
    """

    def test_task_does_not_compile(
        self,
        fake_simplified_circuit: Path,
        mock_pipeline,  # ruff: ignore[unused-method-argument]
        tmp_path: Path,
    ):
        """execute() leaves compiling to sonata-simplify.

        A build here would be found first and used instead of sonata-simplify's,
        which adds TTXDynamicsSwitch for the filter probes.
        """
        config = TestTaskExecution._make_config(tmp_path)
        task = CircuitSimplificationTask(config=config)

        mock_circuit = MagicMock()
        mock_circuit.path = str(fake_simplified_circuit / "circuit_config.json")
        mock_circuit.sonata_circuit = MagicMock()
        mock_entity = MagicMock()

        algo_dir = config.coordinate_output_root / "single_compartment" / "output"
        algo_dir.mkdir(parents=True, exist_ok=True)
        (algo_dir / "circuit_config.json").write_text("{}")

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_db_sdk.resolve_circuit",
                return_value=(mock_circuit, mock_entity),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._get_execution_activity",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._resolve_target_neuron_set",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._smoke_check_loadability",
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._register_output",
                return_value=MagicMock(id="new-circuit-id"),
            ),
            patch(
                "obi_one.scientific.library.simulation.neuron.process.compile_mechanisms",
            ) as mock_compile,
        ):
            task.execute(db_client=MagicMock())

        mock_compile.assert_not_called()


class TestSmokeCheckLoadability:
    """F11: Tests for the loadability smoke check."""

    def test_smoke_check_raises_on_load_failure(self, tmp_path: Path):
        """_smoke_check_loadability should raise RuntimeError when BluePySnap fails."""
        # Create a malformed circuit_config.json
        bad_config = tmp_path / "circuit_config.json"
        bad_config.write_text('{"version": "2.3", "networks": {"nodes": [], "edges": []}}')

        with (
            patch("bluepysnap.Circuit", side_effect=Exception("malformed circuit")),
            pytest.raises(RuntimeError, match="Smoke check FAILED"),
        ):
            CircuitSimplificationTask._smoke_check_loadability(bad_config, "test_algo")

    def test_smoke_check_passes_on_valid_circuit(self, tmp_path: Path):
        """_smoke_check_loadability should not raise when BluePySnap loads successfully."""
        valid_config = tmp_path / "circuit_config.json"
        valid_config.write_text('{"version": "2.3", "networks": {"nodes": [], "edges": []}}')

        with patch("bluepysnap.Circuit"):
            # Should not raise
            CircuitSimplificationTask._smoke_check_loadability(valid_config, "test_algo")

    def test_execute_fails_on_unloadable_circuit(
        self,
        fake_simplified_circuit: Path,
        mock_pipeline,  # ruff: ignore[unused-method-argument]
        tmp_path: Path,
    ):
        """execute() should raise when smoke check fails, not register the circuit."""
        config = TestTaskExecution._make_config(tmp_path)

        task = CircuitSimplificationTask(config=config)

        mock_circuit = MagicMock()
        mock_circuit.path = str(fake_simplified_circuit / "circuit_config.json")
        mock_circuit.sonata_circuit = MagicMock()
        mock_entity = MagicMock()

        # Create the output circuit_config.json so the existence check passes.
        # The task looks in algo_dir/output/circuit_config.json (the sim config
        # sets output_dir to output_dir / "output").
        algo_dir = config.coordinate_output_root / "single_compartment" / "output"
        algo_dir.mkdir(parents=True, exist_ok=True)
        (algo_dir / "circuit_config.json").write_text("{}")

        with (
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.circuit_db_sdk.resolve_circuit",
                return_value=(mock_circuit, mock_entity),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._get_execution_activity",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._resolve_target_neuron_set",
                return_value=None,
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._register_output",
                return_value=MagicMock(id="new-circuit-id"),
            ),
            patch(
                "obi_one.scientific.tasks.circuit_simplification.task.CircuitSimplificationTask._smoke_check_loadability",
                side_effect=RuntimeError("Smoke check FAILED"),
            ),
            pytest.raises(RuntimeError, match="Smoke check FAILED"),
        ):
            task.execute(db_client=MagicMock())
