"""Register cell morphologies with assets and morphometrics."""

import logging
from collections.abc import Generator, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from uuid import UUID

from entitysdk import Client
from entitysdk.downloaders.cell_morphology import MORPHOLOGY_CONTENT_TYPES
from entitysdk.exception import EntitySDKError
from entitysdk.models import CellMorphology, MeasurementAnnotation
from entitysdk.models.asset import Asset
from entitysdk.models.measurement_annotation import MeasurementKind
from entitysdk.types import AssetLabel, ContentType, MeasurableEntity

from obi_one.core.exception import OBIONEError
from obi_one.scientific.library.morphology_measurement_annotation import compute_morphometrics

L = logging.getLogger(__name__)

EXTENSION_CONTENT_TYPE_MAP: dict[str, ContentType] = {
    f".{file_format}": content_type
    for file_format, content_type in MORPHOLOGY_CONTENT_TYPES.items()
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
    file_stem: str | None = None,
    asset_label: AssetLabel = AssetLabel.morphology,
) -> list[Asset]:
    """Upload several morphology files as assets on the given entity.

    Each asset is named ``<file_stem><extension>``, or after its file if ``file_stem`` is not
    given.
    """
    return [
        upload_morphology_file(
            client,
            entity_id,
            file_path,
            file_name=None if file_stem is None else f"{file_stem}{file_path.suffix}",
            asset_label=asset_label,
        )
        for file_path in file_paths
    ]


def register_morphometrics(
    client: Client,
    entity_id: UUID,
    measurement_kinds: Iterable[MeasurementKind | dict[str, Any]],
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


def delete_morphology(client: Client, entity_id: UUID) -> bool:
    """Delete a morphology left incomplete by a failed registration.

    A failed delete is logged as a warning: entitycore lets only service maintainers delete a
    public entity, so it is expected for public ones.

    Returns:
        Whether the morphology was deleted.
    """
    try:
        client.delete_entity(entity_id=entity_id, entity_type=CellMorphology)
    except EntitySDKError:
        L.warning(
            "Could not delete morphology %s after a failed registration", entity_id, exc_info=True
        )
        return False
    return True


class MorphologyNotDeletedError(OBIONEError):
    """A registration failed, and the morphology it registered could not be deleted again.

    Chained from the error of the failed step.
    """

    def __init__(self, entity_id: UUID, error: Exception) -> None:
        """Name the morphology left behind and the error of the failed step."""
        super().__init__(
            f"Could not delete morphology {entity_id} after a failed registration: {error}"
        )
        self.entity_id = entity_id


@contextmanager
def delete_morphology_on_error(client: Client, entity_id: UUID) -> Generator[None]:
    """Delete a registered morphology if the block fails, and re-raise the error of the block.

    Raises:
        MorphologyNotDeletedError: when the morphology cannot be deleted either.
    """
    try:
        yield
    except Exception as err:
        if not delete_morphology(client, entity_id):
            raise MorphologyNotDeletedError(entity_id, err) from err
        raise


class MetricsMode(StrEnum):
    """How the morphometrics of a registered morphology are registered."""

    # A failure, including no file to compute them from, fails the registration.
    required = "required"
    # A failure is logged as a warning.
    best_effort = "best_effort"
    # None are registered.
    skip = "skip"


@dataclass(frozen=True)
class RegisteredMorphology:
    """A registered CellMorphology and the annotation of its morphometrics, if registered."""

    morphology: CellMorphology
    measurement_annotation: MeasurementAnnotation | None


def register_morphology_with_assets_and_metrics(
    client: Client,
    morphology: CellMorphology,
    morphology_files: Iterable[Path],
    *,
    named_files: Mapping[str, Path] | None = None,
    file_stem: str | None = None,
    metrics_source_path: Path | None = None,
    extra_assets: Mapping[AssetLabel, Path] | None = None,
    measurement_kinds: list[MeasurementKind] | None = None,
    metrics: MetricsMode = MetricsMode.best_effort,
) -> RegisteredMorphology:
    """Register a CellMorphology entity, upload its assets, and register its morphometrics.

    The morphology is deleted again if an asset cannot be uploaded, or, with
    ``MetricsMode.required``, if its morphometrics cannot be computed or registered.
    If it cannot be deleted either, a ``MorphologyNotDeletedError`` is raised instead of the error
    of the failed step.

    Args:
        client: entitysdk client.
        morphology: the entity to register.
        morphology_files: morphology files, uploaded as morphology assets named
            ``<file_stem><extension>``, or after the file if ``file_stem`` is not given.
        named_files: morphology files uploaded first, as morphology assets named by their keys.
        file_stem: stem of the assets of ``morphology_files``.
        metrics_source_path: the file to compute the morphometrics of, by default the .h5 or .swc
            file of ``morphology_files``.
        extra_assets: files uploaded as assets with the given labels.
        measurement_kinds: morphometrics to register, instead of computing them.
        metrics: how the morphometrics are registered.

    Raises:
        RuntimeError: when the registered morphology has no id.
    """
    registered_morphology = client.register_entity(entity=morphology)
    entity_id = registered_morphology.id
    if entity_id is None:
        msg = "Registered morphology entity has no id"
        raise RuntimeError(msg)

    morphology_files = list(morphology_files)
    analysis_path = metrics_source_path or next(
        (path for ext in (".h5", ".swc") for path in morphology_files if path.suffix == ext), None
    )
    measurement_annotation = None
    with delete_morphology_on_error(client, entity_id):
        for file_name, file_path in (named_files or {}).items():
            upload_morphology_file(client, entity_id, file_path, file_name=file_name)
        upload_morphology_files(client, entity_id, morphology_files, file_stem=file_stem)
        for asset_label, file_path in (extra_assets or {}).items():
            upload_morphology_file(client, entity_id, file_path, asset_label=asset_label)
        if metrics == MetricsMode.required:
            measurement_annotation = _register_morphometrics_of(
                client, entity_id, measurement_kinds, analysis_path
            )

    if metrics == MetricsMode.best_effort:
        try:
            measurement_annotation = _register_morphometrics_of(
                client, entity_id, measurement_kinds, analysis_path
            )
        except Exception:  # ruff: ignore[blind-except]
            L.warning("Morphometrics computation failed for %s", entity_id, exc_info=True)

    return RegisteredMorphology(registered_morphology, measurement_annotation)


def _register_morphometrics_of(
    client: Client,
    entity_id: UUID,
    measurement_kinds: list[MeasurementKind] | None,
    analysis_path: Path | None,
) -> MeasurementAnnotation:
    """Register the given morphometrics, or those of the file.

    Raises:
        FileNotFoundError: when no morphometrics are given and there is no file to compute them.
    """
    if measurement_kinds is not None:
        return register_morphometrics(client, entity_id, measurement_kinds)
    if analysis_path is None or not analysis_path.exists():
        msg = f"No morphology file to compute the morphometrics of morphology {entity_id} from"
        raise FileNotFoundError(msg)
    return register_morphometrics(client, entity_id, compute_morphometrics(analysis_path))
