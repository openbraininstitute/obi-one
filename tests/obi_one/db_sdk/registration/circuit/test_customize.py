"""Tests for customize_circuit_with_remote_validation."""

from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from entitysdk import models
from entitysdk.types import DerivationType, EntityLifecycleStatus

from obi_one.db_sdk.registration.circuit.customize import customize_circuit_with_remote_validation
from obi_one.utils.circuit_customization.validation import ParentCircuitNotActiveError

MODULE = "obi_one.db_sdk.registration.circuit.customize"
STAGE = f"{MODULE}.stage_customized_circuit"
VALIDATE = f"{MODULE}.validate_overrides"
REGISTER = f"{MODULE}.register_circuit_with_remote_validation"


def _active_parent():
    return MagicMock(lifecycle_status=EntityLifecycleStatus.active)


def _staged_config(_client, *, output_dir: Path, **_kwargs) -> Path:
    return output_dir / "circuit_config.json"


class TestCustomizeCircuitWithRemoteValidation:
    def test_stages_overrides_and_registers_with_parent_metadata(self, tmp_path):
        client, parent, obi_one_client = MagicMock(), _active_parent(), MagicMock()
        edges = [tmp_path / "edges.h5"]
        hocs = [tmp_path / "Cell.hoc"]
        result = (MagicMock(), uuid4())

        with (
            patch(VALIDATE, return_value=[]) as mock_validate,
            patch(STAGE, side_effect=_staged_config) as mock_stage,
            patch(REGISTER, return_value=result) as mock_register,
        ):
            returned = customize_circuit_with_remote_validation(
                client,
                parent,
                obi_one_client=obi_one_client,
                name="custom",
                description="d",
                edge_overrides=edges,
                emodel_overrides=hocs,
                emodel_population_map={"Cell.hoc": "pop"},
            )

        assert returned is result
        validate_kwargs = mock_validate.call_args.kwargs
        assert validate_kwargs["edge_overrides"] == edges
        assert validate_kwargs["emodel_overrides"] == hocs

        stage_kwargs = mock_stage.call_args.kwargs
        assert stage_kwargs["parent"] is parent
        assert stage_kwargs["edge_overrides"] == edges
        assert stage_kwargs["emodel_population_map"] == {"Cell.hoc": "pop"}

        args, kwargs = mock_register.call_args
        assert args == (client, stage_kwargs["output_dir"] / "circuit_config.json")
        assert kwargs["obi_one_client"] is obi_one_client
        assert kwargs["parent"] is parent
        assert kwargs["derivation_type"] == DerivationType.circuit_customization
        assert kwargs["build_category"] == parent.build_category
        assert kwargs["target_simulator"] == parent.target_simulator
        assert kwargs["brain_region"] is parent.brain_region
        assert kwargs["subject"] is parent.subject
        assert kwargs["license"] is parent.license
        assert kwargs["dry_run"] is False

    def test_staged_circuit_exists_while_registering_and_is_removed_after(self, tmp_path):
        staged = []

        def stage(_client, *, output_dir: Path, **_kwargs) -> Path:
            config = output_dir / "circuit_config.json"
            config.write_text("{}")
            staged.append(config)
            return config

        def register(_client, config_path: Path, **_kwargs):
            assert config_path.is_file()
            return (MagicMock(), uuid4())

        with (
            patch(VALIDATE, return_value=[]),
            patch(STAGE, side_effect=stage),
            patch(REGISTER, side_effect=register),
        ):
            customize_circuit_with_remote_validation(
                MagicMock(),
                _active_parent(),
                obi_one_client=MagicMock(),
                name="custom",
                node_sets_override=tmp_path / "node_sets.json",
            )

        assert not staged[0].exists()

    def test_parent_id_is_resolved(self, tmp_path):
        client, parent = MagicMock(), _active_parent()
        client.get_entity.return_value = parent
        parent_id = uuid4()

        with (
            patch(VALIDATE, return_value=[]),
            patch(STAGE, side_effect=_staged_config) as mock_stage,
            patch(REGISTER),
        ):
            customize_circuit_with_remote_validation(
                client,
                parent_id,
                obi_one_client=MagicMock(),
                name="custom",
                node_sets_override=tmp_path / "node_sets.json",
            )

        client.get_entity.assert_called_once_with(entity_id=parent_id, entity_type=models.Circuit)
        assert mock_stage.call_args.kwargs["parent"] is parent

    def test_dry_run_without_project_context_is_allowed(self, tmp_path):
        client = MagicMock()
        client.project_context = None

        with (
            patch(VALIDATE, return_value=[]),
            patch(STAGE, side_effect=_staged_config),
            patch(REGISTER) as mock_register,
        ):
            customize_circuit_with_remote_validation(
                client,
                _active_parent(),
                obi_one_client=MagicMock(),
                name="custom",
                node_sets_override=tmp_path / "node_sets.json",
                dry_run=True,
            )

        assert mock_register.call_args.kwargs["dry_run"] is True

    def test_without_overrides_raises(self):
        client = MagicMock()

        with (
            patch(STAGE) as mock_stage,
            pytest.raises(ValueError, match="At least one override"),
        ):
            customize_circuit_with_remote_validation(
                client, uuid4(), obi_one_client=MagicMock(), name="custom", edge_overrides=[]
            )

        client.get_entity.assert_not_called()
        mock_stage.assert_not_called()

    def test_without_project_context_fails_before_fetching_parent(self, tmp_path):
        client = MagicMock()
        client.project_context = None

        with (
            patch(STAGE) as mock_stage,
            pytest.raises(ValueError, match="project context"),
        ):
            customize_circuit_with_remote_validation(
                client,
                uuid4(),
                obi_one_client=MagicMock(),
                name="custom",
                node_sets_override=tmp_path / "node_sets.json",
            )

        client.get_entity.assert_not_called()
        mock_stage.assert_not_called()

    def test_inactive_parent_raises_before_validation(self, tmp_path):
        parent = MagicMock(lifecycle_status=EntityLifecycleStatus.draft)

        with (
            patch(VALIDATE) as mock_validate,
            patch(STAGE) as mock_stage,
            pytest.raises(ParentCircuitNotActiveError),
        ):
            customize_circuit_with_remote_validation(
                MagicMock(),
                parent,
                obi_one_client=MagicMock(),
                name="custom",
                node_sets_override=tmp_path / "node_sets.json",
            )

        mock_validate.assert_not_called()
        mock_stage.assert_not_called()

    def test_validation_errors_raise_before_staging(self, tmp_path):
        errors = ["edges: 'a.h5': missing 'edges' group", "nodes/hoc cross-check: Orphan"]

        with (
            patch(VALIDATE, return_value=errors),
            patch(STAGE) as mock_stage,
            patch(REGISTER) as mock_register,
            pytest.raises(ValueError, match="failed validation") as exc_info,
        ):
            customize_circuit_with_remote_validation(
                MagicMock(),
                _active_parent(),
                obi_one_client=MagicMock(),
                name="custom",
                edge_overrides=[tmp_path / "a.h5"],
            )

        for error in errors:
            assert error in str(exc_info.value)
        mock_stage.assert_not_called()
        mock_register.assert_not_called()
