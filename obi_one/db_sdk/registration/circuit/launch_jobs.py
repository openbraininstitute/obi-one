"""Launch-system job submission for circuit validation and asset generation."""

import logging
from dataclasses import dataclass
from uuid import UUID

import httpx

from obi_one.utils.versions import release_tag_ref

L = logging.getLogger(__name__)

DEFAULT_OBI_ONE_REPO = "https://github.com/openbraininstitute/obi-one.git"
VALIDATION_LAUNCH_PATH = "launch_scripts/launch_circuit_validation"
ASSET_GENERATION_LAUNCH_PATH = "launch_scripts/launch_circuit_asset_generation"
VALIDATION_IMAGE_TYPE = "python_3_12_openmpi5_neuron9_neurodamus"


@dataclass(frozen=True)
class JobResources:
    """Machine resources of a launch-system job."""

    cores: int
    memory_gb: int
    timelimit: str  # "HH:MM"
    extra_storage_gb: int | None = None  # None keeps the default disk space

    def to_payload(self, compute_cell: str) -> dict:
        """The ``resources`` entry of a launch-system job."""
        payload: dict = {
            "type": "machine",
            "cores": self.cores,
            "memory": self.memory_gb,
            "timelimit": self.timelimit,
            "compute_cell": compute_cell,
        }
        if self.extra_storage_gb is not None:
            payload["ephemeral_storage"] = self.extra_storage_gb
        return payload


# Allocations used when no estimate is given, and the minimum of an estimate
VALIDATION_JOB_RESOURCES = JobResources(cores=1, memory_gb=8, timelimit="00:30")
# Launch-system valid combo for 16GB is 2 cores (1 core allows only ≤8GB).
ASSET_GENERATION_JOB_RESOURCES = JobResources(cores=2, memory_gb=16, timelimit="01:00")


def submit_circuit_validation_job(
    *,
    ls_client: httpx.Client,
    circuit_id: UUID,
    project_id: UUID,
    virtual_lab_id: UUID,
    api_url: str,
    compute_cell: str,
    obi_one_repo: str = DEFAULT_OBI_ONE_REPO,
    app_version: str | None = None,
    force: bool = False,
    generate_assets_on_success: bool = True,
    resources: JobResources = VALIDATION_JOB_RESOURCES,
) -> UUID | None:
    """Submit a circuit validation job to the launch-system.

    The job runs on ``python_3_12_openmpi5_neuron9_neurodamus``, stages the
    circuit, compiles MOD files, runs snap validation, and updates lifecycle
    status. When ``generate_assets_on_success`` is True, a successful run
    callbacks to the generate-assets HTTP endpoint.

    Args:
        ls_client: Launch-system HTTP client (authenticated).
        circuit_id: Circuit entity ID to validate.
        project_id: Project ID for the job.
        virtual_lab_id: Virtual lab ID for the job.
        api_url: Base URL of the obi-one API, already including the ``/api/obi-one``
            path prefix (e.g. ``https://staging.cell-a.openbraininstitute.org/api/obi-one``);
            used to build the generate-assets callback URL.
        compute_cell: Compute cell for the launch-system job (from the vlab).
        obi_one_repo: Git repository URL for the launch script checkout.
        app_version: App version used to form ``tag:<version>``; defaults to ``0.0.0``.
        force: When True, validate even if the circuit is not in ``draft`` status.
        generate_assets_on_success: When True, trigger asset generation after a
            successful validation. Disable for standalone re-validation.
        resources: Machine resources of the job.

    Returns:
        Launch-system job ID if the job was accepted, otherwise ``None``.
        The job ID can be used with ``GET /declared/task/{job_id}`` and
        ``GET /declared/task/{job_id}/stream`` to inspect status and logs.
    """
    callbacks = []
    if generate_assets_on_success:
        callbacks.append(
            {
                "action_type": "http_request_with_token",
                "event_type": "job_on_success",
                "config": {
                    "url": (f"{api_url}/declared/circuit/{circuit_id}/generate-assets"),
                    "method": "POST",
                    "headers": {
                        "virtual-lab-id": str(virtual_lab_id),
                        "project-id": str(project_id),
                    },
                },
            }
        )
    job_data = {
        "code": {
            "type": "python_repository",
            "location": obi_one_repo,
            "ref": release_tag_ref(app_version),
            "path": f"{VALIDATION_LAUNCH_PATH}/main.py",
            "dependencies": f"{VALIDATION_LAUNCH_PATH}/dependencies/bluecellulab.txt",
        },
        "resources": resources.to_payload(compute_cell) | {"image_type": VALIDATION_IMAGE_TYPE},
        "inputs": [
            f"--circuit_id {circuit_id}",
            f"--virtual_lab_id {virtual_lab_id}",
            f"--project_id {project_id}",
            f"--force {str(force).lower()}",
        ],
        "project_id": str(project_id),
        "callbacks": callbacks,
    }

    response = ls_client.post(url="/job", json=job_data)
    if response.is_success:
        job_id = UUID(response.json()["id"])
        L.info("Validation task submitted for circuit %s (job_id=%s)", circuit_id, job_id)
        return job_id

    L.warning("Failed to submit validation task for circuit %s: %s", circuit_id, response.text)
    return None


