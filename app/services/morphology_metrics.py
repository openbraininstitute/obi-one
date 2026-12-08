from http import HTTPStatus
from pathlib import Path
from typing import Any
from uuid import UUID

import entitysdk.client
import entitysdk.exception
from entitysdk.models.cell_morphology import CellMorphology
from entitysdk.types import AssetLabel
from fastapi import HTTPException

from app.errors import ApiError, ApiErrorCode
from app.logger import L
from app.schemas.morphology_metrics import (
    MorphologyFormat,
    MorphologyMeasurementKindsPreview,
    MorphologyMetric,
    MorphologyMetricsRegistration,
)
from app.services.morphology import run_morphology_analysis
from obi_one.db_sdk.registration.morphology import register_morphometrics
from obi_one.scientific.library.morphology_metrics import (
    MorphologyMetricsOutput,
    get_morphology_metrics,
)

MORPHOLOGY_FORMAT_TO_CONTENT_TYPE = {
    "swc": "application/swc",
    "h5": "application/x-hdf5",
    "asc": "application/asc",
}


def calculate_morphology_metrics(
    cell_morphology_id: UUID,
    db_client: entitysdk.client.Client,
    requested_metrics: list[MorphologyMetric] | None,
) -> MorphologyMetricsOutput:
    """Calculate the metrics of a cell morphology."""
    L.info("get_morphology_metrics")
    try:
        metrics = get_morphology_metrics(
            cell_morphology_id=str(cell_morphology_id),
            db_client=db_client,
            requested_metrics=list(requested_metrics) if requested_metrics is not None else None,
        )
    except entitysdk.exception.EntitySDKError as err:
        raise HTTPException(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            detail={
                "code": ApiErrorCode.INTERNAL_ERROR,
                "detail": (f"Internal error retrieving the cell morphology {cell_morphology_id}."),
            },
        ) from err

    if metrics:
        return metrics
    L.error(f"Cell morphology {cell_morphology_id} metrics computation issue")
    raise ApiError(
        message="Internal error retrieving the asset.",
        error_code=ApiErrorCode.INTERNAL_ERROR,
        http_status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
    )


def compute_measurement_kinds(
    cell_morphology_id: UUID,
    db_client: entitysdk.client.Client,
    temp_dir: Path,
    morphology_format: MorphologyFormat = "h5",
) -> list[dict[str, Any]]:
    """Compute the measurement kinds of the morphology asset in the given format.

    The asset is downloaded to ``temp_dir``, which the caller is responsible for removing.
    """
    morphology = db_client.get_entity(
        entity_id=cell_morphology_id,
        entity_type=CellMorphology,
    )

    expected_content_type = MORPHOLOGY_FORMAT_TO_CONTENT_TYPE[morphology_format]
    asset = db_client.select_assets(
        morphology,
        {"content_type": expected_content_type, "label": AssetLabel.morphology},
    ).first()
    if not asset:
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail=(
                f"No {morphology_format.upper()} asset on morphology "
                f"(expected content type: {expected_content_type})"
            ),
        )

    morphology_file = db_client.download_file(
        entity_id=cell_morphology_id,
        entity_type=CellMorphology,
        asset_id=asset.id,
        output_path=temp_dir / f"morphology.{morphology_format}",
    )
    return run_morphology_analysis(str(morphology_file))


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
    try:
        registered = register_morphometrics(db_client, cell_morphology_id, measurement_kinds)
    except entitysdk.exception.EntitySDKError as err:
        raise HTTPException(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            detail={
                "code": ApiErrorCode.INTERNAL_ERROR,
                "detail": f"Entity measurement registration failed for {cell_morphology_id}: {err}",
            },
        ) from err

    return MorphologyMetricsRegistration(
        measurement_entity_id=str(registered.id),
        measurement_kinds=measurement_kinds,
    )
