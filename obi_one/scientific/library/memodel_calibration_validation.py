"""MEModel calibration and bluecellulab validation helpers.

Both computations run in spawned subprocesses because they instantiate a
``bluecellulab.Cell``: NEURON state accumulated by the caller (e.g. an optimisation
run setting globals such as ``celsius``/``v_init``, already-defined hoc templates)
must not leak into the calibration/validation cell, and NEURON mechanism loading is
irreversible.

bluecellulab resolves the compiled mechanism library lazily at first ``Cell``
creation from ``<cwd>/<arch>`` (``x86_64``/``arm64``, auto-loaded by NEURON) or
``BLUECELLULAB_MOD_LIBRARY_PATH``. The workers therefore ``os.chdir(coord_root)``
*before* importing bluecellulab. A caller that compiled the mechanisms elsewhere passes
the ``libnrnmech`` path, which each worker exports as ``BLUECELLULAB_MOD_LIBRARY_PATH``
in its own process only, leaving the caller's environment untouched. Otherwise the
caller must have compiled them into the arch directory under ``coord_root``.

Keep top-level imports light: spawned children re-import this module, so it must
not import bluepyemodel or bluecellulab at module level.
"""

import json
import logging
import os
import tempfile
from collections.abc import Callable
from multiprocessing import get_context
from pathlib import Path

L = logging.getLogger(__name__)

DEFAULT_CELSIUS = 34.0
DEFAULT_V_INIT = -80.0
# bluecellulab's run_validations defaults to 7 nested processes; keep that as the cap.
VALIDATION_MAX_PROCESSES = 7
# bluecellulab reports a skipped check (so far only ais_spiking_test in
# bluecellulab/validation/validation.py, on a cell without an axon) as passed, with details
# starting with this text; it has no "skipped" flag.
SKIPPED_DETAILS_PREFIX = "Validation skipped"


def json_default(obj: object) -> object:
    """JSON fallback converting numpy scalars/arrays, Paths etc. to serialisable values."""
    tolist = getattr(obj, "tolist", None)
    if callable(tolist):
        return tolist()
    return str(obj)


def compute_calibration_and_validation(
    coord_root: Path,
    hoc_path: Path,
    morphology_path: Path,
    *,
    cell_name: str,
    holding_current: float,
    threshold_current: float,
    output_dir: Path,
    n_processes: int | None = None,
    libnrnmech_path: Path | None = None,
) -> dict:
    """Compute MEModel calibration, then run bluecellulab validation on it.

    Pure compute (subprocesses + local files only — no database calls). Raises
    on failure; the caller decides how to handle it.

    Returns:
        Dict with keys ``calibration`` and ``validation``.
    """
    calibration_dict = compute_calibration_in_subprocess(
        coord_root,
        hoc_path,
        morphology_path,
        holding_current=holding_current,
        threshold_current=threshold_current,
        libnrnmech_path=libnrnmech_path,
    )
    validation_dict = run_validations_in_subprocess(
        coord_root,
        hoc_path,
        morphology_path,
        cell_name,
        holding_current=calibration_dict["holding_current"],
        threshold_current=calibration_dict["rheobase"],
        output_dir=output_dir,
        n_processes=n_processes,
        libnrnmech_path=libnrnmech_path,
    )
    return {"calibration": calibration_dict, "validation": validation_dict}


def export_mechanisms_library(libnrnmech_path: str) -> None:
    """Point bluecellulab at a compiled library; only ever called inside a spawned worker."""
    os.environ["BLUECELLULAB_MOD_LIBRARY_PATH"] = libnrnmech_path


