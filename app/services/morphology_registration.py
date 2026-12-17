from collections.abc import Generator, Iterable
from contextlib import contextmanager
from http import HTTPStatus
from pathlib import Path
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
from entitysdk.models.measurement_annotation import MeasurementKind
from entitysdk.types import EntityLifecycleStatus

from app.errors import ApiError, ApiErrorCode, invalid_config_error
from app.logger import L
from app.schemas.morphology_format import MORPHOLOGY_EXTENSIONS
from app.schemas.morphology_registration import MorphologyMetadata, MorphologyRegistrationResponse
from app.services.morphology import (
    DEFAULT_SINGLE_POINT_SOMA_BY_EXT,
    MorphologyFileError,
    convert_morphology,
    load_morphio_morphology,
    run_morphology_analysis,
)
from obi_one.db_sdk.db_sdk import find_identifiable
from obi_one.db_sdk.registration.morphology.register import (
    register_morphometrics,
    upload_morphology_file,
    upload_morphology_files,
)


def _find_reference[T: Identifiable](
    client: Client, entity_class: type[T], entity_id: UUID, field: str
) -> T:
    """Return the referenced entity, failing the request with a 422 if it does not exist."""
    entity = find_identifiable(
        client=client, identifiable_id=entity_id, identifiable_type=entity_class
    )
    if entity is None:
        msg = f"{field} {entity_id} not found."
        raise invalid_config_error(msg)
    return entity


def _find_optional_reference[T: Identifiable](
    client: Client, entity_class: type[T], entity_id: UUID | None, field: str
) -> T | None:
    if entity_id is None:
        return None
    return _find_reference(client, entity_class, entity_id, field)


def build_morphology(
    client: Client, metadata: MorphologyMetadata, morphology_name: str
) -> CellMorphology:
    """Build the CellMorphology to register, resolving the entities the metadata references.

    The lookups happen here, before any file is processed, so that a reference that cannot be
    resolved fails the request early. Unless a name is given, the morphology is named after the
    file.
    """
    protocol_id = metadata.cell_morphology_protocol_id
    if protocol_id is None:
        msg = "cell_morphology_protocol_id is required."
        raise invalid_config_error(msg)

    return CellMorphology(
        name=(
            metadata.name
            if metadata.name is not None
            else f"Morphology: {Path(morphology_name).stem}"
        ),
        description=metadata.description or "",
        authorized_public=metadata.authorized_public,
        location=metadata.brain_location,
        cell_morphology_protocol=_find_reference(
            client, CellMorphologyProtocol, protocol_id, "cell_morphology_protocol_id"
        ),
        subject=_find_optional_reference(client, Subject, metadata.subject_id, "subject_id"),
        brain_region=_find_optional_reference(
            client, BrainRegion, metadata.brain_region_id, "brain_region_id"
        ),
        license=_find_optional_reference(client, License, metadata.license_id, "license_id"),
        repair_pipeline_state=metadata.repair_pipeline_state,
        published_in=metadata.published_in,
        legacy_id=None,
        lifecycle_status=EntityLifecycleStatus.active,
    )


def _register(client: Client, morphology: CellMorphology) -> UUID:
    registered = client.register_entity(entity=morphology)
    return registered.id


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
                error_code=ApiErrorCode.DATABASE_CLIENT_ERROR,
                http_status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
                details={"entity_id": str(entity_id)},
            ) from err
        raise


def _register_disqualified_morphology(
    client: Client,
    morphology: CellMorphology,
    input_file: Path,
    morphology_name: str,
    validation_error: str,
) -> MorphologyRegistrationResponse:
    """Register a morphology that failed validation, keeping the original upload.

    Applies when the file cannot be parsed, converted or analysed. Only the original file is
    kept, without converted files or morphometrics.
    """
    L.warning(
        "Morphology '%s' failed validation, registering as disqualified: %s",
        morphology_name,
        validation_error,
    )
    entity_id = _register(
        client,
        morphology.model_copy(update={"lifecycle_status": EntityLifecycleStatus.disqualified}),
    )
    with _delete_entity_on_error(client, entity_id):
        upload_morphology_file(client, entity_id, input_file, file_name=morphology_name)

    return MorphologyRegistrationResponse(
        entity_id=entity_id,
        measurement_entity_id=None,
        morphology_name=morphology_name,
        lifecycle_status=EntityLifecycleStatus.disqualified,
        validation_error=validation_error,
    )


def _register_valid_morphology(
    client: Client,
    morphology: CellMorphology,
    input_file: Path,
    morphology_name: str,
    converted_files: Iterable[Path],
    measurements: list[MeasurementKind],
) -> MorphologyRegistrationResponse:
    """Register a morphology with its original and converted files and its morphometrics."""
    entity_id = _register(client, morphology)
    with _delete_entity_on_error(client, entity_id):
        upload_morphology_file(client, entity_id, input_file, file_name=morphology_name)
        # The .asc variant is required by the simulator (bluecellulab).
        upload_morphology_files(
            client, entity_id, converted_files, file_stem=Path(morphology_name).stem
        )
        measurement_annotation = register_morphometrics(client, entity_id, measurements)

    return MorphologyRegistrationResponse(
        entity_id=entity_id,
        measurement_entity_id=measurement_annotation.id,
        morphology_name=morphology_name,
        lifecycle_status=EntityLifecycleStatus.active,
        validation_error=None,
    )


def _with_upload_names(message: str, input_file: Path, morphology_name: str) -> str:
    """Name the files in a message as the client knows them, not as they are stored locally.

    The upload and its conversions are stored under the stem of ``input_file``; the client sent
    ``morphology_name``, whose stem names the converted assets.
    """
    stem = Path(morphology_name).stem
    message = message.replace(input_file.name, morphology_name)
    for ext in sorted(MORPHOLOGY_EXTENSIONS - {input_file.suffix}):
        message = message.replace(f"{input_file.stem}{ext}", f"{stem}{ext}")
    return message


def register_morphology_file(
    client: Client,
    input_file: Path,
    *,
    morphology_name: str,
    metadata: MorphologyMetadata,
) -> MorphologyRegistrationResponse:
    """Convert a morphology file, compute its morphometrics and register everything.

    The converted files are written next to the input file, under its stem, and uploaded under
    the stem of ``morphology_name``: the file name the client sent is never used as a local path.

    Args:
        client: entitysdk client.
        input_file: uploaded morphology, with a lower case .swc, .h5 or .asc extension.
        morphology_name: base name of the uploaded file, used as the name of the original asset.
        metadata: request metadata, with the fields of the entity to register and the controls
            of the registration.
    """
    morphology = build_morphology(client, metadata, morphology_name)

    try:
        load_morphio_morphology(file_path=input_file, raise_warnings=False)
        converted_files = convert_morphology(
            input_file=input_file,
            output_dir=input_file.parent,
            single_point_soma_by_ext=DEFAULT_SINGLE_POINT_SOMA_BY_EXT
            | (metadata.single_point_soma_by_ext or {}),
        )
        # The morphometrics are computed on the .h5 file, which is the input when none was made.
        measurements = run_morphology_analysis(converted_files.get(".h5", input_file))
    except MorphologyFileError as err:
        # Server-side failures (OSError, e.g. a full disk) are not file errors and propagate.
        validation_error = _with_upload_names(str(err), input_file, morphology_name)
        if not metadata.store_if_invalid:
            raise invalid_config_error(validation_error) from err
        return _register_disqualified_morphology(
            client, morphology, input_file, morphology_name, validation_error=validation_error
        )

    return _register_valid_morphology(
        client, morphology, input_file, morphology_name, converted_files.values(), measurements
    )
