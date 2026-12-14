"""Circuit customization endpoint."""

import json
import logging
import tempfile
from pathlib import Path
from typing import Annotated
from uuid import UUID

import entitysdk.client
import entitysdk.exception
from entitysdk import models
from entitysdk.types import DerivationType
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from app.dependencies.auth import user_verified
from app.dependencies.compute_cell import ComputeCellDep
from app.dependencies.entitysdk import get_client
from app.dependencies.launch_system import LaunchSystemClientDep
from app.endpoints.circuit_helpers import trigger_validation_task
from obi_one.db_sdk.registration.circuit import register_circuit
from obi_one.utils.circuit_customization.staging import stage_customized_circuit
from obi_one.utils.circuit_customization.validation import (
    ParentCircuitNotActiveError,
    check_parent_circuit,
    validate_overrides,
)

L = logging.getLogger(__name__)

router = APIRouter(prefix="/declared", tags=["declared"], dependencies=[Depends(user_verified)])


class CircuitCustomizationResponse(BaseModel):
    """Response for circuit customization."""

    circuit_id: UUID
    status: str
    message: str
    job_id: UUID | None = None


def _safe_upload_name(filename: str | None) -> str:
    """Return the basename of an upload filename, discarding any path components."""
    if not filename:
        msg = "Uploaded file must have a filename"
        raise ValueError(msg)
    return Path(filename).name


def _save_upload(upload: UploadFile, target_dir: Path) -> Path:
    """Save a single uploaded file into target_dir using only its basename."""
    dest = target_dir / _safe_upload_name(upload.filename)
    dest.write_bytes(upload.file.read())
    return dest


def _save_uploads(files: list[UploadFile], target_dir: Path) -> list[Path]:
    """Save uploaded files to a directory and return their paths."""
    return [_save_upload(f, target_dir) for f in files]


