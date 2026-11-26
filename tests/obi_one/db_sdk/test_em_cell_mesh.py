import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import pytest
from entitysdk.models import TaskActivity
from entitysdk.types import ActivityStatus, TaskActivityType, TaskConfigType

from obi_one.db_sdk import em_cell_mesh as test_module


class TestHasUnfinishedConversion:
    @pytest.mark.parametrize(
        ("statuses", "expected"),
        [
            ([], False),
            ([ActivityStatus.done, ActivityStatus.error], False),
            ([ActivityStatus.error, ActivityStatus.pending], True),
            ([ActivityStatus.created], True),
            ([ActivityStatus.running], True),
        ],
    )
    def test_reports_a_created_pending_or_running_conversion(self, statuses, expected):
        mesh_id = uuid4()
        db_client = Mock()
        db_client.search_entity.return_value = [SimpleNamespace(status=s) for s in statuses]

        assert test_module.has_unfinished_conversion(db_client, mesh_id) is expected
        db_client.search_entity.assert_called_once_with(
            entity_type=TaskActivity,
            query={
                "used__id": str(mesh_id),
                "task_activity_type": TaskActivityType.em_cell_mesh_conversion__execution,
            },
        )


class TestHasEarlierUnfinishedConversion:
    @staticmethod
    def activity(minute, status=ActivityStatus.running, activity_id=None):
        return SimpleNamespace(
            id=activity_id or uuid4(),
            status=status,
            creation_date=datetime(2026, 11, 26, 12, minute, tzinfo=UTC),
        )

    def check(self, own, others):
        db_client = Mock()
        db_client.search_entity.return_value = [*others, own]
        return test_module.has_earlier_unfinished_conversion(db_client, uuid4(), own.id)

    def test_reports_an_earlier_unfinished_conversion(self):
        assert self.check(self.activity(5), [self.activity(1, ActivityStatus.pending)]) is True

    @pytest.mark.parametrize(
        "others",
        [
            [],
            [lambda a: a.activity(9)],
            [lambda a: a.activity(1, ActivityStatus.error)],
            [lambda a: a.activity(1, ActivityStatus.done)],
        ],
    )
    def test_ignores_later_or_finished_conversions(self, others):
        assert self.check(self.activity(5), [make(self) for make in others]) is False

    def test_orders_activities_created_at_the_same_time_by_id(self):
        first = self.activity(5, activity_id=UUID(int=1))
        second = self.activity(5, activity_id=UUID(int=2))

        assert self.check(second, [first]) is True
        assert self.check(first, [second]) is False

    def test_lets_a_job_whose_activity_is_not_found_convert(self):
        db_client = Mock()
        db_client.search_entity.return_value = [self.activity(1)]

        assert test_module.has_earlier_unfinished_conversion(db_client, uuid4(), uuid4()) is False


def test_register_conversion_config_uploads_the_mesh_config():
    mesh = SimpleNamespace(id=uuid4(), name="neuron 42")
    db_client = Mock()
    task_config = SimpleNamespace(id=uuid4())
    uploaded = {}

    def register(**kwargs):
        uploaded.update(kwargs, config=json.loads(kwargs["task_config_file_path"].read_text()))
        return task_config, None

    with patch.object(test_module.db_sdk, "register_task_config_with_asset", side_effect=register):
        result = test_module.register_conversion_config(db_client, mesh)

    assert result is task_config
    assert uploaded["client"] is db_client
    assert uploaded["name"] == "EM cell mesh conversion neuron 42"
    assert uploaded["task_config_type"] == TaskConfigType.em_cell_mesh_conversion__config
    assert uploaded["input_entities"] == [mesh]
    assert uploaded["config"]["em_cell_mesh_id"] == str(mesh.id)
