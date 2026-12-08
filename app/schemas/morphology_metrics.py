from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from entitysdk.models.measurement_annotation import MeasurementKind
from pydantic import BeforeValidator

from app.schemas.base import Schema
from obi_one.scientific.library.morphology_metrics import MORPHOLOGY_METRICS

MorphologyFormat = Annotated[
    Literal["swc", "h5", "asc"],
    BeforeValidator(lambda value: value.strip().lower() if isinstance(value, str) else value),
]

MorphologyMetric = StrEnum("MorphologyMetric", {m: m for m in MORPHOLOGY_METRICS})


class MorphologyMeasurementKindsPreview(Schema):
    cell_morphology_id: UUID
    morphology_format: MorphologyFormat
    measurement_kinds: list[MeasurementKind]
    status: Literal["success"] = "success"


class MorphologyMetricsRegistration(Schema):
    measurement_entity_id: UUID
    measurement_kinds: list[MeasurementKind]
    status: Literal["success"] = "success"
