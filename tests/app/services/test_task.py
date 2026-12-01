import json
from datetime import UTC, datetime
from http import HTTPStatus
from types import SimpleNamespace
from unittest.mock import ANY, Mock, create_autospec, patch
from uuid import UUID, uuid4

import entitysdk
import httpx
import libsonata
import pytest
from entitysdk.common import ProjectContext
from entitysdk.types import (
    ActivityStatus,
    AssetLabel,
    EntityType,
    TaskActivityType,
    TaskConfigType,
)

import app.services.resource_estimation.circuit_simulation
from app.config import settings
from app.errors import ApiError, ApiErrorCode
from app.mappings import TASK_DEFINITIONS, get_launchable_task_definition
from app.schemas.callback import CallBack, CallBackAction, CallBackEvent, HttpRequestCallBackConfig
from app.schemas.cluster import ClusterInstanceInfo
from app.schemas.task import (
    ClusterResources,
    LaunchableTaskDefinition,
    MachineResources,
    TaskGroupLegacyDefinition,
    TaskLaunchSubmit,
)
from app.services import task as test_module
from app.types import BuiltinScript, MachinePlacementType, TaskType
from obi_one.db_sdk import em_cell_mesh
from obi_one.utils.versions import release_tag_ref

from tests.utils import PROJECT_ID, VIRTUAL_LAB_ID

ASSET_ID = uuid4()

TASK_TYPES = [
    task_type for task_type in TASK_DEFINITIONS if task_type != TaskType.circuit_simulation
]

MACHINE_TASK_TYPES = [
    task_type
    for task_type in TASK_TYPES
    if isinstance(TASK_DEFINITIONS[task_type].resources, MachineResources)
]

CLUSTER_TASK_TYPES = [
    task_type
    for task_type in TASK_TYPES
    if isinstance(TASK_DEFINITIONS[task_type].resources, ClusterResources)
]

# Tasks routed to ECS EC2. Everything else keeps the pre-existing behaviour of
# running on Fargate on the AWS cell.
ECS_EC2_TASK_TYPES = {
    TaskType.circuit_simulation_neurodamus_machine,
    TaskType.ion_channel_fitting,
    TaskType.ion_channel_model_simulation_execution,
    TaskType.memodel_build,
    TaskType.single_neuron_simulation_execution,
    TaskType.single_neuron_synaptome_simulation_execution,
}

# Fields the launch-system accepts for machine resources. Guards against an obi-one-internal
# field (such as the per-cell placement map) leaking into the payload.
MACHINE_PAYLOAD_FIELDS = {
    "type",
    "cores",
    "memory",
    "compute_cell",
    "timelimit",
    "image_type",
    "placement_type",
    "ephemeral_storage",
}


@pytest.fixture
def db_client():
    """Database client."""
    return entitysdk.Client(
        api_url="http://my-url",
        token_manager="my-token",  # ruff: ignore[hardcoded-password-func-arg]
        project_context=ProjectContext(virtual_lab_id=VIRTUAL_LAB_ID, project_id=PROJECT_ID),
    )


@pytest.fixture
def ls_client():
    """Launch system client."""
    return httpx.Client(base_url="http://my-launch-system-url")


@pytest.fixture
def config_id():
    return uuid4()


@pytest.fixture
def activity_id():
    return uuid4()


@pytest.fixture
def callbacks(activity_id):
    config = HttpRequestCallBackConfig(
        url="http://failure",
        method="POST",
        params={
            "task_type": TaskType.circuit_simulation_neurodamus_cluster,
            "activity_id": str(activity_id),
        },
        headers={
            "virtual-lab-id": str(VIRTUAL_LAB_ID),
            "project-id": str(PROJECT_ID),
        },
    )
    return [
        CallBack(
            event_type=CallBackEvent.job_on_failure,
            action_type=CallBackAction.http_request_with_token,
            config=config,
        )
    ]


