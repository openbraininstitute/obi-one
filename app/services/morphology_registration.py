import functools
from collections.abc import Callable, Generator
from contextlib import contextmanager
from http import HTTPStatus
from pathlib import Path
from typing import Any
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

from app.errors import ApiError, ApiErrorCode, invalid_config_error
from app.logger import L
from app.schemas.morphology_registration import (
    MorphologyEntityPayload,
    MorphologyMetadata,
    MorphologyRegistrationResponse,
)
from app.services.morphology import (
    DEFAULT_SINGLE_POINT_SOMA_BY_EXT,
    MorphologyFileError,
    MorphologyFiles,
    convert_morphology,
    load_morphio_morphology,
    run_morphology_analysis,
)
from obi_one.db_sdk.db_sdk import find_identifiable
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
        fields["name"] = f"Morphology: {Path(original_filename).stem}"
    return MorphologyEntityPayload(**fields)


def _morphology_registrar(
    client: Client, payload: MorphologyEntityPayload
) -> Callable[..., CellMorphology]:
    """Resolve the entities referenced by the payload and return the function registering it.

    The lookups happen here, before any file is processed, so that a reference that cannot be
    resolved fails the request early.
    """
    protocol_id = payload.cell_morphology_protocol_id
    if protocol_id is None:
        msg = "cell_morphology_protocol_id is required."
        raise invalid_config_error(msg)
    protocol = find_identifiable(
        client=client, identifiable_id=protocol_id, identifiable_type=CellMorphologyProtocol
    )
    if protocol is None:
        msg = f"Cell morphology protocol {protocol_id} not found."
        raise invalid_config_error(msg)

    def find[T: Identifiable](entity_class: type[T], entity_id: str | None) -> T | None:
        return find_identifiable(
            client=client, identifiable_id=entity_id, identifiable_type=entity_class
        )

    return functools.partial(
        register_morphology,
        client,
        name=payload.name,
        description=payload.description,
        authorized_public=payload.authorized_public,
        brain_location=payload.brain_location,
        cell_morphology_protocol=protocol,
        subject=find(Subject, payload.subject_id),
        brain_region=find(BrainRegion, payload.brain_region_id),
        license=find(License, payload.license_id),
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
            raise ApiError(
                message=f"Registration failed and the entity was not removed: {err}",
                error_code=ApiErrorCode.ENTITYSDK_API_FAILURE,
                http_status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
                details={"entity_id": str(entity_id)},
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


def _register_valid_morphology(
    client: Client,
    register: Callable[..., CellMorphology],
    morphology_name: str,
    content: bytes,
    converted_files: MorphologyFiles,
    measurements: list[dict[str, Any]],
) -> MorphologyRegistrationResponse:
    """Register a morphology with its original and converted files and its morphometrics."""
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


def register_morphology_file(
    client: Client,
    input_file: Path,
    *,
    morphology_name: str,
    metadata: MorphologyMetadata,
) -> MorphologyRegistrationResponse:
    """Convert a morphology file, compute its morphometrics and register everything.

    The converted files are written next to the input file.

    Args:
        client: entitysdk client.
        input_file: uploaded morphology, with a lower case .swc, .h5 or .asc extension.
        morphology_name: name of the uploaded file, used as the name of the original asset.
        metadata: request metadata, with the fields of the entity to register and the controls
            of the registration.
    """
    register = _morphology_registrar(client, prepare_entity_payload(metadata, morphology_name))
    content = input_file.read_bytes()

    try:
        load_morphio_morphology(file_path=input_file, raise_warnings=False)
        converted_files = convert_morphology(
            input_file=input_file,
            output_dir=input_file.parent,
            output_stem=Path(morphology_name).stem,
            single_point_soma_by_ext=(
                metadata.single_point_soma_by_ext or DEFAULT_SINGLE_POINT_SOMA_BY_EXT
            ),
        )
    except MorphologyFileError as err:
        # Server-side failures (OSError, e.g. a full disk) are not file errors and propagate.
        if not metadata.store_if_invalid:
            raise invalid_config_error(str(err)) from err
        return _register_disqualified_morphology(
            client, register, morphology_name, content, validation_error=str(err)
        )

    analysis_file = input_file if input_file.suffix == ".h5" else converted_files.hdf5
    measurements = run_morphology_analysis(str(analysis_file or input_file))
    return _register_valid_morphology(
        client, register, morphology_name, content, converted_files, measurements
    )
