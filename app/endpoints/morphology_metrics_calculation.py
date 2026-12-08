from pathlib import PureWindowsPath
from typing import Annotated, cast

import entitysdk
from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import Json

from app.dependencies.auth import user_verified
from app.dependencies.entitysdk import get_client
from app.dependencies.file import TempDirDep
from app.schemas.morphology_registration import MorphologyMetadata, MorphologyRegistrationResponse
from app.services import file as file_service, morphology_registration as registration_service
from app.services.morphology import ALLOWED_EXTENSIONS

router = APIRouter(prefix="/declared", tags=["declared"], dependencies=[Depends(user_verified)])


@router.post(
    "/register-morphology-with-calculated-metrics",
    summary="Calculate morphology metrics and register entities.",
    description=(
        "Performs analysis on a neuron file (.swc, .h5, or .asc) and registers the entity, "
        "assets, and measurements."
    ),
)
def morphology_metrics_calculation(
    file: Annotated[UploadFile, File(description="Neuron file to upload (.swc, .h5, or .asc)")],
    client: Annotated[entitysdk.client.Client, Depends(get_client)],
    temp_dir: TempDirDep,
    metadata: Annotated[Json[MorphologyMetadata], Form()] = "{}",  # ty: ignore[invalid-parameter-default]
) -> MorphologyRegistrationResponse:
    input_file = file_service.save_upload_file(
        upload_file=file,
        output_dir=temp_dir,
        output_stem="input",
        allowed_extensions=ALLOWED_EXTENSIONS,
        force_lower_case=True,
    )
    return registration_service.register_morphology_file(
        client,
        input_file,
        # save_upload_file rejects an upload without a file name. Only the base name is kept,
        # whether the client sent a POSIX or a Windows path.
        morphology_name=PureWindowsPath(cast("str", file.filename)).name,
        metadata=metadata,
    )
