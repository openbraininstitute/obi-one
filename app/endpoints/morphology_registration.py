from typing import Annotated

import entitysdk
from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import Json

from app.dependencies.auth import user_verified
from app.dependencies.entitysdk import get_client
from app.dependencies.file import TempDirDep
from app.schemas.morphology_registration import MorphologyMetadata, MorphologyRegistrationResponse
from app.services import file as file_service, morphology_registration as registration_service
from obi_one.scientific.library.morphology_formats import MORPHOLOGY_EXTENSIONS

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
    metadata: Annotated[
        Json[MorphologyMetadata],
        Form(description="JSON object with the morphology metadata, see MorphologyMetadata."),
    ],
) -> MorphologyRegistrationResponse:
    upload_name = file_service.upload_base_name(file.filename)
    input_file = file_service.save_upload_file(
        upload_file=file,
        output_dir=temp_dir,
        output_stem="input",
        allowed_extensions=MORPHOLOGY_EXTENSIONS,
        force_lower_case=True,
    )
    return registration_service.register_morphology_file(
        client,
        input_file,
        morphology_name=upload_name,
        metadata=metadata,
    )
