import json
from collections.abc import Callable
from http import HTTPStatus
from uuid import UUID

import entitysdk
import httpx
import libsonata
from entitysdk import ProjectContext, models
from entitysdk.types import (
    ActivityStatus,
    AssetLabel,
    CircuitScale,
    ContentType,
    EntityType,
    ExecutorType,
    TargetSimulator,
)

import app.services.resource_estimation.circuit_extraction
import app.services.resource_estimation.circuit_simplification
import app.services.resource_estimation.circuit_simulation
import app.services.resource_estimation.extracellular_weights
import app.services.resource_estimation.synapse_parameterization
from app.config import settings
from app.errors import ApiError, ApiErrorCode
from app.logger import L
from app.schemas.accounting import AccountingParameters
from app.schemas.callback import CallBack, HttpRequestCallBackConfig
from app.schemas.task import (
    AnyTaskDefinition,
    LaunchableTaskDefinition,
    MachineResources,
    Resources,
    TaskDefinitionLegacy,
    TaskLaunchInfo,
    TaskLaunchSubmit,
)
from app.types import CallBackAction, CallBackEvent, TaskType
from obi_one.db_sdk import db_sdk
from obi_one.db_sdk.em_cell_mesh import has_unfinished_conversion, settle_failed_conversion

# Errors raised before the request reached the launch system, so no job can exist.
REQUEST_NOT_SENT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


def apply_placement_type(resources: Resources, compute_cell: str) -> Resources:
    """Pick the placement the task definition declares for this compute cell.

    Cells absent from ``placement_type_map`` get no pinned placement, leaving the launch-system to
    resolve one from the executors the cell offers. Pinning a placement a cell does not provide
    would be rejected.
    """
    if not isinstance(resources, MachineResources):
        return resources
    return resources.model_copy(
        update={"placement_type": resources.placement_type_map.get(compute_cell)}
    )


def submit_task_job(
    *,
    db_client: entitysdk.Client,
    ls_client: httpx.Client,
    config_id: UUID,
    task_definition: LaunchableTaskDefinition,
    project_context: entitysdk.ProjectContext,
    callback_url: str,
    callbacks: list[CallBack],
    extra_used: list[models.Entity] | None = None,
) -> TaskLaunchInfo:
    """Creates an activity and submits a task as a job on the launch-system.

    ``extra_used`` entities are recorded as used by the activity next to the config, so the
    activity can be found from them.
    """
    # TODO: Remove once simulations are migrated to generic configs
    if isinstance(task_definition, TaskDefinitionLegacy):
        config_type = task_definition.config_type
        config = db_client.get_entity(entity_id=config_id, entity_type=config_type)
        activity_type = task_definition.activity_type
        activity_id = db_sdk.create_activity(
            client=db_client,
            used=[config],
            activity_status=ActivityStatus.pending,
            activity_type=activity_type,
        ).id
    else:
        config_type = models.TaskConfig
        config = db_client.get_entity(entity_id=config_id, entity_type=config_type)
        activity_type = models.TaskActivity
        activity_id = db_sdk.create_generic_activity(
            client=db_client,
            used=[config, *(extra_used or [])],
            activity_status=ActivityStatus.pending,
            activity_type=task_definition.activity_type,
        ).id

    failure_callback = _generate_failure_callback(
        activity_id=activity_id,
        task_type=task_definition.task_type,
        callback_url=callback_url,
        project_context=project_context,
    )
    all_callbacks = [failure_callback, *callbacks]

    match task_definition.task_type:
        case TaskType.circuit_simulation_brian2_machine:
            executor_type = ExecutorType.single_node_job
            job_data = _brian2_job_data(
                simulation_id=config_id,
                simulation_execution_id=activity_id,
                project_id=project_context.project_id,
                virtual_lab_id=project_context.virtual_lab_id,  # ty:ignore[invalid-argument-type]
                callbacks=all_callbacks,
                task_definition=task_definition,
            )
        case TaskType.circuit_simulation_inait_machine:
            executor_type = ExecutorType.single_node_job
            job_data = _inait_job_data(
                simulation_id=config_id,
                simulation_execution_id=activity_id,
                project_id=project_context.project_id,
                virtual_lab_id=project_context.virtual_lab_id,  # ty:ignore[invalid-argument-type]
                callbacks=all_callbacks,
                task_definition=task_definition,
            )
        case TaskType.circuit_simulation_neurodamus_cluster:
            executor_type = ExecutorType.distributed_job
            job_data = _circuit_simulation_job_data(
                simulation_id=config_id,
                simulation_execution_id=activity_id,
                project_id=project_context.project_id,
                callbacks=all_callbacks,
                task_definition=task_definition,
            )
        case TaskType.emodel_optimization:
            executor_type = ExecutorType.distributed_job
            job_data = _emodel_optimization_job_data(
                config_id=config_id,
                execution_activity_id=activity_id,
                project_id=project_context.project_id,
                callbacks=all_callbacks,
                task_definition=task_definition,
            )
        case _:
            executor_type = ExecutorType.single_node_job
            job_data = _generic_job_data(
                entity_cache=True,
                config_id=config_id,
                activity_id=activity_id,
                callbacks=all_callbacks,
                task_definition=task_definition,
                project_id=project_context.project_id,
                virtual_lab_id=project_context.virtual_lab_id,  # ty:ignore[invalid-argument-type]
                output_root=settings.LAUNCH_SYSTEM_OUTPUT_DIR,
            )

    # Submit job
    try:
        response = ls_client.post(url="/job", json=job_data)
    except REQUEST_NOT_SENT_ERRORS:
        _mark_activity_error(db_client, activity_id, activity_type)
        raise
    if not response.is_success:
        _mark_activity_error(db_client, activity_id, activity_type)
        msg = f"Job submission failed!\n{json.loads(response.text)}"
        raise RuntimeError(msg)
    response_body = response.json()
    job_id = response_body["id"]
    L.info(f"Job submitted (ID {job_id})")

    db_sdk.update_activity_executor(
        client=db_client,
        activity_id=activity_id,
        activity_type=activity_type,
        execution_id=job_id,
        executor=executor_type,
    )
    return TaskLaunchInfo(
        task_type=task_definition.task_type,
        config_id=config_id,
        activity_id=activity_id,
        job_id=job_id,
    )


