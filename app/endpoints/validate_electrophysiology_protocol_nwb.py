import tempfile
from http import HTTPStatus
from typing import Annotated, Any
from uuid import UUID

import entitysdk.client
import numpy as np
from entitysdk.models import ElectricalCellRecording
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

from app.dependencies.auth import user_verified
from app.dependencies.entitysdk import get_client
from app.dependencies.file import TempDirDep
from app.errors import ApiErrorCode
from app.logger import L
from app.services import file as file_service

# --------------------------------------------

router = APIRouter(prefix="/declared", tags=["declared"], dependencies=[Depends(user_verified)])

# Max file size: 150 MB
MAX_FILE_SIZE = 150 * 1024 * 1024


def inspect_nwb_file_contents(nwb_file_path: str) -> dict[str, Any]:
    """Inspect an NWB file using BluePyEfe's automatic reader detection."""
    from bluepyefe.reader import inspect_nwb  # ruff: ignore[import-outside-top-level]

    return inspect_nwb(nwb_file_path)


def validate_all_nwb_readers(nwb_file_path: str) -> None:
    """Validate an NWB file using BluePyEfe's automatic reader detection."""
    inspect_nwb_file_contents(nwb_file_path)


class NWBValidationResponse(BaseModel):
    """Schema for the NWB file validation success response."""

    status: str
    message: str


class NWBInspectionResponse(BaseModel):
    """Schema for the NWB file inspection response."""

    reader: str
    protocols: list[str]
    trace_count: int
    traces: list[dict[str, Any]]
    metadata: dict[str, Any]


# -------------------------------------------------------------------------------------------------


def _make_json_compatible(value: Any) -> Any:
    """Convert NumPy-backed BluePyEfe results to JSON-compatible values."""
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {key: _make_json_compatible(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_make_json_compatible(item) for item in value]
    return value


def validate_nwb_file(
    file: Annotated[UploadFile, File(description="NWB file to upload (.nwb)")],
    temp_dir: TempDirDep,
) -> NWBValidationResponse:
    """Validates an uploaded .nwb file using registered readers."""
    nwb_file = file_service.save_upload_file(
        upload_file=file,
        output_dir=temp_dir,
        output_stem="input",
        allowed_extensions={".nwb"},
        force_lower_case=True,
        max_file_size=MAX_FILE_SIZE,
    )

    try:
        validate_all_nwb_readers(str(nwb_file))
    except RuntimeError as e:
        L.error(f"NWB validation failed: {e!s}")
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail={
                "code": ApiErrorCode.INVALID_REQUEST,
                "detail": f"NWB validation failed: {e!s}",
            },
        ) from e

    return NWBValidationResponse(
        status="success",
        message="NWB file validation successful.",
    )


def inspect_electrophysiologyrecording(
    recording_id: UUID,
    db_client: Annotated[entitysdk.client.Client, Depends(get_client)],
) -> NWBInspectionResponse:
    """Parse the NWB asset of an electrical cell recording entity."""
    recording = db_client.get_entity(
        entity_id=recording_id,
        entity_type=ElectricalCellRecording,
    )
    asset = next(
        (asset for asset in recording.assets if asset.content_type == "application/nwb"),
        None,
    )
    if asset is None:
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail={
                "code": ApiErrorCode.INVALID_REQUEST,
                "detail": (
                    f"No asset with content type 'application/nwb' found "
                    f"for recording {recording_id}."
                ),
            },
        )
    if asset.id is None:
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail={
                "code": ApiErrorCode.INVALID_REQUEST,
                "detail": "NWB asset is missing an id",
            },
        )

    content = db_client.download_content(
        entity_id=recording_id,
        entity_type=ElectricalCellRecording,
        asset_id=asset.id,
    )
    try:
        with tempfile.NamedTemporaryFile(suffix=".nwb") as temp_file:
            temp_file.write(content)
            temp_file.flush()
            result = _make_json_compatible(inspect_nwb_file_contents(temp_file.name))
        return NWBInspectionResponse(
            reader=result["reader"],
            protocols=result["protocols"],
            trace_count=len(result["traces"]),
            traces=result["traces"],
            metadata=result["metadata"],
        )
    except RuntimeError as e:
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail={
                "code": ApiErrorCode.INVALID_REQUEST,
                "detail": f"NWB inspection failed: {e!s}",
            },
        ) from e
    except OSError as e:
        raise HTTPException(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            detail={"code": "INTERNAL_ERROR", "detail": f"Internal Server Error: {e!s}"},
        ) from e


def activate_test_nwb_endpoint(router: APIRouter) -> None:
    """Define NWB file validation endpoint."""
    router.post(
        "/validate-electrophysiology-protocol-nwb-file",
        summary="Validate NWB file format for OBP.",
        description="Validates an uploaded .nwb file using registered readers.",
    )(validate_nwb_file)


def activate_inspect_nwb_endpoint(router: APIRouter) -> None:
    """Define NWB file inspection endpoint."""
    router.get(
        "/electrophysiologyrecording-inspection/{recording_id}",
        summary="Inspect electrical cell recording NWB traces and metadata.",
        description=(
            "Downloads and parses the NWB asset of an electrical cell recording entity "
            "using BluePyEfe automatic reader detection."
        ),
    )(inspect_electrophysiologyrecording)


def activate_declared_endpoints(router: APIRouter) -> APIRouter:
    """Activate all declared endpoints for the router."""
    activate_test_nwb_endpoint(router)
    activate_inspect_nwb_endpoint(router)
    return router


router = activate_declared_endpoints(router)
