import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Final

import morph_tool
import morph_tool.exceptions
import morphio
import neurom
import neurom.check.morphology_checks as morph_checks
from neurom.check.runner import CheckRunner
from neurom.exceptions import NeuroMError
from pydantic import BaseModel

from obi_one.scientific.library.morphology_measurement_annotation import compute_morphometrics


class MorphologyFileError(ValueError):
    """The morphology file itself is the problem: it cannot be parsed, converted or analysed.

    This is a property of the file, so callers may surface it as a validation error or, with
    the opt-in, keep the morphology as disqualified.
    """


DEFAULT_SINGLE_POINT_SOMA_BY_EXT: dict[str, bool] = {
    ".h5": False,
    ".swc": True,
    ".asc": False,
}
ALLOWED_EXTENSIONS = set(DEFAULT_SINGLE_POINT_SOMA_BY_EXT)
SOMA_RADIUS_THRESHOLD = 100.0

L = logging.getLogger(__name__)

_QUALITY_CHECK_CONFIG: Final[dict] = {
    "checks": {
        "morphology_checks": [
            "has_axon",
            "has_basal_dendrite",
            "has_apical_dendrite",
            "has_no_jumps",
            "has_no_fat_ends",
            "has_nonzero_soma_radius",
            "has_all_nonzero_neurite_radii",
            "has_all_nonzero_section_lengths",
            "has_all_nonzero_segment_lengths",
            "has_no_flat_neurites",
            "has_no_narrow_start",
            "has_no_dangling_branch",
        ]
    },
    "options": {
        "has_nonzero_soma_radius": 0.0,
        "has_all_nonzero_neurite_radii": 0.007,
        "has_all_nonzero_segment_lengths": 0.01,
        "has_all_nonzero_section_lengths": 0.01,
    },
}

_quality_check_runner = CheckRunner(_QUALITY_CHECK_CONFIG)


class MorphologyFiles(BaseModel):
    swc: Path | None = None
    hdf5: Path | None = None
    asc: Path | None = None

    def paths(self) -> list[Path]:
        return [p for p in (self.swc, self.hdf5, self.asc) if p is not None]


def run_quality_checks(file_path: Path) -> dict[str, Any]:
    """Run standard morphology quality checks and return a structured result.

    Returns a dict with:
      - "ran_to_completion": bool
      - "failed_checks": list[str]  - names of checks that returned False
      - "passed_checks": list[str]  - names of checks that returned True
    """
    try:  # ruff: ignore[too-many-statements-in-try-clause]
        neuron = neurom.load_morphology(file_path)

        failed_checks = []
        passed_checks = []

        for check_name in _QUALITY_CHECK_CONFIG["checks"]["morphology_checks"]:
            check_func = getattr(morph_checks, check_name, None)

            if check_func is not None:
                if bool(check_func(neuron)):
                    passed_checks.append(check_name)
                else:
                    failed_checks.append(check_name)
            else:
                L.warning(
                    f"Check function '{check_name}' not found in neurom.check.morphology_checks"
                )
                failed_checks.append(check_name)
    except Exception as exc:  # ruff: ignore[blind-except]
        L.warning(f"run_quality_checks: could not complete checks for {file_path}: {exc}")
        return {
            "ran_to_completion": False,
            "failed_checks": [],
            "passed_checks": [],
        }
    else:
        return {
            "ran_to_completion": True,
            "failed_checks": failed_checks,
            "passed_checks": passed_checks,
        }


def _check_warnings(warning_handler: morphio.WarningHandlerCollector) -> None:
    warnings = warning_handler.get_all()
    if warnings:
        msg = "; ".join(str(w.warning) for w in warnings)
        raise morphio.MorphioError(msg)


