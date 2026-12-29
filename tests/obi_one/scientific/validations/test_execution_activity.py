"""Tests for the TaskActivity that links MEModel validation runs to their results."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from bluecellulab.validation.base import TestResult
from entitysdk.models import TaskActivity
from entitysdk.types import ActivityStatus, TaskActivityType

from obi_one.scientific.mappings_and_registry.config_task_map import TASK_SPECS
from obi_one.scientific.validations.base import (
    ValidationRegistrationError,
    ValidationSingleConfig,
    ValidationTask,
)
from obi_one.scientific.validations.memodel.workflow import (
    MEModelValidationWorkflow,
    MEModelWorkflowContext,
)
from obi_one.scientific.validations.registration import (
    RegisteredResult,
    generated_entities,
    register_execution_activity,
)
from obi_one.types import TaskType

ENTITY_ID = "3f4e8f5e-2a6e-4b40-9a1d-1f4e5f6a7b8c"
START = datetime(2026, 1, 1, tzinfo=UTC)
REGISTRATION = "obi_one.scientific.validations.registration.db_sdk"
CREATE = f"{REGISTRATION}.create_generic_activity"
UPDATE_GENERATED = f"{REGISTRATION}.update_execution_activity_with_generated"
FINALIZE = f"{REGISTRATION}.finalize_activity"


def _registered(name, *, entity=True, skipped=False, updated=False):
    result = TestResult(name=name, passed=True, details="")
    ent = MagicMock(name=f"entity-{name}") if entity else None
    return RegisteredResult(
        entity_id=f"id-{name}" if entity else None,
        test_result=result,
        skipped=skipped,
        updated=updated,
        entity=ent,
    )


class TestGeneratedEntities:
    def test_keeps_created_and_updated_and_drops_skipped_and_failed(self):
        created = _registered("created")
        updated = _registered("updated", updated=True)
        skipped = _registered("skipped", skipped=True)
        failed = _registered("failed", entity=False)

        generated = generated_entities([created, updated, skipped, failed])

        assert generated == [created.entity, updated.entity]


class TestRegisterExecutionActivity:
    @patch(FINALIZE)
    @patch(UPDATE_GENERATED)
    @patch(CREATE)
    def test_creates_the_activity_already_final(self, mock_create, mock_update, mock_finalize):
        memodel = MagicMock()
        created = _registered("created")
        skipped = _registered("skipped", skipped=True)

        activity = register_execution_activity(
            client=MagicMock(),
            activity_type=TaskActivityType.memodel_validation__execution,
            used=memodel,
            start_time=START,
            registered=[created, skipped],
        )

        mock_create.assert_called_once()
        assert activity is mock_create.return_value
        kwargs = mock_create.call_args.kwargs
        assert kwargs["activity_type"] == TaskActivityType.memodel_validation__execution
        assert kwargs["used"] == [memodel]
        assert kwargs["generated"] == [created.entity]
        assert kwargs["start_time"] == START
        assert kwargs["end_time"] >= START
        assert kwargs["end_time"].tzinfo is UTC
        assert kwargs["activity_status"] == ActivityStatus.done
        mock_update.assert_not_called()
        mock_finalize.assert_not_called()

    @patch(FINALIZE)
    @patch(UPDATE_GENERATED)
    @patch(CREATE)
    def test_status_is_error_when_a_result_failed(self, mock_create, mock_update, mock_finalize):
        ok = _registered("ok")

        register_execution_activity(
            client=MagicMock(),
            activity_type=TaskActivityType.memodel_validation__execution,
            used=MagicMock(),
            start_time=START,
            registered=[ok, _registered("bad", entity=False)],
        )

        mock_create.assert_called_once()
        kwargs = mock_create.call_args.kwargs
        assert kwargs["activity_status"] == ActivityStatus.error
        assert kwargs["generated"] == [ok.entity]
        mock_update.assert_not_called()
        mock_finalize.assert_not_called()

    @patch(CREATE)
    def test_skipped_only_run_still_creates_the_activity(self, mock_create):
        register_execution_activity(
            client=MagicMock(),
            activity_type=TaskActivityType.memodel_validation__execution,
            used=MagicMock(),
            start_time=START,
            registered=[_registered("skipped", skipped=True)],
        )

        mock_create.assert_called_once()
        kwargs = mock_create.call_args.kwargs
        assert kwargs["generated"] == []
        assert kwargs["activity_status"] == ActivityStatus.done


class TestWorkflowRegisterActivity:
    def _context(self, tmp_path, memodel=None):
        return MEModelWorkflowContext(
            entity_id=ENTITY_ID,
            out_dir=tmp_path,
            started_at=START,
            extra={"memodel": memodel} if memodel is not None else {},
        )

    @patch("obi_one.scientific.validations.memodel.workflow.register_outcomes")
    @patch(CREATE)
    def test_creates_activity_when_none_is_passed(self, mock_create, mock_reg, tmp_path):
        memodel = MagicMock()
        registered = [_registered("created")]
        mock_reg.return_value = registered

        result = MEModelValidationWorkflow(output_dir=tmp_path).register(
            [], self._context(tmp_path, memodel), MagicMock()
        )

        assert result == registered
        mock_create.assert_called_once()
        kwargs = mock_create.call_args.kwargs
        assert kwargs["activity_type"] == TaskActivityType.memodel_validation__execution
        assert kwargs["used"] == [memodel]
        assert kwargs["activity_status"] == ActivityStatus.done
        assert kwargs["start_time"] == START
        assert kwargs["generated"] == [registered[0].entity]

    @patch("obi_one.scientific.validations.memodel.workflow.register_outcomes")
    @patch(CREATE)
    def test_fetches_the_memodel_when_the_context_has_none(self, mock_create, mock_reg, tmp_path):
        mock_reg.return_value = []
        client = MagicMock()

        MEModelValidationWorkflow(output_dir=tmp_path).register([], self._context(tmp_path), client)

        client.get_entity.assert_called_once()
        assert mock_create.call_args.kwargs["used"] == [client.get_entity.return_value]

    @patch("obi_one.scientific.validations.memodel.workflow.register_outcomes")
    @patch(CREATE)
    def test_does_not_create_a_second_activity_when_one_is_passed(
        self, mock_create, mock_reg, tmp_path
    ):
        mock_reg.return_value = [_registered("created")]

        MEModelValidationWorkflow(output_dir=tmp_path).register(
            [],
            self._context(tmp_path, MagicMock()),
            MagicMock(),
            execution_activity=MagicMock(spec=TaskActivity),
        )

        mock_create.assert_not_called()


class TestTaskPassesItsActivity:
    def _task(self, registered):
        workflow = MagicMock()
        workflow.setup.return_value = SimpleNamespace(entity_id=ENTITY_ID)
        workflow.run.return_value = []
        workflow.register.return_value = registered

        class _Task(ValidationTask):
            config: ValidationSingleConfig

            def get_workflow(self):
                return workflow

        task = _Task(config=ValidationSingleConfig(entity_id=ENTITY_ID))
        task._update_execution_activity = MagicMock()
        return task, workflow

    def _result(self, name, entity_id, *, skipped=False):
        return SimpleNamespace(
            entity_id=entity_id, skipped=skipped, test_result=SimpleNamespace(name=name)
        )

    def test_passes_the_activity_to_register(self):
        task, workflow = self._task([self._result("A", "id-A")])
        activity = MagicMock()
        task._get_execution_activity = MagicMock(return_value=activity)

        task.execute(db_client=MagicMock())

        assert workflow.register.call_args.kwargs["execution_activity"] is activity

    def test_activity_generated_excludes_skipped_but_returned_ids_keep_them(self):
        registered = [
            self._result("created", "id-created"),
            self._result("skipped", "id-skipped", skipped=True),
        ]
        task, _ = self._task(registered)
        task._get_execution_activity = MagicMock(return_value=MagicMock())

        ids = task.execute(db_client=MagicMock())

        assert ids == ["id-created", "id-skipped"]
        assert task._update_execution_activity.call_args.kwargs["generated"] == ["id-created"]

    def test_failed_results_are_not_generated_and_raise(self):
        registered = [self._result("ok", "id-ok"), self._result("bad", None)]
        task, _ = self._task(registered)
        task._get_execution_activity = MagicMock(return_value=MagicMock())

        with pytest.raises(ValidationRegistrationError):
            task.execute(db_client=MagicMock())

        assert task._update_execution_activity.call_args.kwargs["generated"] == ["id-ok"]

    @patch("obi_one.core.task.db_sdk")
    def test_launched_task_leaves_status_and_times_to_the_launcher(self, mock_db_sdk):
        task, _ = self._task([self._result("ok", "id-ok")])
        task._update_execution_activity = ValidationTask._update_execution_activity
        task._get_execution_activity = MagicMock(return_value=MagicMock())

        task.execute(db_client=MagicMock())

        mock_db_sdk.update_execution_activity_with_generated.assert_called_once()
        mock_db_sdk.finalize_activity.assert_not_called()
        mock_db_sdk.update_activity_status.assert_not_called()


class TestTaskSpec:
    def test_memodel_validation_declares_config_and_activity_types(self):
        spec = TASK_SPECS[TaskType.memodel_validation]

        assert spec.campaign_task_config_type == "memodel_validation__campaign"
        assert spec.single_task_config_type == "memodel_validation__config"
        assert spec.campaign_generation_task_activity_type == (
            TaskActivityType.memodel_validation__config_generation
        )
        assert spec.single_task_activity_type == TaskActivityType.memodel_validation__execution
