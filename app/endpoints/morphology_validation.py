from typing import Annotated

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import FileResponse

from app.dependencies.auth import user_verified
from app.dependencies.file import TempDirDep
from app.services import file as file_service, morphology as morphology_service
from app.services.morphology import (
    DEFAULT_SINGLE_POINT_SOMA_BY_EXT,
)
from obi_one.scientific.library.morphology_formats import MORPHOLOGY_EXTENSIONS

router = APIRouter(prefix="/declared", tags=["declared"], dependencies=[Depends(user_verified)])


@router.post(
    "/test-neuron-file",
    summary="Validate a morphology and return the conversion to other formats.",
    description=(
        "Validate a morphology in a supported format (.swc, .h5, or .asc), "
        "and return a zip file containing the morphology converted to the other formats. "
        "If validation fails, diagnostic errors are included in the response."
    ),
)
def validate_neuron_file(
    file: Annotated[UploadFile, File(description="Neuron file to upload (.swc, .h5, or .asc)")],
    temp_dir: TempDirDep,
    *,
    single_point_soma: Annotated[bool, Query(description="Convert soma to single point")] = False,
) -> FileResponse:
    upload_name = file_service.upload_base_name(file.filename)
    input_morphology = file_service.save_upload_file(
        upload_file=file,
        output_dir=temp_dir,
        output_stem="input",
        allowed_extensions=MORPHOLOGY_EXTENSIONS,
        force_lower_case=True,
    )

    if single_point_soma:
        single_point_soma_by_ext = dict.fromkeys(DEFAULT_SINGLE_POINT_SOMA_BY_EXT, True)
    else:
        single_point_soma_by_ext = DEFAULT_SINGLE_POINT_SOMA_BY_EXT

    # Server-side failures during conversion (OSError, e.g. a full disk) are not file errors:
    # they propagate to the application catch-all and become a structured 500 (507).
    with morphology_service.file_errors_as_invalid_request(
        uploaded_as=(input_morphology, upload_name)
    ):
        morphology_service.load_morphio_morphology(input_morphology, raise_warnings=True)
        morphology_service.validate_soma_diameter(file_path=input_morphology)
        morphology = morphology_service.convert_morphology(
            input_file=input_morphology,
            output_dir=input_morphology.parent,
            single_point_soma_by_ext=single_point_soma_by_ext,
        )

    zip_file = temp_dir / "morph_archive.zip"
    file_service.create_zip_file(
        input_files=morphology.values(), output_file=zip_file, delete_input=True
    )

    return FileResponse(
        path=zip_file,
        filename=zip_file.name,
        media_type="application/zip",
    )
