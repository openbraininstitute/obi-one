import json
import logging
import pathlib
import tempfile
import traceback
from contextlib import ExitStack, suppress
from http import HTTPStatus
from pathlib import Path
from typing import Annotated, Final, Self
from uuid import UUID

import entitysdk
from entitysdk import Client
from entitysdk.exception import EntitySDKError
from entitysdk.models import (
    BrainLocation,
    BrainRegion,
    CellMorphology,
    CellMorphologyProtocol,
    License,
    Subject,
)
from entitysdk.models.core import Identifiable
from entitysdk.types import EntityLifecycleStatus, RepairPipelineType
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from app.dependencies.auth import user_verified
from app.dependencies.entitysdk import get_client
from app.services.morphology import (
    DEFAULT_SINGLE_POINT_SOMA_BY_EXT,
    MorphologyFileError,
    MorphologyFiles,
    convert_morphology,
    load_morphio_morphology,
    run_morphology_analysis,
)
from obi_one.db_sdk.registration.morphology import (
    register_morphometrics,
    upload_morphology_content,
    upload_morphology_file,
)
from obi_one.db_sdk.registration.morphology.register import register_morphology

L = logging.getLogger(__name__)


class ApiErrorCode:
    BAD_REQUEST = "BAD_REQUEST"
    ENTITYSDK_API_FAILURE = "ENTITYSDK_API_FAILURE"


ALLOWED_EXTENSIONS: Final[set[str]] = {".swc", ".h5", ".asc"}
ALLOWED_EXT_STR: Final[str] = ", ".join(ALLOWED_EXTENSIONS)

BRAIN_LOCATION_MIN_DIMENSIONS: Final[int] = 3


router = APIRouter(prefix="/declared", tags=["declared"], dependencies=[Depends(user_verified)])


class MorphologyRegistrationResponse(BaseModel):
    entity_id: str
    measurement_entity_id: str | None
    morphology_name: str
    lifecycle_status: EntityLifecycleStatus
    validation_error: str | None


def _handle_empty_file(file: UploadFile) -> None:
    raise HTTPException(
        status_code=HTTPStatus.BAD_REQUEST,
        detail={
            "code": ApiErrorCode.BAD_REQUEST,
            "detail": f"Uploaded file '{file.filename}' is empty",
        },
    )


def _validate_file_extension(filename: str | None) -> str:
    if not filename:
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail={
                "code": ApiErrorCode.BAD_REQUEST,
                "detail": f"File name is missing. Must be one of {ALLOWED_EXT_STR}",
            },
        )

    file_extension = pathlib.Path(filename).suffix.lower()

    if file_extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail={
                "code": ApiErrorCode.BAD_REQUEST,
                "detail": (
                    f"Invalid file extension '{file_extension}'. Must be one of {ALLOWED_EXT_STR}"
                ),
            },
        )
    return file_extension


def _get_h5_analysis_path(
    original_file_path: str,
    file_extension: str,
    converted_files: MorphologyFiles,
) -> str:
    if file_extension == ".h5":
        return original_file_path

    if converted_files.hdf5 and converted_files.hdf5.exists():
        return str(converted_files.hdf5)

    return original_file_path


class MorphologyMetadata(BaseModel):
    name: str | None = None
    description: str | None = None
    license_id: str | None = None
    subject_id: str | None = None
    species_id: str | None = None
    strain_id: str | None = None
    brain_region_id: str | None = None
    repair_pipeline_state: RepairPipelineType | None = None
    cell_morphology_protocol_id: str | None = None
    brain_location: list[float] | None = None
    authorized_public: bool = False
    published_in: str | None = None
    single_point_soma_by_ext: dict[str, bool] | None = None
    store_if_invalid: bool = False


class MorphologyEntityPayload(BaseModel):
    """The CellMorphology fields to register, built from the request metadata."""

    name: str
    description: str = ""
    authorized_public: bool = False
    brain_location: list[float] | None = None
    subject_id: str | None = None
    brain_region_id: str | None = None
    license_id: str | None = None
    cell_morphology_protocol_id: str | None = None
    repair_pipeline_state: RepairPipelineType | None = None
    published_in: str | None = None

    @classmethod
    def from_metadata(cls, metadata: MorphologyMetadata, original_filename: str) -> Self:
        """Build the payload, naming the morphology after the file unless a name was given."""
        fields = metadata.model_dump(exclude_none=True, include=set(cls.model_fields))
        if fields.get("name") in {None, "test"}:
            fields["name"] = f"Morphology: {pathlib.Path(original_filename).stem}"
        return cls(**fields)


