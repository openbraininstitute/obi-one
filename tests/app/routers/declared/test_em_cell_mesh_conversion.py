from http import HTTPStatus
from types import SimpleNamespace
from unittest.mock import create_autospec, patch
from uuid import uuid4

import httpx
import pytest
from entitysdk import Client
from entitysdk.types import (
    AssetLabel,
    AssetStatus,
    ContentType,
    EntityLifecycleStatus,
    TaskConfigType,
)

from app.dependencies.compute_cell import get_compute_cell
from app.dependencies.entitysdk import get_client
from app.schemas.task import TaskLaunchInfo
from app.types import MachinePlacementType, TaskType

TARGET_MODULE = "app.endpoints.em_cell_mesh_conversion"
DB_SDK_MODULE = "obi_one.db_sdk.db_sdk"


def make_asset(content_type, status=AssetStatus.created, size=123):
    return SimpleNamespace(
        id=uuid4(),
        label=AssetLabel.cell_surface_mesh,
        content_type=content_type,
        status=status,
        size=size,
    )


@pytest.fixture
def mesh():
    return SimpleNamespace(
        id=uuid4(),
        name="neuron 42",
        lifecycle_status=EntityLifecycleStatus.draft,
        assets=[make_asset(ContentType.application_obj)],
    )


@pytest.fixture
def db_client(mesh, project_context):
    client = create_autospec(Client, instance=True)
    client.project_context = project_context
    client.get_entity.return_value = mesh
    client.search_entity.return_value = []
    return client


@pytest.fixture
def api(client, db_client):
    client.app.dependency_overrides[get_client] = lambda: db_client
    client.app.dependency_overrides[get_compute_cell] = lambda: "cell_a"
    yield client
    client.app.dependency_overrides.pop(get_client, None)
    client.app.dependency_overrides.pop(get_compute_cell, None)


@pytest.fixture
def task_config():
    return SimpleNamespace(id=uuid4())


@pytest.fixture
def register_config(task_config):
    with patch(
        f"{DB_SDK_MODULE}.register_task_config_with_asset",
        return_value=(task_config, None),
    ) as patched:
        yield patched


def test_convert_launches_a_free_task_with_the_mesh_as_input(
    api, mesh, task_config, register_config
):
    launch_info = TaskLaunchInfo(
        task_type=TaskType.em_cell_mesh_conversion,
        config_id=task_config.id,
        activity_id=uuid4(),
        job_id=uuid4(),
    )
    with patch(f"{TARGET_MODULE}.task_service.submit_task_job", return_value=launch_info) as submit:
        response = api.post(f"/declared/em-cell-mesh/{mesh.id}/convert")

    assert response.status_code == HTTPStatus.OK
    assert response.json()["job_id"] == str(launch_info.job_id)

    config_kwargs = register_config.call_args.kwargs
    assert config_kwargs["task_config_type"] == TaskConfigType.em_cell_mesh_conversion__config
    assert config_kwargs["input_entities"] == [mesh]

    submit_kwargs = submit.call_args.kwargs
    assert submit_kwargs["config_id"] == task_config.id
    assert submit_kwargs["callbacks"] == []
    resources = submit_kwargs["task_definition"].resources
    assert resources.compute_cell == "cell_a"
    assert resources.placement_type == MachinePlacementType.fargate


@pytest.mark.parametrize(
    ("change", "match"),
    [
        (lambda m: setattr(m, "lifecycle_status", EntityLifecycleStatus.active), "is active"),
        (
            lambda m: m.assets.append(make_asset(ContentType.model_gltf_binary)),
            "already has a GLB",
        ),
        (lambda m: m.assets.clear(), "exactly one fully uploaded OBJ"),
        (
            lambda m: setattr(
                m, "assets", [make_asset(ContentType.application_obj, AssetStatus.uploading)]
            ),
            "exactly one fully uploaded OBJ",
        ),
    ],
)
def test_convert_refuses_a_mesh_that_is_not_ready(api, mesh, register_config, change, match):
    change(mesh)

    response = api.post(f"/declared/em-cell-mesh/{mesh.id}/convert")

    assert response.status_code == HTTPStatus.CONFLICT
    assert match in response.json()["message"]
    register_config.assert_not_called()


@pytest.mark.parametrize(
    ("size", "status"),
    [(6 * 1024**3, HTTPStatus.OK), (6 * 1024**3 + 1, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)],
)
def test_convert_refuses_an_obj_over_6_gib(api, mesh, register_config, size, status):
    mesh.assets = [make_asset(ContentType.application_obj, size=size)]
    launch_info = TaskLaunchInfo(
        task_type=TaskType.em_cell_mesh_conversion,
        config_id=uuid4(),
        activity_id=uuid4(),
        job_id=uuid4(),
    )

    with patch(f"{TARGET_MODULE}.task_service.submit_task_job", return_value=launch_info):
        response = api.post(f"/declared/em-cell-mesh/{mesh.id}/convert")

    assert response.status_code == status
    assert register_config.called is (status == HTTPStatus.OK)


@pytest.mark.parametrize(
    ("target", "error"),
    [
        ("task_service.submit_task_job", httpx.ReadTimeout("no response from the launch-system")),
        ("register_conversion_config", RuntimeError("entitycore down")),
    ],
)
def test_convert_reports_a_failed_launch_and_leaves_the_mesh(api, mesh, db_client, target, error):
    with patch(f"{TARGET_MODULE}.{target}", side_effect=error):
        response = api.post(f"/declared/em-cell-mesh/{mesh.id}/convert")

    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert response.json()["message"] == "Failed to submit the conversion task"
    db_client.delete_asset.assert_not_called()
    db_client.update_entity.assert_not_called()
