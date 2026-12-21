"""BluePyEModel e-feature score validation shared by Task 2 and Task 3."""

import json
import logging
import os
import tempfile
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from multiprocessing import get_context
from pathlib import Path
from typing import Any

import entitysdk
from entitysdk.models import ValidationResult
from entitysdk.registration.validation_result import FIGURE_EXT_TO_CONTENT_TYPE, SUFFIX_TO_NAME
from entitysdk.types import ID, AssetLabel, ContentType

L = logging.getLogger(__name__)

OVERALL_RESULT_NAME = "E-feature score validation"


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


def missing_protocols(features_path: Path, validation_protocols: list[str]) -> list[str]:
    """Return the validation protocols that the target e-features do not contain."""
    from bluepyemodel.tools.utils import (  # ruff: ignore[import-outside-top-level]
        are_same_protocol,
    )

    data = json.loads(features_path.read_text(encoding="utf-8"))
    # Dendritic fits are only named by their e-features.
    available = {p.get("name") for p in data.get("protocols", [])}
    available |= {e.get("protocol_name") for e in data.get("efeatures", [])}
    return [
        name
        for name in validation_protocols
        if name not in available and not any(are_same_protocol(name, a) for a in available)
    ]


def held_out_protocols(features_path: Path, configured: list[str]) -> list[str]:
    """Return the protocols held out of the optimisation, for Task 2 and Task 3 alike.

    Configured protocols that the target e-features lack are ignored, e.g. in a campaign
    duplicated with other targets; if none is left, the ones Task 1 flagged are used.
    """
    missing = missing_protocols(features_path, configured)
    if missing:
        L.warning(
            "Ignoring validation protocols that are not in the target e-features: %s",
            ", ".join(missing),
        )
    present = [name for name in configured if name not in missing]
    return present or flagged_validation_protocols(features_path)


def remove_protocols(features_path: Path, names: list[str]) -> None:
    """Remove protocols and their e-features from a fitness-calculator configuration.

    What is removed is logged, so it can be traced in the logs of the run.
    """
    from bluepyemodel.tools.utils import (  # ruff: ignore[import-outside-top-level]
        are_same_protocol,
    )

    def keep(protocol_name: str) -> bool:
        return protocol_name not in names and not any(
            are_same_protocol(protocol_name, name) for name in names
        )

    data = json.loads(features_path.read_text(encoding="utf-8"))
    # Dendritic fits are only named by their e-features.
    removed = {p["name"]: [] for p in data.get("protocols", []) if not keep(p["name"])}
    for e in data.get("efeatures", []):
        if not keep(e["protocol_name"]):
            removed.setdefault(e["protocol_name"], []).append(
                f"{e.get('recording_name')}.{e.get('efel_feature_name')}"
            )
    L.warning(
        "Removed protocols and their e-features from %s: %s",
        features_path.name,
        "; ".join(f"{name} ({', '.join(features)})" for name, features in removed.items()),
    )
    data["protocols"] = [p for p in data.get("protocols", []) if keep(p["name"])]
    data["efeatures"] = [e for e in data.get("efeatures", []) if keep(e["protocol_name"])]
    features_path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def add_dependent_fits(features_path: Path, validation_protocols: list[str]) -> list[str]:
    """Extend the validation protocols with the dendritic fits that depend on them.

    A fit e-feature names several protocols at once, e.g.
    ``LocalInjectionIDrestapic[055,080]_100``, and needs all of them (and the matching
    somatic one), so it cannot be scored in the optimisation when one is held out.
    """
    from bluepyemodel.tools.multiprotocols_efeatures_utils import (  # ruff: ignore[import-outside-top-level]
        get_protocol_list_from_protocol_name,
    )
    from bluepyemodel.tools.utils import (  # ruff: ignore[import-outside-top-level]
        are_same_protocol,
    )

    data = json.loads(features_path.read_text(encoding="utf-8"))
    fits = dict.fromkeys(
        e["protocol_name"] for e in data.get("efeatures", []) if "[" in e["protocol_name"]
    )
    return validation_protocols + [
        fit
        for fit in fits
        if fit not in validation_protocols
        and any(
            are_same_protocol(name, held_out)
            for name in get_protocol_list_from_protocol_name(fit)
            for held_out in validation_protocols
        )
    ]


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
    if not model.scores_validation:
        # A verdict would only rest on the data the model was optimised on.
        msg = (
            "None of the validation protocols could be scored: "
            f"{', '.join(settings.validation_protocols)}. Either the morphology does not reach "
            "their injection or recording sites, or they have no target e-features. Choose "
            "target e-features with validation protocols that this morphology reaches."
        )
        raise RuntimeError(msg)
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

    Cells left in NEURON by earlier work in the same process change the variable-step
    integration of later simulations, so scores of the same parameters could depend on
    what ran before. (The optimisation itself leaves none: BluePyOpt runs every protocol
    in its own child process.) A spawned process starts from a clean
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
    """Name, verdict and assets of one ValidationResult to register."""

    name: str
    passed: bool
    details_text: str
    figure_files: list[Path] | None = None


