from types import SimpleNamespace
from unittest.mock import create_autospec, patch
from uuid import uuid4

import pytest
from entitysdk import Client
from entitysdk.models import TaskConfig
from entitysdk.types import (
    AssetLabel,
    AssetStatus,
    ContentType,
    EntityLifecycleStatus,
    EntityType,
)

from obi_one.db_sdk import em_cell_mesh as test_module


def make_asset(content_type: ContentType, status: AssetStatus = AssetStatus.created):
    return SimpleNamespace(
        id=uuid4(), label=AssetLabel.cell_surface_mesh, content_type=content_type, status=status
    )


def used_config(config_id=None):
    return SimpleNamespace(id=config_id or uuid4(), type=EntityType.task_config)


@pytest.fixture
def obj_asset():
    return make_asset(ContentType.application_obj)


@pytest.fixture
def mesh(obj_asset):
    return SimpleNamespace(
        id=uuid4(), lifecycle_status=EntityLifecycleStatus.draft, assets=[obj_asset]
    )


@pytest.fixture
def db_client(mesh):
    client = create_autospec(Client, instance=True)
    client.get_entity.return_value = mesh
    return client


def lifecycle_updates(db_client):
    return [
        c.kwargs["attrs_or_entity"]["lifecycle_status"] for c in db_client.update_entity.mock_calls
    ]


class TestSettleFailedConversion:
    def test_activates_a_mesh_with_an_uploaded_glb(self, mesh, db_client):
        mesh.assets.append(make_asset(ContentType.model_gltf_binary))

        test_module.settle_failed_conversion(db_client, mesh.id)

        assert lifecycle_updates(db_client) == [EntityLifecycleStatus.active]
        db_client.delete_asset.assert_called_once()

    def test_deletes_an_unfinished_glb_and_disqualifies(self, mesh, obj_asset, db_client):
        unfinished = make_asset(ContentType.model_gltf_binary, AssetStatus.uploading)
        mesh.assets.append(unfinished)

        test_module.settle_failed_conversion(db_client, mesh.id)

        deleted = [c.kwargs["asset_id"] for c in db_client.delete_asset.mock_calls]
        assert deleted == [obj_asset.id, unfinished.id]
        assert lifecycle_updates(db_client) == [EntityLifecycleStatus.disqualified]

    def test_still_disqualifies_when_the_delete_fails(self, mesh, db_client):
        db_client.delete_asset.side_effect = RuntimeError("entitycore down")

        with pytest.raises(RuntimeError, match="entitycore down"):
            test_module.settle_failed_conversion(db_client, mesh.id)

        assert lifecycle_updates(db_client) == [EntityLifecycleStatus.disqualified]

    def test_tries_every_delete_before_raising(self, mesh, db_client):
        mesh.assets.append(make_asset(ContentType.model_gltf_binary, AssetStatus.uploading))
        db_client.delete_asset.side_effect = [RuntimeError("first delete"), None]

        with pytest.raises(RuntimeError, match="first delete"):
            test_module.settle_failed_conversion(db_client, mesh.id)

        assert db_client.delete_asset.call_count == 2
        assert lifecycle_updates(db_client) == [EntityLifecycleStatus.disqualified]

    def test_leaves_a_mesh_that_is_not_draft_alone(self, mesh, db_client):
        mesh.lifecycle_status = EntityLifecycleStatus.active

        test_module.settle_failed_conversion(db_client, mesh.id)

        db_client.delete_asset.assert_not_called()
        db_client.update_entity.assert_not_called()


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
                db_client=db_client,
                activity=SimpleNamespace(id=uuid4(), used=[used_config(config_id)]),
            )

        db_client.get_entity.assert_called_once_with(entity_id=config_id, entity_type=TaskConfig)
        settle.assert_called_once_with(db_client, mesh_id)

    def test_ignores_used_entities_that_are_not_task_configs(self):
        activity = SimpleNamespace(
            id=uuid4(), used=[SimpleNamespace(id=uuid4(), type=EntityType.em_cell_mesh)]
        )
        db_client = create_autospec(Client, instance=True)

        with patch.object(test_module, "settle_failed_conversion") as settle:
            test_module.settle_meshes_of_failed_job(db_client=db_client, activity=activity)

        db_client.get_entity.assert_not_called()
        settle.assert_not_called()

    @pytest.mark.parametrize("used", [None, []])
    def test_warns_about_an_activity_without_used_entities(self, used, caplog):
        with patch.object(test_module, "settle_failed_conversion") as settle:
            test_module.settle_meshes_of_failed_job(
                db_client=create_autospec(Client, instance=True),
                activity=SimpleNamespace(id=uuid4(), used=used),
            )

        settle.assert_not_called()
        assert "no task config with an EM cell mesh input" in caplog.text

    def test_warns_about_a_config_without_inputs(self, caplog):
        db_client = create_autospec(Client, instance=True)
        db_client.get_entity.return_value = SimpleNamespace(inputs=None)

        with patch.object(test_module, "settle_failed_conversion") as settle:
            test_module.settle_meshes_of_failed_job(
                db_client=db_client, activity=SimpleNamespace(id=uuid4(), used=[used_config()])
            )

        settle.assert_not_called()
        assert "no task config with an EM cell mesh input" in caplog.text
