"""Entity registration for Task 3 e-model validation outputs.

Registers one ``TaskResult`` holding the run summary and figures, an overall
``ValidationResult`` and one ``ValidationResult`` per validation protocol, all
validated against the EModel.

On the user's own private EModel, results of the same name are updated in place, so
the EModel carries the latest verdict (see :func:`result_name_suffix`). Anywhere else
(a public EModel, a colleague's, or results someone else registered) the run registers
private copies named with its date and time (see :func:`copy_suffix`).
"""

import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import entitysdk
from entitysdk.models import EModel, TaskActivity, TaskConfig, TaskResult, ValidationResult
from entitysdk.models.entity import Entity
from entitysdk.registration.validation_result import FIGURE_EXT_TO_CONTENT_TYPE
from entitysdk.types import AssetLabel, ContentType, TaskResultType

from obi_one.db_sdk import db_sdk
from obi_one.db_sdk.ownership import current_user_id, owned_by
from obi_one.scientific.tasks.emodel_building.task3_emodel_validation.blocks import (
    FROM_OPTIMISATION,
)
from obi_one.scientific.tasks.emodel_building.task3_emodel_validation.config import (
    EModelValidationSingleConfig,
)
from obi_one.scientific.tasks.emodel_building.task3_emodel_validation.staging import (
    StagedValidation,
    uses_optimisation_targets,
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


def result_name_suffix(
    config: EModelValidationSingleConfig,
    *,
    uses_optimisation_targets: bool,
) -> str:
    """Suffix naming the targets and settings of a Task 3 run that differ from the defaults.

    Used on the user's own private EModel, where results of the same name are updated in
    place. A run with the optimisation's own targets and default settings has no suffix:
    it replaces Task 2's results, and the EModel shows the latest verdict. Any other run
    is suffixed with what differs, e.g. ``" (threshold 3)"``, and replaces only its own
    earlier run.
    """
    settings = config.settings
    parts = []
    if not uses_optimisation_targets:
        parts.append(f"extraction {config.target_efeatures.task_result.id_str[:8]}")
    if settings.validation_protocols_only:
        parts.append("validation protocols only")
    if settings.validation_function != FROM_OPTIMISATION:
        parts.append(settings.validation_function)
    if settings.validation_threshold is not None:
        parts.append(f"threshold {settings.validation_threshold:g}")
    return f" ({', '.join(parts)})" if parts else ""


def as_utc(when: datetime) -> datetime:
    """``when`` in UTC; a naive datetime is taken to be UTC already."""
    return when.replace(tzinfo=UTC) if when.tzinfo is None else when.astimezone(UTC)


def copy_suffix(run_time: datetime, run_id: str | None = None) -> str:
    """Suffix of a run's private copies: a UTC date and time, e.g. ``" (02Dec2026_1435UTC)"``.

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


def sync_emodel_output_verdict(
    db_client: entitysdk.Client,
    emodel: EModel,
    summary: dict,
    work_dir: Path,
) -> None:
    """Refresh the validation verdict on the EModel's optimisation output asset.

    ``emodel_optimization_output`` records the verdict of the optimisation-time
    validation; a re-validation run supersedes it, so ``passedValidation`` and
    ``scoreValidation`` are rewritten with the latest summary. Only called after the
    run updated Task 2's results in place, so the asset and the results agree.

    A failure to read the asset changes nothing, so it is logged and the run goes on.
    Replacing it deletes the old file before uploading the new one, so a failure there
    raises: the EModel may have lost its optimisation output, which later Task 3 runs
    need. The updated file is kept in ``work_dir`` to restore it.
    """
    from bluepyemodel.emodel_pipeline.emodel import (  # ruff: ignore[import-outside-top-level]
        format_dict_for_resource,
    )

    try:
        asset = db_sdk.get_entity_asset_by_label(
            client=db_client,
            config=emodel,
            asset_label=AssetLabel.emodel_optimization_output,
        )
        data = json.loads(
            db_client.download_content(entity_id=emodel.id, entity_type=EModel, asset_id=asset.id)
        )
    except Exception:  # ruff: ignore[blind-except]
        L.exception(
            "Could not read the optimisation output of EModel %s; its verdict is not "
            "updated (the ValidationResults carry it).",
            emodel.id,
        )
        return
    score_validation = {
        feature_name: feature["score"]
        for protocol in summary["protocols"].values()
        if protocol.get("validation")
        for feature_name, feature in protocol.get("features", {}).items()
    }
    data["passedValidation"] = bool(summary["passed"])
    data["scoreValidation"] = format_dict_for_resource(score_validation)

    updated_path = work_dir / Path(asset.path).name
    updated_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        db_client.update_asset_file(
            entity_id=emodel.id,
            entity_type=EModel,
            asset_id=asset.id,
            file_path=updated_path,
            file_content_type=ContentType.application_json,
        )
    except Exception as e:
        msg = (
            f"Replacing the optimisation output of EModel {emodel.id} failed; the asset may "
            f"be gone. The updated file is {updated_path}."
        )
        raise RuntimeError(msg) from e
    L.info(
        "EModel %s optimisation output verdict updated (passedValidation=%s).",
        emodel.id,
        data["passedValidation"],
    )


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


def _all_owned(entities: Iterable[Entity], *, user_id: UUID, project_id: UUID | None) -> bool:
    return all(owned_by(e, user_id=user_id, project_id=project_id) for e in entities)


@dataclass(frozen=True)
class ResultPlan:
    """Names of a run's ValidationResults and whether existing ones are updated in place."""

    suffix: str
    specs: list[ValidationResultSpec]
    existing: dict[str, list[ValidationResult]]
    in_place: bool


def plan_results(
    db_client: entitysdk.Client,
    config: EModelValidationSingleConfig,
    staged: StagedValidation,
    summary: dict,
    *,
    figures: list[Path],
    run_time: datetime,
    details: dict,
) -> ResultPlan:
    """Decide the result names: in place on the user's own results, else private copies.

    Everything is checked here, before anything is registered, so a failure leaves no
    orphan TaskResult.
    """
    emodel = staged.provenance.emodel
    ownership = {
        "user_id": current_user_id(db_client),
        "project_id": getattr(db_client.project_context, "project_id", None),
    }
    suffix = result_name_suffix(
        config,
        uses_optimisation_targets=uses_optimisation_targets(config, staged.provenance.config),
    )
    specs = validation_result_specs(
        summary, name_suffix=suffix, figure_files=figures, run_info=details
    )
    existing = existing_validation_results(db_client, specs, emodel.id)
    in_place = owned_by(emodel, **ownership) and _all_owned(
        (r for matches in existing.values() for r in matches), **ownership
    )
    if not in_place:
        # Copies are always new and never updated: when another run (e.g. another
        # coordinate of the same scan) took the name, this run's ID is added.
        activity_id = details.get("execution_activity_id")
        run_id = str(activity_id)[:8] if activity_id else uuid4().hex[:8]
        # A retried activity has the same start time and ID: fall back to a random ID.
        candidates = (
            copy_suffix(run_time),
            copy_suffix(run_time, run_id),
            copy_suffix(run_time, uuid4().hex[:8]),
        )
        for suffix in candidates:
            specs = validation_result_specs(
                summary, name_suffix=suffix, figure_files=figures, run_info=details
            )
            existing = existing_validation_results(db_client, specs, emodel.id)
            if not any(existing.values()):
                break
        else:
            msg = (
                f"ValidationResults named with {suffix.strip()} already exist on EModel "
                f"{emodel.id}; run the validation again."
            )
            raise ValueError(msg)
        L.info(
            "EModel %s or its results are not the user's own; registering private copies "
            "named with %r.",
            emodel.id,
            suffix,
        )
    ambiguous = sorted(name for name, matches in existing.items() if len(matches) > 1)
    if ambiguous:
        msg = (
            f"Several ValidationResults named {ambiguous} exist for EModel {emodel.id}; "
            "cannot choose the one to update."
        )
        raise ValueError(msg)
    return ResultPlan(suffix=suffix, specs=specs, existing=existing, in_place=in_place)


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
    """Register the TaskResult and ValidationResults of an e-model validation run.

    The results are updated in place only when the EModel and every existing result of
    the same name are the user's own (:func:`owned_by`); otherwise the run registers
    private copies named with its date and time.
    """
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
        config,
        staged,
        summary,
        figures=figures,
        run_time=run_time,
        details=details,
    )
    suffix = plan.suffix
    if not plan.in_place:
        authorized_public = False

    # The ValidationResults go first and the TaskResult last, so a failure part-way
    # leaves no TaskResult without results; the activity records whatever was written.
    generated_ids: list[str] = []
    try:
        write_validation_results(
            client=db_client,
            specs=plan.specs,
            existing=plan.existing,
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
    # The optimisation output holds Task 2's verdict: refresh it only when this run
    # replaced Task 2's results (own EModel, default targets and settings).
    if plan.in_place and not suffix:
        sync_emodel_output_verdict(db_client, emodel, summary, coord_root)
    return RegisteredValidationOutputs(
        task_result_id=str(task_result.id), generated_ids=generated_ids
    )
