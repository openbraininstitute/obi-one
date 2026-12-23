from http import HTTPStatus
from pathlib import Path
from uuid import UUID

import entitysdk.client
from entitysdk.downloaders.cell_morphology import MORPHOLOGY_CONTENT_TYPES
from entitysdk.exception import EntitySDKError
from entitysdk.models.cell_morphology import CellMorphology
from entitysdk.models.measurement_annotation import MeasurementKind
from entitysdk.types import AssetLabel
from entitysdk.utils.http import HTTPStatusError

from app.errors import ApiError, ApiErrorCode
from app.schemas.morphology_format import MorphologyFormat
from app.schemas.morphology_metrics import (
    MorphologyMeasurementKindsPreview,
    MorphologyMetric,
    MorphologyMetricsRegistration,
)
from app.services.morphology import (
    compute_morphology_metrics,
    file_errors_as_invalid_request,
    load_neurom_morphology,
    run_morphology_analysis,
)
from obi_one.db_sdk.registration.morphology.register import register_morphometrics
from obi_one.scientific.library.morphology_metrics import MorphologyMetricsOutput


def _get_morphology(cell_morphology_id: UUID, db_client: entitysdk.client.Client) -> CellMorphology:
    """Get the morphology, failing the request with a 404 if there is none with this id.

    entitysdk reports every failed request as an EntitySDKError, caused by the HTTP error when the
    database answered; only its 404 (no such morphology, or one the user cannot see) is a 404 here,
    any other failure propagates unchanged.
    """
    try:
        return db_client.get_entity(entity_id=cell_morphology_id, entity_type=CellMorphology)
    except EntitySDKError as err:
        if not _is_not_found(err):
            raise
        msg = f"Cell morphology {cell_morphology_id} not found."
        raise ApiError(
            message=msg,
            error_code=ApiErrorCode.NOT_FOUND,
            http_status_code=HTTPStatus.NOT_FOUND,
        ) from err


def _is_not_found(error: EntitySDKError) -> bool:
    cause = error.__cause__
    return isinstance(cause, HTTPStatusError) and cause.response.status_code == HTTPStatus.NOT_FOUND


def fetch_morphology_asset(
    cell_morphology_id: UUID,
    db_client: entitysdk.client.Client,
    temp_dir: Path,
    morphology_format: MorphologyFormat,
) -> Path:
    """Fetch the morphology asset in the given format into ``temp_dir``.

    The caller is responsible for removing ``temp_dir``.

    Returns:
        The path of the file, named ``morphology.<format>`` whatever the stored asset name.
    """
    morphology = _get_morphology(cell_morphology_id, db_client)

    expected_content_type = MORPHOLOGY_CONTENT_TYPES[morphology_format]
    asset = db_client.select_assets(
        morphology,
        {"content_type": expected_content_type, "label": AssetLabel.morphology},
    ).first()
    if not asset:
        msg = (
            f"No {morphology_format.upper()} asset on morphology "
            f"(expected content type: {expected_content_type})"
        )
        raise ApiError(
            message=msg,
            error_code=ApiErrorCode.INVALID_REQUEST,
            http_status_code=HTTPStatus.BAD_REQUEST,
        )

    # Fetched under its stored name, which entitysdk requires the extension of a target file to
    # match. The readers pick the format from the extension, so link it under the one of its
    # content type.
    asset_dir = temp_dir / "asset"
    asset_dir.mkdir()
    asset_file = db_client.fetch_file(
        entity_id=cell_morphology_id,
        entity_type=CellMorphology,
        asset_id=asset,
        output_path=asset_dir,
    )
    morphology_file = temp_dir / f"morphology.{morphology_format}"
    morphology_file.symlink_to(asset_file)
    return morphology_file


def calculate_morphology_metrics(
    cell_morphology_id: UUID,
    db_client: entitysdk.client.Client,
    temp_dir: Path,
    requested_metrics: list[MorphologyMetric] | None,
) -> MorphologyMetricsOutput:
    """Calculate the metrics of a cell morphology from its SWC asset."""
    morphology_file = fetch_morphology_asset(cell_morphology_id, db_client, temp_dir, "swc")
    with file_errors_as_invalid_request():
        return compute_morphology_metrics(
            load_neurom_morphology(morphology_file), requested_metrics
        )


def compute_measurement_kinds(
    cell_morphology_id: UUID,
    db_client: entitysdk.client.Client,
    temp_dir: Path,
    morphology_format: MorphologyFormat,
) -> list[MeasurementKind]:
    """Compute the measurement kinds of the morphology asset in the given format."""
    morphology_file = fetch_morphology_asset(
        cell_morphology_id, db_client, temp_dir, morphology_format
    )
    with file_errors_as_invalid_request():
        return run_morphology_analysis(morphology_file)


def preview_measurement_kinds(
    cell_morphology_id: UUID,
    db_client: entitysdk.client.Client,
    temp_dir: Path,
    morphology_format: MorphologyFormat,
) -> MorphologyMeasurementKindsPreview:
    """Compute the measurement kinds of a morphology without registering them."""
    measurement_kinds = compute_measurement_kinds(
        cell_morphology_id,
        db_client,
        temp_dir,
        morphology_format=morphology_format,
    )
    return MorphologyMeasurementKindsPreview(
        cell_morphology_id=cell_morphology_id,
        morphology_format=morphology_format,
        measurement_kinds=measurement_kinds,
    )


def register_measurement_kinds(
    cell_morphology_id: UUID,
    db_client: entitysdk.client.Client,
    temp_dir: Path,
) -> MorphologyMetricsRegistration:
    """Compute the measurement kinds of a morphology from its h5 asset and register them."""
    measurement_kinds = compute_measurement_kinds(
        cell_morphology_id,
        db_client,
        temp_dir,
        morphology_format="h5",
    )
    registered = register_morphometrics(db_client, cell_morphology_id, measurement_kinds)
    return MorphologyMetricsRegistration(
        measurement_entity_id=registered.id, measurement_kinds=measurement_kinds
    )