def _mark_activity_error(
    db_client: entitysdk.Client, activity_id: UUID, activity_type: type[models.Activity]
) -> None:
    db_sdk.update_activity_status(
        client=db_client,
        activity_id=activity_id,
        activity_type=activity_type,
        status=ActivityStatus.error,
    )


def _circuit_simulation_job_data(
    *,
    simulation_id: UUID,
    simulation_execution_id: UUID,
    project_id: UUID,
    callbacks: list[CallBack],
    task_definition: LaunchableTaskDefinition,
) -> dict:
    resources = task_definition.resources.model_dump(mode="json")
    return {
        "code": task_definition.code.model_dump(mode="json"),
        "resources": resources,
        "inputs": [
            "--simulation-id",
            str(simulation_id),
            "--simulation-execution-id",
            str(simulation_execution_id),
        ],
        "project_id": str(project_id),
        "callbacks": [c.model_dump(mode="json") for c in callbacks],
    }


def _emodel_optimization_job_data(
    *,
    config_id: UUID,
    execution_activity_id: UUID,
    project_id: UUID,
    callbacks: list[CallBack],
    task_definition: LaunchableTaskDefinition,
) -> dict:
    resources = task_definition.resources.model_dump(mode="json")
    return {
        "code": task_definition.code.model_dump(mode="json"),
        "resources": resources,
        "inputs": [
            "--config-id",
            str(config_id),
            "--execution-id",
            str(execution_activity_id),
        ],
        "project_id": str(project_id),
        "callbacks": [c.model_dump(mode="json") for c in callbacks],
    }


def _brian2_job_data(
    *,
    simulation_id: UUID,
    simulation_execution_id: UUID,
    project_id: UUID,
    virtual_lab_id: UUID,
    callbacks: list[CallBack],
    task_definition: LaunchableTaskDefinition,
) -> dict:
    resources = task_definition.resources.model_dump(mode="json")
    return {
        "code": task_definition.code.model_dump(mode="json"),
        "resources": resources,
        "inputs": [
            "sonata-simulation-task",
            f" --project-id {project_id}",
            f" --virtual-lab-id {virtual_lab_id}",
            f" --simulation-id {simulation_id}",
            f" --simulation-execution-id {simulation_execution_id}",
        ],
        "project_id": str(project_id),
        "callbacks": [c.model_dump(mode="json") for c in callbacks],
    }


