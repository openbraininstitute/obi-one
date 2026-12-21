"""Task wrapper for the BluePyEModel optimisation step.

Registered ``TaskConfig``s produced from this stage are normally executed by a
remote launch-system worker, not by calling :meth:`EModelOptimizationTask.execute`
locally: the worker stages entity assets, builds the versioned params/recipe
artifacts via this module's compiler, runs BluePyEModel/NEURON, and registers the
result. ``execute()`` remains available as an optional, lowest-priority local
diagnostic (see the Task 2 living plan) and performs the full local pipeline:
downloads extraction features and entity assets, builds and stages the
params/recipe artifact bundle, compiles mechanisms, runs the full BluePyEModel
pipeline, and registers output entities.

The BluePyEModel optimisation/plot/export steps live in
:func:`run_optimization_pipeline` so remote workers can reuse them after their own
staging without going through :class:`EModelOptimizationTask`; the pipeline also
runs MEModel calibration + bluecellulab validation in isolated subprocesses (pure
compute, no database access).
"""

import json
import logging
import os
import re
from collections.abc import Callable, Generator, Iterable
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from multiprocessing import get_context
from pathlib import Path
from typing import Any, ClassVar, cast

import entitysdk
from bluepyemodel.preprocessing import (
    NormalizedIonChannelModel,
    preflight_morphology,
)
from entitysdk.types import ValidationStatus
from pydantic import PrivateAttr

