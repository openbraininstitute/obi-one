from enum import StrEnum
from http import HTTPStatus
from typing import Annotated, NoReturn

import pylmesh
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

from app.dependencies.auth import user_verified
from app.dependencies.file import TempDirDep
from app.errors import ApiErrorCode
from app.logger import L
from app.services import file as file_service

# --------------------------------------------

router = APIRouter(prefix="/declared", tags=["declared"], dependencies=[Depends(user_verified)])

# Max file size: 5 GB
MAX_FILE_SIZE = 5 * 1024 * 1024 * 1024

# Supported MESH file extensions
VALID_MESH_EXTENSIONS = {".obj", ".glb"}


class ValidationStatus(StrEnum):
    """Enumeration of possible validation outcomes."""

    SUCCESS = "success"
    FAILURE = "failure"


def _handle_empty_geometry(path: str) -> NoReturn:
    """Helper to raise ValueError for empty geometry."""
    msg = f"The file '{path}' contains no geometry or is corrupted."
    raise ValueError(msg)


def _handle_mesh_load_error(error: Exception) -> NoReturn:
    """Helper to raise ValueError for mesh loading failures."""
    msg = f"Failed to load MESH file with PyVista: {error}"
    raise ValueError(msg) from error


def validate_mesh_reader(mesh_file_path: str) -> pylmesh.Mesh:
    """Try pylmesh reader to validate the mesh file."""
    try:
        mesh = pylmesh.load_mesh(mesh_file_path)
    except (RuntimeError, ValueError, OSError) as e:
        _handle_mesh_load_error(e)
    else:
        if mesh.is_empty():
            _handle_empty_geometry(mesh_file_path)

        return mesh


class MESHValidationResponse(BaseModel):
    """Schema for the MESH file validation success response."""

    status: ValidationStatus
    message: str


# -------------------------------------------------------------------------------------------------


def validate_mesh_file(
    file: Annotated[UploadFile, File(description="MESH file to upload (.obj, .glb)")],
    temp_dir: TempDirDep,
) -> MESHValidationResponse:
    """Validates an uploaded .obj or .glb file using pylmesh."""
    mesh_file = file_service.save_upload_file(
        upload_file=file,
        output_dir=temp_dir,
        output_stem="input",
        allowed_extensions=VALID_MESH_EXTENSIONS,
        force_lower_case=True,
        max_file_size=MAX_FILE_SIZE,
    )

    try:
        validate_mesh_reader(str(mesh_file))
    except (RuntimeError, ValueError) as e:
        L.error(f"MESH validation failed: {e!s}")
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail={
                "code": ApiErrorCode.INVALID_REQUEST,
                "detail": f"MESH validation failed: {e!s}",
            },
        ) from e

    return MESHValidationResponse(
        status=ValidationStatus.SUCCESS,
        message="MESH file validation successful.",
    )


def activate_test_mesh_endpoint(router: APIRouter) -> None:
    """Define MESH file validation endpoint."""
    router.post(
        "/test-mesh-file",
        summary="Validate MESH file format for OBP.",
        description="Validates an uploaded .obj or .glb file using pylmesh.",
    )(validate_mesh_file)


def activate_declared_endpoints(router: APIRouter) -> APIRouter:
    """Activate all declared endpoints for the router."""
    activate_test_mesh_endpoint(router)
    return router


router = activate_declared_endpoints(router)