@pytest.mark.parametrize(
    ("task_type", "config_route", "config_response", "activity_route", "activity_response"),
    [
        (
            TaskType.circuit_extraction,
            "task-config",
            {
                "name": "task-config",
                "description": "Test task config.",
                "circuit_id": str(uuid4()),
                "scan_parameters": {},
                "task_config_type": TaskConfigType.circuit_extraction__config,
                "meta": {},
                "assets": [
                    {
                        "id": str(ASSET_ID),
                        "label": AssetLabel.circuit_extraction_config,
                        "path": "foo.txt",
                        "full_path": "/foo.txt",
                        "size": 0,
                        "storage_type": "aws_s3_internal",
                        "is_directory": True,
                        "content_type": "application/json",
                    },
                ],
            },
            "task-activity",
            {
                "task_activity_type": TaskActivityType.circuit_extraction__execution,
            },
        ),
        (
            TaskType.circuit_simulation_neurodamus_cluster,
            "simulation",
            {
                "name": "sim",
                "description": "Test simulation.",
                "entity_id": str(uuid4()),
                "simulation_campaign_id": str(uuid4()),
                "number_neurons": 1000,
                "scan_parameters": {},
            },
            "simulation-execution",
            {},
        ),
        (
            TaskType.circuit_simulation_brian2_machine,
            "simulation",
            {
                "name": "sim",
                "description": "Test simulation.",
                "entity_id": str(uuid4()),
                "simulation_campaign_id": str(uuid4()),
                "number_neurons": 1000,
                "scan_parameters": {},
            },
            "simulation-execution",
            {},
        ),
    ],
)
def test_submit_task_job__success(
    task_type,
    config_route,
    config_response,
    activity_route,
    activity_response,
    db_client,
    ls_client,
    project_context,
    httpx_mock,
):
    job_id = uuid4()
    config_id = uuid4()
    activity_id = uuid4()
    callback_url = "http://my-callback-url"

    httpx_mock.add_response(
        url=f"http://my-url/{config_route}/{config_id}",
        method="GET",
        json=config_response | {"id": str(config_id)},
    )
    httpx_mock.add_callback(
        lambda request: httpx.Response(
            status_code=200,
            json=json.loads(request.content) | activity_response | {"id": str(activity_id)},
        ),
        url=f"http://my-url/{activity_route}",
        method="POST",
    )
    httpx_mock.add_callback(
        lambda request: httpx.Response(
            status_code=200,
            json=json.loads(request.content) | {"id": str(job_id)},
        ),
        url="http://my-launch-system-url/job",
        method="POST",
    )
    httpx_mock.add_callback(
        lambda request: httpx.Response(
            status_code=200,
            json={
                "id": str(activity_id),
                "start_time": datetime.now(UTC).isoformat(),
                "status": "pending",
            }
            | activity_response
            | json.loads(request.content),
        ),
        url=f"http://my-url/{activity_route}/{activity_id}",
        method="PATCH",
    )
    res = test_module.submit_task_job(
        config_id=config_id,
        db_client=db_client,
        ls_client=ls_client,
        task_definition=TASK_DEFINITIONS[task_type],
        project_context=project_context,
        callback_url=callback_url,
        callbacks=[],
    )
    assert res.task_type == task_type
    assert res.config_id == config_id
    assert res.activity_id == activity_id
    assert res.job_id == job_id


@pytest.mark.parametrize(
    ("task_type", "config_route", "config_response", "activity_route", "activity_response"),
    [
        (
            TaskType.circuit_extraction,
            "task-config",
            {
                "name": "task-config",
                "description": "Test task config.",
                "circuit_id": str(uuid4()),
                "scan_parameters": {},
                "assets": [
                    {
                        "id": str(ASSET_ID),
                        "label": AssetLabel.circuit_extraction_config,
                        "path": "foo.txt",
                        "full_path": "/foo.txt",
                        "size": 0,
                        "storage_type": "aws_s3_internal",
                        "is_directory": True,
                        "content_type": "application/json",
                    },
                ],
                "task_config_type": TaskConfigType.circuit_extraction__config,
                "meta": {},
            },
            "task-activity",
            {
                "task_activity_type": TaskActivityType.circuit_extraction__execution,
            },
        ),
        (
            TaskType.circuit_simulation_neurodamus_cluster,
            "simulation",
            {
                "name": "sim",
                "description": "Test simulation.",
                "entity_id": str(uuid4()),
                "simulation_campaign_id": str(uuid4()),
                "number_neurons": 1000,
                "scan_parameters": {},
            },
            "simulation-execution",
            {},
        ),
        (
            TaskType.circuit_simulation_brian2_machine,
            "simulation",
            {
                "name": "sim",
                "description": "Test simulation.",
                "entity_id": str(uuid4()),
                "simulation_campaign_id": str(uuid4()),
                "number_neurons": 1000,
                "scan_parameters": {},
            },
            "simulation-execution",
            {},
        ),
    ],
)
def test_submit_task_job__failure(
    task_type,
    config_route,
    config_response,
    activity_route,
    activity_response,
    db_client,
    ls_client,
    project_context,
    httpx_mock,
):
    config_id = uuid4()
    activity_id = uuid4()
    callback_url = "http://my-callback-url"

    httpx_mock.add_response(
        url=f"http://my-url/{config_route}/{config_id}",
        method="GET",
        json=config_response | {"id": str(config_id)},
    )
    httpx_mock.add_callback(
        lambda request: httpx.Response(
            status_code=200,
            json=json.loads(request.content) | activity_response | {"id": str(activity_id)},
        ),
        url=f"http://my-url/{activity_route}",
        method="POST",
    )
    httpx_mock.add_callback(
        lambda request: httpx.Response(
            status_code=500,
            json=json.loads(request.content),
        ),
        url="http://my-launch-system-url/job",
        method="POST",
    )
    httpx_mock.add_callback(
        lambda request: httpx.Response(
            status_code=200,
            json={
                "id": str(activity_id),
                "start_time": datetime.now(UTC).isoformat(),
                "status": "pending",
            }
            | activity_response
            | json.loads(request.content),
        ),
        url=f"http://my-url/{activity_route}/{activity_id}",
        method="PATCH",
    )

    with pytest.raises(RuntimeError, match="Job submission failed"):
        test_module.submit_task_job(
            config_id=config_id,
            db_client=db_client,
            ls_client=ls_client,
            task_definition=TASK_DEFINITIONS[task_type],
            project_context=project_context,
            callback_url=callback_url,
            callbacks=[],
        )