def load_morphio_morphology(file_path: Path, *, raise_warnings: bool) -> morphio.Morphology:
    """Load a morphology with morphio.

    Raises:
        MorphologyFileError: when the file cannot be parsed.

    """
    warning_handler = morphio.WarningHandlerCollector()
    try:
        morphology = morphio.Morphology(file_path, warning_handler=warning_handler)
        if raise_warnings:
            _check_warnings(warning_handler=warning_handler)
    except morphio.MorphioError as e:
        msg = f"Morphology validation failed: {e!s}"
        raise MorphologyFileError(msg) from e
    return morphology


def _check_soma_radius(radius: float | None, threshold: float) -> None:
    if radius is None or not (0 < float(radius) <= threshold):
        msg = "Unrealistic soma diameter detected."
        raise ValueError(msg)


def validate_soma_diameter(file_path: Path, threshold: float = SOMA_RADIUS_THRESHOLD) -> None:
    """Check the soma diameter is realistic.

    Raises:
        MorphologyFileError: when the soma diameter is missing or out of range.

    """
    try:
        m = neurom.load_morphology(file_path)
        _check_soma_radius(m.soma.radius, threshold)
    except (NeuroMError, ValueError) as e:
        msg = f"Soma diameter validation failed: {e!s}"
        raise MorphologyFileError(msg) from e


def convert_morphology(
    input_file: Path,
    *,
    output_dir: Path,
    single_point_soma_by_ext: dict[str, bool],
    target_exts: Iterable[str] | None = None,
    output_stem: str | None = None,
) -> MorphologyFiles:
    """Convert a morphology to every target extension.

    Raises:
        MorphologyFileError: when the file loads but cannot be converted (bad structure).
        OSError: for server-side failures such as a full disk; propagated unchanged.

    """
    file_extension = input_file.suffix
    output_stem = output_stem or input_file.stem
    target_exts = target_exts or ALLOWED_EXTENSIONS - {file_extension}

    output_paths = {}
    for ext in target_exts:
        output_file = output_dir / f"{output_stem}{ext}"
        single_point_soma = single_point_soma_by_ext.get(ext, False)
        try:
            morph_tool.convert(
                input_file=str(input_file),
                output_file=str(output_file),
                single_point_soma=single_point_soma,
            )
        except OSError:
            # Disk full, permissions, etc. A server problem, not the file's fault and nothing
            # morphology-specific, so let it propagate for the caller's generic error handling.
            raise
        except (morph_tool.exceptions.MorphToolException, morphio.MorphioError, ValueError) as e:
            # The file loaded but could not be converted, e.g. an unsupported soma type or
            # degenerate geometry from the numeric soma conversion. morph_tool and morphio signal
            # these as MorphToolException/MorphioError, and the numeric soma fit can raise
            # ValueError; all are tied to this input, so attribute them to the file rather than the
            # server. Any other exception is unexpected and propagates unchanged.
            msg = f"Failed to convert the file: {e!s}"
            raise MorphologyFileError(msg) from e
        if ext == ".swc":
            output_paths["swc"] = output_file
        elif ext == ".h5":
            output_paths["hdf5"] = output_file
        elif ext == ".asc":
            output_paths["asc"] = output_file

    return MorphologyFiles(**output_paths)


def run_morphology_analysis(morphology_path: Path) -> list[dict[str, Any]]:
    """Compute the morphometrics of a morphology file.

    Raises:
        MorphologyFileError: when NeuroM or morphio cannot analyse the file. Any other error is a
            server-side failure and propagates unchanged.
    """
    try:
        return compute_morphometrics(morphology_path)
    except (NeuroMError, morphio.MorphioError) as e:
        msg = f"Morphology analysis failed: {e!s}"
        raise MorphologyFileError(msg) from e


def load_neurom_morphology(morphology_path: Path) -> neurom.core.Morphology:
    """Load a morphology with NeuroM.

    Raises:
        MorphologyFileError: when NeuroM or morphio cannot load the file.
    """
    try:
        return neurom.load_morphology(morphology_path)
    except (NeuroMError, morphio.MorphioError) as e:
        msg = f"Morphology could not be loaded: {e!s}"
        raise MorphologyFileError(msg) from e
