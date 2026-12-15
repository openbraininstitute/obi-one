"""Shared helpers for circuit registration and customization endpoints."""

import logging
from uuid import UUID

import entitysdk
import httpx

from app.config import settings
from app.services.resource_estimation.circuit_registration_jobs import (
    count_circuit_synapses,
    estimate_circuit_job_resources,
)
from obi_one.db_sdk.registration.circuit.launch_jobs import (
    ASSET_GENERATION_JOB_RESOURCES,
    submit_circuit_asset_generation_job,
    submit_circuit_validation_job,
)

L = logging.getLogger(__name__)


def trigger_validation_task(
    *,
    ls_client: httpx.Client,
    circuit_id: UUID,
    project_id: UUID,
    virtual_lab_id: UUID,
    compute_cell: str,
    force: bool = False,
    generate_assets_on_success: bool = True,
) -> UUID | None:
    """Submit a circuit validation job to the launch-system.

    The job uses fixed resources (``VALIDATION_JOB_RESOURCES``), which are sufficient for
    most circuits.

    Args:
        ls_client: Launch-system HTTP client.
        circuit_id: Circuit entity ID to validate.
        project_id: Project ID for the job.
        virtual_lab_id: Virtual lab ID for the job.
        compute_cell: Compute cell for the launch-system job (from the vlab).
        force: When True, validate even if the circuit is not in ``draft`` status.
        generate_assets_on_success: When True, trigger asset generation after a
            successful validation. Disable for standalone re-validation.

    Returns:
        Launch-system job ID if accepted, otherwise ``None``.
    """
    return submit_circuit_validation_job(
        ls_client=ls_client,
        circuit_id=circuit_id,
        project_id=project_id,
        virtual_lab_id=virtual_lab_id,
        api_url=settings.API_URL,
        compute_cell=compute_cell,
        obi_one_repo=settings.OBI_ONE_REPO,
        app_version=settings.APP_VERSION,
        force=force,
        generate_assets_on_success=generate_assets_on_success,
    )


def trigger_asset_generation_task(
    *,
    ls_client: httpx.Client,
    db_client: entitysdk.Client,
    circuit_id: UUID,
    project_id: UUID,
    virtual_lab_id: UUID,
    compute_cell: str,
    force: bool = False,
) -> UUID | None:
    """Submit an asset generation job to the launch-system, sized for the circuit.

    Args:
        ls_client: Launch-system HTTP client.
        db_client: Entitysdk client, used to count the circuit's synapses for the job size.
        circuit_id: Circuit entity ID to generate assets for.
        project_id: Project ID for the job.
        virtual_lab_id: Virtual lab ID for the job.
        compute_cell: Compute cell for the launch-system job (from the vlab).
        force: When True, regenerate compressed archive even if it already exists.

    Returns:
        Launch-system job ID if accepted, otherwise ``None``.
    """
    resources = estimate_circuit_job_resources(
        count_circuit_synapses(db_client, circuit_id), minimum=ASSET_GENERATION_JOB_RESOURCES
    )
    L.info("Asset generation job resources for circuit %s: %s", circuit_id, resources)
    return submit_circuit_asset_generation_job(
        ls_client=ls_client,
        circuit_id=circuit_id,
        project_id=project_id,
        virtual_lab_id=virtual_lab_id,
        compute_cell=compute_cell,
        obi_one_repo=settings.OBI_ONE_REPO,
        app_version=settings.APP_VERSION,
        force=force,
        resources=resources,
    )