async def _parse_file_and_metadata(
    file: UploadFile, metadata_str: str
) -> tuple[str, str, bytes, MorphologyMetadata]:
    morphology_name = file.filename
    file_extension = _validate_file_extension(morphology_name)
    if morphology_name is None:
        msg = "filename must not be None"
        raise AssertionError(msg)
    content = await file.read()

    if not content:
        _handle_empty_file(file)

    try:
        metadata_dict = json.loads(metadata_str) if metadata_str != "{}" else {}
        metadata_obj = MorphologyMetadata(**metadata_dict)
    except (json.JSONDecodeError, ValueError) as e:
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail={"code": "INVALID_METADATA", "detail": f"Invalid metadata: {e}"},
        ) from e

    return morphology_name, file_extension, content, metadata_obj


def _raise_entitysdk_failure(operation: str, error: EntitySDKError) -> None:
    raise HTTPException(
        status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
        detail={
            "code": ApiErrorCode.ENTITYSDK_API_FAILURE,
            "detail": f"Entity {operation} failed: {error}",
        },
    ) from error


def _to_brain_location(position: object) -> BrainLocation | None:
    """Convert an [x, y, z] position to a BrainLocation, ignoring unusable values."""
    if not isinstance(position, list) or len(position) < BRAIN_LOCATION_MIN_DIMENSIONS:
        return None
    with suppress(TypeError, ValueError):
        return BrainLocation(x=float(position[0]), y=float(position[1]), z=float(position[2]))
    return None


def _get_entity[T: Identifiable](
    client: Client, entity_class: type[T], entity_id: str | None
) -> T | None:
    if entity_id is None:
        return None
    return client.search_entity(entity_type=entity_class, query={"id": entity_id}).one_or_none()


def _register_morphology(
    client: Client,
    payload: MorphologyEntityPayload,
    *,
    lifecycle_status: EntityLifecycleStatus = EntityLifecycleStatus.active,
) -> CellMorphology:
    return register_morphology(
        client,
        name=payload.name,
        description=payload.description,
        authorized_public=payload.authorized_public,
        brain_location=_to_brain_location(payload.brain_location),
        cell_morphology_protocol=_get_entity(
            client, CellMorphologyProtocol, payload.cell_morphology_protocol_id
        ),
        subject=_get_entity(client, Subject, payload.subject_id),
        brain_region=_get_entity(client, BrainRegion, payload.brain_region_id),
        license=_get_entity(client, License, payload.license_id),
        repair_pipeline_state=payload.repair_pipeline_state,
        published_in=payload.published_in,
        lifecycle_status=lifecycle_status,
    )


def _upload_converted_morphology_assets(
    client: Client,
    entity_uuid: UUID,
    converted_files: MorphologyFiles,
) -> None:
    """Upload every converted morphology variant (.swc, .h5, .asc) that exists.

    The .asc variant is required by the simulator (bluecellulab), so it must be
    registered alongside the .swc and .h5 variants.
    """
    for file_path in (converted_files.swc, converted_files.hdf5, converted_files.asc):
        if file_path and file_path.exists():
            upload_morphology_file(client, entity_uuid, file_path)


def _register_disqualified_morphology(
    client: Client,
    morphology_name: str,
    content: bytes,
    entity_payload: MorphologyEntityPayload,
    validation_error: str,
) -> MorphologyRegistrationResponse:
    """Register a morphology that failed validation, keeping the original upload.

    Applies when the file cannot be parsed or cannot be converted. Conversion and morphometrics
    are skipped, since neither can run on a file that could not be processed.
    """
    L.warning(
        "Morphology '%s' failed validation, registering as disqualified: %s",
        morphology_name,
        validation_error,
    )
    data = _register_morphology(
        client, entity_payload, lifecycle_status=EntityLifecycleStatus.disqualified
    )
    entity_uuid = UUID(str(data.id))
    try:
        upload_morphology_content(client, entity_uuid, morphology_name, content)
    except EntitySDKError as err:
        # An entity with no file is unusable, so roll the registration back.
        orphan_id = None
        try:
            client.delete_entity(entity_id=entity_uuid, entity_type=CellMorphology)
        except EntitySDKError:
            L.exception("Could not remove morphology %s after a failed upload", entity_uuid)
            orphan_id = str(entity_uuid)

        raise HTTPException(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            detail={
                "code": ApiErrorCode.ENTITYSDK_API_FAILURE,
                "detail": f"Could not attach the original file to the morphology: {err}",
                "entity_id": orphan_id,
            },
        ) from err

    return MorphologyRegistrationResponse(
        entity_id=str(entity_uuid),
        measurement_entity_id=None,
        morphology_name=morphology_name,
        lifecycle_status=EntityLifecycleStatus.disqualified,
        validation_error=validation_error,
    )


