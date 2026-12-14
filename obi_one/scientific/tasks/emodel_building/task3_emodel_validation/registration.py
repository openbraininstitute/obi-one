"""Entity registration for Task 3 e-model validation outputs.

Registers one ``TaskResult`` holding the run summary and figures, an overall
``ValidationResult`` and one ``ValidationResult`` per validation protocol, all
validated against the EModel.

Results are append-only: every run registers new ones, named with its date and time
(see :func:`run_suffix`), and never updates earlier results or the EModel's assets.
"""

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import entitysdk
from entitysdk.models import EModel, TaskActivity, TaskConfig, TaskResult
from entitysdk.registration.validation_result import FIGURE_EXT_TO_CONTENT_TYPE
from entitysdk.types import AssetLabel, ContentType, TaskResultType

from obi_one.db_sdk import db_sdk
from obi_one.scientific.tasks.emodel_building.task3_emodel_validation.config import (
    EModelValidationSingleConfig,
)
from obi_one.scientific.tasks.emodel_building.task3_emodel_validation.staging import (
    StagedValidation,
)
from obi_one.scientific.tasks.emodel_building.validation_scoring import (
    ValidationResultSpec,
    existing_validation_results,
    validation_result_specs,
    write_validation_results,
)

L = logging.getLogger(__name__)

SUMMARY_FILENAME = "emodel_validation_summary.txt"
# Fixed English month abbreviations; strftime's %b follows the locale.
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(frozen=True)
class RegisteredValidationOutputs:
    """IDs of entities registered after a validation run."""

    task_result_id: str
    generated_ids: list[str]


def as_utc(when: datetime) -> datetime:
    """``when`` in UTC; a naive datetime is taken to be UTC already."""
    return when.replace(tzinfo=UTC) if when.tzinfo is None else when.astimezone(UTC)


def run_suffix(run_time: datetime, run_id: str | None = None) -> str:
    """Suffix of a run's result names: a UTC date and time, e.g. ``" (02Dec2026_1435UTC)"``.

    ``run_time`` is the start time of the execution activity (set when the job is
    submitted) or, for a run without one, the time of registration. ``run_id`` is added
    when another run already took the name, e.g. ``" (02Dec2026_1435UTC, a1b2c3d4)"``.

    The run's settings are in each result's details, not in the name.
    """
    when = as_utc(run_time)
    stamp = f"{when.day:02d}{MONTHS[when.month - 1]}{when.year}_{when:%H%M}UTC"
    return f" ({stamp}, {run_id})" if run_id else f" ({stamp})"


def figure_files(figures_dir: Path) -> list[Path]:
    """Return the uploadable figure files produced by the validation run."""
    if not figures_dir.exists():
        return []
    return [p for p in sorted(figures_dir.rglob("*")) if p.suffix in FIGURE_EXT_TO_CONTENT_TYPE]


def run_info(
    db_client: entitysdk.Client,
    config: EModelValidationSingleConfig,
    run_time: datetime,
    execution_activity_id: str | None,
) -> dict:
    """Where a result comes from, for its details: date, activity, task config, campaign.

    Platform and notebook runs attach the single TaskConfig to the config
    (``obi_one/core/run_tasks.py``); a config run without one has no IDs to report.
    """
    task_config = config.single_entity
    campaign = None
    if isinstance(task_config, TaskConfig) and task_config.task_config_generator_id is not None:
        campaign = db_client.get_entity(
            entity_id=task_config.task_config_generator_id, entity_type=TaskConfig
        )
    return {
        "date": as_utc(run_time).isoformat(timespec="seconds"),
        "execution_activity_id": execution_activity_id,
        "task_config_id": None if task_config is None else str(task_config.id),
        "campaign_id": None if campaign is None else str(campaign.id),
        "campaign_name": None if campaign is None else campaign.name,
        "target_efeatures_task_result_id": config.target_efeatures.task_result.id_str,
    }


@dataclass(frozen=True)
class ResultPlan:
    """Names of a run's ValidationResults."""

    suffix: str
    specs: list[ValidationResultSpec]