def calibration_worker(
    coord_root: str,
    hoc_path: str,
    morphology_path: str,
    holding_current: float,
    threshold_current: float,
    libnrnmech_path: str | None,
    result_json_path: str,
) -> None:
    """Compute MEModel calibration properties; runs in a spawned subprocess.

    Builds a ``bluecellulab.Cell`` and calls
    ``bluecellulab.tools.compute_memodel_properties``, writing
    ``{holding_current, rheobase, rin}`` to ``result_json_path`` for the parent.
    """
    os.chdir(coord_root)
    if libnrnmech_path is not None:
        export_mechanisms_library(libnrnmech_path)
    try:
        from bluecellulab import Cell  # ruff: ignore[import-outside-top-level]
        from bluecellulab.circuit.circuit_access import (  # ruff: ignore[import-outside-top-level]
            EmodelProperties,
        )
        from bluecellulab.tools import (  # ruff: ignore[import-outside-top-level]
            compute_memodel_properties,
        )
    except ImportError as exc:
        msg = (
            "MEModel calibration requires bluecellulab. "
            "Install with: pip install 'obi-one[bluecellulab]'"
        )
        raise ImportError(msg) from exc

    emodel_properties = EmodelProperties(
        threshold_current=threshold_current,
        holding_current=holding_current,
        AIS_scaler=1.0,
    )
    cell = Cell(
        template_path=hoc_path,
        morphology_path=morphology_path,
        template_format="v6",
        emodel_properties=emodel_properties,
    )

    calibration_dict = compute_memodel_properties(cell)
    Path(result_json_path).write_text(
        json.dumps(calibration_dict, indent=2, default=json_default), encoding="utf-8"
    )


def validation_worker(
    coord_root: str,
    hoc_path: str,
    morphology_path: str,
    cell_name: str,
    holding_current: float,
    threshold_current: float,
    celsius: float,
    v_init: float,
    n_processes: int,
    output_dir: str,
    libnrnmech_path: str | None,
    result_json_path: str,
) -> None:
    """Run bluecellulab validations; runs in a spawned subprocess.

    ``run_validations`` internally uses a ``NestedPool`` of worker processes, so
    this process must stay non-daemonic. Results are written to
    ``result_json_path`` for the parent.
    """
    os.chdir(coord_root)
    if libnrnmech_path is not None:
        export_mechanisms_library(libnrnmech_path)
    try:
        from bluecellulab import Cell  # ruff: ignore[import-outside-top-level]
        from bluecellulab.circuit.circuit_access import (  # ruff: ignore[import-outside-top-level]
            EmodelProperties,
        )
        from bluecellulab.validation.validation import (  # ruff: ignore[import-outside-top-level]
            run_validations,
        )
    except ImportError as exc:
        msg = (
            "MEModel validation requires bluecellulab. "
            "Install with: pip install 'obi-one[bluecellulab]'"
        )
        raise ImportError(msg) from exc

    emodel_properties = EmodelProperties(
        threshold_current=threshold_current,
        holding_current=holding_current,
        AIS_scaler=1.0,
    )
    cell = Cell(
        template_path=hoc_path,
        morphology_path=morphology_path,
        template_format="v6",
        emodel_properties=emodel_properties,
    )

    validation_dict = run_validations(
        cell,
        cell_name,
        output_dir=output_dir,
        celsius=celsius,
        v_init=v_init,
        n_processes=n_processes,
    )

    Path(result_json_path).write_text(
        json.dumps(validation_dict, indent=2, default=json_default), encoding="utf-8"
    )


def run_worker_in_subprocess(target: Callable[..., object], args: tuple, description: str) -> dict:
    """Run ``target`` in a spawned subprocess and return its JSON result file.

    The last element of ``args`` must be the path the worker writes its result
    JSON to. Raises ``RuntimeError`` on non-zero exit or missing output.
    """
    fd, result_json_path = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    Path(result_json_path).unlink()  # let the worker create it

    process = get_context("spawn").Process(target=target, args=(*args, result_json_path))
    process.start()
    process.join()

    if process.exitcode != 0:
        msg = (
            f"{description} subprocess failed with exit code {process.exitcode}. "
            "Check logs for bluecellulab/NEURON errors."
        )
        raise RuntimeError(msg)

    result_path = Path(result_json_path)
    if not result_path.exists():
        msg = f"{description} subprocess did not produce a result file."
        raise RuntimeError(msg)

    result = json.loads(result_path.read_text(encoding="utf-8"))
    result_path.unlink()
    return result


