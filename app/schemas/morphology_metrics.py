from enum import StrEnum
from typing import Literal
from uuid import UUID

from entitysdk.models.measurement_annotation import MeasurementKind

from app.schemas.base import Schema
from app.schemas.morphology_format import MorphologyFormat
from obi_one.scientific.library.morphology_metrics import MORPHOLOGY_METRICS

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
