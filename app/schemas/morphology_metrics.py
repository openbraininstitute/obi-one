from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from app.schemas.base import Schema
from obi_one.scientific.library.morphology_metrics import MORPHOLOGY_METRICS

MorphologyFormat = Literal["swc", "h5", "asc"]

MorphologyMetric = StrEnum("MorphologyMetric", {m: m for m in MORPHOLOGY_METRICS})


class MorphologyMeasurementKindsPreview(Schema):
    cell_morphology_id: UUID
    morphology_format: MorphologyFormat
    measurement_kinds: list[dict[str, Any]]
    status: Literal["success"] = "success"


class MorphologyMetricsRegistration(Schema):
    measurement_entity_id: str
    measurement_kinds: list[dict[str, Any]]
    status: Literal["success"] = "success"
