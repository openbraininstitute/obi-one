"""Entity registration for Task 2 optimisation outputs.

Registers the TaskResult, EModel, and MEModel after BluePyEModel
has written checkpoints, figures, and ``final.json`` into the working directory.
"""

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import entitysdk
from bluepyemodel.emodel_pipeline.emodel import EModel as BPEMEModel, format_dict_for_resource
from bluepyemodel.emodel_pipeline.emodel_metadata import EModelMetadata
from entitysdk import MultipartDirectoryUploadTransferConfig
from entitysdk.models import License, TaskActivity, TaskResult
from entitysdk.registration.emodel import register_emodel
from entitysdk.registration.memodel import (
    register_memodel,
    register_memodel_calibration_result,
)
from entitysdk.registration.validation_result import (
    SUFFIX_TO_NAME,
    register_memodel_validation_results,
    register_validation_result,
)
from entitysdk.types import (
    ID,
    AssetLabel,
    ContentType,
    EntityLifecycleStatus,
    TaskResultType,
    ValidationStatus,
)

from obi_one.db_sdk import db_sdk
from obi_one.scientific.library.memodel_calibration_validation import (
    registrable_validation_results,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.config import (
    EModelOptimizationSingleConfig,
)
from obi_one.scientific.tasks.emodel_building.validation_scoring import (
    register_validation_results,
)

L = logging.getLogger(__name__)


@dataclass(frozen=True)
class OptimizationPipelineResults:
    """Outputs of ``run_optimization_pipeline`` consumed by registration.

    ``calibration``/``memodel_validation`` are the ME-model (BlueCelluLab) calibration and
    validation results; they are ``None`` when that compute failed, and
    ``validation_status`` (the MEModel status derived from ``memodel_validation``) then reports
    ``error``. ``emodel_validation`` is separate: the e-model e-feature score validation.
    """

    em_metrics: dict
    calibration: dict | None
    memodel_validation: dict | None
    validation_status: ValidationStatus
    emodel_validation: dict | None = None


@dataclass(frozen=True)
class RegisteredOptimizationOutputs:
    """IDs of entities registered after a local optimisation run."""

    task_result_id: str
    emodel_id: str
    memodel_id: str
    authorized_public: bool
    generated_ids: list[str]


def _feature_value(features: dict, efel_name: str) -> float | None:
    """Value of the ``final.json`` feature ``<protocol>.<location>.<efel_name>``, if any."""
    return next((v for k, v in features.items() if k.endswith(f".{efel_name}")), None)


def parse_final_json(final_path: Path, emodel_name: str, seed: int) -> dict:
    """Parse final.json (written by store_best_model) for score, currents and iteration.

    BluePyEModel's ``store_best_model`` writes ``final.json`` at the coordinate
    output root, one entry per optimised model keyed ``{emodel}__{iteration}__{seed}``,
    or ``{emodel}__{seed}`` without an iteration tag::

        {"L5PC__1": {"emodel": "L5PC", "seed": 1, "score": <sum of the objective
                     scores>, "fitness": {<objective>: <score>}, "features": {...},
                     "iteration": ..., ...}}

    A threshold-based (relative-amplitude) model has the holding and threshold currents
    its current searches found among the features (``bpo_holding_current``,
    ``bpo_threshold_current``); an absolute-amplitude model has neither, and they are
    ``None`` (the MEModel calibration computes them).

    Raises ValueError when the file or the seed's scored entry is missing: it is written
    just before, so either is a bug, and registering a default score would hide it.

    Returns a dict with keys: name, total_score, holding_current,
    threshold_current, iteration.
    """
    if not final_path.exists():
        msg = f"final.json not found at {final_path}."
        raise ValueError(msg)

    data = json.loads(final_path.read_text(encoding="utf-8"))
    entry = find_emodel_data(data, emodel_name, seed) if isinstance(data, dict) else None
    if entry is None or entry.get("score") is None:
        msg = (
            f"final.json at {final_path} has no scored entry for emodel={emodel_name!r}, "
            f"seed={seed}."
        )
        raise ValueError(msg)

    features = entry.get("features") or {}
    holding = _feature_value(features, "bpo_holding_current")
    threshold = _feature_value(features, "bpo_threshold_current")
    iteration = entry.get("iteration")
    return {
        "name": emodel_name,
        "total_score": float(entry["score"]),
        "holding_current": entry.get("holding_current") if holding is None else holding,
        "threshold_current": entry.get("threshold_current") if threshold is None else threshold,
        "iteration": "0" if iteration is None else str(iteration),
    }


def find_emodel_data(data: dict, emodel_name: str, seed: int) -> dict | None:
    """Return the ``final.json`` entry matching ``emodel_name`` and ``seed``, if any."""
    for entry in data.values():
        if (
            isinstance(entry, dict)
            and entry.get("emodel") == emodel_name
            and entry.get("seed") == seed
        ):
            return entry
    return None


def find_figure_files(figures_dir: Path) -> dict[os.PathLike, os.PathLike]:
    """Return the analysis figures by path relative to ``figures_dir``; there may be none."""
    figures: dict[os.PathLike, os.PathLike] = {
        p.relative_to(figures_dir): p for p in sorted(figures_dir.rglob("*")) if p.is_file()
    }
    if not figures:
        L.warning(
            "No analysis figures found under %s; registering the e-model without them.",
            figures_dir,
        )
    return figures


def _figure_kind(figure: Path) -> str:
    """BluePyEModel figure kind: the stem's suffix after the last ``__``, e.g. ``thumbnail``."""
    return figure.stem.rsplit("__", maxsplit=1)[-1].split(".")[0]


def register_thumbnail_fallback(
    *,
    client: entitysdk.Client,
    validation: dict,
    emodel_figures: list[Path],
    emodel_id: ID,
    authorized_public: bool,
) -> list[str]:
    """Register bluecellulab's thumbnail on the EModel if BluePyEModel made none.

    BluePyEModel makes one only with ``plot_thumbnail=True`` and when plotting works;
    the platform preview looks up ``ValidationResult(name="thumbnail")``. Returns the
    registered ID, if any.
    """
    if any(_figure_kind(figure) == "thumbnail" for figure in emodel_figures):
        return []
    figures = [
        Path(figure)
        for value in validation.values()
        if isinstance(value, dict) and value.get("name") == "thumbnail"
        for figure in value.get("figures", [])
    ]
    if not figures:
        return []
    result = register_validation_result(
        client=client,
        name="thumbnail",
        passed=True,
        validated_entity_id=emodel_id,
        authorized_public=authorized_public,
        figure_files=figures,
    )
    return [] if result is None else [str(result.id)]


def write_emodel_optimization_output(
    final_path: Path, emodel_name: str, seed: int, out_dir: Path
) -> Path:
    """Convert a ``final.json`` entry into the EModel optimisation-output resource format.

    ``final.json`` is BluePyEModel's LocalAccessPoint store (keyed by ``<emodel>__<seed>``,
    dict-valued fields). The ``emodel_optimization_output`` asset is expected in the
    resource format of ``EModel.as_dict()`` (``fitness``, ``parameter``, ``score``,
    ``features``, ``scoreValidation``, ``passedValidation``, ``seed``), written to
    ``emodel_optimization_output.json``.
    """
    data = json.loads(final_path.read_text(encoding="utf-8"))
    model_data = find_emodel_data(data, emodel_name, seed)
    if model_data is None:
        msg = f"No entry for emodel={emodel_name!r}, seed={seed} in {final_path}."
        raise ValueError(msg)

    metadata = EModelMetadata(
        emodel=model_data.get("emodel"),
        etype=model_data.get("etype"),
        ttype=model_data.get("ttype"),
        mtype=model_data.get("mtype"),
        species=model_data.get("species"),
        brain_region=model_data.get("brain_region"),
        iteration_tag=model_data.get("iteration"),
        synapse_class=model_data.get("synapse_class"),
    )
    emodel = BPEMEModel(
        parameter=model_data.get("parameters"),
        score=model_data.get("fitness"),
        features=model_data.get("features"),
        scoreValidation=model_data.get("validation_fitness"),
        passedValidation=model_data.get("validated"),
        seed=seed,
        emodel_metadata=metadata,
    )
    optimization_output = {
        "fitness": sum(emodel.scores.values()),
        "parameter": format_dict_for_resource(emodel.parameters),
        "score": format_dict_for_resource(emodel.scores),
        "features": format_dict_for_resource(emodel.features),
        "scoreValidation": format_dict_for_resource(emodel.scores_validation),
        "passedValidation": emodel.passed_validation,
        "seed": seed,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "emodel_optimization_output.json"
    out_path.write_text(json.dumps(optimization_output, indent=2), encoding="utf-8")
    return out_path


def upload_optimization_assets(
    coord_root: Path,
    task_result_id: ID,
) -> None:
    """Upload recipes, params, and the SONATA export to the TaskResult.

    Currently a no-op: entitycore's ``ALLOWED_ASSET_LABELS_PER_TASK_RESULT`` for
    ``TaskResultType.emodel_optimization__result`` only allows
    ``emodel_optimisation_checkpoint``, ``emodel_analysis_figures``, and
    ``emodel_analysis_summary`` (see entitycore ``app/db/types.py``). The labels this
    function used to pass — ``AssetLabel.task_result``, ``AssetLabel.neuron_mechanisms``,
    and ``AssetLabel.emodel_optimization_output`` — are not in that allow-list (the last
    one is reserved for the ``EModel`` entity, where ``register_emodel`` already uploads
    ``final.json`` under it) and every upload here raised a 422 ``ASSET_INVALID_SCHEMA``
    error. Re-enable once entitycore adds asset labels for recipes/params/SONATA on
    ``TaskResult``.
    """
    recipes_path = coord_root / "config" / "recipes.json"
    params_path = coord_root / "config" / "params" / "params.json"
    sonata_dir = coord_root / "export_emodels_sonata"
    if (
        recipes_path.exists()
        or params_path.exists()
        or (sonata_dir.exists() and any(sonata_dir.rglob("*")))
    ):
        L.warning(
            "Skipping upload of recipes.json/params.json/SONATA export to TaskResult(id=%s): "
            "entitycore has no allowed asset label for these on task_result_type "
            "'emodel_optimization__result'.",
            task_result_id,
        )


def register_emodel_validation(
    client: entitysdk.Client,
    *,
    summary: dict | None,
    emodel_id: ID,
    authorized_public: bool,
) -> list[str]:
    """Register the e-feature score validation of the EModel; return the result IDs.

    ``summary`` is ``None`` when no protocol was held out or scoring failed: nothing is
    registered, and a missing result means the EModel was not validated.
    """
    if summary is None:
        return []
    return register_validation_results(
        client=client,
        summary=summary,
        validated_entity_id=emodel_id,
        authorized_public=authorized_public,
    )


def register_output_entities(  # ruff: ignore[too-many-locals,too-many-statements]
    config: EModelOptimizationSingleConfig,
    coord_root: Path,
    db_client: entitysdk.Client,
    *,
    pipeline_results: OptimizationPipelineResults,
    trace_ids: list | None = None,
    execution_activity_id: str | None = None,
) -> RegisteredOptimizationOutputs:
    """Register TaskResult, EModel, MEModel (+ calibration/validation) in one pass.

    Uses the shared ``entitysdk.registration`` helper package so this local path and
    the remote launch-system worker register output entities identically.

    ``pipeline_results`` comes from :func:`task.run_optimization_pipeline` (which
    parses ``final.json`` and runs the calibration/validation subprocesses). When
    the calibration/validation results are present, a ``MEModelCalibrationResult``
    and per-test ``ValidationResult`` entities are registered against the MEModel,
    which itself is registered with the final ``validation_status``.
    """
    init = config.initialize
    emodel_name = init.emodel
    seed = int(config.optimization_settings.seed)  # ty:ignore[invalid-argument-type]

    # --- Gather metadata ---
    # Species and brain region come from the morphology entity, so the
    # registered emodel/me-model inherit the morphology's provenance.
    morph_entity = config.morphology.cell_morphology.entity(db_client=db_client)
    species_entity, brain_region_entity = config.morphology.cell_morphology.metadata_entities(
        db_client=db_client
    )

    # Fetch license (CC-BY-4.0)
    license_entity = db_client.search_entity(
        entity_type=License,
        query={"label": "CC BY 4.0"},
    ).one()

    # ETypeClass entity from user selection
    etype_class = init.etype.entity(db_client=db_client)

    # Determine authorized_public from execution activity if available
    authorized_public = False
    if execution_activity_id is not None:
        activity = db_client.get_entity(
            entity_id=UUID(execution_activity_id),
            entity_type=TaskActivity,
        )
        authorized_public = getattr(activity, "authorized_public", False)

    # --- Pipeline outputs ---
    final_path = coord_root / "final.json"
    em_metrics = pipeline_results.em_metrics
    calibration = pipeline_results.calibration
    validation = pipeline_results.memodel_validation
    validation_status = pipeline_results.validation_status

    # --- Collect file paths for helpers ---
    # Checkpoints: BluePyOpt writes .pkl files; task.py converts them to .h5
    # via bluepyemodel.tools.checkpoint_hdf5.convert_checkpoint before registration.
    # A missing checkpoint/summary means optimisation or storage did not actually
    # succeed (BluePyEModel can fail some of these steps without raising), so we fail
    # loudly here rather than silently registering an incomplete TaskResult. Figures are
    # optional: they may be switched off or have failed, and the e-model is still valid.
    checkpoint_dir = coord_root / "checkpoints"
    checkpoint_file = next(checkpoint_dir.rglob("*.h5"), None) if checkpoint_dir.exists() else None
    if checkpoint_file is None:
        msg = (
            f"No .h5 checkpoint found under {checkpoint_dir}. Optimisation did not "
            "produce a valid checkpoint; refusing to register an incomplete TaskResult."
        )
        raise RuntimeError(msg)

    figures_dir = coord_root / "figures"
    figure_files = find_figure_files(figures_dir)

    # Summary file: use final.json (written by store_best_model)
    emodel_summary_file = final_path
    if not emodel_summary_file.exists():
        msg = (
            f"final.json not found at {emodel_summary_file}. store_best_model did not "
            "produce a summary; refusing to register an incomplete TaskResult."
        )
        raise RuntimeError(msg)

    # EModel analysis figures are registered as ValidationResult assets by
    # register_emodel; entitysdk uploads them with extension-preserving names.
    # Only BluePyEModel figure kinds known to entitysdk are registered, including its
    # thumbnail (thumbnail generation looks up ValidationResult(name="thumbnail") on the
    # EModel).
    emodel_figures: list[Path] = [
        fp
        for fp in sorted(figures_dir.rglob("*"))
        if fp.is_file() and fp.suffix in {".pdf", ".png"} and _figure_kind(fp) in SUFFIX_TO_NAME
    ]

    # --- Register TaskResult ---
    # entitysdk's register_emodel_optimization_result uses iterdir() on
    # analysis_figures_dir, which only finds top-level files. BluePyEModel writes
    # figures into nested subdirectories (e.g. figures/L5PC/scores/all/), so we
    # inline the registration here and collect figure files recursively with rglob.
    task_result = db_client.register_entity(
        TaskResult(
            name=f"EModel Optimization Result — {emodel_name}",
            description=f"Optimisation + analysis + export for emodel '{emodel_name}'.",
            authorized_public=authorized_public,
            task_result_type=TaskResultType.emodel_optimization__result,
        )
    )
    db_client.upload_file(
        entity_id=task_result.id,
        entity_type=TaskResult,
        file_path=checkpoint_file,
        file_content_type=ContentType.application_x_hdf5,
        asset_label=AssetLabel.emodel_optimisation_checkpoint,
    )
    if figure_files:
        db_client.upload_directory(
            entity_id=task_result.id,
            entity_type=TaskResult,
            paths=figure_files,
            name="analysis_figures",
            label=AssetLabel.emodel_analysis_figures,
            transfer_config=MultipartDirectoryUploadTransferConfig(),
        )
    db_client.upload_file(
        entity_id=task_result.id,
        entity_type=TaskResult,
        file_path=emodel_summary_file,
        file_content_type=ContentType.application_json,
        asset_label=AssetLabel.emodel_analysis_summary,
    )
    L.info("TaskResult registered: %s", task_result.id)

    # --- Upload additional assets needed by task3 (export + validation) ---
    upload_optimization_assets(coord_root, task_result.id)

    # --- Collect ion channel model entities ---
    references = config.parameters_selection.ion_channel_model_references
    ion_channel_models = [reference.entity(db_client=db_client) for reference in references]

    # --- Register EModel via helper ---
    # Standalone HOC export is not produced; SONATA may still contain a HOC asset.
    sonata_dir = coord_root / "export_emodels_sonata"
    hoc_file = next(sonata_dir.rglob("*.hoc"), None) if sonata_dir.exists() else None
    emodel_entity = register_emodel(
        client=db_client,
        name=f"{emodel_name}",
        description=f"EModel from optimisation (emodel={emodel_name}).",
        authorized_public=authorized_public,
        species=species_entity,
        brain_region=brain_region_entity,
        license=license_entity,
        seed=seed,
        iteration=em_metrics["iteration"],
        score=em_metrics["total_score"],
        exemplar_morphology=morph_entity,
        ion_channel_models=ion_channel_models,
        lifecycle_status=EntityLifecycleStatus.active,
        etype_class=etype_class,
        hoc_file=hoc_file,  # ty:ignore[invalid-argument-type]
        emodel_summary_file=write_emodel_optimization_output(
            emodel_summary_file, emodel_name, seed, coord_root / "emodel_optimization_output"
        ),
        electrical_cell_recording_ids=trace_ids or [],
        validation_result_figure_files=emodel_figures,
        # Analysis figures are not tests. The platform's EModel verdict is the AND of
        # all its ValidationResults, so it comes from the e-feature score validation
        # registered below.
        validation_result_status=True,
    )
    L.info("EModel registered: %s", emodel_entity.id)

    # --- Register MEModel via helper ---
    memodel_entity = register_memodel(
        client=db_client,
        name=f"{emodel_name} MEModel",
        description=f"MEModel from optimisation (emodel={emodel_name}).",
        species=species_entity,
        brain_region=brain_region_entity,
        license=license_entity,
        morphology=morph_entity,
        emodel=emodel_entity,
        threshold_current=em_metrics["threshold_current"],
        holding_current=em_metrics["holding_current"],
        authorized_public=authorized_public,
        validation_status=validation_status,
        lifecycle_status=EntityLifecycleStatus.active,
    )
    L.info("MEModel registered: %s", memodel_entity.id)

    memodel_id = str(memodel_entity.id)
    generated_ids = [str(task_result.id), str(emodel_entity.id), memodel_id]

    # --- EModel e-feature score validation (held-out protocols) ---
    generated_ids.extend(
        register_emodel_validation(
            db_client,
            summary=pipeline_results.emodel_validation,
            emodel_id=emodel_entity.id,
            authorized_public=authorized_public,
        )
    )

    # --- MEModel calibration/validation results (computed pre-registration) ---
    if calibration is not None:
        calibration_result = register_memodel_calibration_result(
            client=db_client,
            calibrated_entity_id=memodel_entity.id,
            holding_current=calibration["holding_current"],
            threshold_current=calibration["rheobase"],
            rin=calibration.get("rin"),
            authorized_public=authorized_public,
        )
        if calibration_result is not None:
            generated_ids.append(str(calibration_result.id))
    if validation is not None:
        # The bluecellulab validations (with their thumbnail) belong to the MEModel; the
        # EModel carries its own analysis figures and e-feature validation, and gets
        # bluecellulab's thumbnail only when BluePyEModel made none.
        generated_ids.extend(
            register_thumbnail_fallback(
                client=db_client,
                validation=validation,
                emodel_figures=emodel_figures,
                emodel_id=emodel_entity.id,
                authorized_public=authorized_public,
            )
        )
        generated_ids.extend(
            str(result.id)
            for result in register_memodel_validation_results(
                client=db_client,
                memodel_id=memodel_entity.id,
                validation_dict=registrable_validation_results(validation),
                authorized_public=authorized_public,
            )
        )

    # --- Update TaskActivity with generated_ids ---
    if execution_activity_id is not None:
        db_sdk.update_execution_activity_with_generated(
            client=db_client,
            execution_activity_id=UUID(execution_activity_id),
            generated_ids=generated_ids,
        )

    return RegisteredOptimizationOutputs(
        task_result_id=str(task_result.id),
        emodel_id=str(emodel_entity.id),
        memodel_id=memodel_id,
        authorized_public=authorized_public,
        generated_ids=generated_ids,
    )
