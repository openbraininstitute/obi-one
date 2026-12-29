"""Registration of test results as ValidationResult entities.

Handles:
- Existing-result behavior (skip or update)
- Duplicate-match detection
- Entity creation and updates via entitysdk
- Figure/asset upload and replacement
- Validation details upload
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from uuid import UUID

from bluecellulab.validation.base import TestResult
from entitysdk import Client
from entitysdk.exception import EntitySDKError
from entitysdk.models import Entity, TaskActivity, ValidationResult
from entitysdk.types import ActivityStatus, AssetLabel, ContentType, TaskActivityType
from entitysdk.utils.http import HTTPStatusError

from obi_one.db_sdk import db_sdk

logger = logging.getLogger(__name__)


class ValidationResultAlreadyExistsError(ValueError):
    """Raised when multiple matching ValidationResults are found."""


class ValidationResultPermissionError(PermissionError):
    """Raised when the user is not authorized to overwrite an existing ValidationResult.

    This typically means the existing result (or one of its assets) is owned by
    another user or a service account, so it cannot be updated or its assets
    replaced with the current credentials.
    """


def _write_refusal_status(exc: EntitySDKError) -> int | None:
    """Return the HTTP status if the server refused a write the caller may not make, else None.

    entitycore answers 404 when updating an entity of another project, and 403 when deleting
    one of its assets. A 404 can also mean the entity or asset is really gone.
    """
    cause = exc.__cause__
    if isinstance(cause, HTTPStatusError) and cause.response.status_code in {
        HTTPStatus.FORBIDDEN,
        HTTPStatus.NOT_FOUND,
    }:
        return cause.response.status_code
    return None


@dataclass
class RegisteredResult:
    """A ValidationResult that was processed on the platform.

    Attributes:
        entity_id: The platform-assigned ID. For skipped or updated results, this is
            the existing entity ID.
        test_result: The original test result.
        skipped: True if registration was skipped because the result already exists.
        updated: True if an existing result was updated in place.
        entity: The platform entity for the result, or None when registration failed.
            For skipped results this is the existing, unmodified entity.
    """

    entity_id: str | None
    test_result: TestResult
    skipped: bool = False
    updated: bool = False
    entity: ValidationResult | None = None


def _find_existing(
    client: Client,
    name: str,
    validated_entity_id: UUID,
) -> ValidationResult | None:
    """Find the single result matching a validation name and target entity.

    Matching is by validation name and entity only, not by protocol. This is
    intentional: a validation name (e.g. "Spiking Validation") is one logical
    verdict per model. A cell is validated under the single profile appropriate
    to its e-type -- for example the thalamic profile holds at -65 mV before the
    step to inactivate T-type Ca, which a standard profile does not -- so there
    is exactly one correct protocol per cell and therefore one result per name.
    Running a second profile that emits the same name on the same entity is
    treated as a re-registration of that one verdict, not as a distinct result.
    """
    iterator = client.search_entity(
        entity_type=ValidationResult,
        query={"name": name, "validated_entity_id": validated_entity_id},
    )
    matches = list(iterator.all())
    if len(matches) > 1:
        msg = (
            f"Multiple ValidationResults named {name!r} exist for "
            f"validated entity {validated_entity_id}; refusing to choose one."
        )
        raise ValidationResultAlreadyExistsError(msg)
    return matches[0] if matches else None


def _result_id(validation_result: ValidationResult) -> UUID:
    """Return a result ID or fail if the server returned an invalid entity."""
    if validation_result.id is None:
        msg = "ValidationResult has no platform-assigned ID"
        raise RuntimeError(msg)
    return validation_result.id


def _upload_figures(
    client: Client,
    entity_id: UUID,
    figures: list[Path],
) -> None:
    """Upload figure files as assets on the ValidationResult entity."""
    for fig_path in figures:
        resolved_path = Path(fig_path)
        if not resolved_path.exists():
            logger.warning("Figure not found, skipping: %s", resolved_path)
            continue

        if resolved_path.suffix == ".pdf":
            content_type = ContentType.application_pdf
        elif resolved_path.suffix == ".png":
            content_type = ContentType.image_png
        else:
            logger.warning("Unsupported figure format, skipping: %s", resolved_path)
            continue

        client.upload_file(
            entity_id=entity_id,
            entity_type=ValidationResult,
            file_path=resolved_path,
            file_content_type=content_type,
            asset_label=AssetLabel.validation_result_figure,
        )


def _upload_details(
    client: Client,
    entity_id: UUID,
    name: str,
    details: str,
    out_dir: Path,
) -> None:
    """Upload validation details as a text file asset."""
    if not details:
        return

    details_fname = f"{name.replace(' ', '')}_validation_details.txt"
    details_path = Path(out_dir) / details_fname
    details_path.write_text(details)

    client.upload_file(
        entity_id=entity_id,
        entity_type=ValidationResult,
        file_path=details_path,
        file_content_type=ContentType.text_plain,
        asset_label=AssetLabel.validation_result_details,
    )


def _delete_validation_assets(client: Client, entity_id: UUID) -> None:
    """Delete old validation figures and details before uploading replacements."""
    assets = client.get_entity_assets(
        entity_id=entity_id,
        entity_type=ValidationResult,
    ).all()
    replaceable_labels = {
        AssetLabel.validation_result_figure,
        AssetLabel.validation_result_details,
    }
    for asset in assets:
        if asset.label not in replaceable_labels:
            continue
        if asset.id is None:
            msg = "ValidationResult asset has no platform-assigned ID"
            raise RuntimeError(msg)
        client.delete_asset(
            entity_id=entity_id,
            entity_type=ValidationResult,
            asset_id=asset.id,
        )


def _update_existing(
    client: Client,
    existing: ValidationResult,
    test_result: TestResult,
    validated_entity_id: UUID,
    out_dir: Path | None,
    description: str | None,
) -> ValidationResult:
    """Update a result in place, replace its validation artifacts and return it.

    Raises:
        ValidationResultPermissionError: If the existing result or its assets are
            owned by another user and cannot be updated/replaced (HTTP 403 or 404).
    """
    entity_id = _result_id(existing)
    # The details text is persisted separately as an asset via _upload_details below,
    # so it is not sent here; the update endpoint rejects unknown fields with a 422.
    attrs: dict[str, object] = {
        "name": test_result.name,
        "passed": test_result.passed,
        "validated_entity_id": validated_entity_id,
    }
    # Without a new description the existing one is kept rather than cleared.
    if description is not None:
        attrs["description"] = description
    try:
        updated = client.update_entity(
            entity_id=entity_id,
            entity_type=ValidationResult,
            attrs_or_entity=attrs,
        )

        # Asset replacement is intentionally explicit. The EntitySDK update operation
        # only patches entity fields and does not remove stale figures or details.
        _delete_validation_assets(client, entity_id)
        _upload_figures(client, entity_id, test_result.figures)
        if out_dir:
            _upload_details(client, entity_id, test_result.name, test_result.details, out_dir)
    except EntitySDKError as exc:
        if (status := _write_refusal_status(exc)) is not None:
            msg = (
                f"Not authorized to overwrite ValidationResult '{test_result.name}' "
                f"(id={entity_id}), or it was not found (HTTP {status}). It is likely owned "
                f"by another user or a service account, or was deleted in the meantime. "
                f"Ask the owner to update it, or register the result under an entity you own."
            )
            raise ValidationResultPermissionError(msg) from exc
        raise
    return updated


def register_outcome(
    client: Client,
    test_result: TestResult,
    validated_entity_id: str,
    *,
    out_dir: Path | None = None,
    overwrite_existing: bool = False,
    description: str | None = None,
) -> RegisteredResult:
    """Register or optionally update a single TestResult.

    Args:
        client: entitysdk Client instance.
        test_result: The test result to register.
        validated_entity_id: The entity ID that was validated.
        out_dir: Directory for writing temporary detail files.
        overwrite_existing: If False, skip a matching result. If True, update the
            matching result in place while preserving its platform ID.
        description: Plain-text description of what the test ran. When None, a new
            result gets an empty description and an updated one keeps its existing
            description.

    Returns:
        A RegisteredResult indicating whether the result was created, updated, or skipped.
    """
    validated_entity_uuid = UUID(validated_entity_id)
    existing = _find_existing(client, test_result.name, validated_entity_uuid)

    should_overwrite = overwrite_existing

    if existing is not None:
        existing_id = _result_id(existing)
        if not should_overwrite:
            logger.warning(
                "ValidationResult '%s' already exists for entity %s; skipping and "
                "keeping the existing result. The new result (possibly from a "
                "different profile or run) is NOT stored. Pass overwrite_existing=True "
                "to replace it.",
                test_result.name,
                validated_entity_id,
            )
            return RegisteredResult(
                entity_id=str(existing_id),
                test_result=test_result,
                skipped=True,
                entity=existing,
            )

        updated = _update_existing(
            client,
            existing,
            test_result,
            validated_entity_uuid,
            out_dir,
            description,
        )
        logger.info(
            "Updated ValidationResult '%s' (id=%s, passed=%s)",
            test_result.name,
            existing_id,
            test_result.passed,
        )
        return RegisteredResult(
            entity_id=str(existing_id),
            test_result=test_result,
            updated=True,
            entity=updated,
        )

    # Details are persisted as an asset via _upload_details, not as an entity field.
    validation_result = ValidationResult(
        name=test_result.name,
        # entitycore rejects a null description on create.
        description=description or "",
        passed=test_result.passed,
        validated_entity_id=validated_entity_uuid,
    )
    registered = client.register_entity(entity=validation_result)
    entity_id = _result_id(registered)

    _upload_figures(client, entity_id, test_result.figures)
    if out_dir:
        _upload_details(client, entity_id, test_result.name, test_result.details, out_dir)

    logger.info(
        "Registered ValidationResult '%s' (id=%s, passed=%s)",
        test_result.name,
        entity_id,
        test_result.passed,
    )

    return RegisteredResult(
        entity_id=str(entity_id),
        test_result=test_result,
        entity=registered,
    )


def register_outcomes(
    client: Client,
    test_results: list[TestResult],
    validated_entity_id: str,
    *,
    out_dir: Path | None = None,
    overwrite_existing: bool = False,
    descriptions: Mapping[str, str] | None = None,
) -> list[RegisteredResult]:
    """Register multiple test results using one overwrite policy.

    Args:
        client: entitysdk Client instance.
        test_results: List of test results.
        validated_entity_id: The entity ID that was validated.
        out_dir: Directory for writing temporary detail files.
        overwrite_existing: If False, skip matching results. If True, update matching
            results in place while preserving their platform IDs.
        descriptions: Plain-text descriptions keyed by test result name. A new result
            without an entry gets an empty description; an updated one keeps its
            existing description.

    Returns:
        List of RegisteredResult objects.

    Raises:
        ValidationResultAlreadyExistsError: If multiple matching results are found.
    """
    results = []
    for test_result in test_results:
        try:
            result = register_outcome(
                client,
                test_result,
                validated_entity_id,
                out_dir=out_dir,
                overwrite_existing=overwrite_existing,
                description=(descriptions or {}).get(test_result.name),
            )
            results.append(result)
        except ValidationResultAlreadyExistsError:
            # Duplicate matching entities indicate inconsistent persisted state and
            # must not be converted into a generic failed result.
            raise
        except ValidationResultPermissionError as exc:
            # A permission problem is actionable but not a crash: report it clearly
            # for this result and continue with the rest of the batch.
            logger.warning("%s", exc)
            results.append(RegisteredResult(entity_id=None, test_result=test_result))
        except Exception:
            logger.exception(
                "Failed to register ValidationResult '%s' for entity %s",
                test_result.name,
                validated_entity_id,
            )
            results.append(RegisteredResult(entity_id=None, test_result=test_result))
    return results


def generated_entities(registered: list[RegisteredResult]) -> list[Entity]:
    """Return the ValidationResults a run created or updated.

    Skipped results are left out: they already existed and were not produced by the
    run, so they cannot be generated by its activity. Failed results have no entity.
    """
    return [r.entity for r in registered if r.entity is not None and not r.skipped]


def register_execution_activity(
    *,
    client: Client,
    activity_type: TaskActivityType,
    used: Entity,
    start_time: datetime,
    registered: list[RegisteredResult],
) -> TaskActivity:
    """Register the TaskActivity that links a run to the ValidationResults it produced.

    The activity is created in one call, already final: ``start_time`` is the run's start,
    ``end_time`` is now (UTC), and the status is ``error`` when any result failed to register
    and ``done`` otherwise. Launched tasks go through ``running`` because their activity
    exists while the job runs. Here the activity is created only after the run finished, so
    that lifecycle adds no information, and a failed final update would leave the activity
    stuck in ``running``. Launched activities have the TaskConfig as ``used``. Direct use
    has no TaskConfig, so ``used`` is the validated entity.

    Args:
        client: entitysdk Client instance.
        activity_type: The task activity type recorded on the activity.
        used: The validated entity.
        start_time: When the run started.
        registered: Outcomes returned by ``register_outcomes``.

    Returns:
        The registered TaskActivity.
    """
    failed = any(r.entity_id is None for r in registered)
    return db_sdk.create_generic_activity(
        client=client,
        used=[used],
        activity_type=activity_type,
        activity_status=ActivityStatus.error if failed else ActivityStatus.done,
        generated=generated_entities(registered),
        start_time=start_time,
        end_time=datetime.now(UTC),
    )
