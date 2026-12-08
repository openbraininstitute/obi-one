from typing import Annotated, Any

from entitysdk.models import BrainLocation
from entitysdk.types import EntityLifecycleStatus, RepairPipelineType
from pydantic import BaseModel, BeforeValidator


def _position_to_brain_location(value: Any) -> Any:
    """Accept an [x, y, z] position as a BrainLocation."""
    if isinstance(value, list | tuple):
        if len(value) != 3:  # ruff: ignore[magic-value-comparison]
            msg = "brain_location must be a list of 3 coordinates [x, y, z]"
            raise ValueError(msg)
        x, y, z = value
        return BrainLocation(x=x, y=y, z=z)
    return value


BrainLocationInput = Annotated[BrainLocation | None, BeforeValidator(_position_to_brain_location)]


class MorphologyRegistrationResponse(BaseModel):
    entity_id: str
    measurement_entity_id: str | None
    morphology_name: str
    lifecycle_status: EntityLifecycleStatus
    validation_error: str | None


class MorphologyEntityFields(BaseModel):
    """The CellMorphology fields that can be set when registering a morphology."""

    description: str | None = None
    authorized_public: bool = False
    brain_location: BrainLocationInput = None
    license_id: str | None = None
    subject_id: str | None = None
    brain_region_id: str | None = None
    cell_morphology_protocol_id: str | None = None
    repair_pipeline_state: RepairPipelineType | None = None
    published_in: str | None = None


class MorphologyMetadata(MorphologyEntityFields):
    """The request metadata: the entity fields and the controls of the registration."""

    name: str | None = None
    single_point_soma_by_ext: dict[str, bool] | None = None
    store_if_invalid: bool = False


class MorphologyEntityPayload(MorphologyEntityFields):
    """The CellMorphology fields to register, built from the request metadata."""

    name: str
    description: str = ""
