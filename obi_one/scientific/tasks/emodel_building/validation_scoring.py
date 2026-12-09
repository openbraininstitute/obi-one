"""BluePyEModel e-feature score validation shared by Task 2 and Task 3."""

import json
import logging
import os
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from multiprocessing import get_context
from pathlib import Path
from typing import Any

import entitysdk
from entitysdk.models import ValidationResult
from entitysdk.registration.validation_result import (
    register_validation_result,
    update_validation_result,
)
from entitysdk.types import ID

L = logging.getLogger(__name__)

OVERALL_RESULT_NAME = "E-feature score validation"
PROTOCOL_RESULT_PREFIX = "E-feature validation"


@dataclass(frozen=True)
class ResolvedValidationSettings:
    """Validation protocols and scoring after all defaults are applied."""

    validation_protocols: list[str]
    validation_protocols_only: bool
    validation_function: str
    validation_threshold: float


def flagged_validation_protocols(features_path: Path) -> list[str]:
    """Return the protocols flagged ``validation`` in a fitness-calculator configuration.

    Task 1 flags the amplitudes marked ``is_validation``; these protocols are excluded
    from the optimisation even when Task 2 lists no validation protocols.
    """
    data = json.loads(features_path.read_text(encoding="utf-8"))
    return [p["name"] for p in data.get("protocols", []) if p.get("validation")]


def mark_validation_protocols(features_path: Path, validation_protocols: list[str]) -> None:
    """Align each protocol's ``validation`` flag with the chosen validation protocols.

    BluePyEModel skips flagged protocols but filters their e-features by the recipe's
    ``validation_protocols``; the two must agree or the evaluator cannot be built.
    """
    from bluepyemodel.tools.utils import (  # ruff: ignore[import-outside-top-level]
        are_same_protocol,
    )

    data = json.loads(features_path.read_text(encoding="utf-8"))
    for protocol in data.get("protocols", []):
        protocol["validation"] = any(
            are_same_protocol(protocol.get("name"), name) for name in validation_protocols
        )
    features_path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def aggregate(scores: list[float], validation_function: str) -> float:
    """Aggregate e-feature scores the way BluePyEModel's validation functions do."""
    from numpy import max as np_max, mean as np_mean  # ruff: ignore[import-outside-top-level]

    if not scores:
        msg = "Cannot aggregate an empty list of scores."
        raise ValueError(msg)
    if validation_function == "max_score":
        return float(np_max(scores))
    if validation_function == "mean_score":
        return float(np_mean(scores))
    msg = f"Unknown validation function {validation_function!r}."
    raise ValueError(msg)


def not_validated_summary(reason: str) -> dict:
    """Summary of an e-feature validation that did not run: failed, with the reason.

    Registered like a real summary, so the EModel shows that it was not validated
    instead of passing on its analysis figures alone.
    """
    return {"passed": False, "not_run": reason, "settings": {}, "protocols": {}}


def summarise_model(model: Any, settings: ResolvedValidationSettings) -> dict:
    """Build the per-protocol and overall validation summary of a scored BPEM EModel."""
    from bluepyemodel.tools.utils import (  # ruff: ignore[import-outside-top-level]
        get_protocol_name,
    )

    all_scores = {**model.scores, **model.scores_validation}
    protocols: dict[str, dict] = {}
    for feature_name, score in sorted(all_scores.items()):
        protocol = get_protocol_name(feature_name)
        entry = protocols.setdefault(
            protocol,
            {"validation": feature_name in model.scores_validation, "features": {}},
        )
        entry["features"][feature_name] = {
            "score": float(score),
            "model_value": model.features.get(feature_name),
        }
    for entry in protocols.values():
        entry["score"] = aggregate(
            [f["score"] for f in entry["features"].values()], settings.validation_function
        )
        entry["passed"] = entry["score"] < settings.validation_threshold

    overall_scores = (
        list(model.scores_validation.values())
        if settings.validation_protocols_only
        else list(all_scores.values())
    )
    overall_score = aggregate(overall_scores, settings.validation_function)
    return {
        "passed": overall_score < settings.validation_threshold,
        "score": overall_score,
        "settings": {
            "validation_protocols": settings.validation_protocols,
            "validation_protocols_only": settings.validation_protocols_only,
            "validation_function": settings.validation_function,
            "validation_threshold": settings.validation_threshold,
        },
        "protocols": protocols,
    }


