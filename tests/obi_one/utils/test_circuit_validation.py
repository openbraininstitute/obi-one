"""Tests for SONATA circuit validation utilities."""

import json
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
from pathlib import Path
from unittest.mock import patch

import h5py
import pytest

from obi_one.utils.circuit_validation import run_validation

from tests.utils import CIRCUIT_DIR, DATA_DIR, copy_circuit_without_model_template

# NEST and Brian2 exports of N_10__top_nodes_dim6 by circuit simplification (sonata-simplify 0.4).
SIMPLIFIED_CIRCUIT_DIR = DATA_DIR / "simplified_circuits"
NEST_EXPORT_DIR = SIMPLIFIED_CIRCUIT_DIR / "N_10__top_nodes_dim6__lif_nest"


def add_nest_population(circuit_dir: Path, export_dir: Path, name: str) -> Path:
    """Add the point population of a NEST export of N_10__top_nodes_dim6 to a circuit, as *name*.

    Returns the circuit config path.
    """
    nodes_file = circuit_dir / name / "nodes.h5"
    nodes_file.parent.mkdir()
    shutil.copy(export_dir / "S1nonbarrel_neurons" / "nodes.h5", nodes_file)
    with h5py.File(nodes_file, "r+") as h5:
        h5.move("nodes/S1nonbarrel_neurons", f"nodes/{name}")
    shutil.copytree(
        export_dir / "model_templates" / "S1nonbarrel_neurons",
        circuit_dir / "model_templates" / name,
    )
    config_path = circuit_dir / "circuit_config.json"
    config = json.loads(config_path.read_text())
    config["networks"]["nodes"].append(
        {
            "nodes_file": f"$BASE_DIR/{name}/nodes.h5",
            "populations": {
                name: {
                    "type": "nest_point",
                    "point_neuron_models_dir": f"$BASE_DIR/model_templates/{name}",
                }
            },
        }
    )
    config_path.write_text(json.dumps(config))
    return config_path


def set_population_type(circuit_dir: Path, population: str, node_type: str) -> Path:
    """Set the type of *population*, in the circuit config and as its nodes' model_type.

    Returns the circuit config path.
    """
    config_path = circuit_dir / "circuit_config.json"
    config = json.loads(config_path.read_text())
    for nodes in config["networks"]["nodes"]:
        if population in nodes["populations"]:
            nodes["populations"][population]["type"] = node_type
    config_path.write_text(json.dumps(config))
    with h5py.File(circuit_dir / population / "nodes.h5", "r+") as h5:
        library = h5[f"nodes/{population}/0/@library"]
        del library["model_type"]
        library.create_dataset("model_type", data=[node_type], dtype=h5py.string_dtype())
    return config_path


# The example tiny circuits, except the config-only one, which has no data files
EXAMPLE_TINY_CIRCUITS = sorted(
    path.parent.name
    for path in CIRCUIT_DIR.glob("*/circuit_config.json")
    if not path.parent.name.endswith("__config_only")
)