def test_inait_job_data(config_id, activity_id, callbacks):
    task_type = TaskType.circuit_simulation_inait_machine
    task_definition = TASK_DEFINITIONS[task_type]

    res = test_module._inait_job_data(
        simulation_id=config_id,
        simulation_execution_id=activity_id,
        project_id=PROJECT_ID,
        virtual_lab_id=VIRTUAL_LAB_ID,
        callbacks=callbacks,
        task_definition=task_definition,
    )

    assert res == {
        "code": {
            "type": "python_repository",
            "location": "https://github.com/openbraininstitute-partners/inait",
            "ref": ANY,
            "path": "scripts/simulate-circuits/run.py",
            "dependencies": "scripts/simulate-circuits/requirements.txt",
            "capabilities": {"private_packages": False, "env_secrets": []},
            "staged_directories": ["wheels", "scripts/simulate-circuits/"],
        },
        "resources": {
            "type": "machine",
            "cores": 1,
            "memory": 8,
            "compute_cell": "local",
            "timelimit": "02:00",
            "image_type": "python_3_12_inait",
            "placement_type": None,
            "ephemeral_storage": None,
        },
        "inputs": [
            "sonata-simulation-task",
            f" --project-id {PROJECT_ID}",
            f" --virtual-lab-id {VIRTUAL_LAB_ID}",
            f" --simulation-id {config_id}",
            f" --simulation-execution-id {activity_id}",
        ],
        "project_id": PROJECT_ID,
        "callbacks": [
            {
                "action_type": "http_request_with_token",
                "event_type": "job_on_failure",
                "config": {
                    "url": "http://failure",
                    "method": "POST",
                    "params": {
                        "task_type": "circuit_simulation_neurodamus_cluster",
                        "activity_id": str(activity_id),
                    },
                    "headers": {
                        "virtual-lab-id": VIRTUAL_LAB_ID,
                        "project-id": PROJECT_ID,
                    },
                    "payload": None,
                },
            }
        ],
    }


def test_brian2_job_data(config_id, activity_id, callbacks):
    task_type = TaskType.circuit_simulation_brian2_machine
    task_definition = TASK_DEFINITIONS[task_type]

    res = test_module._brian2_job_data(
        simulation_id=config_id,
        simulation_execution_id=activity_id,
        project_id=PROJECT_ID,
        virtual_lab_id=VIRTUAL_LAB_ID,
        callbacks=callbacks,
        task_definition=task_definition,
    )

    assert res == {
        "code": {
            "type": "python_repository",
            "location": task_definition.code.location,
            "ref": release_tag_ref(settings.APP_VERSION),
            "path": "obi_one/scientific/library/simulation/brian2/simulate_brian2.py",
            "dependencies": "launch_scripts/launch_brian2_simulation/dependencies/brian2.txt",
            "capabilities": {"private_packages": False, "env_secrets": []},
            "staged_directories": [],
        },
        "resources": {
            "type": "machine",
            "cores": 1,
            "memory": 8,
            "compute_cell": "local",
            "timelimit": "02:00",
            "image_type": "python_3_12_compiler",
            "placement_type": None,
            "ephemeral_storage": None,
        },
        "inputs": [
            "sonata-simulation-task",
            f" --project-id {PROJECT_ID}",
            f" --virtual-lab-id {VIRTUAL_LAB_ID}",
            f" --simulation-id {config_id}",
            f" --simulation-execution-id {activity_id}",
        ],
        "project_id": PROJECT_ID,
        "callbacks": [
            {
                "action_type": "http_request_with_token",
                "event_type": "job_on_failure",
                "config": {
                    "url": "http://failure",
                    "method": "POST",
                    "params": {
                        "task_type": "circuit_simulation_neurodamus_cluster",
                        "activity_id": str(activity_id),
                    },
                    "headers": {
                        "virtual-lab-id": VIRTUAL_LAB_ID,
                        "project-id": PROJECT_ID,
                    },
                    "payload": None,
                },
            }
        ],
    }


def test_circuit_simulation_job_data(config_id, activity_id, callbacks):
    task_type = TaskType.circuit_simulation_neurodamus_cluster

    task_definition = TASK_DEFINITIONS[task_type]

    res = test_module._circuit_simulation_job_data(
        simulation_id=config_id,
        simulation_execution_id=activity_id,
        project_id=PROJECT_ID,
        callbacks=callbacks,
        task_definition=task_definition,
    )

    assert res == {
        "resources": {
            "type": "cluster",
            "instances": 1,
            "instance_type": "small",
            "timelimit": None,
            "compute_cell": "local",
        },
        "inputs": [
            "--simulation-id",
            str(config_id),
            "--simulation-execution-id",
            str(activity_id),
        ],
        "code": {
            "type": "builtin",
            "script": "circuit_simulation",
        },
        "project_id": PROJECT_ID,
        "callbacks": [
            {
                "action_type": "http_request_with_token",
                "event_type": "job_on_failure",
                "config": {
                    "url": "http://failure",
                    "method": "POST",
                    "params": {
                        "task_type": task_type,
                        "activity_id": str(activity_id),
                    },
                    "headers": {
                        "virtual-lab-id": VIRTUAL_LAB_ID,
                        "project-id": PROJECT_ID,
                    },
                    "payload": None,
                },
            }
        ],
    }