def score_model(
    access_point: Any,
    *,
    seed: int,
    settings: ResolvedValidationSettings,
    mapper: Any = map,
    cell_evaluator: Any = None,
) -> tuple[dict, Any]:
    """Score the stored model of ``seed`` and write the verdict back to ``final.json``.

    Like ``bluepyemodel.validation.validation.validate``, but the verdict honours
    ``validation_protocols_only``. Must run from the BluePyEModel working directory.
    """
    from bluepyemodel.evaluation.evaluation import (  # ruff: ignore[import-outside-top-level]
        compute_responses,
        get_evaluator_from_access_point,
    )
    from bluepyemodel.validation.validation import (  # ruff: ignore[import-outside-top-level]
        compute_scores,
    )

    if cell_evaluator is None:
        cell_evaluator = get_evaluator_from_access_point(
            access_point, include_validation_protocols=True
        )
    models = compute_responses(
        access_point, cell_evaluator=cell_evaluator, map_function=mapper, seeds=[seed]
    )
    if len(models) != 1:
        msg = f"Expected one optimised model to validate for seed {seed}, got {len(models)}."
        raise RuntimeError(msg)
    model = models[0]
    compute_scores(model, settings.validation_protocols)
    summary = summarise_model(model, settings)
    model.passed_validation = bool(summary["passed"])
    access_point.store_or_update_emodel(model)
    L.info(
        "E-model validation %s (score=%.3f, threshold=%.3f).",
        "passed" if summary["passed"] else "failed",
        summary["score"],
        settings.validation_threshold,
    )
    return summary, cell_evaluator


def score_model_worker(
    access_point_factory: Callable[..., Any],
    access_point_kwargs: dict,
    working_dir: Path,
    seed: int,
    settings: ResolvedValidationSettings,
) -> dict:
    """Build the access point in ``working_dir`` and score the model; return the summary."""
    from obi_one.utils.filesystem import chdir  # ruff: ignore[import-outside-top-level]

    with chdir(working_dir):
        access_point = access_point_factory(**access_point_kwargs)
        summary, _ = score_model(access_point, seed=seed, settings=settings)
    return summary


def score_model_isolated(
    *,
    access_point_factory: Callable[..., Any],
    access_point_kwargs: dict,
    working_dir: Path,
    seed: int,
    settings: ResolvedValidationSettings,
) -> dict:
    """Run :func:`score_model` in a freshly spawned process.

    Cells left in NEURON by earlier evaluators (e.g. the optimisation) change the
    variable-step integration of later simulations, so scores of the same parameters
    depend on what ran before in the process. A spawned process starts from a clean
    NEURON state. ``access_point_factory`` must be a picklable top-level function.
    """
    # NEURON loads the compiled mechanisms from the cwd once, when it is first imported.
    # Changing into the working directory before anything imports NEURON makes that
    # automatic load pick up this model's mechanisms; loading them again explicitly
    # fails with "The user defined name already exists".
    with ProcessPoolExecutor(
        max_workers=1,
        mp_context=get_context("spawn"),
        initializer=os.chdir,
        initargs=(str(working_dir),),
    ) as pool:
        return pool.submit(
            score_model_worker,
            access_point_factory,
            access_point_kwargs,
            working_dir,
            seed,
            settings,
        ).result()


@dataclass(frozen=True)
class ValidationResultSpec:
    """Name, verdict and assets of one ValidationResult to register or update."""

    name: str
    passed: bool
    details_text: str
    figure_files: list[Path] | None = None