class TestRunValidation:
    @pytest.mark.parametrize("circuit_name", EXAMPLE_TINY_CIRCUITS)
    def test_valid_circuit(self, circuit_name):
        """Validation passes for every example tiny circuit."""
        circuit_path = str(CIRCUIT_DIR / circuit_name / "circuit_config.json")
        fatals, warnings = run_validation(circuit_path)
        assert fatals == []
        assert isinstance(warnings, list)

    def test_invalid_path(self, tmp_path):
        """Validation raises for a non-existent circuit."""
        with pytest.raises((FileNotFoundError, ValueError)):
            run_validation(str(tmp_path / "nonexistent" / "circuit_config.json"))

    def test_invalid_circuit(self):
        """Validation raises for a circuit with missing data files."""
        circuit_path = str(
            CIRCUIT_DIR / "N_10__top_nodes_dim6__config_only" / "circuit_config.json"
        )
        with pytest.raises(ValueError, match="Circuit validation error"):
            run_validation(circuit_path)

    def test_returns_errors_without_raising(self):
        """raise_on_error=False returns fatal errors instead of raising."""
        circuit_path = str(
            CIRCUIT_DIR / "N_10__top_nodes_dim6__config_only" / "circuit_config.json"
        )
        fatals, warnings = run_validation(circuit_path, raise_on_error=False)
        assert fatals
        assert isinstance(warnings, list)

    @patch("obi_one.utils.circuit_validation.snap_circuit_validation.validate")
    def test_returns_warnings_without_fatals(self, mock_validate, tmp_path):
        """Warnings-only SNAP results should not raise and should be returned."""
        from bluepysnap.circuit_validation import (  # ruff: ignore[import-outside-top-level]
            BluepySnapValidationError,
        )

        mock_validate.return_value = {BluepySnapValidationError.warning("partial circuit warning")}
        circuit_path = tmp_path / "circuit_config.json"

        fatals, warnings = run_validation(circuit_path, raise_on_error=True)

        assert fatals == []
        assert any("partial circuit warning" in warning for warning in warnings)
        mock_validate.assert_called_once()
        assert mock_validate.call_args.kwargs["only_errors"] is False
        assert mock_validate.call_args.kwargs["ignore_edge_properties"]
        assert "ignore_node_properties" in mock_validate.call_args.kwargs

    @patch("obi_one.utils.circuit_validation.snap_circuit_validation.validate", return_value=[])
    def test_clean_validation_logs_no_errors(self, mock_validate):
        """A clean SNAP result returns empty fatal and warning lists."""
        fatals, warnings = run_validation("circuit_config.json")

        assert fatals == []
        assert warnings == []
        mock_validate.assert_called_once()

    @patch("obi_one.utils.circuit_validation.snap_circuit_validation.validate", return_value=[])
    def test_ignores_physiology_properties_for_structural_circuit(self, mock_validate, monkeypatch):
        """Structural-only circuits (no synapse physiology) ignore the physiology properties."""
        monkeypatch.setattr(
            "obi_one.utils.circuit_validation.has_synapse_physiology", lambda _c: False
        )
        monkeypatch.setattr(
            "obi_one.utils.circuit_validation.SYNAPSE_PHYSIOLOGY_PROPERTIES", ["conductance"]
        )
        circuit_path = str(CIRCUIT_DIR / "N_10__top_nodes_dim6" / "circuit_config.json")

        run_validation(circuit_path)

        assert "conductance" in mock_validate.call_args.kwargs["ignore_edge_properties"]

    @patch("obi_one.utils.circuit_validation.snap_circuit_validation.validate", return_value=[])
    def test_keeps_physiology_properties_for_parameterized_circuit(
        self, mock_validate, monkeypatch
    ):
        """Circuits with synapse physiology are validated strictly on those properties."""
        monkeypatch.setattr(
            "obi_one.utils.circuit_validation.has_synapse_physiology", lambda _c: True
        )
        monkeypatch.setattr(
            "obi_one.utils.circuit_validation.SYNAPSE_PHYSIOLOGY_PROPERTIES", ["conductance"]
        )
        circuit_path = str(CIRCUIT_DIR / "N_10__top_nodes_dim6" / "circuit_config.json")

        run_validation(circuit_path)

        assert "conductance" not in mock_validate.call_args.kwargs["ignore_edge_properties"]

    @patch("obi_one.utils.circuit_validation.snap_circuit_validation.validate", return_value=[])
    def test_ignores_node_properties_without_electrical_models(self, mock_validate, monkeypatch):
        """Circuits without electrical cell models ignore the e-model node properties."""
        monkeypatch.setattr(
            "obi_one.utils.circuit_validation.has_electrical_cell_models",
            lambda _c, **_kwargs: False,
        )
        monkeypatch.setattr(
            "obi_one.utils.circuit_validation.ELECTRICAL_MODEL_NODE_PROPERTIES", ["model_template"]
        )
        circuit_path = str(CIRCUIT_DIR / "N_10__top_nodes_dim6" / "circuit_config.json")

        run_validation(circuit_path)

        assert mock_validate.call_args.kwargs["ignore_node_properties"] == ["model_template"]

    @patch("obi_one.utils.circuit_validation.snap_circuit_validation.validate", return_value=[])
    def test_keeps_node_properties_with_electrical_models(self, mock_validate, monkeypatch):
        """Circuits with electrical cell models are validated strictly on node properties."""
        monkeypatch.setattr(
            "obi_one.utils.circuit_validation.has_electrical_cell_models",
            lambda _c, **_kwargs: True,
        )
        monkeypatch.setattr(
            "obi_one.utils.circuit_validation.ELECTRICAL_MODEL_NODE_PROPERTIES", ["model_template"]
        )
        circuit_path = str(CIRCUIT_DIR / "N_10__top_nodes_dim6" / "circuit_config.json")

        run_validation(circuit_path)

        assert mock_validate.call_args.kwargs["ignore_node_properties"] == []

    @pytest.mark.parametrize(
        "export", ["N_10__top_nodes_dim6__lif_nest", "N_10__top_nodes_dim6__adex_brian2"]
    )
    def test_point_neuron_circuit_without_model_template_fails(self, export, tmp_path):
        """A NEST or Brian2 circuit without model_template is invalid: it cannot be simulated."""
        circuit_path = copy_circuit_without_model_template(
            SIMPLIFIED_CIRCUIT_DIR / export, tmp_path / export
        )

        fatals, _ = run_validation(circuit_path, raise_on_error=False)

        assert any("'model_template' is a required property" in error for error in fatals)

    def test_structural_circuit_without_model_template_is_valid(self, tmp_path):
        """A biophysical circuit without e-models (structural) passes without model_template."""
        circuit_path = copy_circuit_without_model_template(
            CIRCUIT_DIR / "N_10__top_nodes_dim6", tmp_path / "circuit"
        )

        fatals, _ = run_validation(circuit_path)

        assert fatals == []

    def test_other_point_type_without_model_template_is_structural(self, tmp_path):
        """Point populations other than NEST and Brian2 ones don't need model_template."""
        copy_circuit_without_model_template(CIRCUIT_DIR / "N_10__top_nodes_dim6", tmp_path)
        circuit_path = set_population_type(tmp_path, "S1nonbarrel_neurons", "point_process")

        fatals, _ = run_validation(circuit_path)

        assert fatals == []

    def test_point_population_leaves_structural_population_structural(self, tmp_path):
        """A NEST population doesn't make the structural population of its circuit strict."""
        copy_circuit_without_model_template(CIRCUIT_DIR / "N_10__top_nodes_dim6", tmp_path)
        circuit_path = add_nest_population(tmp_path, NEST_EXPORT_DIR, "S1_nest")

        fatals, _ = run_validation(circuit_path)

        assert fatals == []

    def test_point_population_without_model_template_fails_alone(self, tmp_path):
        """In a structural circuit, only the NEST population must have model_template."""
        nest_config = copy_circuit_without_model_template(NEST_EXPORT_DIR, tmp_path / "nest")
        copy_circuit_without_model_template(
            CIRCUIT_DIR / "N_10__top_nodes_dim6", tmp_path / "circuit"
        )
        circuit_path = add_nest_population(tmp_path / "circuit", nest_config.parent, "S1_nest")

        fatals, _ = run_validation(circuit_path, raise_on_error=False)

        assert len(fatals) == 1
        assert "nodes/S1_nest/0: 'model_template' is a required property" in fatals[0]

    @patch("obi_one.utils.circuit_validation.snap_circuit_validation.validate", return_value=[])
    def test_falls_back_to_strict_when_circuit_unreadable(self, mock_validate, monkeypatch, caplog):
        """An unreadable circuit path is validated strictly, and the reason is logged."""
        monkeypatch.setattr(
            "obi_one.utils.circuit_validation.SYNAPSE_PHYSIOLOGY_PROPERTIES", ["conductance"]
        )
        monkeypatch.setattr(
            "obi_one.utils.circuit_validation.ELECTRICAL_MODEL_NODE_PROPERTIES", ["model_template"]
        )

        run_validation("circuit_config.json")

        assert "conductance" not in mock_validate.call_args.kwargs["ignore_edge_properties"]
        assert mock_validate.call_args.kwargs["ignore_node_properties"] == []
        assert "validating strictly" in caplog.text


def test_simulation_execution_does_not_import_circuit_validation():
    """Normal simulation imports must not load the validation dependency."""
    script = """
import sys
import obi_one.scientific.tasks.simulation_execution
assert "bluepysnap.circuit_validation" not in sys.modules
assert "obi_one.utils.circuit_validation" not in sys.modules
"""
    subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        [sys.executable, "-c", script], check=True
    )