def test_generic_job_data(config_id, activity_id, callbacks):
    task_definition = TASK_DEFINITIONS["circuit_extraction"]

    res = test_module._generic_job_data(
        config_id=config_id,
        activity_id=activity_id,
        project_id=UUID(PROJECT_ID),
        virtual_lab_id=UUID(VIRTUAL_LAB_ID),
        task_definition=task_definition,
        entity_cache=True,
        output_root="/foo",
        callbacks=callbacks,
    )

    assert res == {
        "resources": {
            "type": "machine",
            "cores": 1,
            "memory": 2,
            "timelimit": "00:10",
            "compute_cell": "local",
            "image_type": "python_3_12_compiler",
            "placement_type": None,
            "ephemeral_storage": None,
        },
        "code": {
            "type": "python_repository",
            "location": "https://github.com/openbraininstitute/obi-one.git",
            "ref": task_definition.code.ref,
            "path": "launch_scripts/launch_task_for_single_config_asset/main.py",
            "dependencies": (
                "launch_scripts/launch_task_for_single_config_asset/dependencies"
                "/circuit_extraction.txt"
            ),
            "capabilities": {
                "private_packages": False,
                "env_secrets": [],
            },
            "staged_directories": [],
        },
        "inputs": [
            "--task-type circuit_extraction",
            f"--config_entity_id {config_id}",
            "--entity_cache True",
            "--scan_output_root /foo",
            f"--virtual_lab_id {VIRTUAL_LAB_ID}",
            f"--project_id {PROJECT_ID}",
            f"--execution_activity_id {activity_id}",
        ],
        "project_id": PROJECT_ID,
        "callbacks": [
            {
                "action_type": "http_request_with_token",
                "event_type": "job_on_failure",
                "config": {
                    "url": "http://failure",
                    "method": "POST",
                    "params": {
                        "task_type": "circuit_simulation_neurodamus_cluster",
                        "activity_id": str(activity_id),
                    },
                    "headers": {
                        "virtual-lab-id": VIRTUAL_LAB_ID,
                        "project-id": PROJECT_ID,
                    },
                    "payload": None,
                },
            }
        ],
    }


def test_generic_job_data_legacy(config_id, activity_id, callbacks):
    task_definition = TASK_DEFINITIONS[TaskType.circuit_simulation_neuron]

    res = test_module._generic_job_data(
        config_id=config_id,
        activity_id=activity_id,
        project_id=UUID(PROJECT_ID),
        virtual_lab_id=UUID(VIRTUAL_LAB_ID),
        task_definition=task_definition,
        entity_cache=True,
        output_root="/foo",
        callbacks=callbacks,
    )

    assert f"--config_entity_type {task_definition.config_type_name}" in res["inputs"]
    assert f"--execution_activity_type {task_definition.activity_type_name}" in res["inputs"]
    assert f"--execution_activity_id {activity_id}" in res["inputs"]


def test_generate_failure_callback(project_context, activity_id):
    res = test_module._generate_failure_callback(
        callback_url="my-callback-url",
        task_type="circuit_extraction",
        activity_id=activity_id,
        project_context=project_context,
    )

    assert res.event_type == CallBackEvent.job_on_failure
    assert res.action_type == CallBackAction.http_request_with_token
    assert res.config.url == "my-callback-url/failure"
    assert res.config.method == "POST"
    assert res.config.params == {"task_type": "circuit_extraction", "activity_id": str(activity_id)}


@pytest.mark.parametrize(
    ("task_type", "activity_route", "activity_response"),
    [
        (
            TaskType.circuit_extraction,
            "task-activity",
            {"task_activity_type": TaskActivityType.circuit_extraction__execution},
        ),
        (TaskType.circuit_simulation_neurodamus_cluster, "simulation-execution", {}),
    ],
)
def test_handle_task_failure_callback(
    db_client, task_type, activity_route, activity_response, httpx_mock
):
    activity_id = uuid4()
    activity_payload = {
        "id": str(activity_id),
        "status": "running",
        "start_time": datetime.now(UTC).isoformat(),
    }
    httpx_mock.add_response(
        url=f"http://my-url/{activity_route}/{activity_id}",
        method="GET",
        json=activity_payload | activity_response,
    )
    httpx_mock.add_callback(
        lambda request: httpx.Response(
            status_code=200,
            json=activity_payload | activity_response | json.loads(request.content),
        ),
        url=f"http://my-url/{activity_route}/{activity_id}",
        method="PATCH",
    )
    test_module.handle_task_failure_callback(
        activity_id=activity_id,
        db_client=db_client,
        task_definition=TASK_DEFINITIONS[task_type],
    )


@pytest.mark.parametrize(
    ("task_type", "activity_route", "activity_response"),
    [
        (
            TaskType.circuit_extraction,
            "task-activity",
            {"task_activity_type": TaskActivityType.circuit_extraction__execution},
        ),
        (TaskType.circuit_simulation_neurodamus_cluster, "simulation-execution", {}),
    ],
)
def test_handle_task_failure_callback__do_nothing(
    db_client, task_type, activity_route, activity_response, httpx_mock
):
    activity_id = uuid4()

    activity_payload = {
        "id": str(activity_id),
        "status": "done",
        "start_time": datetime.now(UTC).isoformat(),
    }
    httpx_mock.add_response(
        url=f"http://my-url/{activity_route}/{activity_id}",
        method="GET",
        json=activity_payload | activity_response,
    )
    test_module.handle_task_failure_callback(
        activity_id=activity_id,
        db_client=db_client,
        task_definition=TASK_DEFINITIONS[task_type],
    )


@pytest.mark.parametrize(
    ("compute_cell", "expected"),
    [
        ("cell_a", MachinePlacementType.fargate),
        ("cell_b", MachinePlacementType.azure_container_apps),
        ("local", None),
    ],
)
def test_apply_placement_type_per_cell(compute_cell, expected):
    """The placement declared for the cell is pinned; cells without one are left unset."""
    resources = TASK_DEFINITIONS[TaskType.circuit_extraction].resources

    result = test_module.apply_placement_type(resources, compute_cell)

    assert result.placement_type == expected
    # The per-cell map is internal and must never reach the launch-system payload.
    assert "placement_type_map" not in result.model_dump(mode="json")


