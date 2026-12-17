import errno
import logging
import re
import shutil
from collections.abc import Generator, Iterable, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final

import morph_tool
import morph_tool.exceptions
import morphio
import neurom
import neurom.check.morphology_checks as morph_checks
from entitysdk.models.measurement_annotation import MeasurementKind
from neurom.check.runner import CheckRunner
from neurom.exceptions import NeuroMError

from app.errors import invalid_config_error
from app.schemas.morphology_format import MORPHOLOGY_EXTENSIONS, MorphologyExtension
from obi_one.scientific.library.morphology_measurement_annotation import compute_morphometrics
from obi_one.scientific.library.morphology_metrics import (
    MORPHOLOGY_METRICS,
    MorphologyMetricsOutput,
)


class MorphologyFileError(ValueError):
    """The morphology file itself is the problem: it cannot be parsed, converted or analysed.

    This is a property of the file, so callers may surface it as a validation error or, with
    the opt-in, keep the morphology as disqualified.
    """


def describe_error(error: Exception, *file_paths: Path) -> str:
    """The message of a morphology library error, fit to show to the client.

    morphio colours its messages with ANSI escape codes and names files by their full path; drop
    the codes, name the files by their base name, which is not a server path, and put the
    message on one line.
    """
    message = ANSI_ESCAPE.sub("", str(error))
    for file_path in file_paths:
        message = message.replace(str(file_path), file_path.name)
    return " ".join(message.split())


@contextmanager
def file_errors_as_invalid_request() -> Generator[None]:
    """Report a morphology that cannot be loaded, converted or analysed as a 422."""
    try:
        yield
    except MorphologyFileError as err:
        raise invalid_config_error(str(err)) from err


DEFAULT_SINGLE_POINT_SOMA_BY_EXT: dict[MorphologyExtension, bool] = {
    ".h5": False,
    ".swc": True,
    ".asc": False,
}
ALLOWED_EXTENSIONS: set[str] = set(MORPHOLOGY_EXTENSIONS)
SOMA_RADIUS_THRESHOLD = 100.0
# Metrics NeuroM cannot compute without a soma.
SOMA_METRICS: Final[frozenset[str]] = frozenset({"circularity", "length_fraction_above_soma"})
# Metrics computed on the convex hull of the points projected on the xy plane. NeuroM's
# convex_hull returns None when those points do not span an area (fewer than three, or
# collinear), and the metric then fails on the hull's attributes.
HULL_METRICS: Final[frozenset[str]] = frozenset({"circularity"})

# morphio cannot read a single-point soma back from these formats, since it takes a soma contour
# of one point as invalid, so files written with one are not checked by reloading them.
UNCHECKED_SINGLE_POINT_SOMA_EXTENSIONS: Final[frozenset[str]] = frozenset({".asc", ".h5"})
ANSI_ESCAPE: Final[re.Pattern[str]] = re.compile(r"\x1b\[[0-9;]*m")
# A write that fails with less free space than this is attributed to a full disk.
DISK_FULL_THRESHOLD = 1024 * 1024  # bytes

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
        msg = f"Morphology validation failed: {describe_error(e, file_path)}"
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
        msg = f"Soma diameter validation failed: {describe_error(e, file_path)}"
        raise MorphologyFileError(msg) from e


def convert_morphology(
    input_file: Path,
    *,
    output_dir: Path,
    single_point_soma_by_ext: Mapping[MorphologyExtension, bool],
    target_exts: Iterable[MorphologyExtension] | None = None,
    output_stem: str | None = None,
) -> dict[MorphologyExtension, Path]:
    """Convert a morphology to every target extension, by default every other supported one.

    Each converted file is read back and must have the sections and points of the input, since
    morph-tool does not report a failed write of an .swc or .asc file and would otherwise leave a
    truncated one.

    Returns:
        The converted files, by extension.

    Raises:
        MorphologyFileError: when the file cannot be loaded or converted (bad structure).
        OSError: for server-side failures, such as a file that could not be written, with errno
            ENOSPC when the disk is full.

    """
    file_extension = input_file.suffix
    output_stem = output_stem or input_file.stem
    target_exts = target_exts or sorted(MORPHOLOGY_EXTENSIONS - {file_extension})
    try:
        expected_size = _morphology_size(morphio.Morphology(input_file))
    except morphio.MorphioError as e:
        msg = f"Failed to convert the file: {describe_error(e, input_file)}"
        raise MorphologyFileError(msg) from e

    output_paths: dict[MorphologyExtension, Path] = {}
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
            msg = f"Failed to convert the file: {describe_error(e, input_file, output_file)}"
            raise MorphologyFileError(msg) from e
        except RuntimeError as e:
            # The .h5 writer reports a failed write, e.g. on a full disk, as a RuntimeError.
            raise _write_error(output_file, describe_error(e, input_file, output_file)) from e
        if not (single_point_soma and ext in UNCHECKED_SINGLE_POINT_SOMA_EXTENSIONS):
            _check_written(output_file, expected_size)
        output_paths[ext] = output_file

    return output_paths


