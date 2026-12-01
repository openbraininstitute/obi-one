from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import create_autospec, patch
from uuid import UUID, uuid4

import pytest
from entitysdk import Client
from entitysdk.models import TaskActivity
from entitysdk.types import ActivityStatus, EntityType, TaskActivityType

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
        db_client = create_autospec(Client, instance=True)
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
        db_client = create_autospec(Client, instance=True)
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
        db_client = create_autospec(Client, instance=True)
        db_client.search_entity.return_value = [self.activity(1)]

        assert test_module.has_earlier_unfinished_conversion(db_client, uuid4(), uuid4()) is False


class TestSettleUnlessConverting:
    def test_settles_a_mesh_with_no_unfinished_conversion(self):
        mesh_id = uuid4()
        db_client = create_autospec(Client, instance=True)
        db_client.search_entity.return_value = [SimpleNamespace(status=ActivityStatus.error)]

        with patch.object(test_module, "settle_failed_conversion") as settle:
            assert test_module.settle_unless_converting(db_client, mesh_id) is True

        settle.assert_called_once_with(db_client, mesh_id)

    def test_leaves_a_mesh_to_an_unfinished_conversion(self):
        db_client = create_autospec(Client, instance=True)
        db_client.search_entity.return_value = [SimpleNamespace(status=ActivityStatus.pending)]

        with patch.object(test_module, "settle_failed_conversion") as settle:
            assert test_module.settle_unless_converting(db_client, uuid4()) is False

        settle.assert_not_called()


def test_settle_meshes_of_failed_job_settles_only_the_meshes_the_job_used():
    mesh_id = uuid4()
    activity = SimpleNamespace(
        used=[
            SimpleNamespace(id=uuid4(), type=EntityType.task_config),
            SimpleNamespace(id=mesh_id, type=EntityType.em_cell_mesh),
        ]
    )
    db_client = create_autospec(Client, instance=True)

    with patch.object(test_module, "settle_unless_converting") as settle:
        test_module.settle_meshes_of_failed_job(db_client=db_client, activity=activity)

    settle.assert_called_once_with(db_client, mesh_id)


def test_settle_meshes_of_failed_job_accepts_an_activity_without_used_entities():
    with patch.object(test_module, "settle_unless_converting") as settle:
        test_module.settle_meshes_of_failed_job(
            db_client=create_autospec(Client, instance=True), activity=SimpleNamespace(used=None)
        )

    settle.assert_not_called()
