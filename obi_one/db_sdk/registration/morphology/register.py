"""Register cell morphologies with assets and morphometrics."""

import logging
import pathlib
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar, cast
from uuid import UUID

from entitysdk import Client
from entitysdk.exception import EntitySDKError
from entitysdk.models import (
    BrainLocation,
    BrainRegion,
    CellMorphology,
    CellMorphologyProtocol,
    License,
    MeasurementAnnotation,
    Subject,
)
from entitysdk.models.asset import Asset
from entitysdk.models.core import Identifiable
from entitysdk.models.measurement_annotation import MeasurementKind
from entitysdk.types import (
    AssetLabel,
    ContentType,
    EntityLifecycleStatus,
    MeasurableEntity,
    RepairPipelineType,
)

from obi_one.scientific.library.morphology_measurement_annotation import compute_morphometrics

if TYPE_CHECKING:
    from entitysdk.models.cell_morphology_protocol import CellMorphologyProtocolUnion

L = logging.getLogger(__name__)

T = TypeVar("T", bound=Identifiable)

EXTENSION_CONTENT_TYPE_MAP: dict[str, ContentType] = {
    ".asc": ContentType.application_asc,
    ".swc": ContentType.application_swc,
    ".h5": ContentType.application_x_hdf5,
}


def _get_content_type(file_extension: str) -> ContentType:
    content_type = EXTENSION_CONTENT_TYPE_MAP.get(file_extension.lower())
    if not content_type:
        error_msg = f"Unsupported file extension: '{file_extension}'."
        raise ValueError(error_msg)
    return content_type


def upload_morphology_file(
    client: Client,
    entity_id: UUID,
    file_path: Path,
    *,
    asset_label: AssetLabel = AssetLabel.morphology,
) -> Asset:
    """Upload a morphology file as an asset on the given entity."""
    content_type = _get_content_type(file_path.suffix)
    return client.upload_file(
        entity_id=entity_id,
        entity_type=CellMorphology,
        file_path=file_path,
        file_content_type=content_type,
        asset_label=asset_label,
    )


def upload_morphology_content(
    client: Client,
    entity_id: UUID,
    file_name: str,
    content: bytes,
    *,
    asset_label: AssetLabel = AssetLabel.morphology,
) -> Asset:
    """Upload morphology content (bytes) as an asset on the given entity."""
    file_extension = pathlib.Path(file_name).suffix
    content_type = _get_content_type(file_extension)
    return client.upload_content(
        entity_id=entity_id,
        entity_type=CellMorphology,
        file_content=content,
        file_name=file_name,
        file_content_type=content_type,
        asset_label=asset_label,
    )


def register_morphometrics(
    client: Client,
    entity_id: UUID,
    measurement_kinds: list[dict[str, Any]],
) -> MeasurementAnnotation:
    """Register morphometric measurements for a CellMorphology entity."""
    measurement_annotation = MeasurementAnnotation(
        entity_id=entity_id,
        entity_type=MeasurableEntity.cell_morphology,
        measurement_kinds=[
            MeasurementKind.model_validate(measurement_kind)
            for measurement_kind in measurement_kinds
        ],
    )
    return client.register_entity(entity=measurement_annotation)


def register_morphology(
    client: Client,
    *,
    name: str,
    description: str,
    authorized_public: bool = False,
    brain_location: BrainLocation | None = None,
    subject_id: UUID | str | None = None,
    brain_region_id: UUID | str | None = None,
    license_id: UUID | str | None = None,
    cell_morphology_protocol_id: UUID | str | None = None,
    repair_pipeline_state: RepairPipelineType | None = None,
    published_in: str | None = None,
    lifecycle_status: EntityLifecycleStatus = EntityLifecycleStatus.active,
) -> CellMorphology:
    """Register a CellMorphology, resolving the referenced entities by id.

    A referenced entity that cannot be fetched is left unset.
    """

    def _get_entity(entity_id: UUID | str | None, entity_class: type[T]) -> T | None:
        if entity_id is None:
            return None
        try:
            return client.search_entity(
                entity_type=entity_class, query={"id": entity_id}
            ).one_or_none()
        except EntitySDKError:
            return None

    morphology_protocol = _get_entity(cell_morphology_protocol_id, CellMorphologyProtocol)
    morphology = CellMorphology(
        cell_morphology_protocol=cast("CellMorphologyProtocolUnion", morphology_protocol),
        repair_pipeline_state=repair_pipeline_state,
        name=name,
        description=description,
        subject=_get_entity(subject_id, Subject),
        license=_get_entity(license_id, License),
        brain_region=_get_entity(brain_region_id, BrainRegion),
        location=brain_location,
        legacy_id=None,
        authorized_public=authorized_public,
        published_in=published_in,
        lifecycle_status=lifecycle_status,
    )
    return client.register_entity(entity=morphology)


def register_morphology_with_assets_and_metrics(
    client: Client,
    morphology: CellMorphology,
    morphology_files: dict[str, Path],
    *,
    metrics_source_path: Path | None = None,
    extra_assets: dict[AssetLabel, Path] | None = None,
) -> CellMorphology:
    """Register a CellMorphology entity, upload assets, and compute metrics."""
    registered_morphology = client.register_entity(entity=morphology)
    entity_id = registered_morphology.id
    if entity_id is None:
        msg = "Registered morphology entity has no id"
        raise RuntimeError(msg)

    for file_path in morphology_files.values():
        upload_morphology_file(client, entity_id, file_path)

    if extra_assets:
        for asset_label, file_path in extra_assets.items():
            content_type = _get_content_type(file_path.suffix)
            client.upload_file(
                entity_id=entity_id,
                entity_type=CellMorphology,
                file_path=file_path,
                file_content_type=content_type,
                asset_label=asset_label,
            )

    analysis_path = metrics_source_path
    if analysis_path is None:
        analysis_path = morphology_files.get(".h5") or morphology_files.get(".swc")

    if analysis_path and analysis_path.exists():
        try:
            measurement_kinds = compute_morphometrics(analysis_path)
            register_morphometrics(client, entity_id, measurement_kinds)
        except Exception:  # ruff: ignore[blind-except]
            L.warning("Morphometrics computation failed for %s", entity_id, exc_info=True)

    return registered_morphology