def _morphology_size(morphology: morphio.Morphology) -> tuple[int, int]:
    return len(morphology.sections), len(morphology.points)


def _check_written(output_file: Path, expected_size: tuple[int, int]) -> None:
    """Fail unless the converted file reads back with the sections and points of the input."""
    try:
        written = morphio.Morphology(output_file)
    except morphio.MorphioError as e:
        raise _write_error(output_file, "it cannot be read back") from e
    if _morphology_size(written) != expected_size:
        raise _write_error(output_file, "it does not have the sections and points of the input")


def _write_error(output_file: Path, reason: str) -> OSError:
    """A converted file that was not written completely, a server-side failure."""
    disk_full = shutil.disk_usage(output_file.parent).free < DISK_FULL_THRESHOLD
    code = errno.ENOSPC if disk_full else errno.EIO
    return OSError(code, f"Failed to write {output_file.name}: {reason}")


def run_morphology_analysis(morphology_path: Path) -> list[MeasurementKind]:
    """Compute the morphometrics of a morphology file.

    Raises:
        MorphologyFileError: when NeuroM or morphio cannot analyse the file. Any other error is a
            server-side failure and propagates unchanged.
    """
    try:
        measurement_kinds = compute_morphometrics(morphology_path)
    except (NeuroMError, morphio.MorphioError) as e:
        msg = f"Morphology analysis failed: {describe_error(e, morphology_path)}"
        raise MorphologyFileError(msg) from e
    return [MeasurementKind.model_validate(kind) for kind in measurement_kinds]


def compute_morphology_metrics(
    neurom_morphology: neurom.core.Morphology, metrics: Iterable[str] | None = None
) -> MorphologyMetricsOutput:
    """Compute the given metrics of a morphology, or all of them if none are given.

    Raises:
        MorphologyFileError: when a metric cannot be computed for this morphology: one that
            needs a soma for a morphology without one, or one computed on the convex hull of a
            morphology whose points do not span an area on the xy plane.
    """
    metrics = list(metrics or MORPHOLOGY_METRICS)
    if len(neurom_morphology.soma.points) == 0 and (
        soma_metrics := sorted(SOMA_METRICS.intersection(metrics))
    ):
        msg = f"The morphology has no soma, which {', '.join(soma_metrics)} require."
        raise MorphologyFileError(msg)
    try:
        return MorphologyMetricsOutput.from_morphology(neurom_morphology, metrics)
    except NeuroMError as e:
        msg = f"Morphology analysis failed: {e!s}"
        raise MorphologyFileError(msg) from e
    except AttributeError as e:
        hull_metrics = sorted(HULL_METRICS.intersection(metrics))
        if not hull_metrics or not _is_missing_hull_error(e):
            raise
        msg = (
            "The points of the morphology do not span an area on the xy plane, which "
            f"{', '.join(hull_metrics)} require."
        )
        raise MorphologyFileError(msg) from e


def _is_missing_hull_error(error: AttributeError) -> bool:
    """Whether NeuroM failed on the convex hull it could not build (it returns None)."""
    return error.obj is None and error.name in {"volume", "area"}


def load_neurom_morphology(morphology_path: Path) -> neurom.core.Morphology:
    """Load a morphology with NeuroM.

    Raises:
        MorphologyFileError: when NeuroM or morphio cannot load the file.
    """
    try:
        return neurom.load_morphology(morphology_path)
    except (NeuroMError, morphio.MorphioError) as e:
        msg = f"Morphology could not be loaded: {describe_error(e, morphology_path)}"
        raise MorphologyFileError(msg) from e
