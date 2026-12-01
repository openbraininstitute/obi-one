from types import SimpleNamespace
from unittest.mock import create_autospec, patch
from uuid import uuid4

import pytest
from entitysdk import Client
from entitysdk.models import TaskActivity, TaskConfig
from entitysdk.types import ActivityStatus, EntityType

from obi_one.db_sdk import em_cell_mesh as test_module


class TestHasUnfinishedActivity:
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
    def test_reports_a_created_pending_or_running_activity(self, statuses, expected):
        config_id = uuid4()
        db_client = create_autospec(Client, instance=True)
        db_client.search_entity.return_value = [SimpleNamespace(status=s) for s in statuses]

        assert test_module.has_unfinished_activity(db_client, config_id) is expected
        db_client.search_entity.assert_called_once_with(
            entity_type=TaskActivity, query={"used__id": str(config_id)}
        )


def used_config(config_id=None):
    return SimpleNamespace(id=config_id or uuid4(), type=EntityType.task_config)


class TestSettleMeshesOfFailedJob:
    def test_settles_the_meshes_of_the_config_the_job_used(self):
        config_id = uuid4()
        mesh_id = uuid4()
        db_client = create_autospec(Client, instance=True)
        db_client.get_entity.return_value = SimpleNamespace(
            inputs=[
                SimpleNamespace(id=uuid4(), type=EntityType.cell_morphology),
                SimpleNamespace(id=mesh_id, type=EntityType.em_cell_mesh),
            ]
        )

        with patch.object(test_module, "settle_failed_conversion") as settle:
            test_module.settle_meshes_of_failed_job(
                db_client=db_client, activity=SimpleNamespace(used=[used_config(config_id)])
            )

        db_client.get_entity.assert_called_once_with(entity_id=config_id, entity_type=TaskConfig)
        settle.assert_called_once_with(db_client, mesh_id)

    def test_ignores_used_entities_that_are_not_task_configs(self):
        activity = SimpleNamespace(used=[SimpleNamespace(id=uuid4(), type=EntityType.em_cell_mesh)])
        db_client = create_autospec(Client, instance=True)

        with patch.object(test_module, "settle_failed_conversion") as settle:
            test_module.settle_meshes_of_failed_job(db_client=db_client, activity=activity)

        db_client.get_entity.assert_not_called()
        settle.assert_not_called()

    @pytest.mark.parametrize("used", [None, []])
    def test_accepts_an_activity_without_used_entities(self, used):
        with patch.object(test_module, "settle_failed_conversion") as settle:
            test_module.settle_meshes_of_failed_job(
                db_client=create_autospec(Client, instance=True),
                activity=SimpleNamespace(used=used),
            )

        settle.assert_not_called()

    def test_accepts_a_config_without_inputs(self):
        db_client = create_autospec(Client, instance=True)
        db_client.get_entity.return_value = SimpleNamespace(inputs=None)

        with patch.object(test_module, "settle_failed_conversion") as settle:
            test_module.settle_meshes_of_failed_job(
                db_client=db_client, activity=SimpleNamespace(used=[used_config()])
            )

        settle.assert_not_called()