def validation_result_specs(
    summary: dict,
    *,
    figure_files: list[Path] | None = None,
    run_info: dict | None = None,
) -> list[ValidationResultSpec]:
    """Describe the e-feature score result of ``summary``.

    One result per run: its details hold the per-protocol scores and verdicts, so no
    result is registered per protocol. ``run_info`` (e.g. the run's date, activity and
    campaign) is added to the details under ``run``.
    """
    run = {"run": run_info} if run_info else {}
    return [
        ValidationResultSpec(
            name=OVERALL_RESULT_NAME,
            passed=bool(summary["passed"]),
            details_text=json.dumps({**run, **summary}, indent=2),
            figure_files=figure_files or None,
        )
    ]


def _figure_name(figure: Path) -> str:
    """Asset name entitysdk gives a BluePyEModel figure, e.g. ``scores.pdf``.

    Same rule as entitysdk's figure registration (used for Task 2's analysis figures): the
    kind after the last ``__`` (``currentscape.<protocol>.<location>`` counts as
    ``currentscape``), mapped through ``SUFFIX_TO_NAME``; other figures keep their file name.
    """
    kind = figure.stem.split("__")[-1]
    for suffix, name in SUFFIX_TO_NAME.items():
        if kind == suffix or kind.startswith(f"{suffix}."):
            return f"{name}{figure.suffix}"
    return figure.name


def figure_asset_names(figures: list[Path]) -> list[str]:
    """Asset names for validation figures, as Task 2's (e.g. ``scores.pdf``).

    BluePyEModel names figures ``emodel=...__seed=1__scores.pdf``; the web app captions and
    documents a figure by its asset name. If two figures would share a name, the full file
    names are kept so assets stay unique.
    """
    names = [_figure_name(figure) for figure in figures]
    return names if len(set(names)) == len(names) else [figure.name for figure in figures]


def register_new_validation_result(
    *,
    client: entitysdk.Client,
    spec: ValidationResultSpec,
    validated_entity_id: ID,
    authorized_public: bool,
) -> ValidationResult:
    """Register a ValidationResult with its figures and details, even if the name exists.

    Results are append-only: every run registers its own under the standard names, and
    the run is told apart by the activity that generated it. entitysdk's
    ``register_validation_result`` skips a name that already exists, so it is not used.
    Assets are uploaded as it does (figures under their short names, see
    ``figure_asset_names``; details as ``<name without spaces>_validation_details.txt``).
    """
    result = client.register_entity(
        ValidationResult(
            name=spec.name,
            description="",
            passed=spec.passed,
            validated_entity_id=validated_entity_id,
            authorized_public=authorized_public,
        )
    )
    figures = spec.figure_files or []
    for figure, file_name in zip(figures, figure_asset_names(figures), strict=True):
        client.upload_file(
            entity_id=result.id,
            entity_type=ValidationResult,
            file_path=figure,
            file_content_type=FIGURE_EXT_TO_CONTENT_TYPE[figure.suffix],
            file_name=file_name,
            asset_label=AssetLabel.validation_result_figure,
        )
    with tempfile.TemporaryDirectory() as tmpdir:
        details_path = Path(tmpdir) / f"{spec.name.replace(' ', '')}_validation_details.txt"
        details_path.write_text(spec.details_text, encoding="utf-8")
        client.upload_file(
            entity_id=result.id,
            entity_type=ValidationResult,
            file_path=details_path,
            file_content_type=ContentType.text_plain,
            asset_label=AssetLabel.validation_result_details,
        )
    L.info(
        "Registered ValidationResult(id=%s, name=%r, passed=%s)", result.id, spec.name, spec.passed
    )
    return result


def write_validation_results(
    *,
    client: entitysdk.Client,
    specs: list[ValidationResultSpec],
    validated_entity_id: ID,
    authorized_public: bool,
    generated: list[str] | None = None,
) -> list[str]:
    """Register a new ValidationResult for each of ``specs``; return their IDs.

    Each ID is appended to ``generated`` (when given) as soon as it is registered, so a
    caller still has the IDs written before a failure.
    """
    generated = [] if generated is None else generated
    for spec in specs:
        result = register_new_validation_result(
            client=client,
            spec=spec,
            validated_entity_id=validated_entity_id,
            authorized_public=authorized_public,
        )
        generated.append(str(result.id))
    return generated


def register_validation_results(
    *,
    client: entitysdk.Client,
    summary: dict,
    validated_entity_id: ID,
    authorized_public: bool,
) -> list[str]:
    """Register the e-feature score result of ``summary``."""
    return write_validation_results(
        client=client,
        specs=validation_result_specs(summary),
        validated_entity_id=validated_entity_id,
        authorized_public=authorized_public,
    )