def validation_result_specs(
    summary: dict,
    *,
    name_suffix: str = "",
    figure_files: list[Path] | None = None,
    run_info: dict | None = None,
) -> list[ValidationResultSpec]:
    """Describe the overall result and one result per validation protocol.

    ``run_info`` (e.g. the run's date, activity and campaign) is added to every
    result's details under ``run``.
    """
    run = {"run": run_info} if run_info else {}
    specs = [
        ValidationResultSpec(
            name=f"{OVERALL_RESULT_NAME}{name_suffix}",
            passed=bool(summary["passed"]),
            details_text=json.dumps({**run, **summary}, indent=2),
            # no figures keeps the existing ones (entitysdk rejects an empty list)
            figure_files=figure_files or None,
        )
    ]
    specs.extend(
        ValidationResultSpec(
            name=f"{PROTOCOL_RESULT_PREFIX}: {protocol}{name_suffix}",
            passed=bool(entry["passed"]),
            details_text=json.dumps(
                {**run, "protocol": protocol, "settings": summary["settings"], **entry},
                indent=2,
            ),
        )
        for protocol, entry in summary["protocols"].items()
        if entry["validation"]
    )
    return specs


def register_validation_results(
    *,
    client: entitysdk.Client,
    summary: dict,
    validated_entity_id: ID,
    authorized_public: bool,
    name_suffix: str = "",
    figure_files: list[Path] | None = None,
) -> list[str]:
    """Register overall and per-validation-protocol results; return their IDs.

    A result whose name already exists on the entity is kept (entitysdk skips it).
    """
    generated = []
    for spec in validation_result_specs(
        summary, name_suffix=name_suffix, figure_files=figure_files
    ):
        registered = register_validation_result(
            client=client,
            name=spec.name,
            passed=spec.passed,
            validated_entity_id=validated_entity_id,
            authorized_public=authorized_public,
            figure_files=spec.figure_files,
            details_text=spec.details_text,
        )
        if registered is not None:
            generated.append(str(registered.id))
    return generated


def existing_validation_results(
    client: entitysdk.Client,
    specs: list[ValidationResultSpec],
    validated_entity_id: ID,
) -> dict[str, list[ValidationResult]]:
    """Return the visible ValidationResults of the entity named like ``specs``, by name."""
    return {
        spec.name: client.search_entity(
            entity_type=ValidationResult,
            query={"name": spec.name, "validated_entity_id": validated_entity_id},
        ).all()
        for spec in specs
    }


def write_validation_results(
    *,
    client: entitysdk.Client,
    specs: list[ValidationResultSpec],
    existing: dict[str, list[ValidationResult]],
    validated_entity_id: ID,
    authorized_public: bool,
    generated: list[str] | None = None,
) -> list[str]:
    """Update the results in ``existing`` in place and register the others; return their IDs.

    The caller has checked that it may update every result in ``existing``. Each ID is
    appended to ``generated`` (when given) as soon as it is written, so a caller still
    has the IDs written before a failure.
    """
    generated = [] if generated is None else generated
    for spec in specs:
        matches = existing.get(spec.name, [])
        if len(matches) > 1:
            msg = (
                f"{len(matches)} ValidationResults named {spec.name!r} exist for "
                f"{validated_entity_id}; cannot choose the one to update."
            )
            raise ValueError(msg)
        if matches:
            result = update_validation_result(
                client=client,
                validation_result_id=matches[0].id,
                passed=spec.passed,
                figure_files=spec.figure_files,
                details_text=spec.details_text,
            )
        else:
            result = register_validation_result(
                client=client,
                name=spec.name,
                passed=spec.passed,
                validated_entity_id=validated_entity_id,
                authorized_public=authorized_public,
                figure_files=spec.figure_files,
                details_text=spec.details_text,
            )
            if result is None:
                msg = (
                    f"ValidationResult {spec.name!r} of {validated_entity_id} was registered "
                    "by another run while this one was writing its results."
                )
                raise RuntimeError(msg)
        generated.append(str(result.id))
    return generated