@pytest.mark.parametrize("task_type", sorted(ECS_EC2_TASK_TYPES))
def test_apply_placement_type_pinned_to_ecs_ec2(task_type):
    """Simulation execution tasks are routed to ECS EC2 on cell_a."""
    resources = TASK_DEFINITIONS[task_type].resources

    result = test_module.apply_placement_type(resources, "cell_a")

    assert result.placement_type == MachinePlacementType.ecs_ec2


def test_apply_placement_type_leaves_cluster_resources_untouched():
    """Cluster jobs have no placement concept."""
    resources = TASK_DEFINITIONS[TaskType.emodel_optimization].resources

    assert test_module.apply_placement_type(resources, "cell_a") is resources


def test_ecs_ec2_declared_by_expected_tasks():
    """Only the expected tasks opt into ECS EC2, on any cell."""
    declared = {
        task_type
        for task_type in MACHINE_TASK_TYPES
        if MachinePlacementType.ecs_ec2
        in TASK_DEFINITIONS[task_type].resources.placement_type_map.values()
    }

    assert declared == ECS_EC2_TASK_TYPES


def test_ecs_ec2_declared_only_for_cell_a():
    """ECS EC2 exists only on the AWS cell, so no other cell may pin it."""
    for task_type in MACHINE_TASK_TYPES:
        for cell, placement in TASK_DEFINITIONS[task_type].resources.placement_type_map.items():
            if placement == MachinePlacementType.ecs_ec2:
                assert cell == "cell_a", f"{task_type} pins ecs_ec2 on {cell}"


@pytest.mark.parametrize("task_type", MACHINE_TASK_TYPES)
def test_cell_a_placement_preserves_previous_behaviour(task_type):
    """On the AWS cell tasks stay on Fargate, apart from those pinned to ECS EC2."""
    resources = TASK_DEFINITIONS[task_type].resources

    result = test_module.apply_placement_type(resources, "cell_a")

    expected = (
        MachinePlacementType.ecs_ec2
        if task_type in ECS_EC2_TASK_TYPES
        else MachinePlacementType.fargate
    )
    assert result.placement_type == expected


@pytest.mark.parametrize("task_type", MACHINE_TASK_TYPES)
def test_cell_b_never_receives_an_aws_placement(task_type):
    """The Azure cell resolves to azure_container_apps, or is left for the launch-system."""
    resources = TASK_DEFINITIONS[task_type].resources

    result = test_module.apply_placement_type(resources, "cell_b")

    assert result.placement_type in {None, MachinePlacementType.azure_container_apps}


@pytest.mark.parametrize("task_type", MACHINE_TASK_TYPES)
def test_machine_payload_fields_unchanged(task_type):
    """placement_type is the only field added to the payload; the per-cell map stays internal."""
    resources = TASK_DEFINITIONS[task_type].resources

    payload = test_module.apply_placement_type(resources, "cell_a").model_dump(mode="json")

    assert set(payload) == MACHINE_PAYLOAD_FIELDS


def test_get_launchable_task_definition_returns_launchable_entry():
    """Concrete task types resolve to a definition with code and resources."""
    task_definition = get_launchable_task_definition(TaskType.circuit_extraction)

    assert isinstance(task_definition, LaunchableTaskDefinition)
    assert not isinstance(task_definition, TaskGroupLegacyDefinition)
    assert task_definition.task_type == TaskType.circuit_extraction


def test_get_launchable_task_definition_rejects_task_group():
    """Task groups must be remapped before they can be launched."""
    assert isinstance(TASK_DEFINITIONS[TaskType.circuit_simulation], TaskGroupLegacyDefinition)

    with pytest.raises(TypeError, match="task group"):
        get_launchable_task_definition(TaskType.circuit_simulation)


def test_task_definition_type_name_properties():
    """Modern task definitions expose config/activity type names for launch payloads."""
    task_definition = get_launchable_task_definition(TaskType.circuit_extraction)

    assert task_definition.config_type_name == TaskConfigType.circuit_extraction__config
    assert task_definition.activity_type_name == TaskActivityType.circuit_extraction__execution


@pytest.mark.parametrize("task_type", CLUSTER_TASK_TYPES)
def test_cluster_payload_has_no_placement(task_type):
    """Cluster resources are unaffected by the placement work."""
    resources = TASK_DEFINITIONS[task_type].resources

    payload = test_module.apply_placement_type(resources, "cell_a").model_dump(mode="json")

    assert "placement_type" not in payload
    assert "placement_type_map" not in payload


def test_estimate_task_resources_passthrough(db_client):
    """Non-circuit_extraction tasks should return resources unchanged."""
    task_definition = TASK_DEFINITIONS[TaskType.morphology_skeletonization]
    json_model = TaskLaunchSubmit(
        task_type=TaskType.morphology_skeletonization,
        config_id=uuid4(),
    )

    result = test_module.estimate_task_resources(
        json_model=json_model,
        db_client=db_client,
        task_definition=task_definition,
        compute_cell="cell_b",
    )
    assert result == task_definition.resources.model_copy(
        update={
            "compute_cell": "cell_b",
            "placement_type": task_definition.resources.placement_type_map["cell_b"],
        }
    )