def _inait_job_data(
    *,
    simulation_id: UUID,
    simulation_execution_id: UUID,
    project_id: UUID,
    virtual_lab_id: UUID,
    callbacks: list[CallBack],
    task_definition: LaunchableTaskDefinition,
) -> dict:
    resources = task_definition.resources.model_dump(mode="json")
    return {
        "code": task_definition.code.model_dump(mode="json"),
        "resources": resources,
        "inputs": [
            "sonata-simulation-task",
            f" --project-id {project_id}",
            f" --virtual-lab-id {virtual_lab_id}",
            f" --simulation-id {simulation_id}",
            f" --simulation-execution-id {simulation_execution_id}",
        ],
        "project_id": str(project_id),
        "callbacks": [c.model_dump(mode="json") for c in callbacks],
    }


def _generic_job_data(
    *,
    config_id: UUID,
    activity_id: UUID,
    project_id: UUID,
    virtual_lab_id: UUID,
    entity_cache: bool,
    output_root: str,
    callbacks: list[CallBack],
    task_definition: LaunchableTaskDefinition,
) -> dict:
    resources = task_definition.resources.model_dump(mode="json")

    if isinstance(task_definition, TaskDefinitionLegacy):
        inputs = [
            f"--task-type {task_definition.task_type}",
            f"--config_entity_type {task_definition.config_type_name}",
            f"--config_entity_id {config_id}",
            f"--entity_cache {entity_cache}",
            f"--scan_output_root {output_root}",
            f"--virtual_lab_id {virtual_lab_id}",
            f"--project_id {project_id}",
            f"--execution_activity_type {task_definition.activity_type_name}",
            f"--execution_activity_id {activity_id}",
        ]
    else:
        inputs = [
            f"--task-type {task_definition.task_type}",
            f"--config_entity_id {config_id}",
            f"--entity_cache {entity_cache}",
            f"--scan_output_root {output_root}",
            f"--virtual_lab_id {virtual_lab_id}",
            f"--project_id {project_id}",
            f"--execution_activity_id {activity_id}",
        ]

    return {
        "code": task_definition.code.model_dump(mode="json"),
        "resources": resources,
        "inputs": inputs,
        "project_id": str(project_id),
        "callbacks": [c.model_dump(mode="json") for c in callbacks],
    }


def _generate_failure_callback(
    *,
    callback_url: str,
    task_type: TaskType,
    activity_id: UUID,
    project_context: ProjectContext,
) -> CallBack:
    """Builds the callback URL for task failure notifications."""
    config = HttpRequestCallBackConfig(
        url=f"{callback_url}/failure",
        method="POST",
        params={
            "task_type": task_type,
            "activity_id": str(activity_id),
        },
        headers={
            "virtual-lab-id": str(project_context.virtual_lab_id),
            "project-id": str(project_context.project_id),
        },
    )
    return CallBack(
        event_type=CallBackEvent.job_on_failure,
        action_type=CallBackAction.http_request_with_token,
        config=config,
    )


def handle_task_failure_callback(
    *,
    activity_id: UUID,
    db_client: entitysdk.Client,
    task_definition: AnyTaskDefinition,
) -> None:
    # TODO: Remove once simulations are migrated to generic configs
    if isinstance(task_definition, TaskDefinitionLegacy):
        task_activity_type = task_definition.activity_type
    else:
        task_activity_type = models.TaskActivity

    activity = db_client.get_entity(entity_id=activity_id, entity_type=task_activity_type)

    if activity.status != ActivityStatus.done:
        db_sdk.finalize_activity(
            client=db_client,
            activity_id=activity_id,
            activity_type=task_activity_type,
            status=ActivityStatus.error,
        )

    on_failure = FAILURE_HANDLERS.get(task_definition.task_type)
    if on_failure:
        on_failure(db_client=db_client, activity=activity)


def _settle_failed_mesh_conversion(
    *, db_client: entitysdk.Client, activity: models.Activity
) -> None:
    """Leaves no mesh in draft with an OBJ when the conversion job died without cleaning up.

    The job settles the mesh itself on errors it can catch; this covers a killed container, a
    timeout and a job that never started. A mesh that another conversion is still working on is
    left to that one.
    """
    for entity in activity.used or []:
        if entity.type != EntityType.em_cell_mesh:
            continue
        if has_unfinished_conversion(db_client, entity.id):
            L.warning(f"EM cell mesh {entity.id} has another unfinished conversion; not settling")
            continue
        settle_failed_conversion(db_client, entity.id)


# Cleanup a task type needs when its job fails, after the activity is marked as error.
FAILURE_HANDLERS: dict[TaskType, Callable[..., None]] = {
    TaskType.em_cell_mesh_conversion: _settle_failed_mesh_conversion,
}