async def _run_pipeline(
    client: Client,
    morphology_name: str,
    file_extension: str,
    content: bytes,
    entity_payload: MorphologyEntityPayload,
    single_point_soma_by_ext: dict[str, bool],
    *,
    store_if_invalid: bool = False,
) -> MorphologyRegistrationResponse:
    with ExitStack() as stack:
        temp_file_obj = stack.enter_context(
            tempfile.NamedTemporaryFile(delete=False, suffix=file_extension)
        )
        temp_file_path = temp_file_obj.name
        temp_file_obj.write(content)
        temp_file_obj.close()
        stack.callback(pathlib.Path(temp_file_path).unlink, missing_ok=True)

        # Registered before conversion: it raises mid-loop, so partial output needs cleanup too.
        output_stem = Path(morphology_name).stem
        output_dir = pathlib.Path(temp_file_path).parent
        for ext in ALLOWED_EXTENSIONS:
            stack.callback((output_dir / f"{output_stem}{ext}").unlink, missing_ok=True)

        try:
            await run_in_threadpool(
                load_morphio_morphology,
                file_path=pathlib.Path(temp_file_path),
                raise_warnings=False,
            )
            converted_files: MorphologyFiles = await run_in_threadpool(
                convert_morphology,
                input_file=pathlib.Path(temp_file_path),
                output_dir=output_dir,
                output_stem=output_stem,
                single_point_soma_by_ext=single_point_soma_by_ext,
            )
        except MorphologyFileError as err:
            # The file cannot be parsed or converted. With the opt-in, keep it as disqualified;
            # otherwise reject it as a validation error. Server-side failures (OSError, e.g. a
            # full disk) are not caught here and fall through to the 500 handler below.
            if not store_if_invalid:
                raise HTTPException(
                    status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
                    detail={"code": "INVALID_REQUEST", "detail": str(err)},
                ) from err
            return _register_disqualified_morphology(
                client=client,
                morphology_name=morphology_name,
                content=content,
                entity_payload=entity_payload,
                validation_error=str(err),
            )

        analysis_path = _get_h5_analysis_path(
            original_file_path=temp_file_path,
            file_extension=file_extension,
            converted_files=converted_files,
        )
        measurement_list = run_morphology_analysis(analysis_path)

        data = _register_morphology(client, entity_payload)
        entity_uuid = UUID(str(data.id))
        try:
            upload_morphology_content(client, entity_uuid, morphology_name, content)
            _upload_converted_morphology_assets(client, entity_uuid, converted_files)
        except EntitySDKError as err:
            _raise_entitysdk_failure("registration", err)
        try:
            measurement_annotation = register_morphometrics(client, entity_uuid, measurement_list)
        except EntitySDKError as err:
            _raise_entitysdk_failure("registration", err)

        return MorphologyRegistrationResponse(
            entity_id=str(entity_uuid),
            measurement_entity_id=str(measurement_annotation.id),
            morphology_name=morphology_name,
            lifecycle_status=EntityLifecycleStatus.active,
            validation_error=None,
        )


@router.post(
    "/register-morphology-with-calculated-metrics",
    summary="Calculate morphology metrics and register entities.",
    description=(
        "Performs analysis on a neuron file (.swc, .h5, or .asc) and registers the entity, "
        "assets, and measurements."
    ),
)
async def morphology_metrics_calculation(
    file: Annotated[UploadFile, File(description="Neuron file to upload (.swc, .h5, or .asc)")],
    client: Annotated[entitysdk.client.Client, Depends(get_client)],
    metadata: Annotated[str, Form()] = "{}",
) -> MorphologyRegistrationResponse:
    (
        morphology_name,
        file_extension,
        content,
        metadata_obj,
    ) = await _parse_file_and_metadata(file, metadata)

    entity_payload = MorphologyEntityPayload.from_metadata(metadata_obj, morphology_name)
    single_point_soma_by_ext = (
        metadata_obj.model_dump().get("single_point_soma_by_ext")
        or DEFAULT_SINGLE_POINT_SOMA_BY_EXT
    )
    try:
        return await _run_pipeline(
            client=client,
            morphology_name=morphology_name,
            file_extension=file_extension,
            content=content,
            entity_payload=entity_payload,
            single_point_soma_by_ext=single_point_soma_by_ext,
            store_if_invalid=metadata_obj.store_if_invalid,
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            detail={
                "code": "UNEXPECTED_ERROR",
                "detail": f"Pipeline failed: {type(e).__name__} - {e!s}",
            },
        ) from e
