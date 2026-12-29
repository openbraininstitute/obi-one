import math
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from entitysdk.models import BrainLocation
from entitysdk.types import EntityLifecycleStatus, RepairPipelineType
from pydantic import AliasChoices, BeforeValidator, Field, field_validator, model_validator

from app.schemas.base import Schema
from obi_one.scientific.library.morphology_formats import (
    SINGLE_POINT_SOMA_EXTENSIONS,
    MorphologyExtension,
)


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _position_to_brain_location(value: Any) -> Any:
    """Accept an [x, y, z] position as a BrainLocation, with finite numbers as coordinates.

    BrainLocation alone would also take booleans, numeric strings, NaN and infinities (which JSON
    parsing gives for NaN, Infinity and 1e400) as coordinates.
    """
    if isinstance(value, list | tuple):
        if len(value) != 3:  # ruff: ignore[magic-value-comparison]
            msg = "The location must be a list of 3 coordinates [x, y, z]"
            raise ValueError(msg)
        value = dict(zip("xyz", value, strict=True))
    if isinstance(value, dict) and not all(
        _is_finite_number(coordinate)
        for axis, coordinate in value.items()
        if axis in {"x", "y", "z"}
    ):
        msg = "The location coordinates must be finite numbers"
        raise ValueError(msg)
    return value


# An [x, y, z] position, as the OpenAPI schema shows it.
Position = Annotated[list[float], Field(min_length=3, max_length=3)]
BrainLocationInput = Annotated[
    BrainLocation | None,
    BeforeValidator(
        _position_to_brain_location, json_schema_input_type=BrainLocation | Position | None
    ),
]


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
    # core-web-app sends it as `location`, the name of the entity field.
    brain_location: BrainLocationInput = Field(
        default=None,
        validation_alias=AliasChoices("brain_location", "location"),
        description="Also accepted as `location`; both names together are rejected.",
    )
    license_id: UUID | None = None
    # Required by entitycore for a cell morphology.
    subject_id: UUID
    brain_region_id: UUID
    cell_morphology_protocol_id: UUID
    repair_pipeline_state: RepairPipelineType | None = None
    published_in: str | None = None
    experiment_date: datetime | None = None
    contact_email: str | None = None
    # Sent by core-web-app but not used: the project and virtual lab come from the request headers.
    project_id: UUID | None = None
    virtual_lab_id: UUID | None = None
    # Sent by UploadScripts and accepted on main, but a morphology has no species or strain: they
    # are its subject's. Ignored with a warning until the clients stop sending them.
    species_id: str | None = Field(
        default=None, deprecated=True, description="Ignored: give the subject as `subject_id`."
    )
    strain_id: str | None = Field(
        default=None, deprecated=True, description="Ignored: give the subject as `subject_id`."
    )
    # Merged over DEFAULT_SINGLE_POINT_SOMA_BY_EXT.
    single_point_soma_by_ext: dict[MorphologyExtension, bool] | None = Field(
        default=None,
        description="Whether to write a single-point soma, per extension; only .swc can hold one.",
    )
    store_if_invalid: bool = False

    @field_validator("single_point_soma_by_ext")
    @classmethod
    def reject_unreadable_single_point_soma(
        cls, value: dict[MorphologyExtension, bool] | None
    ) -> dict[MorphologyExtension, bool] | None:
        """Reject a single-point soma for .asc and .h5, which morphio could not read back."""
        if value and (
            unsupported := sorted(
                ext
                for ext, single in value.items()
                if single and ext not in SINGLE_POINT_SOMA_EXTENSIONS
            )
        ):
            msg = f"A single-point soma can only be written to .swc, not {', '.join(unsupported)}"
            raise ValueError(msg)
        return value

    @model_validator(mode="before")
    @classmethod
    def reject_two_locations(cls, data: Any) -> Any:
        """Reject both names of the location, which would otherwise keep one silently."""
        if isinstance(data, dict) and {"brain_location", "location"} <= data.keys():
            msg = "Give the location as brain_location or location, not both"
            raise ValueError(msg)
        return data
