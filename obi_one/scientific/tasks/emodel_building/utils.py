"""Shared helpers for the four emodel-optimisation pipeline stages.

These helpers materialise a BluePyEModel working directory inside a stage's
``coordinate_output_root`` so that BluePyEModel can be invoked with relative
paths (its access points read ``./config/recipes.json``, write to
``./checkpoints/``, ``./figures/<emodel>/``, ``./final.json`` etc.).
"""

import logging
import os
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
from pathlib import Path
from typing import Any

from obi_one.utils.filesystem import copy_tree

L = logging.getLogger(__name__)

# BluePyEModel working-directory subpaths that downstream stages must see.
WORKING_DIR_SUBPATHS: tuple[str, ...] = (
    "config",
    "morphologies",
    "mechanisms",
    "ephys_data",
    "extraction",
    "extracted_features.json",
    "checkpoints",
    "figures",
    "recordings",
    "run",
    "x86_64",
    "arm64",
    "final.json",
    "export_emodels_sonata",
)


def seed_working_dir_from_previous(
    previous_stage_output_path: Path,
    coordinate_output_root: Path,
) -> None:
    """Copy every BluePyEModel working-directory artefact from a previous stage.

    Only the well-known subpaths in :data:`WORKING_DIR_SUBPATHS` are copied so
    that we don't drag along OBI-ONE bookkeeping files
    (``obi_one_scan.json``, ``obi_one_coordinate.json``).
    """
    if not previous_stage_output_path.exists():
        msg = f"previous_stage_output_path does not exist: {previous_stage_output_path}"
        raise FileNotFoundError(msg)

    for sub in WORKING_DIR_SUBPATHS:
        source = previous_stage_output_path / sub
        if source.exists():
            target = coordinate_output_root / sub
            copy_tree(source, target)
            L.info("Seeded %s -> %s", source, target)


def _resolve_nrnivmodl() -> str:
    """Return an absolute path to ``nrnivmodl``.

    Falls back to ``<sys.prefix>/bin/nrnivmodl`` so the task still works inside
    a venv whose ``bin/`` directory hasn't been prepended to ``PATH`` (e.g. when
    Jupyter is launched without first activating the venv).
    """
    found = shutil.which("nrnivmodl")
    if found:
        return found
    candidate = Path(sys.prefix) / "bin" / "nrnivmodl"
    if candidate.exists():
        return str(candidate)
    msg = (
        "Could not locate nrnivmodl. Install NEURON in the active venv"
        " (BluePyEModel pulls it in as a dependency) or add nrnivmodl to PATH."
    )
    raise FileNotFoundError(msg)


def compile_mechanisms(mechanisms_dir: Path) -> None:
    """Compile NEURON mod files via ``nrnivmodl``.

    Looks for already-compiled output (`x86_64/special` or `arm64/special` next
    to ``mechanisms_dir``) and skips compilation if found.
    """
    if not mechanisms_dir.is_dir():
        msg = f"mechanisms_dir is not a directory: {mechanisms_dir}"
        raise FileNotFoundError(msg)

    parent = mechanisms_dir.parent
    for arch in ("x86_64", "arm64"):
        if (parent / arch / "special").exists():
            L.info("Mechanisms already compiled (%s); skipping nrnivmodl.", arch)
            return

    nrnivmodl = _resolve_nrnivmodl()
    L.info("Compiling NEURON mechanisms in %s with %s ...", mechanisms_dir, nrnivmodl)
    subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        [nrnivmodl, mechanisms_dir.name],
        cwd=parent,
        check=True,
    )


