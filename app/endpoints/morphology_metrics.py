from typing import Annotated
from uuid import UUID

import entitysdk.client
from entitysdk.types import MorphologyFormat
from fastapi import APIRouter, Depends, Query

from app.dependencies.auth import user_verified
from app.dependencies.entitysdk import get_client
from app.dependencies.file import TempDirDep
from app.schemas.morphology_format import MorphologyFormatInput
from app.schemas.morphology_metrics import (
    MorphologyMeasurementKindsPreview,
    MorphologyMetric,
    MorphologyMetricsRegistration,
)
from app.services import morphology_metrics as morphology_metrics_service
from obi_one.scientific.library.morphology_metrics import MorphologyMetricsOutput

router = APIRouter(prefix="/declared", tags=["declared"], dependencies=[Depends(user_verified)])


@router.get(
    "/neuron-morphology-metrics/{cell_morphology_id}",
    summary="Neuron morphology metrics",
    description=("This calculates neuron morphology metrics for a given cell morphology."),
)
def neuron_morphology_metrics_endpoint(
    cell_morphology_id: UUID,
    db_client: Annotated[entitysdk.client.Client, Depends(get_client)],
    temp_dir: TempDirDep,
    requested_metrics: Annotated[
        list[MorphologyMetric] | None,
        Query(
            description="List of requested metrics",
        ),
    ] = None,
) -> MorphologyMetricsOutput:
    return morphology_metrics_service.calculate_morphology_metrics(
        cell_morphology_id, db_client, temp_dir, requested_metrics
    )


@router.get(
    "/neuron-morphology-metrics/{cell_morphology_id}/measurement-kinds",
    summary="Preview morphology measurement kinds without registering",
)
def preview_morphology_measurement_kinds(
    cell_morphology_id: UUID,
    db_client: Annotated[entitysdk.client.Client, Depends(get_client)],
    temp_dir: TempDirDep,
    morphology_format: Annotated[
        MorphologyFormatInput,
        Query(description="Morphology asset format to use for computation"),
    ] = MorphologyFormat.swc,
) -> MorphologyMeasurementKindsPreview:
    return morphology_metrics_service.preview_measurement_kinds(
        cell_morphology_id, db_client, temp_dir, morphology_format
    )


@router.post(
    "/neuron-morphology-metrics/{cell_morphology_id}/register",
    summary="Compute & register morphology metrics for an existing morphology",
)
def register_morphology_metrics(
    cell_morphology_id: UUID,
    db_client: Annotated[entitysdk.client.Client, Depends(get_client)],
    temp_dir: TempDirDep,
) -> MorphologyMetricsRegistration:
    return morphology_metrics_service.register_measurement_kinds(
        cell_morphology_id, db_client, temp_dir
    )