def test_estimate_task_resources_circuit_extraction(db_client):
    """Circuit extraction tasks should delegate to circuit_extraction.estimate_task_resources."""
    task_definition = TASK_DEFINITIONS[TaskType.circuit_extraction]
    json_model = TaskLaunchSubmit(task_type=TaskType.circuit_extraction, config_id=uuid4())
    expected = MachineResources(cores=4, memory=16, timelimit="02:00", compute_cell="local")

    with patch(
        "app.services.resource_estimation.circuit_extraction.estimate_task_resources",
        return_value=expected,
        autospec=True,
    ) as mock_estimate:
        result = test_module.estimate_task_resources(
            json_model=json_model,
            db_client=db_client,
            task_definition=task_definition,
            compute_cell="cell_b",
        )

    # estimate_task_resources returns a placement-resolved copy, so compare by value.
    assert result == expected
    mock_estimate.assert_called_once_with(
        json_model=json_model,
        db_client=db_client,
        task_definition=task_definition,
        compute_cell="cell_b",
        accounting_parameters=None,
    )


def test_estimate_task_resources_synapse_parameterization(db_client):
    """Synapse parameterization delegates to its own estimate_task_resources."""
    task_definition = TASK_DEFINITIONS[TaskType.circuit_synaptic_physiology_assignment]
    json_model = TaskLaunchSubmit(
        task_type=TaskType.circuit_synaptic_physiology_assignment, config_id=uuid4()
    )
    expected = MachineResources(cores=1, memory=8, timelimit="01:00", compute_cell="local")

    with patch(
        "app.services.resource_estimation.synapse_parameterization.estimate_task_resources",
        return_value=expected,
        autospec=True,
    ) as mock_estimate:
        result = test_module.estimate_task_resources(
            json_model=json_model,
            db_client=db_client,
            task_definition=task_definition,
            compute_cell="cell_b",
        )

    # estimate_task_resources returns a placement-resolved copy, so compare by value.
    assert result == expected
    mock_estimate.assert_called_once_with(
        json_model=json_model,
        db_client=db_client,
        task_definition=task_definition,
        compute_cell="cell_b",
        accounting_parameters=None,
    )


def test_estimate_task_resources_extracellular_recording_weights(db_client):
    """The weights calculation delegates to its own estimate_task_resources."""
    task_definition = TASK_DEFINITIONS[TaskType.extracellular_recording_weights_calculation]
    json_model = TaskLaunchSubmit(
        task_type=TaskType.extracellular_recording_weights_calculation, config_id=uuid4()
    )
    expected = MachineResources(cores=8, memory=60, timelimit="02:00", compute_cell="local")

    with patch(
        "app.services.resource_estimation.extracellular_weights.estimate_task_resources",
        return_value=expected,
        autospec=True,
    ) as mock_estimate:
        result = test_module.estimate_task_resources(
            json_model=json_model,
            db_client=db_client,
            task_definition=task_definition,
            compute_cell="cell_b",
        )

    # estimate_task_resources returns a placement-resolved copy, so compare by value.
    assert result == expected
    mock_estimate.assert_called_once_with(
        json_model=json_model,
        db_client=db_client,
        task_definition=task_definition,
        compute_cell="cell_b",
        accounting_parameters=None,
    )


def test_estimate_task_resources_circuit_simulation(db_client, config_id, httpx_mock):
    task_definition = TASK_DEFINITIONS[TaskType.circuit_simulation_neurodamus_cluster]

    circuit_id = uuid4()
    json_model = TaskLaunchSubmit(
        task_type=TaskType.circuit_simulation_neurodamus_cluster, config_id=config_id
    )
    mocked_instances = {
        "cell_a": [
            ClusterInstanceInfo(name="big", max_neurons=1_000_000, memory_per_instance_gb=100),
            ClusterInstanceInfo(name="small", max_neurons=100, memory_per_instance_gb=10),
        ]
    }

    httpx_mock.add_response(
        url=f"http://my-url/simulation/{config_id}",
        method="GET",
        json={
            "name": "sim",
            "description": "Test simulation.",
            "id": str(config_id),
            "entity_id": str(circuit_id),
            "simulation_campaign_id": str(uuid4()),
            "scan_parameters": {},
            "number_neurons": 1000,
        },
    )
    with patch.object(
        app.services.resource_estimation.circuit_simulation,
        "CLUSTER_INSTANCES_INFO",
        mocked_instances,
    ):
        result = test_module.estimate_task_resources(
            json_model=json_model,
            db_client=db_client,
            task_definition=task_definition,
            compute_cell="cell_a",
        )
    assert result.type == "cluster"
    assert result.instance_type == "big"
    assert result.instances == 1
    assert result.compute_cell == "cell_a"


@pytest.mark.parametrize(
    ("target_simulator_name", "circuit_scale", "expected_task"),
    [
        ("LearningEngine", "system", TaskType.circuit_simulation_inait_machine),
        ("NEURON", "small", TaskType.circuit_simulation_neurodamus_machine),
        ("NEURON", "single", TaskType.circuit_simulation_neurodamus_machine),
        ("NEURON", "pair", TaskType.circuit_simulation_neurodamus_machine),
        ("CORENEURON", "small", TaskType.circuit_simulation_neurodamus_machine),
        ("CORENEURON", "microcircuit", TaskType.circuit_simulation_neurodamus_cluster),
        ("Brian2", "small", TaskType.circuit_simulation_brian2_machine),
        ("NEST", "small", TaskType.circuit_simulation_nest_machine),
        ("NEST", "microcircuit", TaskType.circuit_simulation_nest_machine),
    ],
)
def test_select_simulation_task(
    target_simulator_name,
    circuit_scale,
    expected_task,
):
    db_client = Mock()
    config_id = uuid4()
    simulation_entity_id = uuid4()

    simulation = SimpleNamespace(entity_id=simulation_entity_id)
    circuit = SimpleNamespace(
        scale=circuit_scale,
        target_simulator=target_simulator_name,
    )
    db_client.get_entity.side_effect = [simulation, circuit]

    with (
        patch.object(test_module.db_sdk, "select_asset_content", return_value="config_json"),
        patch.object(
            test_module.libsonata,
            "SimulationConfig",
            return_value=SimpleNamespace(
                target_simulator=SimpleNamespace(name=target_simulator_name),
            ),
        ),
    ):
        task_type = test_module.select_simulation_task(
            db_client=db_client,
            config_id=config_id,
            config_type=entitysdk.models.Simulation,
        )

    assert task_type == expected_task