def plan_results(
    db_client: entitysdk.Client,
    staged: StagedValidation,
    summary: dict,
    *,
    figures: list[Path],
    run_time: datetime,
    details: dict,
) -> ResultPlan:
    """Name the run's results with its date and time, unused on the EModel.

    Checked before anything is registered, so a failure leaves no orphan TaskResult.
    When another run (e.g. another coordinate of the same scan) took the name, this
    run's ID is added.
    """
    emodel = staged.provenance.emodel
    activity_id = details.get("execution_activity_id")
    run_id = str(activity_id)[:8] if activity_id else uuid4().hex[:8]
    # A retried activity has the same start time and ID: fall back to a random ID.
    candidates = (
        run_suffix(run_time),
        run_suffix(run_time, run_id),
        run_suffix(run_time, uuid4().hex[:8]),
    )
    for suffix in candidates:
        specs = validation_result_specs(
            summary, name_suffix=suffix, figure_files=figures, run_info=details
        )
        if not any(existing_validation_results(db_client, specs, emodel.id).values()):
            return ResultPlan(suffix=suffix, specs=specs)
    msg = (
        f"ValidationResults named with {suffix.strip()} already exist on EModel "
        f"{emodel.id}; run the validation again."
    )
    raise ValueError(msg)


def write_summary(coord_root: Path, details: dict, summary: dict) -> Path:
    """Write the run summary (with where it comes from) for the TaskResult."""
    summary_path = coord_root / SUMMARY_FILENAME
    summary_path.write_text(json.dumps({"run": details, **summary}, indent=2), encoding="utf-8")
    return summary_path


def register_task_result(
    db_client: entitysdk.Client,
    *,
    name: str,
    emodel: EModel,
    summary_path: Path,
    figures: list[Path],
    authorized_public: bool,
) -> TaskResult:
    """Register the run's TaskResult with its summary and figures."""
    task_result = db_client.register_entity(
        TaskResult(
            name=name,
            description=f"BluePyEModel score validation of EModel {emodel.id}.",
            authorized_public=authorized_public,
            task_result_type=TaskResultType.optimized_emodel_analysis_validation__result,
        )
    )
    db_client.upload_file(
        entity_id=task_result.id,
        entity_type=TaskResult,
        file_path=summary_path,
        file_content_type=ContentType.text_plain,
        asset_label=AssetLabel.validation_result_details,
    )
    for figure in figures:
        db_client.upload_file(
            entity_id=task_result.id,
            entity_type=TaskResult,
            file_path=figure,
            file_content_type=FIGURE_EXT_TO_CONTENT_TYPE[figure.suffix],
            asset_label=AssetLabel.validation_result_figure,
        )
    L.info("TaskResult registered: %s", task_result.id)
    return task_result


def register_output_entities(
    config: EModelValidationSingleConfig,
    coord_root: Path,
    db_client: entitysdk.Client,
    *,
    staged: StagedValidation,
    summary: dict,
    figures_dir: Path,
    execution_activity_id: str | None = None,
) -> RegisteredValidationOutputs:
    """Register the TaskResult and new ValidationResults of an e-model validation run."""
    authorized_public = False
    run_time = datetime.now(UTC)
    if execution_activity_id is not None:
        activity = db_client.get_entity(
            entity_id=UUID(execution_activity_id),
            entity_type=TaskActivity,
        )
        authorized_public = getattr(activity, "authorized_public", False)
        run_time = getattr(activity, "start_time", None) or run_time

    emodel = staged.provenance.emodel
    figures = figure_files(figures_dir)
    details = run_info(db_client, config, run_time, execution_activity_id)
    plan = plan_results(
        db_client,
        staged,
        summary,
        figures=figures,
        run_time=run_time,
        details=details,
    )
    suffix = plan.suffix

    # The ValidationResults go first and the TaskResult last, so a failure part-way
    # leaves no TaskResult without results; the activity records whatever was written.
    generated_ids: list[str] = []
    try:
        write_validation_results(
            client=db_client,
            specs=plan.specs,
            validated_entity_id=emodel.id,
            authorized_public=authorized_public,
            generated=generated_ids,
        )
        task_result = register_task_result(
            db_client,
            name=f"EModel Validation Result — {emodel.name}{suffix}",
            emodel=emodel,
            summary_path=write_summary(coord_root, details, summary),
            figures=figures,
            authorized_public=authorized_public,
        )
        generated_ids.append(str(task_result.id))
    finally:
        if execution_activity_id is not None and generated_ids:
            db_sdk.update_execution_activity_with_generated(
                client=db_client,
                execution_activity_id=UUID(execution_activity_id),
                generated_ids=generated_ids,
            )
    return RegisteredValidationOutputs(
        task_result_id=str(task_result.id), generated_ids=generated_ids
    )
