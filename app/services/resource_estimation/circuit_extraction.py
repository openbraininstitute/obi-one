import json
import math
from http import HTTPStatus

import entitysdk
from entitysdk import models

from app.errors import ApiError, ApiErrorCode
from app.schemas.accounting import AccountingParameters
from app.schemas.task import LaunchableTaskDefinition, Resources, TaskLaunchSubmit
from obi_one.core.deserialize import deserialize_obi_object_from_json_data
from obi_one.db_sdk import db_sdk
from obi_one.scientific.library.circuit_constants import CircuitStatsLevelOfDetail
from obi_one.scientific.library.circuit_metrics import get_circuit_metrics
from obi_one.scientific.mappings_and_registry.config_task_map import (
    get_task_spec_for_task_type,
)

# From launch-system: the memory (GB) a task can have for each number of CPUs, and the disk
# space (GB) it gets by default and at most.
CPU_MEMORY_COMBINATIONS: dict[int, set[int]] = {
    1: {2, 4, 6, 8},
    2: {4, 8, 12, 16},
    4: {8, 16, 24, 30},
    8: {16, 32, 48, 60},
    16: {32, 64, 96, 120},
    32: {60, 120, 244},
}
MAX_MEMORY_GB = max(max(memory) for memory in CPU_MEMORY_COMBINATIONS.values())
DEFAULT_DISK_SPACE_LIMIT_GB = 20
EXTRA_DISK_SPACE_LIMIT_GB = 200
MAX_TIME_LIMIT_H = 24
EXTERNAL_POPULATION_PREFIX = "external_"


def get_required_cpu_memory_combo(
    mem_gb_required: float, min_cpus: int = 1, mem_gb_per_cpu: float = 0
) -> tuple[int, int]:
    """Returns the smallest CPU/memory combination with at least min_cpus CPUs.

    Its memory exceeds mem_gb_required plus mem_gb_per_cpu for each of its CPUs.
    """
    max_mem = 0
    for ncpu, mem_values in CPU_MEMORY_COMBINATIONS.items():
        if ncpu < min_cpus:
            continue
        for mem in sorted(mem_values):
            max_mem = max(max_mem, mem)
            if mem > mem_gb_required + ncpu * mem_gb_per_cpu:
                return (ncpu, mem)
    msg = (
        f"No CPU/memory combination found"
        f" (required: {mem_gb_required:.1f} GB, available: {max_mem:.1f} GB)!"
    )
    raise ValueError(msg)


def get_required_extra_storage_space(disk_space_gb_required: float) -> int | None:
    """Return the required extra storage space."""
    if disk_space_gb_required <= DEFAULT_DISK_SPACE_LIMIT_GB:
        # No extra space requires, use default
        return None
    if disk_space_gb_required <= EXTRA_DISK_SPACE_LIMIT_GB:
        # Allocate extra space
        return math.ceil(disk_space_gb_required)

    msg = (
        f"Not enough disk space"
        f" (required: {disk_space_gb_required:.1f} GB,"
        f" available: {EXTRA_DISK_SPACE_LIMIT_GB:.1f} GB)!"
    )
    raise ValueError(msg)


def estimate_extraction_resources(input_synapses: float) -> tuple[float, float]:
    """Memory (GB) and time (h) to extract a sub-circuit from a parent with input_synapses."""
    memory_gb = 1.2 * min(17, 2 + 0.04e-6 * input_synapses)
    time_h = 2 * 0.4e-9 * input_synapses
    return memory_gb, time_h


def estimate_registration_resources(output_synapses: float) -> tuple[float, float]:
    """Memory (GB) and time (h) to register a circuit with output_synapses.

    Includes its validation and the generation of additional assets.
    """
    memory_gb = 1.2 * (2 + 0.044e-6 * output_synapses)
    time_h = 2 * 10.5e-9 * output_synapses
    return memory_gb, time_h


def estimate_registration_storage_gb(output_synapses: float) -> float:
    """Disk space (GB) to register a circuit with output_synapses, including its assets."""
    return 1 + output_synapses * 3.9e-7


