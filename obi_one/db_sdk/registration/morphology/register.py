"""Register cell morphologies with assets and morphometrics."""

import logging
import pathlib
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from uuid import UUID

from entitysdk import Client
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
from entitysdk.models.measurement_annotation import MeasurementKind
from entitysdk.types import (
    AssetLabel,
    ContentType,
    EntityLifecycleStatus,
    MeasurableEntity,
    RepairPipelineType,
)

from obi_one.scientific.library.morphology_measurement_annotation import compute_morphometrics

L = logging.getLogger(__name__)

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
    file_name: str | None = None,
    asset_label: AssetLabel = AssetLabel.morphology,
) -> Asset:
    """Upload a morphology file as an asset on the given entity.

    The asset is named ``file_name``, or after the file if it is not given. The content type is
    taken from the extension of the file.
    """
    content_type = _get_content_type(file_path.suffix)
    return client.upload_file(
        entity_id=entity_id,
        entity_type=CellMorphology,
        file_path=file_path,
        file_content_type=content_type,
        file_name=file_name,
        asset_label=asset_label,
    )


def upload_morphology_files(
    client: Client,
    entity_id: UUID,
    file_paths: Iterable[Path],
    *,
    asset_label: AssetLabel = AssetLabel.morphology,
) -> list[Asset]:
    """Upload several morphology files as assets on the given entity."""
    return [
        upload_morphology_file(client, entity_id, file_path, asset_label=asset_label)
        for file_path in file_paths
    ]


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
    cell_morphology_protocol: CellMorphologyProtocol,
    subject: Subject | None = None,
    brain_region: BrainRegion | None = None,
    license: License | None = None,
    brain_location: BrainLocation | None = None,
    authorized_public: bool = False,
    repair_pipeline_state: RepairPipelineType | None = None,
    published_in: str | None = None,
    lifecycle_status: EntityLifecycleStatus = EntityLifecycleStatus.active,
) -> CellMorphology:
    """Register a CellMorphology entity."""
    morphology = CellMorphology(
        cell_morphology_protocol=cell_morphology_protocol,
        repair_pipeline_state=repair_pipeline_state,
        name=name,
        description=description,
        subject=subject,
        license=license,
        brain_region=brain_region,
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

    upload_morphology_files(client, entity_id, morphology_files.values())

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