def submit_circuit_asset_generation_job(
    *,
    ls_client: httpx.Client,
    circuit_id: UUID,
    project_id: UUID,
    virtual_lab_id: UUID,
    compute_cell: str,
    obi_one_repo: str = DEFAULT_OBI_ONE_REPO,
    app_version: str | None = None,
    force: bool = False,
    resources: JobResources = ASSET_GENERATION_JOB_RESOURCES,
) -> UUID | None:
    """Submit a circuit asset-generation job to the launch-system.

    Stages the circuit and generates the compressed SONATA circuit, connectivity
    matrices and plots, and the overview image (skipped if the user already uploaded one
    at registration time). A sim-designer image is never generated.

    Args:
        ls_client: Launch-system HTTP client (authenticated).
        circuit_id: Circuit entity ID to generate assets for.
        project_id: Project ID for the job.
        virtual_lab_id: Virtual lab ID for the job.
        compute_cell: Compute cell for the launch-system job (from the vlab).
        obi_one_repo: Git repository URL for the launch script checkout.
        app_version: App version used to form ``tag:<version>``; defaults to ``0.0.0``.
        force: When True, regenerate compressed archive even if it already exists.
        resources: Machine resources of the job.

    Returns:
        Launch-system job ID if the job was accepted, otherwise ``None``.
        The job ID can be used with ``GET /declared/task/{job_id}`` and
        ``GET /declared/task/{job_id}/stream`` to inspect status and logs.
    """
    job_data = {
        "code": {
            "type": "python_repository",
            "location": obi_one_repo,
            "ref": release_tag_ref(app_version),
            "path": f"{ASSET_GENERATION_LAUNCH_PATH}/main.py",
            "dependencies": f"{ASSET_GENERATION_LAUNCH_PATH}/dependencies/default.txt",
        },
        "resources": resources.to_payload(compute_cell),
        "inputs": [
            f"--circuit_id {circuit_id}",
            f"--virtual_lab_id {virtual_lab_id}",
            f"--project_id {project_id}",
            f"--force {str(force).lower()}",
        ],
        "project_id": str(project_id),
        "callbacks": [],
    }

    response = ls_client.post(url="/job", json=job_data)
    if response.is_success:
        job_id = UUID(response.json()["id"])
        L.info("Asset generation task submitted for circuit %s (job_id=%s)", circuit_id, job_id)
        return job_id

    L.warning(
        "Failed to submit asset generation task for circuit %s: %s", circuit_id, response.text
    )
    return None