def test_select_simulation_task_falls_back_to_circuit_target_simulator():
    db_client = Mock()
    config_id = uuid4()
    simulation_entity_id = uuid4()

    simulation = SimpleNamespace(entity_id=simulation_entity_id)
    circuit = SimpleNamespace(
        scale="small",
        target_simulator="NEURON",
    )
    db_client.get_entity.side_effect = [simulation, circuit]

    unspecified = libsonata.SimulationConfig.SimulatorType.UNSPECIFIED

    with (
        patch.object(test_module.db_sdk, "select_asset_content", return_value="config_json"),
        patch.object(test_module.libsonata, "SimulationConfig") as mock_sim_config,
    ):
        mock_sim_config.return_value = SimpleNamespace(target_simulator=unspecified)
        mock_sim_config.SimulatorType.UNSPECIFIED = unspecified
        task_type = test_module.select_simulation_task(
            db_client=db_client,
            config_id=config_id,
            config_type=entitysdk.models.Simulation,
        )

    assert task_type == TaskType.circuit_simulation_neurodamus_machine


def test_select_simulation_task_raises_for_unsupported_target_simulator():
    db_client = Mock()
    config_id = uuid4()
    simulation_entity_id = uuid4()

    simulation = SimpleNamespace(entity_id=simulation_entity_id)
    circuit = SimpleNamespace(
        scale="small",
        target_simulator="UNSUPPORTED",
    )
    db_client.get_entity.side_effect = [simulation, circuit]

    with (
        patch.object(test_module.db_sdk, "select_asset_content", return_value="config_json"),
        patch.object(
            test_module.libsonata,
            "SimulationConfig",
            return_value=SimpleNamespace(
                target_simulator=libsonata.SimulationConfig.SimulatorType.UNSPECIFIED
            ),
        ),
        pytest.raises(RuntimeError, match="Unsupported target simulator"),
    ):
        test_module.select_simulation_task(
            db_client=db_client,
            config_id=config_id,
            config_type=entitysdk.models.Simulation,
        )


def test_select_simulation_task_raises_api_error_for_invalid_config_format():
    db_client = Mock()
    config_id = uuid4()
    simulation = SimpleNamespace(id=config_id, entity_id=uuid4())
    db_client.get_entity.return_value = simulation
    sonata_error = test_module.libsonata.SonataError("invalid simulation config")

    with (
        patch.object(test_module.db_sdk, "select_asset_content", return_value="config_json"),
        patch.object(test_module.libsonata, "SimulationConfig", side_effect=sonata_error),
        pytest.raises(ApiError) as exc_info,
    ):
        test_module.select_simulation_task(
            db_client=db_client,
            config_id=config_id,
            config_type=entitysdk.models.Simulation,
        )

    assert exc_info.value.error_code == ApiErrorCode.INVALID_CONFIG_FORMAT
    assert exc_info.value.http_status_code == HTTPStatus.BAD_REQUEST
    assert exc_info.value.details == "invalid simulation config"
    assert str(config_id) in exc_info.value.message


def test_emodel_optimization_definition_uses_builtin_cluster_profile():
    task_definition = TASK_DEFINITIONS[TaskType.emodel_optimization]

    assert task_definition.code.script == BuiltinScript.emodel_optimisation
    assert isinstance(task_definition.resources, ClusterResources)
    assert task_definition.resources.model_dump(mode="json") == {
        "type": "cluster",
        "instances": 1,
        "instance_type": "large",
        "timelimit": "02:00",
        "compute_cell": "cell_a",
    }


def test_emodel_optimization_job_data(config_id, activity_id, callbacks):
    task_definition = TASK_DEFINITIONS[TaskType.emodel_optimization]

    result = test_module._emodel_optimization_job_data(
        config_id=config_id,
        execution_activity_id=activity_id,
        project_id=UUID(PROJECT_ID),
        callbacks=callbacks,
        task_definition=task_definition,
    )

    assert result["code"] == {
        "type": "builtin",
        "script": "emodel_optimisation",
    }
    assert result["resources"] == {
        "type": "cluster",
        "instances": 1,
        "instance_type": "large",
        "timelimit": "02:00",
        "compute_cell": "cell_a",
    }
    assert result["inputs"] == [
        "--config-id",
        str(config_id),
        "--execution-id",
        str(activity_id),
    ]
    assert result["project_id"] == PROJECT_ID
    assert result["callbacks"]