def estimate_task_resources(
    json_model: TaskLaunchSubmit,
    db_client: entitysdk.Client,
    task_definition: LaunchableTaskDefinition,
    compute_cell: str,
    accounting_parameters: AccountingParameters | None = None,
) -> Resources:
    """Estimates the machine resources for a given task."""
    match task_definition.task_type:
        case TaskType.circuit_extraction:
            resources = app.services.resource_estimation.circuit_extraction.estimate_task_resources(
                json_model=json_model,
                db_client=db_client,
                task_definition=task_definition,
                compute_cell=compute_cell,
                accounting_parameters=accounting_parameters,
            )
        case TaskType.circuit_simulation_neurodamus_cluster:
            resources = app.services.resource_estimation.circuit_simulation.estimate_task_resources(
                json_model=json_model,
                db_client=db_client,
                task_definition=task_definition,
                compute_cell=compute_cell,
            )
        case TaskType.circuit_simplification:
            resources = (
                app.services.resource_estimation.circuit_simplification.estimate_task_resources(
                    json_model=json_model,
                    db_client=db_client,
                    task_definition=task_definition,
                    compute_cell=compute_cell,
                    accounting_parameters=accounting_parameters,
                )
            )
        case TaskType.circuit_synaptic_physiology_assignment:
            resources = (
                app.services.resource_estimation.synapse_parameterization.estimate_task_resources(
                    json_model=json_model,
                    db_client=db_client,
                    task_definition=task_definition,
                    compute_cell=compute_cell,
                    accounting_parameters=accounting_parameters,
                )
            )
        case TaskType.extracellular_recording_weights_calculation:
            resources = (
                app.services.resource_estimation.extracellular_weights.estimate_task_resources(
                    json_model=json_model,
                    db_client=db_client,
                    task_definition=task_definition,
                    compute_cell=compute_cell,
                    accounting_parameters=accounting_parameters,
                )
            )
        case _:
            resources = task_definition.resources.model_copy(update={"compute_cell": compute_cell})

    return apply_placement_type(resources, compute_cell)


def select_simulation_task(
    *, db_client: entitysdk.Client, config_id: UUID, config_type: models.Entity
) -> TaskType:
    simulation = db_client.get_entity(entity_id=config_id, entity_type=config_type)  # ty:ignore[invalid-argument-type]

    simulation_config_content = db_sdk.select_asset_content(
        client=db_client,
        entity=simulation,
        selection={
            "label": AssetLabel.sonata_simulation_config,
            "content_type": ContentType.application_json,
        },
    )

    try:
        simulation_config = libsonata.SimulationConfig(simulation_config_content, ".")
    except libsonata.SonataError as e:
        raise ApiError(
            message=(
                f"Simulation {simulation.id} config format "
                f"is not supported by libsonata=={libsonata.version}."
            ),
            error_code=ApiErrorCode.INVALID_CONFIG_FORMAT,
            http_status_code=HTTPStatus.BAD_REQUEST,
            details=str(e),
        ) from e

    if simulation_config.target_simulator != libsonata.SimulatorType.UNSPECIFIED:
        target_simulator = TargetSimulator(simulation_config.target_simulator.name)
        msg = f"Using target simulator '{target_simulator}' from simulation config."
        L.info(msg)
    else:
        target_simulator = None
        L.info("`target_simulator` in unspecified in simulation config.")

    circuit = db_client.get_entity(
        entity_id=simulation.entity_id,
        entity_type=models.Circuit,
    )

    if target_simulator is None:
        target_simulator = circuit.target_simulator
        msg = f"Using target simulator '{target_simulator}' from circuit config."
        L.info(msg)

    msg = f"Circuit scale: {circuit.scale}"
    L.info(msg)

    match target_simulator:
        case TargetSimulator.Brian2:
            return TaskType.circuit_simulation_brian2_machine
        case TargetSimulator.NEST:
            return TaskType.circuit_simulation_nest_machine
        case TargetSimulator.LearningEngine:
            return TaskType.circuit_simulation_inait_machine
        case TargetSimulator.NEURON | TargetSimulator.CORENEURON:
            match circuit.scale:
                case CircuitScale.single | CircuitScale.pair | CircuitScale.small:
                    return TaskType.circuit_simulation_neurodamus_machine
                case _:
                    return TaskType.circuit_simulation_neurodamus_cluster
        case _:
            msg = f"Unsupported target simulator {target_simulator}"
            raise RuntimeError(msg)