def _stage_and_register(  # ruff: ignore[too-many-arguments]
    *,
    db_client: entitysdk.client.Client,
    parent: models.Circuit,
    brain_region: models.BrainRegion,
    subject: models.Subject,
    name: str,
    description: str,
    tmp: Path,
    edge_paths: list[Path],
    hoc_paths: list[Path],
    mod_paths: list[Path],
    node_paths: list[Path],
    node_sets_path: Path | None,
    cfg_path: Path | None,
    pop_map: dict[str, str],
) -> models.Circuit:
    """Stage the parent circuit with the overrides applied, then register the merged circuit.

    Registration itself is delegated to ``register_circuit``, which computes metadata,
    creates the entity and its derivation from the parent, and registers the SONATA
    folder plus visualization assets. The compressed archive is left to the
    post-validation asset job: the staged folder is a tree of symlinks into the parent's
    storage, so compressing it here would archive links rather than data.
    """
    staged_dir = tmp / "staged"
    staged_dir.mkdir()

    try:
        merged_config = stage_customized_circuit(
            db_client,
            parent=parent,
            output_dir=staged_dir,
            edge_overrides=edge_paths or None,
            emodel_overrides=hoc_paths or None,
            emodel_population_map=pop_map or None,
            mechanism_overrides=mod_paths or None,
            node_overrides=node_paths or None,
            node_sets_override=node_sets_path,
            circuit_config_override=cfg_path,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    try:
        registered = register_circuit(
            client=db_client,
            circuit_path=merged_config,
            name=name,
            description=description,
            build_category=parent.build_category,
            brain_region=brain_region,
            subject=subject,
            target_simulator=parent.target_simulator,
            license=parent.license,
            parent=parent,
            derivation_type=DerivationType.circuit_customization,
            skip_validation=True,
            lifecycle_status="draft",
            include_compressed=False,
        )
    except (OSError, ValueError, RuntimeError) as e:
        raise HTTPException(
            status_code=422, detail=f"Failed to register customized circuit: {e}"
        ) from e
    except entitysdk.exception.EntitySDKError as e:
        raise HTTPException(status_code=500, detail=f"Failed to register circuit: {e}") from e

    if registered is None:
        raise HTTPException(status_code=500, detail="Circuit registration returned no entity")
    return registered


def _parse_population_manifest(manifest_json: str | None) -> dict[str, str]:
    """Parse and validate the optional emodel population manifest JSON."""
    if not manifest_json:
        return {}
    try:
        pop_map = json.loads(manifest_json)
        if not isinstance(pop_map, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in pop_map.items()
        ):
            msg = "must be a JSON object with string keys and values"
            raise ValueError(msg)  # ruff: ignore[raise-within-try]
    except (json.JSONDecodeError, ValueError) as e:
        raise HTTPException(
            status_code=422,
            detail=f"emodel_population_manifest: invalid JSON: {e}",
        ) from e
    return pop_map


@router.post(
    "/circuit/customize",
    summary="Create a customized circuit from a parent circuit",
    description=(
        "Upload overrides (edges, emodels, mechanisms, nodes, node_sets, circuit_config) to create"
        " a new customized circuit entity derived from the parent. The circuit is created"
        " with status 'draft' and transitions to 'active' after async validation passes."
        "\n\nWhen uploading nodes or edges alongside a circuit_config override, every uploaded"
        " file must be referenced in the config's networks section."
        "\n\nA node_sets upload replaces the file the circuit config references when it carries"
        " the same name, and is otherwise added with the config repointed at it. Alongside a"
        " circuit_config override, that config is authoritative and must reference the upload."
        "\n\nHOC files are placed into the model directory of a biophysical population."
        " Supply emodel_population_manifest as a JSON object mapping filename → population"
        " name, unless the biophysical populations share a single model directory."
        "\n\nLimitation: the infrastructure layer rejects any single uploaded file larger than"
        " 2 GB, so each uploaded file must stay below that size. For larger files, use the SDK"
        " function"
        " obi_one.db_sdk.registration.circuit.customize.customize_circuit_with_remote_validation,"
        " which runs the same checks in the calling process and the same remote validation."
    ),
)
def customize_circuit_endpoint(  # ruff: ignore[too-many-arguments, too-many-positional-arguments]
    db_client: Annotated[entitysdk.client.Client, Depends(get_client)],
    ls_client: LaunchSystemClientDep,
    compute_cell: ComputeCellDep,
    parent_circuit_id: Annotated[UUID, Form(...)],
    name: Annotated[str, Form(...)],
    description: Annotated[str, Form()] = "",
    edges_files: Annotated[
        list[UploadFile] | None, File(description="Edge population H5 files")
    ] = None,
    emodel_files: Annotated[list[UploadFile] | None, File(description="HOC e-model files")] = None,
    emodel_population_manifest: Annotated[
        str | None,
        Form(
            description=(
                "JSON object mapping HOC filename → population name for per-population"
                ' placement, e.g. \'{"MyCell.hoc": "my_population"}\''
            )
        ),
    ] = None,
    mechanism_files: Annotated[
        list[UploadFile] | None, File(description="MOD mechanism files")
    ] = None,
    node_files: Annotated[
        list[UploadFile] | None, File(description="Node population H5 files")
    ] = None,
    node_sets_file: Annotated[
        UploadFile | None, File(description="SONATA nodeset JSON file")
    ] = None,
    circuit_config_file: Annotated[
        UploadFile | None, File(description="circuit_config.json override")
    ] = None,
) -> CircuitCustomizationResponse:
    """Create a customized circuit from a parent circuit with overrides."""
    has_overrides = any(
        [
            edges_files,
            emodel_files,
            mechanism_files,
            node_files,
            node_sets_file,
            circuit_config_file,
        ]
    )
    if not has_overrides:
        raise HTTPException(status_code=422, detail="At least one override file must be provided.")

    pop_map = _parse_population_manifest(emodel_population_manifest)

    # 1. Fetch parent circuit
    try:
        parent = db_client.get_entity(entity_id=parent_circuit_id, entity_type=models.Circuit)
    except entitysdk.exception.EntitySDKError as e:
        raise HTTPException(
            status_code=404, detail=f"Parent circuit {parent_circuit_id} not found: {e}"
        ) from e

    try:
        brain_region, subject = check_parent_circuit(parent)
    except ParentCircuitNotActiveError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    # 2. Save uploads and run Layer 1 validations
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir)

        cfg_path = _save_upload(circuit_config_file, tmp) if circuit_config_file else None
        edge_paths = _save_uploads(edges_files or [], tmp)
        hoc_paths = _save_uploads(emodel_files or [], tmp)
        mod_paths = _save_uploads(mechanism_files or [], tmp)
        node_paths = _save_uploads(node_files or [], tmp)
        node_sets_path = _save_upload(node_sets_file, tmp) if node_sets_file else None

        errors = validate_overrides(
            db_client,
            parent,
            edge_overrides=edge_paths,
            emodel_overrides=hoc_paths,
            mechanism_overrides=mod_paths,
            node_overrides=node_paths,
            node_sets_override=node_sets_path,
        )
        if errors:
            raise HTTPException(status_code=422, detail={"validation_errors": errors})

        # 3. Stage, override, and register
        registered = _stage_and_register(
            db_client=db_client,
            parent=parent,
            brain_region=brain_region,
            subject=subject,
            name=name,
            description=description,
            tmp=tmp,
            edge_paths=edge_paths,
            hoc_paths=hoc_paths,
            mod_paths=mod_paths,
            node_paths=node_paths,
            node_sets_path=node_sets_path,
            cfg_path=cfg_path,
            pop_map=pop_map,
        )

    # 4. Trigger async validation task via launch-system
    job_id = trigger_validation_task(
        ls_client=ls_client,
        circuit_id=registered.id,
        project_id=db_client.project_context.project_id,  # ty:ignore[unresolved-attribute]
        virtual_lab_id=db_client.project_context.virtual_lab_id,  # ty:ignore[unresolved-attribute, invalid-argument-type]
        compute_cell=compute_cell,
    )

    L.info(
        "Customized circuit '%s' created: %s (parent: %s, job_id=%s)",
        name,
        registered.id,
        parent_circuit_id,
        job_id,
    )

    return CircuitCustomizationResponse(
        circuit_id=registered.id,
        status="draft",
        message=f"Circuit created from parent {parent_circuit_id}. Validation pending.",
        job_id=job_id,
    )