def compute_calibration_in_subprocess(
    coord_root: Path,
    hoc_path: Path,
    morphology_path: Path,
    *,
    holding_current: float = 0.0,
    threshold_current: float = 0.0,
    libnrnmech_path: Path | None = None,
) -> dict:
    """Compute ``holding_current``/``rheobase``/``rin`` in an isolated subprocess.

    Returns:
        Dict with keys ``holding_current``, ``rheobase``, ``rin``.
    """
    L.info("Computing MEModel calibration in subprocess")
    result = run_worker_in_subprocess(
        calibration_worker,
        (
            str(coord_root),
            str(hoc_path),
            str(morphology_path),
            holding_current,
            threshold_current,
            None if libnrnmech_path is None else str(libnrnmech_path),
        ),
        "Calibration",
    )
    L.info(
        "Calibration computed: holding=%s, rheobase=%s, rin=%s",
        result.get("holding_current"),
        result.get("rheobase"),
        result.get("rin"),
    )
    return result


def run_validations_in_subprocess(
    coord_root: Path,
    hoc_path: Path,
    morphology_path: Path,
    cell_name: str,
    *,
    holding_current: float = 0.0,
    threshold_current: float = 0.0,
    celsius: float = DEFAULT_CELSIUS,
    v_init: float = DEFAULT_V_INIT,
    n_processes: int | None = None,
    output_dir: Path,
    libnrnmech_path: Path | None = None,
) -> dict:
    """Run bluecellulab validations in an isolated subprocess.

    Returns:
        Dict from ``run_validations`` with per-test results and figure paths.
    """
    if n_processes is None:
        n_processes = min(VALIDATION_MAX_PROCESSES, os.cpu_count() or 1)

    L.info("Running validations in subprocess for %s", cell_name)
    return run_worker_in_subprocess(
        validation_worker,
        (
            str(coord_root),
            str(hoc_path),
            str(morphology_path),
            cell_name,
            holding_current,
            threshold_current,
            celsius,
            v_init,
            n_processes,
            str(output_dir),
            None if libnrnmech_path is None else str(libnrnmech_path),
        ),
        "Validation",
    )


def _is_skipped(value: dict) -> bool:
    return str(value.get("validation_details") or "").startswith(SKIPPED_DETAILS_PREFIX)


def registrable_validation_results(validation_dict: dict) -> dict:
    """Return the entries of a validation dict to register as ``ValidationResult``s.

    bluecellulab's ``run_validations`` reports skipped checks — e.g. the AIS spiking
    test on an axonless cell — with ``passed=True`` and details starting
    ``"Validation skipped"``. They are not verdicts and are dropped. The
    ``thumbnail`` figure entry is kept: the platform displays it with the
    ME-model's validation results.
    """
    return {
        key: value
        for key, value in validation_dict.items()
        if isinstance(value, dict) and not _is_skipped(value)
    }


def scored_validation_results(validation_dict: dict) -> dict:
    """Return only the entries of a validation dict that carry a real verdict.

    Like :func:`registrable_validation_results`, minus the ``thumbnail`` figure
    entry, which bluecellulab always reports with ``passed=True``.
    """
    return {
        key: value
        for key, value in registrable_validation_results(validation_dict).items()
        if value.get("name") != "thumbnail" and "passed" in value
    }


def validation_passed(validation_dict: dict) -> bool:
    """Whether at least one real validation test ran and every one of them passed."""
    tests = scored_validation_results(validation_dict).values()
    return bool(tests) and all(bool(value["passed"]) for value in tests)
