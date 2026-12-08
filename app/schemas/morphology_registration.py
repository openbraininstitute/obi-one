from typing import Annotated, Any, Literal
from uuid import UUID

from entitysdk.models import BrainLocation
from entitysdk.types import EntityLifecycleStatus, RepairPipelineType
from pydantic import BeforeValidator

from app.schemas.base import Schema


def _position_to_brain_location(value: Any) -> Any:
    """Accept an [x, y, z] position as a BrainLocation."""
    if isinstance(value, list | tuple):
        if len(value) != 3:  # ruff: ignore[magic-value-comparison]
            msg = "brain_location must be a list of 3 coordinates [x, y, z]"
            raise ValueError(msg)
        x, y, z = value
        return BrainLocation(x=x, y=y, z=z)
    return value


MorphologyExtension = Literal[".swc", ".h5", ".asc"]

BrainLocationInput = Annotated[BrainLocation | None, BeforeValidator(_position_to_brain_location)]


class MorphologyRegistrationResponse(Schema):
    entity_id: UUID
    measurement_entity_id: UUID | None
    morphology_name: str
    lifecycle_status: EntityLifecycleStatus
    validation_error: str | None


class MorphologyEntityFields(Schema):
    """The CellMorphology fields that can be set when registering a morphology.

    Unknown fields are rejected, so that a misspelled field is not silently ignored.
    """

    description: str | None = None
    authorized_public: bool = False
    brain_location: BrainLocationInput = None
    license_id: UUID | None = None
    subject_id: UUID | None = None
    brain_region_id: UUID | None = None
    cell_morphology_protocol_id: UUID | None = None
    repair_pipeline_state: RepairPipelineType | None = None
    published_in: str | None = None


class MorphologyMetadata(MorphologyEntityFields):
    """The request metadata: the entity fields and the controls of the registration."""

    name: str | None = None
    # Merged over DEFAULT_SINGLE_POINT_SOMA_BY_EXT.
    single_point_soma_by_ext: dict[MorphologyExtension, bool] | None = None
    store_if_invalid: bool = False


class MorphologyEntityPayload(MorphologyEntityFields):
    """The CellMorphology fields to register, built from the request metadata."""

    name: str
    description: str = ""