def estimate_task_resources(  # ruff: ignore[too-many-locals]
    json_model: TaskLaunchSubmit,
    db_client: entitysdk.Client,
    task_definition: LaunchableTaskDefinition,
    compute_cell: str,
    accounting_parameters: AccountingParameters | None = None,
) -> Resources:
    """Estimate machine resources for a circuit extraction task."""
    # Get extraction config
    config_type = models.TaskConfig
    config = db_client.get_entity(
        entity_id=json_model.config_id,
        entity_type=config_type,
    )
    config_asset_id = db_sdk.get_entity_asset_by_label(
        client=db_client,
        config=config,
        asset_label=get_task_spec_for_task_type(task_definition.task_type).asset_label,  # ty:ignore[invalid-argument-type]
    ).id
    if config_asset_id is None:
        msg = "Config asset must have an id"
        raise ValueError(msg)

    json_str = db_client.download_content(
        entity_id=json_model.config_id,
        entity_type=config_type,
        asset_id=config_asset_id,
    ).decode(encoding="utf-8")

    json_dict = json.loads(json_str)
    single_config = deserialize_obi_object_from_json_data(json_dict)

    # Get parent circuit metrics
    circuit_id = config.inputs[0].id  # ty:ignore[not-subscriptable]
    level_of_detail_nodes_dict = {"_ALL_": CircuitStatsLevelOfDetail.basic}
    level_of_detail_edges_dict = {"_ALL_": CircuitStatsLevelOfDetail.basic}
    circuit_metrics = get_circuit_metrics(
        circuit_id=str(circuit_id),
        db_client=db_client,
        level_of_detail_nodes=level_of_detail_nodes_dict,
        level_of_detail_edges=level_of_detail_edges_dict,
    )

    # Get the size of the input and the output. All non-virtual (biophysical and point) populations
    # are extracted, with their chemical and electrical synapses. Virtual populations count when
    # included, where "external_*" ones (externalized by an earlier extraction) are only kept by
    # create_external.
    do_virtual = single_config.initialize.do_virtual  # ty:ignore[unresolved-attribute]
    create_external = single_config.initialize.create_external  # ty:ignore[unresolved-attribute]
    included_virtual_names = [
        name
        for name in circuit_metrics.names_of_virtual_node_populations
        if (create_external if name.startswith(EXTERNAL_POPULATION_PREFIX) else do_virtual)
    ]
    non_virtual_names = (
        circuit_metrics.names_of_biophys_node_populations
        + circuit_metrics.names_of_point_node_populations
    )
    non_virtual_neurons = sum(
        npop.number_of_nodes  # ty:ignore[unresolved-attribute]
        for npop in circuit_metrics.biophysical_node_populations
        + circuit_metrics.point_node_populations
    )
    edge_populations = (
        circuit_metrics.chemical_edge_populations + circuit_metrics.electrical_edge_populations
    )
    non_virtual_synapses = sum(
        epop.number_of_edges  # ty:ignore[unresolved-attribute]
        for epop in edge_populations
        if epop.source_name in non_virtual_names  # ty:ignore[unresolved-attribute]
    )
    virtual_synapses = sum(
        epop.number_of_edges  # ty:ignore[unresolved-attribute]
        for epop in edge_populations
        if epop.source_name in included_virtual_names  # ty:ignore[unresolved-attribute]
    )
    input_size_synapses = non_virtual_synapses + virtual_synapses
    extracted_neurons = (
        accounting_parameters.count if accounting_parameters else non_virtual_neurons
    )
    output_fraction = extracted_neurons / non_virtual_neurons
    output_size_synapses = input_size_synapses * output_fraction

    # Extraction and registration run one after the other
    extraction_mem_gb, extraction_time_h = estimate_extraction_resources(input_size_synapses)
    registration_mem_gb, registration_time_h = estimate_registration_resources(output_size_synapses)

    # Estimate memory
    mem_gb_required = max(extraction_mem_gb, registration_mem_gb)
    hint = (
        "Extract fewer neurons, or turn off including virtual and/or creating external populations."
        if do_virtual or create_external
        else "Extract fewer neurons."
    )
    try:
        ncpu, mem_gb = get_required_cpu_memory_combo(mem_gb_required)
    except ValueError as e:
        msg = (
            f"Extracting {extracted_neurons:,} neurons needs about {mem_gb_required:.0f} GB of"
            f" memory, more than the largest machine has ({MAX_MEMORY_GB} GB). {hint}"
        )
        raise ApiError(
            message=msg,
            error_code=ApiErrorCode.RESOURCE_ESTIMATION_ERROR,
            http_status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
        ) from e

    # Estimate time limit
    time_h = math.ceil(1 + extraction_time_h + registration_time_h)
    if time_h > MAX_TIME_LIMIT_H:
        msg = (
            f"Extracting {extracted_neurons:,} neurons needs about {time_h} hours, more than the"
            f" {MAX_TIME_LIMIT_H} hours a task can run. {hint}"
        )
        raise ApiError(
            message=msg,
            error_code=ApiErrorCode.RESOURCE_ESTIMATION_ERROR,
            http_status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
        )

    # Estimate storage space based on the number of output synapses
    output_size_gb = estimate_registration_storage_gb(output_size_synapses)
    # Extra storage is requested in steps of 50 GB
    requested_gb = (
        math.ceil(output_size_gb / 50) * 50
        if output_size_gb > DEFAULT_DISK_SPACE_LIMIT_GB
        else output_size_gb
    )
    try:
        storage_gb = get_required_extra_storage_space(requested_gb)
    except ValueError as e:
        msg = (
            f"The extracted circuit would hold about {output_size_synapses:,.0f} synapses, about"
            f" {output_size_gb:.0f} GB, more than the {EXTRA_DISK_SPACE_LIMIT_GB} GB of storage"
            f" a task can have. {hint}"
        )
        raise ApiError(
            message=msg,
            error_code=ApiErrorCode.RESOURCE_ESTIMATION_ERROR,
            http_status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
        ) from e

    # Update resources
    return task_definition.resources.model_copy(
        update={
            "cores": ncpu,
            "memory": mem_gb,
            "timelimit": f"{time_h:02d}:00",
            "compute_cell": compute_cell,
            "ephemeral_storage": storage_gb,
        }
    )