def test_handle_task_failure_callback_settles_the_converted_mesh():
    mesh_id = uuid4()
    activity = SimpleNamespace(
        status="running",
        used=[
            SimpleNamespace(id=uuid4(), type=EntityType.task_config),
            SimpleNamespace(id=mesh_id, type=EntityType.em_cell_mesh),
        ],
    )
    db_client = create_autospec(entitysdk.Client, instance=True)
    db_client.get_entity.return_value = activity
    db_client.search_entity.return_value = []

    with (
        patch.object(test_module.db_sdk, "finalize_activity") as finalize,
        patch.object(em_cell_mesh, "settle_failed_conversion") as settle,
    ):
        test_module.handle_task_failure_callback(
            activity_id=uuid4(),
            db_client=db_client,
            task_definition=TASK_DEFINITIONS[TaskType.em_cell_mesh_conversion],
        )

    finalize.assert_called_once()
    settle.assert_called_once_with(db_client, mesh_id)


def test_handle_task_failure_callback_leaves_a_mesh_another_conversion_works_on():
    activity = SimpleNamespace(
        status="running", used=[SimpleNamespace(id=uuid4(), type=EntityType.em_cell_mesh)]
    )
    db_client = create_autospec(entitysdk.Client, instance=True)
    db_client.get_entity.return_value = activity
    db_client.search_entity.return_value = [SimpleNamespace(status=ActivityStatus.running)]

    with (
        patch.object(test_module.db_sdk, "finalize_activity"),
        patch.object(em_cell_mesh, "settle_failed_conversion") as settle,
    ):
        test_module.handle_task_failure_callback(
            activity_id=uuid4(),
            db_client=db_client,
            task_definition=TASK_DEFINITIONS[TaskType.em_cell_mesh_conversion],
        )

    settle.assert_not_called()


def test_handle_task_failure_callback_finalizes_before_a_settle_error():
    activity = SimpleNamespace(
        status="running", used=[SimpleNamespace(id=uuid4(), type=EntityType.em_cell_mesh)]
    )
    db_client = create_autospec(entitysdk.Client, instance=True)
    db_client.get_entity.return_value = activity
    db_client.search_entity.return_value = []

    with (
        patch.object(test_module.db_sdk, "finalize_activity") as finalize,
        patch.object(
            em_cell_mesh, "settle_failed_conversion", side_effect=RuntimeError("mesh deleted")
        ),
        pytest.raises(RuntimeError, match="mesh deleted"),
    ):
        test_module.handle_task_failure_callback(
            activity_id=uuid4(),
            db_client=db_client,
            task_definition=TASK_DEFINITIONS[TaskType.em_cell_mesh_conversion],
        )

    finalize.assert_called_once()


def test_submit_task_job_records_extra_used_entities(project_context):
    config = SimpleNamespace(id=uuid4())
    mesh = SimpleNamespace(id=uuid4())
    db_client = Mock()
    db_client.get_entity.return_value = config
    ls_client = Mock()
    ls_client.post.return_value = Mock(
        is_success=True, json=Mock(return_value={"id": str(uuid4())})
    )

    with (
        patch.object(
            test_module.db_sdk,
            "create_generic_activity",
            return_value=SimpleNamespace(id=uuid4()),
        ) as create_activity,
        patch.object(test_module.db_sdk, "update_activity_executor"),
    ):
        test_module.submit_task_job(
            db_client=db_client,
            ls_client=ls_client,
            config_id=config.id,
            task_definition=get_launchable_task_definition(TaskType.em_cell_mesh_conversion),
            project_context=project_context,
            callback_url="http://my-callback-url",
            callbacks=[],
            extra_used=[mesh],
        )

    assert create_activity.call_args.kwargs["used"] == [config, mesh]


@pytest.mark.parametrize(
    "error", [httpx.ConnectError("refused"), httpx.ConnectTimeout("timed out")]
)
def test_submit_task_job_marks_the_activity_error_when_the_launch_request_fails(
    project_context, error
):
    activity_id = uuid4()
    db_client = Mock()
    db_client.get_entity.return_value = SimpleNamespace(id=uuid4())
    ls_client = Mock()
    ls_client.post.side_effect = error

    with (
        patch.object(
            test_module.db_sdk,
            "create_generic_activity",
            return_value=SimpleNamespace(id=activity_id),
        ),
        patch.object(test_module.db_sdk, "update_activity_status") as update_status,
        pytest.raises(type(error)),
    ):
        test_module.submit_task_job(
            db_client=db_client,
            ls_client=ls_client,
            config_id=uuid4(),
            task_definition=get_launchable_task_definition(TaskType.em_cell_mesh_conversion),
            project_context=project_context,
            callback_url="http://my-callback-url",
            callbacks=[],
        )

    assert update_status.call_args.kwargs["activity_id"] == activity_id
    assert update_status.call_args.kwargs["status"] == ActivityStatus.error


def test_submit_task_job_keeps_the_activity_pending_when_the_job_may_exist(project_context):
    db_client = Mock()
    db_client.get_entity.return_value = SimpleNamespace(id=uuid4())
    ls_client = Mock()
    ls_client.post.side_effect = httpx.ReadTimeout("no response")

    with (
        patch.object(
            test_module.db_sdk,
            "create_generic_activity",
            return_value=SimpleNamespace(id=uuid4()),
        ),
        patch.object(test_module.db_sdk, "update_activity_status") as update_status,
        pytest.raises(httpx.ReadTimeout),
    ):
        test_module.submit_task_job(
            db_client=db_client,
            ls_client=ls_client,
            config_id=uuid4(),
            task_definition=get_launchable_task_definition(TaskType.em_cell_mesh_conversion),
            project_context=project_context,
            callback_url="http://my-callback-url",
            callbacks=[],
        )

    update_status.assert_not_called()
