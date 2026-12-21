"""Working-directory staging for the BluePyEModel e-model validation stage.

Resolves the optimisation that produced an EModel through EntityCore provenance and
rebuilds its BluePyEModel working directory (features, exemplar morphology, mechanisms,
params/recipes, ``final.json``) so the optimised parameters can be scored, optionally
against other targets.
"""

import dataclasses
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import entitysdk
from bluepyemodel.preprocessing import NormalizedIonChannelModel, preflight_morphology
from entitysdk.exception import IteratorResultError
from entitysdk.models import EModel, TaskActivity, TaskConfig, TaskResult
from entitysdk.types import AssetLabel, EntityType, TaskActivityType, TaskResultType
from pydantic import ValidationError

from obi_one.core.deserialize import deserialize_obi_object_from_json_data
from obi_one.core.scan_generation import ScanGenerationTask
from obi_one.db_sdk import db_sdk
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization import (
    staging as optimisation_staging,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.config import (
    EModelOptimizationScanConfig,
    EModelOptimizationSingleConfig,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.utils import (
    resolve_ion_channel_models,
)
from obi_one.scientific.tasks.emodel_building.task3_emodel_validation.blocks import (
    FROM_OPTIMISATION,
)
from obi_one.scientific.tasks.emodel_building.task3_emodel_validation.config import (
    EModelValidationSingleConfig,
)
from obi_one.scientific.tasks.emodel_building.validation_scoring import (
    ResolvedValidationSettings,
    add_dependent_fits,
    flagged_validation_protocols,
    mark_validation_protocols,
    missing_protocols,
)

L = logging.getLogger(__name__)


@dataclass(frozen=True)
class OptimisationProvenance:
    """Entities of the optimisation run that produced the validated EModel."""

    emodel: EModel
    config: EModelOptimizationSingleConfig
    task_result: TaskResult | None


@dataclass(frozen=True)
class StagedValidation:
    """Everything the validation run needs from the staged working directory."""

    provenance: OptimisationProvenance
    settings: ResolvedValidationSettings
    final_entry: dict
    normalized_models: dict[str, NormalizedIonChannelModel]


def _task_config_json(task_config: TaskConfig, db_client: entitysdk.client.Client) -> dict | None:
    """Return the ``task_config`` JSON asset of a TaskConfig, or None if it has none.

    Several ``task_config`` assets are ambiguous and still raise.
    """
    try:
        return db_sdk.select_json_asset_content(
            client=db_client,
            entity=task_config,
            selection={"label": AssetLabel.task_config},
        )
    except IteratorResultError:
        if any(asset.label == AssetLabel.task_config for asset in task_config.assets or []):
            raise
        return None


def _campaign_config(
    task_config: TaskConfig, db_client: entitysdk.client.Client
) -> EModelOptimizationSingleConfig:
    """Rebuild the single optimisation config from the campaign's scan config asset.

    Provenance created outside the scan-generation flow (e.g. backfilled for e-models
    optimised off-platform) may leave the coordinate JSON asset off the child
    TaskConfig; the campaign's scan JSON still holds the full optimisation config. The
    scan is expanded as generation does, so a one-value list becomes its value; a scan
    with several coordinates cannot say which one the EModel came from, and raises.
    """
    if task_config.meta.get("scan_parameters"):
        msg = (
            f"TaskConfig {task_config.id} has no task_config asset and its scan "
            "coordinates cannot be reconstructed from the campaign."
        )
        raise ValueError(msg)
    generator_id = task_config.task_config_generator_id
    if generator_id is None:
        msg = f"TaskConfig {task_config.id} has no task_config asset and no campaign."
        raise ValueError(msg)
    campaign = db_client.get_entity(entity_id=generator_id, entity_type=TaskConfig)
    scan_json = _task_config_json(campaign, db_client)
    if scan_json is None:
        msg = f"Campaign TaskConfig {campaign.id} has no task_config asset either."
        raise ValueError(msg)
    # obi-one's campaigns store the ScanGenerationTask dump, with the scan config under
    # "form" (core/scan_generation.py); campaign TaskConfigs registered outside obi-one,
    # e.g. those backfilled for existing EModels, store the scan config itself. Both stay.
    scan_config_json = scan_json.get("form", scan_json)
    try:
        scan_config = EModelOptimizationScanConfig.model_validate(
            {**scan_config_json, "type": EModelOptimizationScanConfig.__name__}
        )
    except ValidationError as e:
        msg = (
            f"The scan config of campaign TaskConfig {campaign.id} is not a valid "
            "e-model optimisation config."
        )
        raise ValueError(msg) from e
    scan = ScanGenerationTask.from_config(scan_config, output_root=Path())
    if scan.coordinate_count() != 1:
        scanned = ", ".join(p.location_str for p in scan.multiple_value_parameters())
        msg = (
            f"TaskConfig {task_config.id} has no task_config asset and its campaign "
            f"{campaign.id} scans {scanned}: cannot tell which coordinate it is."
        )
        raise ValueError(msg)
    (config,) = scan.create_single_configs()
    if not isinstance(config, EModelOptimizationSingleConfig):
        msg = f"Campaign {campaign.id} does not expand to an EModelOptimizationSingleConfig."
        raise TypeError(msg)
    return config


def resolve_optimisation_provenance(
    emodel_id: str,
    db_client: entitysdk.client.Client,
) -> OptimisationProvenance:
    """Find the optimisation execution activity, its TaskConfig and its TaskResult."""
    emodel = db_client.get_entity(entity_id=UUID(emodel_id), entity_type=EModel)
    activity = db_client.search_entity(
        entity_type=TaskActivity,
        query={
            "generated__id": emodel.id,
            "task_activity_type": TaskActivityType.emodel_optimization__execution,
        },
    ).first()
    if activity is None:
        msg = (
            f"EModel {emodel_id} has no generating "
            f"'{TaskActivityType.emodel_optimization__execution}' activity; only e-models "
            "optimised on the platform can be validated."
        )
        raise ValueError(msg)

    task_config_ids = [e.id for e in activity.used or [] if e.type == EntityType.task_config]
    if len(task_config_ids) != 1:
        msg = (
            f"Expected one TaskConfig used by activity {activity.id}, found {len(task_config_ids)}."
        )
        raise ValueError(msg)
    task_config = db_client.get_entity(entity_id=task_config_ids[0], entity_type=TaskConfig)
    config_json = _task_config_json(task_config, db_client)
    if config_json is None:
        config = _campaign_config(task_config, db_client)
    else:
        config = deserialize_obi_object_from_json_data(config_json)
    if not isinstance(config, EModelOptimizationSingleConfig):
        msg = f"TaskConfig {task_config.id} is not an EModelOptimizationSingleConfig."
        raise TypeError(msg)

    task_results = [
        db_client.get_entity(entity_id=e.id, entity_type=TaskResult)
        for e in activity.generated or []
        if e.type == EntityType.task_result
    ]
    task_result = next(
        (
            tr
            for tr in task_results
            if tr.task_result_type == TaskResultType.emodel_optimization__result
        ),
        None,
    )
    if task_result is None:
        L.info(
            "Activity %s generated no emodel_optimization__result TaskResult; the "
            "final.json entry will be synthesized from the EModel's optimisation output.",
            activity.id,
        )

    return OptimisationProvenance(emodel=emodel, config=config, task_result=task_result)


def _pref_label(items: list | None) -> str | None:
    """Return the pref_label of the first classification, or None."""
    return items[0].pref_label if items else None


def _synthesized_final_entry(
    provenance: OptimisationProvenance,
    db_client: entitysdk.client.Client,
) -> tuple[str, dict]:
    """Build a ``final.json`` entry from the EModel's ``emodel_optimization_output``.

    The optimisation output asset carries the same optimised parameters, scores and
    features as the ``final.json`` entry of the optimisation TaskResult, so it can
    stand in when no such TaskResult exists (e.g. backfilled provenance).
    """
    emodel = provenance.emodel
    try:
        output = db_sdk.select_json_asset_content(
            client=db_client,
            entity=emodel,
            selection={"label": AssetLabel.emodel_optimization_output},
        )
    except IteratorResultError as e:
        count = sum(
            asset.label == AssetLabel.emodel_optimization_output for asset in emodel.assets or []
        )
        problem = "no" if count == 0 else f"{count}"
        msg = (
            f"EModel {emodel.id} has {problem} emodel_optimization_output assets; one is "
            "needed to rebuild the final.json entry."
        )
        raise ValueError(msg) from e

    emodel_name = provenance.config.initialize.emodel
    if emodel.seed is None:
        msg = f"EModel {emodel.id} has no seed to rebuild the final.json entry with."
        raise ValueError(msg)
    seed = int(emodel.seed)
    parameters = {p["name"]: p["value"] for p in output.get("parameter", [])}
    if not parameters:
        msg = f"EModel {emodel.id} optimisation output has no parameters."
        raise ValueError(msg)
    entry = {
        "emodel": emodel_name,
        "etype": _pref_label(emodel.etypes),
        "ttype": None,
        "mtype": _pref_label(emodel.mtypes),
        "species": emodel.species.name if emodel.species else None,
        "brain_region": emodel.brain_region.name if emodel.brain_region else None,
        "iteration": emodel.iteration,
        "synapse_class": None,
        "allen_notation": None,
        "score": output.get("fitness", emodel.score),
        "parameters": parameters,
        "fitness": {s["name"]: s["value"] for s in output.get("score", [])},
        "features": {f["name"]: f["value"] for f in output.get("features", [])},
        "seed": seed,
        "pdfs": [],
    }
    return final_key(entry), entry


def final_key(entry: dict) -> str:
    """Key of a ``final.json`` entry, as BluePyEModel's ``get_model_name_for_final`` makes it.

    Scoring stores the model back under this key; any other key would leave two entries
    for the same model, and BluePyEModel would then simulate and plot it twice.
    """
    if entry.get("iteration"):
        return f"{entry['emodel']}__{entry['iteration']}__{entry['seed']}"
    return f"{entry['emodel']}__{entry['seed']}"


def stage_final_entry(
    provenance: OptimisationProvenance,
    coord_root: Path,
    db_client: entitysdk.client.Client,
) -> dict:
    """Write a ``final.json`` holding only the optimised model of the EModel's seed.

    The optimisation TaskResult stores BluePyEModel's ``final.json`` as its
    ``emodel_analysis_summary``; when the provenance has no such TaskResult the
    entry is synthesized from the EModel's ``emodel_optimization_output`` asset.
    Previous validation results are cleared so the entry is re-scored from scratch.
    """
    if provenance.task_result is None:
        _, entry = _synthesized_final_entry(provenance, db_client)
    else:
        download_dir = coord_root / "optimisation_summary"
        path = db_sdk.fetch_asset_by_label(
            client=db_client,
            entity=provenance.task_result,
            asset_label=AssetLabel.emodel_analysis_summary,
            output_path=download_dir,
        )
        final = json.loads(Path(path).read_text(encoding="utf-8"))
        emodel_name = provenance.config.initialize.emodel
        seed = int(provenance.emodel.seed)
        entry = next(
            (
                v
                for v in final.values()
                if isinstance(v, dict) and v.get("emodel") == emodel_name and v.get("seed") == seed
            ),
            None,
        )
        if entry is None:
            msg = f"No final.json entry for emodel={emodel_name!r}, seed={seed}."
            raise ValueError(msg)

    entry = {**entry, "validation_fitness": {}, "validated": None}
    key = final_key(entry)
    (coord_root / "final.json").write_text(json.dumps({key: entry}, indent=2), encoding="utf-8")
    L.info("Staged final.json entry %s", key)
    return entry


THRESHOLD_SEARCH_PROTOCOL_TYPES = {"ThresholdBasedProtocol", "LocalThresholdBasedProtocol"}
THRESHOLD_PROTOCOL_TYPES = {*THRESHOLD_SEARCH_PROTOCOL_TYPES, "ThresholdBasedNoHoldingProtocol"}


def check_threshold_search_targets(features_path: Path) -> None:
    """Require the RMP/Rin/holding targets that threshold-based protocols need.

    Threshold-based protocols are scaled by BluePyEModel's holding and threshold current
    search, which uses e-features stored under the ``RMPProtocol``, ``RinProtocol`` and
    (with holding current) ``SearchHoldingCurrent`` pre-protocols of the features file.
    """
    data = json.loads(features_path.read_text(encoding="utf-8"))
    types = {p.get("protocol_type") for p in data.get("protocols", [])}
    if not types & THRESHOLD_PROTOCOL_TYPES:
        return
    required = {"RMPProtocol", "RinProtocol"}
    if types & THRESHOLD_SEARCH_PROTOCOL_TYPES:
        required.add("SearchHoldingCurrent")
    present = {f.get("protocol_name") for f in data.get("efeatures", [])}
    missing = sorted(required - present)
    if missing:
        msg = (
            "The target e-features have threshold-based protocols but no e-features for "
            f"{missing}; extract them with RMP and Rin protocols set."
        )
        raise ValueError(msg)


def protocol_names(features_path: Path) -> list[str]:
    """Return the protocol names of a fitness-calculator configuration file."""
    data = json.loads(features_path.read_text(encoding="utf-8"))
    return [p["name"] for p in data.get("protocols", []) if "name" in p]


def uses_optimisation_targets(
    config: EModelValidationSingleConfig,
    optimisation_config: EModelOptimizationSingleConfig,
) -> bool:
    """Whether the selected targets are the extraction the e-model was optimised on."""
    return (
        config.target_efeatures.task_result.id_str
        == optimisation_config.target_efeatures.task_result.id_str
    )


def resolve_settings(
    config: EModelValidationSingleConfig,
    optimisation_config: EModelOptimizationSingleConfig,
    features_path: Path,
) -> ResolvedValidationSettings:
    """Fill unset validation settings from the optimisation configuration or targets."""
    settings = config.settings
    optimisation_settings = optimisation_config.optimization_settings

    if not uses_optimisation_targets(config, optimisation_config):
        validation_protocols = protocol_names(features_path)
    else:
        validation_protocols = list(
            optimisation_settings.validation_protocols
        ) or flagged_validation_protocols(features_path)
        # A listed protocol that the targets lack was never held out.
        missing = missing_protocols(features_path, validation_protocols)
        validation_protocols = [name for name in validation_protocols if name not in missing]
    validation_protocols = add_dependent_fits(features_path, validation_protocols)
    if not validation_protocols:
        # Scoring the optimisation protocols alone would pass a model that no held-out
        # data checked.
        msg = (
            "No validation protocol to score: the optimisation held none out. Choose target "
            "e-features from another extraction to validate this e-model."
        )
        raise ValueError(msg)

    validation_function = (
        optimisation_settings.validation_function
        if settings.validation_function == FROM_OPTIMISATION
        else settings.validation_function
    )
    validation_threshold = (
        settings.validation_threshold
        if settings.validation_threshold is not None
        else optimisation_settings.validation_threshold
    )
    return ResolvedValidationSettings(
        validation_protocols=list(validation_protocols),
        validation_protocols_only=settings.validation_protocols_only,
        validation_function=str(validation_function),
        validation_threshold=float(validation_threshold),  # ty:ignore[invalid-argument-type]
    )


def stage_working_directory(
    config: EModelValidationSingleConfig,
    coord_root: Path,
    db_client: entitysdk.client.Client,
) -> StagedValidation:
    """Rebuild the optimisation's BluePyEModel working directory for validation.

    The morphology is always the optimisation's exemplar, so the result describes the
    validated EModel itself.
    """
    provenance = resolve_optimisation_provenance(config.emodel.emodel.id_str, db_client)
    optimisation_config = provenance.config

    features_path = optimisation_staging.download_extraction_features(
        optimisation_config, config.target_efeatures.task_result, coord_root, db_client
    )
    check_threshold_search_targets(features_path)

    morph_filename = optimisation_staging.stage_morphology(
        optimisation_config, coord_root, db_client
    )
    morphology_capabilities = preflight_morphology(
        coord_root / "morphologies" / morph_filename,
        optimisation_config.morphology_settings.axon_modifier,
    )
    optimisation_staging.stage_mechanisms(optimisation_config, coord_root, db_client)

    normalized_models = resolve_ion_channel_models(
        optimisation_config.parameters_selection.ion_channel_model_references,
        db_client,
    )
    artifacts = optimisation_staging.build_artifacts(
        optimisation_config,
        db_client=db_client,
        mtype=optimisation_staging.derive_mtype(optimisation_config, db_client),
        morph_filename=morph_filename,
        morphology_capabilities=morphology_capabilities,
        normalized_models=normalized_models,
    )

    settings = resolve_settings(config, optimisation_config, features_path)
    mark_validation_protocols(features_path, settings.validation_protocols)
    recipes = json.loads(json.dumps(artifacts.recipes))
    pipeline_settings = recipes[optimisation_config.initialize.emodel].setdefault(
        "pipeline_settings", {}
    )
    pipeline_settings.update(
        {
            "validation_protocols": settings.validation_protocols,
            "validation_function": settings.validation_function,
            "validation_threshold": settings.validation_threshold,
        }
    )
    dataclasses.replace(artifacts, recipes=recipes).write(coord_root)

    final_entry = stage_final_entry(provenance, coord_root, db_client)
    return StagedValidation(
        provenance=provenance,
        settings=settings,
        final_entry=final_entry,
        normalized_models=normalized_models,
    )