def run_plot_models(
    access_point: Any,
    mapper: object,
    seeds: list[int],
    figures_dir: Path,
    *,
    only_validated: bool = False,
) -> None:
    """Run ``plotting.plot_models`` with all settings from the access point.

    Centralises the ~20 keyword arguments that ``plotting.plot_models`` expects,
    reading them from ``access_point.pipeline_settings``.

    The figures are not needed to register the e-model, so one that cannot be made is
    logged and does not fail the finished optimisation. The bAP/EPSP and sine figures
    simulate extra protocols and are made separately, so they cannot stop the others.
    """
    from bluepyemodel.emodel_pipeline import plotting  # ruff: ignore[import-outside-top-level]

    pp = access_point.pipeline_settings
    figures = {
        "plot_optimisation_progress": pp.plot_optimisation_progress,
        "plot_parameter_evolution": pp.plot_parameter_evolution,
        "plot_distributions": pp.plot_distributions,
        "plot_scores": pp.plot_scores,
        "plot_traces": pp.plot_traces,
        "plot_thumbnail": pp.plot_thumbnail,
        "plot_currentscape": pp.plot_currentscape,
        "plot_dendritic_ISI_CV": pp.plot_dendritic_ISI_CV,
        "plot_dendritic_rheobase": pp.plot_dendritic_rheobase,
        "plot_IV_curve": pp.plot_IV_curves,
        "plot_FI_curve_comparison": pp.plot_FI_curve_comparison,
        "plot_phase_plot": pp.plot_phase_plot,
        "plot_traces_comparison": pp.plot_traces_comparison,
    }
    extra_figures = {
        "plot_bAP_EPSP": pp.plot_bAP_EPSP,
        "run_plot_custom_sinspec": pp.run_plot_custom_sinspec,
    }
    all_off = dict.fromkeys([*figures, *extra_figures], False)
    groups = [figures, *({name: True} for name, wanted in extra_figures.items() if wanted)]
    for group in groups:
        try:
            plotting.plot_models(
                access_point=access_point,
                mapper=mapper,
                seeds=seeds,
                figures_dir=figures_dir,
                optimiser=pp.optimiser,
                IV_curve_prot_name=pp.IV_curve_prot_name,
                FI_curve_prot_name=pp.FI_curve_prot_name,
                phase_plot_settings=pp.phase_plot_settings,
                sinespec_settings=pp.sinespec_settings,
                custom_bluepyefe_cells_pklpath=pp.custom_bluepyefe_cells_pklpath,
                custom_bluepyefe_protocols_pklpath=pp.custom_bluepyefe_protocols_pklpath,
                only_validated=only_validated,
                save_recordings=pp.save_recordings,
                **{**all_off, **group},
            )
        except Exception:  # ruff: ignore[blind-except]
            L.warning(
                "Some e-model figures could not be made (%s); continuing without them.",
                ", ".join(name for name, wanted in group.items() if wanted),
                exc_info=True,
            )


def convert_checkpoints_to_hdf5(checkpoint_dir: Path) -> None:
    """Convert every BluePyOpt ``.pkl`` checkpoint under ``checkpoint_dir`` to ``.h5``.

    BluePyOpt always writes ``.pkl`` checkpoints; entitycore only accepts ``.h5``
    for the ``emodel_optimisation_checkpoint`` asset label. Call this once after
    the optimisation loop (idempotent: skips a ``.pkl`` if its ``.h5`` sibling
    already exists), so ``.h5`` files are present for registration regardless of
    which caller runs the optimisation loop.
    """
    from bluepyemodel.tools.checkpoint_hdf5 import (  # ruff: ignore[import-outside-top-level]
        convert_checkpoint,
    )

    if not checkpoint_dir.exists():
        return

    for pkl_path in sorted(checkpoint_dir.rglob("*.pkl")):
        h5_path = pkl_path.with_suffix(".h5")
        if not h5_path.exists():
            L.info("Converting checkpoint %s -> %s", pkl_path.name, h5_path.name)
            convert_checkpoint(str(pkl_path), str(h5_path))


def determine_core_count(
    offspring_size: int,
    max_ngen: int,
    *,
    max_cpus: int | None = None,
) -> int:
    """Deterministically compute the number of CPU cores for an optimisation run.

    The formula is::

        cores = min(offspring_size, max_cpus if given else offspring_size)

    Rationale:
        - Each individual in a generation is evaluated independently, so
          ``offspring_size`` is the natural upper bound for parallelism.
        - Capping at ``max_cpus`` (default: ``os.cpu_count()``) avoids
          oversubscription when the job is allocated fewer cores than the
          offspring size.
        - ``max_ngen`` does not affect core count (generations run
          sequentially), but is accepted as a parameter for future extensions
          (e.g. adaptive resource allocation).

    The result is always at least 1.
    """
    if offspring_size < 1:
        msg = f"offspring_size must be >= 1, got {offspring_size}"
        raise ValueError(msg)
    if max_ngen < 1:
        msg = f"max_ngen must be >= 1, got {max_ngen}"
        raise ValueError(msg)

    if max_cpus is None:
        max_cpus = os.cpu_count() or 1

    return max(1, min(offspring_size, max_cpus))
