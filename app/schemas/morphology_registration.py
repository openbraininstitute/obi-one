import math
from typing import Annotated, Any
from uuid import UUID

from entitysdk.models import BrainLocation
from entitysdk.types import EntityLifecycleStatus, RepairPipelineType
from pydantic import BeforeValidator

from app.schemas.base import Schema
from obi_one.scientific.library.morphology_formats import MorphologyExtension


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _position_to_brain_location(value: Any) -> Any:
    """Accept an [x, y, z] position as a BrainLocation, with finite numbers as coordinates.

    BrainLocation alone would also take booleans, numeric strings, NaN and infinities (which JSON
    parsing gives for NaN, Infinity and 1e400) as coordinates.
    """
    if isinstance(value, list | tuple):
        if len(value) != 3:  # ruff: ignore[magic-value-comparison]
            msg = "brain_location must be a list of 3 coordinates [x, y, z]"
            raise ValueError(msg)
        value = dict(zip("xyz", value, strict=True))
    if isinstance(value, dict) and not all(
        _is_finite_number(coordinate)
        for axis, coordinate in value.items()
        if axis in {"x", "y", "z"}
    ):
        msg = "brain_location coordinates must be finite numbers"
        raise ValueError(msg)
    return value


BrainLocationInput = Annotated[BrainLocation | None, BeforeValidator(_position_to_brain_location)]


class MorphologyRegistrationResponse(Schema):
    entity_id: UUID
    measurement_entity_id: UUID | None
    morphology_name: str
    lifecycle_status: EntityLifecycleStatus
    validation_error: str | None


class MorphologyMetadata(Schema):
    """The request metadata: the fields of the entity to register and the registration controls.

    Unknown fields are rejected, so that a misspelled field is not silently ignored.
    """

    name: str | None = None
    description: str | None = None
    authorized_public: bool = False
    brain_location: BrainLocationInput = None
    license_id: UUID | None = None
    subject_id: UUID | None = None
    brain_region_id: UUID | None = None
    cell_morphology_protocol_id: UUID
    repair_pipeline_state: RepairPipelineType | None = None
    published_in: str | None = None
    # Merged over DEFAULT_SINGLE_POINT_SOMA_BY_EXT.
    single_point_soma_by_ext: dict[MorphologyExtension, bool] | None = None
    store_if_invalid: bool = False
