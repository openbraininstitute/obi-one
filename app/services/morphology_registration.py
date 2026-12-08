import functools
import pathlib
from collections.abc import Callable, Generator
from contextlib import contextmanager
from http import HTTPStatus
from pathlib import Path
from typing import NoReturn
from uuid import UUID

from entitysdk import Client
from entitysdk.exception import EntitySDKError
from entitysdk.models import (
    BrainRegion,
    CellMorphology,
    CellMorphologyProtocol,
    License,
    Subject,
)
from entitysdk.models.core import Identifiable
from entitysdk.types import EntityLifecycleStatus
from fastapi import HTTPException

from app.errors import ApiErrorCode
from app.logger import L
from app.schemas.morphology_registration import (
    MorphologyEntityPayload,
    MorphologyMetadata,
    MorphologyRegistrationResponse,
)
from app.services.morphology import (
    MorphologyFileError,
    convert_morphology,
    load_morphio_morphology,
    run_morphology_analysis,
)
from obi_one.db_sdk.registration.morphology import (
    register_morphometrics,
    upload_morphology_content,
)
from obi_one.db_sdk.registration.morphology.register import (
    register_morphology,
    upload_morphology_files,
)


def prepare_entity_payload(
    metadata: MorphologyMetadata, original_filename: str
) -> MorphologyEntityPayload:
    """Build the payload, naming the morphology after the file unless a name was given."""
    fields = metadata.model_dump(
        exclude_none=True, include=set(MorphologyEntityPayload.model_fields)
    )
    if fields.get("name") in {None, "test"}:
        fields["name"] = f"Morphology: {pathlib.Path(original_filename).stem}"
    return MorphologyEntityPayload(**fields)


def _get_entity[T: Identifiable](
    client: Client, entity_class: type[T], entity_id: str | None
) -> T | None:
    if entity_id is None:
        return None
    return client.search_entity(entity_type=entity_class, query={"id": entity_id}).one_or_none()


def _reject_request(detail: str) -> NoReturn:
    raise HTTPException(
        status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
        detail={"code": ApiErrorCode.INVALID_REQUEST, "detail": detail},
    )


def _morphology_registrar(
    client: Client, payload: MorphologyEntityPayload
) -> Callable[..., CellMorphology]:
    """Resolve the entities referenced by the payload and return the function registering it.

    The lookups happen here, before any file is processed, so that a reference that cannot be
    resolved fails the request early.
    """
    protocol_id = payload.cell_morphology_protocol_id
    if protocol_id is None:
        _reject_request("cell_morphology_protocol_id is required.")
    protocol = _get_entity(client, CellMorphologyProtocol, protocol_id)
    if protocol is None:
        _reject_request(f"Cell morphology protocol {protocol_id} not found.")

    return functools.partial(
        register_morphology,
        client,
        name=payload.name,
        description=payload.description,
        authorized_public=payload.authorized_public,
        brain_location=payload.brain_location,
        cell_morphology_protocol=protocol,
        subject=_get_entity(client, Subject, payload.subject_id),
        brain_region=_get_entity(client, BrainRegion, payload.brain_region_id),
        license=_get_entity(client, License, payload.license_id),
        repair_pipeline_state=payload.repair_pipeline_state,
        published_in=payload.published_in,
    )


@contextmanager
def _delete_entity_on_error(client: Client, entity_id: UUID) -> Generator[None]:
    """Remove a registered morphology if the block fails, since it would be left incomplete.

    The original error is re-raised. If the entity cannot be removed either, its id is reported
    to the caller so that it can be cleaned up.
    """
    try:
        yield
    except Exception as err:
        try:
            client.delete_entity(entity_id=entity_id, entity_type=CellMorphology)
        except EntitySDKError:
            L.exception("Could not remove morphology %s after a failed registration", entity_id)
            raise HTTPException(
                status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
                detail={
                    "code": ApiErrorCode.ENTITYSDK_API_FAILURE,
                    "detail": f"Registration failed and the entity was not removed: {err}",
                    "entity_id": str(entity_id),
                },
            ) from err
        raise


def _register_disqualified_morphology(
    client: Client,
    register: Callable[..., CellMorphology],
    morphology_name: str,
    content: bytes,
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
    entity_id = register(lifecycle_status=EntityLifecycleStatus.disqualified).id
    with _delete_entity_on_error(client, entity_id):
        upload_morphology_content(client, entity_id, morphology_name, content)

    return MorphologyRegistrationResponse(
        entity_id=str(entity_id),
        measurement_entity_id=None,
        morphology_name=morphology_name,
        lifecycle_status=EntityLifecycleStatus.disqualified,
        validation_error=validation_error,
    )


def register_morphology_file(
    client: Client,
    input_file: Path,
    *,
    morphology_name: str,
    payload: MorphologyEntityPayload,
    single_point_soma_by_ext: dict[str, bool],
    store_if_invalid: bool,
) -> MorphologyRegistrationResponse:
    """Convert a morphology file, compute its morphometrics and register everything.

    The converted files are written next to the input file.

    Args:
        client: entitysdk client.
        input_file: uploaded morphology, with a lower case .swc, .h5 or .asc extension.
        morphology_name: name of the uploaded file, used as the name of the original asset.
        payload: fields of the CellMorphology entity to register.
        single_point_soma_by_ext: whether to convert the soma to a single point, per extension.
        store_if_invalid: register a file that cannot be parsed or converted as disqualified
            instead of rejecting it.
    """
    register = _morphology_registrar(client, payload)
    content = input_file.read_bytes()

    try:
        load_morphio_morphology(file_path=input_file, raise_warnings=False)
        converted_files = convert_morphology(
            input_file=input_file,
            output_dir=input_file.parent,
            output_stem=Path(morphology_name).stem,
            single_point_soma_by_ext=single_point_soma_by_ext,
        )
    except MorphologyFileError as err:
        # Server-side failures (OSError, e.g. a full disk) are not file errors and propagate.
        if not store_if_invalid:
            _reject_request(str(err))
        return _register_disqualified_morphology(
            client, register, morphology_name, content, validation_error=str(err)
        )

    analysis_file = input_file if input_file.suffix == ".h5" else converted_files.hdf5
    measurements = run_morphology_analysis(str(analysis_file or input_file))

    entity_id = register().id
    with _delete_entity_on_error(client, entity_id):
        upload_morphology_content(client, entity_id, morphology_name, content)
        # The .asc variant is required by the simulator (bluecellulab).
        upload_morphology_files(client, entity_id, converted_files.paths())
        measurement_annotation = register_morphometrics(client, entity_id, measurements)

    return MorphologyRegistrationResponse(
        entity_id=str(entity_id),
        measurement_entity_id=str(measurement_annotation.id),
        morphology_name=morphology_name,
        lifecycle_status=EntityLifecycleStatus.active,
        validation_error=None,
    )
