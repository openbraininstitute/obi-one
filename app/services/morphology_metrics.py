import tempfile
from http import HTTPStatus
from typing import Any, Literal
from uuid import UUID

import entitysdk.client
import entitysdk.exception
from entitysdk.models.asset import Asset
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


def _run_analysis_with_temp_file(
    content: bytes,
    suffix: Literal[".swc", ".h5", ".asc"],
) -> list[dict[str, Any]]:
    with tempfile.NamedTemporaryFile(suffix=suffix) as tmp:
        tmp.write(content)
        tmp.flush()
        return run_morphology_analysis(tmp.name)


def _select_morphology_asset(
    morphology: CellMorphology,
    expected_content_type: str,
) -> Asset | None:
    return next(
        (
            asset
            for asset in morphology.assets
            if asset.content_type == expected_content_type and asset.label == AssetLabel.morphology
        ),
        None,
    )


def compute_measurement_kinds(
    cell_morphology_id: UUID,
    db_client: entitysdk.client.Client,
    morphology_format: str = "h5",
) -> list[dict[str, Any]]:
    morphology = db_client.get_entity(
        entity_id=cell_morphology_id,
        entity_type=CellMorphology,
    )

    normalized_format = morphology_format.strip().lower()

    if normalized_format not in MORPHOLOGY_FORMAT_TO_CONTENT_TYPE:
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail=(
                f"Unsupported morphology format: {normalized_format} "
                f"(expected one of: {', '.join(MORPHOLOGY_FORMAT_TO_CONTENT_TYPE)})"
            ),
        )

    expected_content_type = MORPHOLOGY_FORMAT_TO_CONTENT_TYPE[normalized_format]
    asset = _select_morphology_asset(morphology, expected_content_type)
    if not asset:
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail=(
                f"No {normalized_format.upper()} asset on morphology "
                f"(expected content type: {expected_content_type})"
            ),
        )

    if asset.id is None:
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail="Morphology asset is missing an id",
        )

    content = db_client.download_content(
        entity_id=cell_morphology_id,
        entity_type=CellMorphology,
        asset_id=asset.id,
    )

    match normalized_format:
        case "swc":
            return _run_analysis_with_temp_file(content, ".swc")
        case "h5":
            return _run_analysis_with_temp_file(content, ".h5")
        case "asc":
            return _run_analysis_with_temp_file(content, ".asc")

    raise HTTPException(
        status_code=HTTPStatus.BAD_REQUEST,
        detail=(
            f"Unsupported morphology format: {normalized_format} "
            f"(expected one of: {', '.join(MORPHOLOGY_FORMAT_TO_CONTENT_TYPE)})"
        ),
    )


def preview_measurement_kinds(
    cell_morphology_id: UUID,
    db_client: entitysdk.client.Client,
    morphology_format: MorphologyFormat,
) -> MorphologyMeasurementKindsPreview:
    """Compute the measurement kinds of a morphology without registering them."""
    measurement_kinds = compute_measurement_kinds(
        cell_morphology_id,
        db_client,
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
) -> MorphologyMetricsRegistration:
    """Compute the measurement kinds of a morphology from its h5 asset and register them."""
    measurement_kinds = compute_measurement_kinds(
        cell_morphology_id,
        db_client,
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