from obi_one.core.task import Task
from obi_one.scientific.library import memodel_calibration_validation as calibration_validation
from obi_one.scientific.tasks.emodel_building import (
    utils as emodel_building_utils,
    validation_scoring,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization import (
    registration,
    staging,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.config import (
    EModelOptimizationSingleConfig,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.utils import (
    resolve_ion_channel_models,
)
from obi_one.utils.filesystem import chdir

L = logging.getLogger(__name__)

EMODEL_VALIDATION_FILENAME = "emodel_validation_results.json"
RECIPES_RELPATH = "config/recipes.json"


def tag_local_mechanisms(
    available_mechanisms: list[Any] | None,
    normalized_models: dict[str, NormalizedIonChannelModel],
) -> list[Any] | None:
    """Attach EntityCore metadata to mechanisms discovered from local ``.mod`` files."""
    if available_mechanisms is None:
        return None

    models_by_suffix = {model.nmodl_suffix: model for model in normalized_models.values()}
    for mechanism in available_mechanisms:
        model = models_by_suffix.get(mechanism.name)
        if model is None:
            continue
        mechanism.temperature = model.temperature_celsius
        mechanism.ljp_corrected = model.is_ljp_corrected
        mechanism.id = model.entity_id
    return available_mechanisms


def fresh_morph_modifiers(pipeline_settings: Any) -> list[str] | None:
    """Return a new morphology-modifier list for a single evaluator build.

    ``bluepyemodel.model.model.define_morphology`` rewrites the list it receives in
    place, replacing each modifier name with its resolved callable. Task 2 builds
    several evaluators from one access point (optimisation, model storage, plotting and
    SONATA export), so a shared list keeps only callables after the first build. The branch
    that also resolves the matching HOC snippet is then skipped, leaving
    ``morph_modifiers_hoc = [None]`` and breaking the HOC generation inside
    ``export_emodels_sonata`` with
    ``TypeError: can only concatenate str (not "NoneType") to str``.

    ``None`` is passed through unchanged so BluePyEModel keeps applying its own
    default modifier, which it resolves into freshly created lists.
    """
    configured = pipeline_settings.morph_modifiers
    if configured is None:
        return None
    return list(configured)


def resolve_inline_validation_settings(
    config: EModelOptimizationSingleConfig,
    access_point: Any,
    features_path: Path,
) -> validation_scoring.ResolvedValidationSettings | None:
    """Validation settings of the optimisation, or ``None`` when nothing is held out.

    Validation protocols come from the recipe, falling back to the protocols Task 1
    flagged as validation in the extracted features.
    """
    protocols = list(
        access_point.pipeline_settings.validation_protocols or []
    ) or validation_scoring.flagged_validation_protocols(features_path)
    if not protocols:
        return None
    settings = config.optimization_settings
    return validation_scoring.ResolvedValidationSettings(
        validation_protocols=protocols,
        validation_protocols_only=False,
        validation_function=str(settings.validation_function),
        validation_threshold=float(settings.validation_threshold),  # ty:ignore[invalid-argument-type]
    )


def run_inline_validation(
    *,
    config: EModelOptimizationSingleConfig,
    access_point: Any,
    access_point_kwargs: dict,
    coord_root: Path,
    seed: int,
) -> dict | None:
    """Score the optimised model against its held-out validation protocols.

    Scoring runs in a spawned process (see ``validation_scoring.score_model_isolated``)
    so the optimisation's NEURON state cannot change the result. Returns ``None`` when
    no protocol is held out. Like calibration, a failure is logged and does not abort
    the pipeline; the EModel is then registered without e-feature validation results.
    The held-out protocols are then also removed from the staged features, because plotting
    and export simulate them again and would fail the same way.
    """
    features_path = coord_root / "config" / "features" / f"{config.initialize.emodel}.json"
    settings = resolve_inline_validation_settings(config, access_point, features_path)
    if settings is None:
        L.info("No validation protocols held out; skipping e-feature validation.")
        return None
    try:
        summary = validation_scoring.score_model_isolated(
            access_point_factory=create_entitycore_access_point,
            access_point_kwargs=access_point_kwargs,
            working_dir=coord_root,
            seed=seed,
            settings=settings,
        )
    except Exception:  # ruff: ignore[blind-except]
        L.warning(
            "E-feature validation failed; the EModel is registered without it.",
            exc_info=True,
        )
        validation_scoring.remove_protocols(features_path, settings.validation_protocols)
        return None
    return summary


def create_entitycore_access_point(
    *,
    normalized_models: dict[str, NormalizedIonChannelModel],
    emodel: str,
    etype: str | None,
    mtype: str | None,
    species: str | None,
    brain_region: str | None,
    iteration_tag: str | None = None,
    recipes_path: str = "./config/recipes.json",
) -> Any:
    """Create a BluePyEModel ``LocalAccessPoint`` backed by staged EntityCore assets.

    Must be called from inside the staged working directory: the access point resolves
    ``recipes_path``, ``final.json`` and the compiled mechanisms relative to the cwd.
    ``emodel_dir`` is pinned to the cwd because, given an ``iteration_tag`` (e.g. the
    iteration of a backfilled EModel), BluePyEModel would look in ``./run/<iteration>``.
    """
    from bluepyemodel.access_point.local import (  # ruff: ignore[import-outside-top-level]
        LocalAccessPoint,
    )

    class EntityCoreLocalAccessPoint(LocalAccessPoint):
        """Use downloaded mechanisms and EntityCore metadata without Nexus lookup."""

        def get_available_mechanisms(self) -> list[Any] | None:
            mechanisms = super().get_available_mechanisms()
            return tag_local_mechanisms(mechanisms, normalized_models)

        def get_model_configuration(self, *args: Any, **kwargs: Any) -> Any:
            """Hand every evaluator build its own morphology-modifier list."""
            configuration = super().get_model_configuration(*args, **kwargs)
            configuration.morph_modifiers = fresh_morph_modifiers(self.pipeline_settings)
            return configuration

    return EntityCoreLocalAccessPoint(
        emodel=emodel,
        etype=etype,
        mtype=mtype,
        ttype=None,
        species=species,
        brain_region=brain_region,
        iteration_tag=iteration_tag,
        emodel_dir=str(Path.cwd()),
        recipes_path=recipes_path,
    )


def locate_hoc(coord_root: Path, seed: int) -> Path:
    """Locate the exported HOC and verify compiled mechanisms exist.

    The HOC comes from the SONATA export (``export_emodels_sonata``). With
    ``only_best=False`` several candidates may exist; prefer a filename
    containing ``seed=<seed>``. The morphology and mechanisms are pipeline
    inputs — the caller passes the morphology path in, and this function only
    verifies the compiled arch dir (``arm64``/``x86_64``) exists.
    """
    sonata_dir = coord_root / "export_emodels_sonata"
    hoc_candidates = sorted(sonata_dir.rglob("*.hoc")) if sonata_dir.exists() else []
    if not hoc_candidates:
        msg = f"No .hoc file found under {sonata_dir}; SONATA export missing."
        raise FileNotFoundError(msg)
    if len(hoc_candidates) > 1:
        seeded = [p for p in hoc_candidates if re.search(rf"seed={seed}(?!\d)", p.stem)]
        if len(seeded) == 1:
            hoc_candidates = seeded
        else:
            msg = (
                f"Ambiguous HOC candidates under {sonata_dir}: "
                f"{[p.name for p in hoc_candidates]} (seed={seed})."
            )
            raise RuntimeError(msg)
    hoc_path = hoc_candidates[0]

    for arch in ("x86_64", "arm64"):
        if (coord_root / arch / "special").exists():
            break
    else:
        msg = (
            f"No compiled mechanisms (arm64|x86_64/special) under {coord_root}; "
            "run compile_mechanisms first."
        )
        raise FileNotFoundError(msg)

    L.info("Calibration/validation HOC: %s", hoc_path)
    return hoc_path


def align_validation_protocols(
    config: EModelOptimizationSingleConfig, coord_root: Path
) -> list[str]:
    """Make the staged recipe and features agree on the validation protocols.

    BluePyEModel skips protocols flagged ``validation`` in the features file but drops
    their e-features only when they are listed in the recipe's ``validation_protocols``;
    a mismatch fails with "Could not find protocol". The configured list wins, falling
    back to the protocols Task 1 flagged. Dendritic fits that depend on a held-out
    protocol are held out with it.

    Configured protocols that the target e-features lack are ignored, e.g. in a campaign
    duplicated with other targets; if none is left, the flagged ones are used.
    """
    features_path = coord_root / "config" / "features" / f"{config.initialize.emodel}.json"
    flagged = validation_scoring.flagged_validation_protocols(features_path)
    protocols = list(config.optimization_settings.validation_protocols)
    if missing := validation_scoring.missing_protocols(features_path, protocols):
        L.warning(
            "Ignoring validation protocols that are not in the target e-features: %s",
            ", ".join(missing),
        )
        protocols = [name for name in protocols if name not in missing]
    protocols = protocols or flagged
    if dropped := [p for p in flagged if p not in protocols]:
        L.warning(
            "Protocols Task 1 held out for validation are not in the configured "
            "validation_protocols and become optimisation targets: %s",
            ", ".join(dropped),
        )
    protocols = validation_scoring.add_dependent_fits(features_path, protocols)
    validation_scoring.mark_validation_protocols(features_path, protocols)

    recipes_path = coord_root / RECIPES_RELPATH
    recipes = json.loads(recipes_path.read_text(encoding="utf-8"))
    recipes[config.initialize.emodel].setdefault("pipeline_settings", {})[
        "validation_protocols"
    ] = protocols
    recipes_path.write_text(json.dumps(recipes, indent=2), encoding="utf-8")
    return protocols


def validation_status_from_results(validation_dict: dict) -> ValidationStatus:
    """Map a bluecellulab validation result dict to a MEModel ``ValidationStatus``.

    ``done`` only when at least one real test ran and every one passed (the
    ``thumbnail`` figure and skipped checks do not count); otherwise the status
    stays ``created``. A crash in calibration/validation is reported as ``error``
    by the caller.
    """
    if calibration_validation.validation_passed(validation_dict):
        return ValidationStatus.done
    return ValidationStatus.created


def available_cpu_count() -> int:
    """Return the number of CPUs this process may run on.

    Uses the CPU affinity mask where available, so a Slurm/cpuset CPU binding is
    respected; ``os.cpu_count()`` would report every core of the node. A CPU quota
    (cgroup ``cpu.max``, Docker ``--cpus``, a Kubernetes CPU limit) does not change the
    mask and is not taken into account.
    """
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


@contextmanager
def candidate_mapper(
    n_processes: int,
) -> Generator[Callable[[Callable, Iterable], list]]:
    """Yield a ``map`` that evaluates optimisation candidates in ``n_processes`` processes.

    Uses ``ProcessPoolExecutor`` rather than a ``multiprocessing.Pool``: if a worker dies
    (OOM kill, a segfault in a C extension), the executor raises ``BrokenProcessPool``
    and stops the other workers, where ``Pool.map`` would wait forever. Its workers are
    not daemonic, so they can start the child process BluePyOpt runs each protocol in.
    ``fork`` matches BluePyOpt's protocol children and keeps the loaded mechanisms.

    If the optimisation fails, queued candidates are cancelled and the ones already
    running finish before the processes exit. If a worker dies, the protocol child
    processes BluePyOpt has already started keep running until their protocol ends;
    on the cluster, Slurm stops them when the job ends.
    """
    executor = ProcessPoolExecutor(max_workers=n_processes, mp_context=get_context("fork"))
    try:
        yield lambda func, iterable: list(executor.map(func, iterable))
    except BaseException:
        executor.shutdown(wait=False, cancel_futures=True)
        raise
    else:
        executor.shutdown()


def run_optimization_pipeline(
    *,
    config: EModelOptimizationSingleConfig,
    coord_root: Path,
    normalized_models: dict[str, NormalizedIonChannelModel],
    mtype: str | None,
    etype: str,
    species: str,
    brain_region: str,
    morphology_path: Path,
) -> registration.OptimizationPipelineResults:
    """Run BluePyEModel optimisation, plot, SONATA export, calibration, validation.

    Expects ``coord_root`` to already contain staged features, morphology, compiled
    mechanisms, and the params/recipe artifact bundle. Does not compile mechanisms,
    stage assets, or register entities.

    MEModel calibration + bluecellulab validation run here (in isolated
    subprocesses) so remote launch-system workers get them without PCS changes;
    they only need local artifacts, never the database. A failure is logged and
    reported via ``validation_status`` — it does not abort the pipeline.

    Returns:
        ``OptimizationPipelineResults`` with ``em_metrics`` (parsed
        ``final.json``), ``calibration``, ``validation``, and
        ``validation_status`` for downstream registration.
    """
    from bluepyemodel.export_emodel.export_emodel import (  # ruff: ignore[import-outside-top-level]
        export_emodels_sonata,
    )
    from bluepyemodel.optimisation import (  # ruff: ignore[import-outside-top-level]
        setup_and_run_optimisation,
        store_best_model,
    )
    from bluepyemodel.tools.checkpoint_hdf5 import (  # ruff: ignore[import-outside-top-level]
        convert_checkpoint,
    )

    emodel = config.initialize.emodel

    access_point_kwargs: dict[str, Any] = {
        "normalized_models": normalized_models,
        "emodel": emodel,
        "etype": etype,
        "mtype": mtype,
        "species": species,
        "brain_region": brain_region,
    }
    # Done here, not while staging, so that remote workers get it too.
    align_validation_protocols(config, coord_root)
    with chdir(coord_root):
        access_point = create_entitycore_access_point(**access_point_kwargs)

        # A single config optimises one seed (scans sweep the seed across configs).
        seed = cast("int", config.optimization_settings.seed)
        seeds = [seed]
        # Evaluate each generation's candidates in parallel (see candidate_mapper).
        n_processes = emodel_building_utils.determine_core_count(
            offspring_size=cast("int", config.optimization_settings.offspring_size),
            max_ngen=cast("int", config.optimization_settings.max_ngen),
            max_cpus=available_cpu_count(),
        )
        L.info("Evaluating optimisation candidates with %d processes", n_processes)
        with candidate_mapper(n_processes) as mapper:
            setup_and_run_optimisation(
                access_point,
                seed=seed,
                mapper=mapper,
                terminator=None,
            )
            store_best_model(access_point=access_point, seed=seed)

        # Convert pkl checkpoints to HDF5 for storage and registration.
        # BluePyOpt always writes .pkl; we convert after each seed so that
        # the .h5 files are present even if a later seed fails.
        checkpoint_dir = coord_root / "checkpoints"
        if checkpoint_dir.exists():
            for pkl_path in sorted(checkpoint_dir.rglob("*.pkl")):
                h5_path = pkl_path.with_suffix(".h5")
                if not h5_path.exists():
                    L.info("Converting checkpoint %s → %s", pkl_path.name, h5_path.name)
                    convert_checkpoint(str(pkl_path), str(h5_path))
        # Score the held-out validation protocols before plotting/export so the
        # verdict is stored in final.json and the registered EModel output.
        emodel_validation = run_inline_validation(
            config=config,
            access_point=access_point,
            access_point_kwargs=access_point_kwargs,
            coord_root=coord_root,
            seed=seed,
        )

        # Plotting and export handle the few final models only, so they stay serial.
        emodel_building_utils.run_plot_models(
            access_point=access_point,
            mapper=map,
            seeds=seeds,
            figures_dir=Path("./figures") / emodel,
            only_validated=False,
        )

        # Export the SONATA package. It contains the model HOC required by SONATA,
        # but no standalone export_emodels_hoc output is produced.
        export_emodels_sonata(
            access_point=access_point,
            only_best=False,
            seeds=seeds,
            map_function=map,
        )

    # --- MEModel calibration + bluecellulab validation (subprocesses, local files) ---
    # final.json is written by store_best_model above; parse once here and reuse
    # for registration. Validation figures land outside ``figures/`` so they are
    # not swept into the EModel optimisation-figure ValidationResults.
    em_metrics = registration.parse_final_json(coord_root / "final.json", emodel, seed=seed)
    calibration_dict: dict | None = None
    validation_dict: dict | None = None
    validation_status = ValidationStatus.created
    try:
        cv_results = calibration_validation.compute_calibration_and_validation(
            coord_root,
            locate_hoc(coord_root, seed),
            morphology_path,
            cell_name=emodel,
            holding_current=em_metrics["holding_current"] or 0.0,
            threshold_current=em_metrics["threshold_current"] or 0.0,
            output_dir=coord_root / "validation_figures",
        )
        calibration_dict = cv_results["calibration"]
        validation_dict = cv_results["validation"]
        validation_status = validation_status_from_results(validation_dict)
    except Exception:  # ruff: ignore[blind-except]
        L.warning(
            "MEModel calibration/validation failed; results will be registered "
            "without them (validation_status='error').",
            exc_info=True,
        )
        validation_status = ValidationStatus.error

    L.info(
        "Completed optimisation pipeline for emodel=%s (validation_status=%s).",
        emodel,
        validation_status.value,
    )
    if emodel_validation is not None:
        (coord_root / EMODEL_VALIDATION_FILENAME).write_text(
            json.dumps(emodel_validation, indent=2), encoding="utf-8"
        )
    return registration.OptimizationPipelineResults(
        em_metrics=em_metrics,
        calibration=calibration_dict,
        memodel_validation=validation_dict,
        validation_status=validation_status,
        emodel_validation=emodel_validation,
    )


class EModelOptimizationTask(Task):
    """Run optimisation + analysis + export in a fresh working directory.

    Steps performed in ``coordinate_output_root``:

    1. Download extracted features from the extraction ``TaskResult``.
    2. Download morphology SWC from ``CellMorphology`` entity.
    3. Download ion channel model ``.mod`` files.
    4. Fetch trace IDs via the derivation chain without downloading raw traces.
    5. Reconstruct the optimisation recipe and merge optimisation settings.
    6. Compile mechanisms via ``nrnivmodl``.
    7. Run optimisation / plot / SONATA export via :func:`run_optimization_pipeline`,
       which also computes MEModel calibration and runs bluecellulab validations
       in spawned subprocesses (non-fatal on failure).
    8. Register ``TaskResult`` + ``EModel`` + ``MEModel`` + ``Derivation`` links;
       the MEModel gets its final ``validation_status``, then
       ``MEModelCalibrationResult`` and per-test ``ValidationResult`` entities
       are registered against it.
    """

    name: ClassVar[str] = "EModel Optimization"
    description: ClassVar[str] = (
        "Run BluePyEModel parameter optimisation against extracted features,"
        " followed by analysis and emodel export."
    )

    config: EModelOptimizationSingleConfig

    _registered_task_result_id: str | None = PrivateAttr(default=None)
    _registered_emodel_id: str | None = PrivateAttr(default=None)
    _registered_memodel_id: str | None = PrivateAttr(default=None)

    def execute(
        self,
        *,
        db_client: entitysdk.client.Client,
        entity_cache: bool = False,  # ruff: ignore[unused-method-argument]
        execution_activity_id: str | None = None,
    ) -> Path:
        init = self.config.initialize
        coord_root = Path(self.config.coordinate_output_root).resolve()
        mtype = staging.derive_mtype(self.config, db_client)

        # --- 1. Download extracted features ---
        extraction_tr = self.config.target_efeatures.task_result
        staging.download_extraction_features(self.config, extraction_tr, coord_root, db_client)

        # --- 2. Download and preflight morphology ---
        morph_filename = staging.stage_morphology(self.config, coord_root, db_client)
        morphology_capabilities = preflight_morphology(
            coord_root / "morphologies" / morph_filename,
            self.config.morphology_settings.axon_modifier,
        )

        # --- 3. Download ion channel models (.mod files) ---
        staging.stage_mechanisms(self.config, coord_root, db_client)

        # --- 4. Fetch traces via derivation chain ---
        trace_ids = staging.stage_traces(extraction_tr, db_client)

        # --- 5. Build and stage the versioned params/recipe artifact bundle ---
        normalized_models = resolve_ion_channel_models(
            self.config.parameters_selection.ion_channel_model_references,
            db_client,
        )
        artifacts = staging.build_artifacts(
            self.config,
            db_client=db_client,
            mtype=mtype,
            morph_filename=morph_filename,
            morphology_capabilities=morphology_capabilities,
            normalized_models=normalized_models,
        )
        artifacts.write(coord_root)

        # --- 6. Compile mechanisms ---
        emodel_building_utils.compile_mechanisms(coord_root / "mechanisms")

        # --- 7. Run optimisation / plot / export / calibration / validation ---
        etype_entity = init.etype.entity(db_client=db_client)
        species_entity, brain_region_entity = (
            self.config.morphology.cell_morphology.metadata_entities(db_client=db_client)
        )
        pipeline_results = run_optimization_pipeline(
            config=self.config,
            coord_root=coord_root,
            normalized_models=normalized_models,
            mtype=mtype,
            etype=etype_entity.pref_label,
            species=species_entity.name,
            brain_region=brain_region_entity.name,
            morphology_path=coord_root / "morphologies" / morph_filename,
        )

        # --- 8. Register output entities ---
        if db_client is not None:
            outputs = registration.register_output_entities(
                self.config,
                coord_root,
                db_client,
                pipeline_results=pipeline_results,
                trace_ids=trace_ids,
                execution_activity_id=execution_activity_id,
            )
            self._registered_task_result_id = outputs.task_result_id
            self._registered_emodel_id = outputs.emodel_id
            self._registered_memodel_id = outputs.memodel_id

        return coord_root
