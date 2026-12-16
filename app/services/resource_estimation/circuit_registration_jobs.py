"""Resource estimation for the asset-generation job of a registered circuit.

Uses the registration part of the circuit extraction model, which was benchmarked with
validation, upload and asset generation as one step, so it is on the safe side for the asset
job alone. See ``projects/benchmarks/resource_estimation_updates.md``. The validation job keeps
fixed resources, which are sufficient for most circuits.
"""

import logging
import math
from uuid import UUID

import entitysdk

from app.services.resource_estimation.circuit_extraction import (
    CPU_MEMORY_COMBINATIONS,
    DEFAULT_DISK_SPACE_LIMIT_GB,
    EXTRA_DISK_SPACE_LIMIT_GB,
    MAX_MEMORY_GB,
    MAX_TIME_LIMIT_H,
    estimate_registration_resources,
    estimate_registration_storage_gb,
    get_required_cpu_memory_combo,
)
from obi_one.db_sdk.registration.circuit.launch_jobs import (
    ASSET_GENERATION_JOB_RESOURCES,
    JobResources,
)
from obi_one.scientific.library.circuit_constants import CircuitStatsLevelOfDetail
from obi_one.scientific.library.circuit_metrics import get_circuit_metrics

L = logging.getLogger(__name__)

EXTRA_STORAGE_STEP_GB = 50


def count_circuit_synapses(db_client: entitysdk.Client, circuit_id: UUID) -> int:
    """Count all chemical and electrical synapses of a circuit, from virtual sources too.

    The circuit entity's ``number_synapses`` only counts synapses between non-virtual neurons,
    which can be a small part of the total (e.g. rCA1: 0.8G out of 9.9G).
    """
    metrics = get_circuit_metrics(
        circuit_id=str(circuit_id),
        db_client=db_client,
        level_of_detail_nodes={"_ALL_": CircuitStatsLevelOfDetail.basic},
        level_of_detail_edges={"_ALL_": CircuitStatsLevelOfDetail.basic},
    )
    return sum(
        epop.number_of_edges  # ty:ignore[unresolved-attribute]
        for epop in metrics.chemical_edge_populations + metrics.electrical_edge_populations
    )


def estimate_asset_job_resources(db_client: entitysdk.Client, circuit_id: UUID) -> JobResources:
    """Estimate the resources of the asset-generation job of a circuit.

    The job is usually started by the callback after validation, where nobody would see an
    error. If the circuit's synapses cannot be counted, for whatever reason, the job gets its
    fixed minimum resources instead of not being started at all.
    """
    try:
        number_of_synapses = count_circuit_synapses(db_client, circuit_id)
    except Exception:  # ruff: ignore[blind-except]
        L.warning(
            "Could not count the synapses of circuit %s, using the default asset job resources",
            circuit_id,
            exc_info=True,
        )
        return ASSET_GENERATION_JOB_RESOURCES
    resources = estimate_circuit_job_resources(
        number_of_synapses, minimum=ASSET_GENERATION_JOB_RESOURCES
    )
    L.info(
        "Asset generation job resources for circuit %s (%d synapses): %s",
        circuit_id,
        number_of_synapses,
        resources,
    )
    return resources


def _hours(timelimit: str) -> int:
    """Whole hours (rounded up) of a launch-system time limit given as ``HH:MM``."""
    hours, minutes = timelimit.split(":")
    return int(hours) + math.ceil(int(minutes) / 60)


def estimate_circuit_job_resources(number_of_synapses: int, minimum: JobResources) -> JobResources:
    """Estimate the machine resources of a job for a circuit with ``number_of_synapses``.

    The result never has less memory or time than ``minimum``, and its time limit is the
    estimated time plus an hour. Circuits beyond the largest machine, 24 h or the extra disk
    limit get those limits instead of being rejected: the jobs are often started from
    callbacks, where nobody would see an error.
    """
    memory_gb, time_h = estimate_registration_resources(number_of_synapses)

    if memory_gb <= minimum.memory_gb:
        cores, memory = minimum.cores, minimum.memory_gb
    elif memory_gb >= MAX_MEMORY_GB:
        cores = max(CPU_MEMORY_COMBINATIONS)
        memory = MAX_MEMORY_GB
        L.warning(
            "Circuit with %d synapses needs about %.0f GB, using the largest machine (%d GB)",
            number_of_synapses,
            memory_gb,
            MAX_MEMORY_GB,
        )
    else:
        cores, memory = get_required_cpu_memory_combo(memory_gb, min_cpus=minimum.cores)

    hours = max(math.ceil(1 + time_h), _hours(minimum.timelimit))
    if hours > MAX_TIME_LIMIT_H:
        L.warning(
            "Circuit with %d synapses needs about %d h, using the limit of %d h",
            number_of_synapses,
            hours,
            MAX_TIME_LIMIT_H,
        )
        hours = MAX_TIME_LIMIT_H

    storage_gb = estimate_registration_storage_gb(number_of_synapses)
    extra_storage_gb = None
    if storage_gb > DEFAULT_DISK_SPACE_LIMIT_GB:
        extra_storage_gb = math.ceil(storage_gb / EXTRA_STORAGE_STEP_GB) * EXTRA_STORAGE_STEP_GB
        if extra_storage_gb > EXTRA_DISK_SPACE_LIMIT_GB:
            L.warning(
                "Circuit with %d synapses needs about %.0f GB of disk, using the limit of %d GB",
                number_of_synapses,
                storage_gb,
                EXTRA_DISK_SPACE_LIMIT_GB,
            )
            extra_storage_gb = EXTRA_DISK_SPACE_LIMIT_GB

    return JobResources(
        cores=cores,
        memory_gb=memory,
        timelimit=f"{hours:02d}:00",
        extra_storage_gb=extra_storage_gb,
    )
