import errno
import logging
import re
import shutil
from collections.abc import Generator, Iterable, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Final

import morph_tool
import morph_tool.exceptions
import morphio
import neurom
from entitysdk.models.measurement_annotation import MeasurementKind
from neurom.exceptions import NeuroMError

from app.errors import invalid_config_error
from obi_one.scientific.library.morphology_formats import (
    MORPHOLOGY_EXTENSIONS,
    SINGLE_POINT_SOMA_EXTENSIONS,
    MorphologyExtension,
)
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
def file_errors_as_invalid_request(uploaded_as: tuple[Path, str] | None = None) -> Generator[None]:
    """Report a morphology that cannot be loaded, converted or analysed as a 422.

    With ``uploaded_as``, the local input file and the name the client sent for it, the message
    names the files as uploaded (see ``name_files_as_uploaded``).
    """
    try:
        yield
    except MorphologyFileError as err:
        message = str(err)
        if uploaded_as is not None:
            message = name_files_as_uploaded(message, *uploaded_as)
        raise invalid_config_error(message) from err


def name_files_as_uploaded(message: str, input_file: Path, upload_name: str) -> str:
    """Name the files in a message as the client knows them, not as they are stored locally.

    The upload and its conversions are stored under the stem of ``input_file``; the client sent
    ``upload_name``, whose stem names the conversions.
    """
    stem = Path(upload_name).stem
    upload_names = {input_file.name: upload_name} | {
        f"{input_file.stem}{ext}": f"{stem}{ext}"
        for ext in MORPHOLOGY_EXTENSIONS - {input_file.suffix}
    }
    # One pass, so that a name the client sent is not renamed again when it contains a local
    # name (an upload named input.swc.h5 has the local input.swc in it).
    local_names = re.compile("|".join(re.escape(name) for name in upload_names))
    return local_names.sub(lambda match: upload_names[match.group()], message)


DEFAULT_SINGLE_POINT_SOMA_BY_EXT: dict[MorphologyExtension, bool] = {
    ".h5": False,
    ".swc": True,
    ".asc": False,
}
SOMA_RADIUS_THRESHOLD = 100.0
# Metrics NeuroM cannot compute without a soma.
SOMA_METRICS: Final[frozenset[str]] = frozenset({"circularity", "length_fraction_above_soma"})
# Metrics computed on the convex hull of the points projected on the xy plane. NeuroM's
# convex_hull returns None when those points do not span an area (fewer than three, or
# collinear), and the metric then fails on the hull's attributes.
HULL_METRICS: Final[frozenset[str]] = frozenset({"circularity"})

ANSI_ESCAPE: Final[re.Pattern[str]] = re.compile(r"\x1b\[[0-9;]*m")
# A write that fails with less free space than this is attributed to a full disk.
DISK_FULL_THRESHOLD = 1024 * 1024  # bytes

L = logging.getLogger(__name__)


def _check_warnings(warning_handler: morphio.WarningHandlerCollector) -> None:
    warnings = warning_handler.get_all()
    if warnings:
        # str() of a morphio warning is its object repr; msg() is its message.
        msg = "; ".join(w.warning.msg() for w in warnings)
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


def check_has_soma(morphology: morphio.Morphology, file_path: Path) -> None:
    """Check that a morphology has a soma.

    Without one, the soma morphometrics are meaningless and a single-point soma is written with
    NaN coordinates, which morphio cannot always read back.

    Raises:
        MorphologyFileError: when the morphology has no soma points.
    """
    if len(morphology.soma.points) == 0:
        msg = f"Morphology validation failed: {file_path.name} has no soma"
        raise MorphologyFileError(msg)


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
        ValueError: when a single-point soma is asked for a format that cannot hold one.

    """
    if unsupported := sorted(
        ext
        for ext, single in single_point_soma_by_ext.items()
        if single and ext not in SINGLE_POINT_SOMA_EXTENSIONS
    ):
        msg = f"A single-point soma cannot be written to {', '.join(unsupported)}"
        raise ValueError(msg)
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
        msg = f"Cannot compute {', '.join(soma_metrics)}: the morphology has no soma."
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
            f"Cannot compute {', '.join(hull_metrics)}: the points of the morphology do not span "
            "an area on the xy plane."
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
