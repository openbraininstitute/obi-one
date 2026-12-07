from entitysdk.types import EntityLifecycleStatus, RepairPipelineType
from pydantic import BaseModel


class MorphologyRegistrationResponse(BaseModel):
    entity_id: str
    measurement_entity_id: str | None
    morphology_name: str
    lifecycle_status: EntityLifecycleStatus
    validation_error: str | None


class MorphologyMetadata(BaseModel):
    name: str | None = None
    description: str | None = None
    license_id: str | None = None
    subject_id: str | None = None
    species_id: str | None = None
    strain_id: str | None = None
    brain_region_id: str | None = None
    repair_pipeline_state: RepairPipelineType | None = None
    cell_morphology_protocol_id: str | None = None
    brain_location: list[float] | None = None
    authorized_public: bool = False
    published_in: str | None = None
    single_point_soma_by_ext: dict[str, bool] | None = None
    store_if_invalid: bool = False


class MorphologyEntityPayload(BaseModel):
    """The CellMorphology fields to register, built from the request metadata."""

    name: str
    description: str = ""
    authorized_public: bool = False
    brain_location: list[float] | None = None
    subject_id: str | None = None
    brain_region_id: str | None = None
    license_id: str | None = None
    cell_morphology_protocol_id: str | None = None
    repair_pipeline_state: RepairPipelineType | None = None
    published_in: str | None = None
