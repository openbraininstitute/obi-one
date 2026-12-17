import errno
import math
import re
import shutil
from pathlib import Path
from typing import NamedTuple
from unittest.mock import MagicMock, patch

import morph_tool.exceptions
import morphio
import pytest
from neurom.exceptions import NeuroMError

from app.services.morphology import (
    MorphologyFileError,
    _check_soma_radius,
    _check_warnings,
    compute_morphology_metrics,
    convert_morphology,
    describe_error,
    load_morphio_morphology,
    load_neurom_morphology,
    run_morphology_analysis,
    run_quality_checks,
    validate_soma_diameter,
)

from tests.utils import DATA_DIR, failing_writes

_COLLECTOR = "app.services.morphology.morphio.WarningHandlerCollector"
_MORPHOLOGY = "app.services.morphology.morphio.Morphology"
_CHECK_WARNINGS = "app.services.morphology._check_warnings"
_LOAD_MORPHOLOGY = "app.services.morphology.neurom.load_morphology"
_MORPH_TOOL = "app.services.morphology.morph_tool.convert"
ALL_EXTENSIONS = {".swc", ".h5", ".asc"}
NO_SINGLE_POINT_SOMA = dict.fromkeys(ALL_EXTENSIONS, False)


class DiskUsage(NamedTuple):
    total: int
    used: int
    free: int


class TestRunQualityChecks:
    def test_returns_ran_to_completion_false_on_exception(self, tmp_path):
        bad_file = tmp_path / "bad.swc"
        bad_file.write_text("not a morphology")
        result = run_quality_checks(bad_file)
        assert result["ran_to_completion"] is False
        assert result["failed_checks"] == []
        assert result["passed_checks"] == []

    def test_ran_to_completion_true_on_success(self, tmp_path):
        mock_neuron = MagicMock()
        custom_config = {"checks": {"morphology_checks": ["has_axon", "has_basal_dendrite"]}}
        with (
            patch(_LOAD_MORPHOLOGY, return_value=mock_neuron),
            patch("app.services.morphology._QUALITY_CHECK_CONFIG", custom_config),
            patch("app.services.morphology.morph_checks.has_axon", return_value=True),
            patch("app.services.morphology.morph_checks.has_basal_dendrite", return_value=False),
        ):
            result = run_quality_checks(tmp_path / "dummy.swc")

        assert result["ran_to_completion"] is True
        assert "has_axon" in result["passed_checks"]
        assert "has_basal_dendrite" in result["failed_checks"]

    def test_passed_and_failed_checks_are_separated_correctly(self):
        mock_neuron = MagicMock()
        custom_config = {"checks": {"morphology_checks": ["check_a", "check_b", "check_c"]}}
        with (
            patch(_LOAD_MORPHOLOGY, return_value=mock_neuron),
            patch("app.services.morphology._QUALITY_CHECK_CONFIG", custom_config),
            patch("app.services.morphology.morph_checks.check_a", return_value=True, create=True),
            patch("app.services.morphology.morph_checks.check_b", return_value=True, create=True),
            patch("app.services.morphology.morph_checks.check_c", return_value=False, create=True),
        ):
            result = run_quality_checks(Path("anything.swc"))

        assert set(result["passed_checks"]) == {"check_a", "check_b"}
        assert result["failed_checks"] == ["check_c"]

    def test_empty_morphology_checks_key(self):
        mock_neuron = MagicMock()
        custom_config = {"checks": {"morphology_checks": []}}
        with (
            patch(_LOAD_MORPHOLOGY, return_value=mock_neuron),
            patch("app.services.morphology._QUALITY_CHECK_CONFIG", custom_config),
        ):
            result = run_quality_checks(Path("anything.swc"))

        assert result["ran_to_completion"] is True
        assert result["passed_checks"] == []
        assert result["failed_checks"] == []

    def test_check_function_missing_falls_back_to_failed(self):
        mock_neuron = MagicMock()
        custom_config = {"checks": {"morphology_checks": ["missing_check"]}}
        with (
            patch(_LOAD_MORPHOLOGY, return_value=mock_neuron),
            patch("app.services.morphology._QUALITY_CHECK_CONFIG", custom_config),
        ):
            result = run_quality_checks(Path("anything.swc"))

        assert result["ran_to_completion"] is True
        assert result["passed_checks"] == []
        assert result["failed_checks"] == ["missing_check"]


class TestCheckWarnings:
    def test_no_warnings_does_not_raise(self):
        handler = MagicMock()
        handler.get_all.return_value = []
        _check_warnings(handler)

    def test_warnings_raises_morphio_error(self):
        warning = MagicMock()
        warning.warning = "SomeWarning"
        handler = MagicMock()
        handler.get_all.return_value = [warning]

        with pytest.raises(morphio.MorphioError):
            _check_warnings(handler)

    def test_multiple_warnings_joined_in_message(self):
        w1, w2 = MagicMock(), MagicMock()
        w1.warning = "WarningOne"
        w2.warning = "WarningTwo"
        handler = MagicMock()
        handler.get_all.return_value = [w1, w2]

        with pytest.raises(morphio.MorphioError, match="WarningOne"):
            _check_warnings(handler)


class TestLoadMorphioMorphology:
    def test_returns_morphology_on_success(self, tmp_path):
        mock_morphology = MagicMock(spec=morphio.Morphology)
        mock_handler = MagicMock()
        mock_handler.get_all.return_value = []

        with (
            patch(_COLLECTOR, return_value=mock_handler),
            patch(_MORPHOLOGY, return_value=mock_morphology),
        ):
            result = load_morphio_morphology(tmp_path / "neuron.swc", raise_warnings=False)

        assert result is mock_morphology

    def test_raises_file_error_on_morphio_error(self, tmp_path):
        mock_handler = MagicMock()

        with (
            pytest.raises(MorphologyFileError, match="Morphology validation failed"),
            patch(_COLLECTOR, return_value=mock_handler),
            patch(_MORPHOLOGY, side_effect=morphio.MorphioError("bad morphology")),
        ):
            load_morphio_morphology(tmp_path / "bad.swc", raise_warnings=False)

    def test_raise_warnings_true_calls_check_warnings(self, tmp_path):
        mock_morphology = MagicMock(spec=morphio.Morphology)
        mock_handler = MagicMock()
        mock_handler.get_all.return_value = []

        with (
            patch(_COLLECTOR, return_value=mock_handler),
            patch(_MORPHOLOGY, return_value=mock_morphology),
            patch(_CHECK_WARNINGS) as mock_check,
        ):
            load_morphio_morphology(tmp_path / "neuron.swc", raise_warnings=True)

        mock_check.assert_called_once_with(warning_handler=mock_handler)

    def test_raise_warnings_false_skips_check_warnings(self, tmp_path):
        mock_morphology = MagicMock(spec=morphio.Morphology)
        mock_handler = MagicMock()

        with (
            patch(_COLLECTOR, return_value=mock_handler),
            patch(_MORPHOLOGY, return_value=mock_morphology),
            patch(_CHECK_WARNINGS) as mock_check,
        ):
            load_morphio_morphology(tmp_path / "neuron.swc", raise_warnings=False)

        mock_check.assert_not_called()

    def test_warnings_with_raise_warnings_true_raises_file_error(self, tmp_path):
        mock_morphology = MagicMock(spec=morphio.Morphology)
        mock_handler = MagicMock()

        with (
            pytest.raises(MorphologyFileError),
            patch(_COLLECTOR, return_value=mock_handler),
            patch(_MORPHOLOGY, return_value=mock_morphology),
            patch(_CHECK_WARNINGS, side_effect=morphio.MorphioError("a warning")),
        ):
            load_morphio_morphology(tmp_path / "neuron.swc", raise_warnings=True)


class TestCheckSomaRadius:
    @pytest.mark.parametrize("radius", [1.0, 50.0, 100.0])
    def test_valid_radii_do_not_raise(self, radius):
        _check_soma_radius(radius, threshold=100.0)

    @pytest.mark.parametrize("radius", [None, 0.0, -1.0, 101.0, 200.0])
    def test_invalid_radii_raise_value_error(self, radius):
        with pytest.raises(ValueError, match="Unrealistic soma diameter"):
            _check_soma_radius(radius, threshold=100.0)

    def test_radius_exactly_at_threshold_is_valid(self):
        _check_soma_radius(100.0, threshold=100.0)

    def test_radius_just_above_threshold_raises(self):
        with pytest.raises(ValueError, match="Unrealistic soma diameter"):
            _check_soma_radius(100.001, threshold=100.0)


class TestValidateSomaDiameter:
    def test_valid_soma_does_not_raise(self, tmp_path):
        mock_morphology = MagicMock()
        mock_morphology.soma.radius = 10.0

        with patch(_LOAD_MORPHOLOGY, return_value=mock_morphology):
            validate_soma_diameter(tmp_path / "neuron.swc")

    def test_invalid_soma_radius_raises_file_error(self, tmp_path):
        mock_morphology = MagicMock()
        mock_morphology.soma.radius = 999.0

        with (
            pytest.raises(MorphologyFileError, match="Soma diameter validation failed"),
            patch(_LOAD_MORPHOLOGY, return_value=mock_morphology),
        ):
            validate_soma_diameter(tmp_path / "neuron.swc")

    def test_neurom_error_raises_file_error(self, tmp_path):
        with (
            pytest.raises(MorphologyFileError),
            patch(_LOAD_MORPHOLOGY, side_effect=NeuroMError("neurom failed")),
        ):
            validate_soma_diameter(tmp_path / "neuron.swc")

    def test_soma_radius_within_custom_threshold_does_not_raise(self, tmp_path):
        mock_morphology = MagicMock()
        mock_morphology.soma.radius = 3.0

        with patch(_LOAD_MORPHOLOGY, return_value=mock_morphology):
            validate_soma_diameter(tmp_path / "neuron.swc", threshold=4.0)

    def test_soma_radius_above_custom_threshold_raises(self, tmp_path):
        mock_morphology = MagicMock()
        mock_morphology.soma.radius = 10.0

        with (
            pytest.raises(MorphologyFileError),
            patch(_LOAD_MORPHOLOGY, return_value=mock_morphology),
        ):
            validate_soma_diameter(tmp_path / "neuron.swc", threshold=5.0)


class TestConvertMorphology:
    @staticmethod
    def _input(tmp_path: Path, ext: str) -> Path:
        input_file = tmp_path / f"neuron{ext}"
        shutil.copyfile(DATA_DIR / f"minimal_morphology{ext}", input_file)
        return input_file

    @pytest.mark.parametrize("ext", [".swc", ".h5", ".asc"])
    def test_converts_to_every_other_extension(self, tmp_path, ext):
        input_file = self._input(tmp_path, ext)
        expected = morphio.Morphology(input_file)

        result = convert_morphology(
            input_file, output_dir=tmp_path, single_point_soma_by_ext=NO_SINGLE_POINT_SOMA
        )

        assert result == {e: tmp_path / f"neuron{e}" for e in ALL_EXTENSIONS - {ext}}
        for path in result.values():
            converted = morphio.Morphology(path)
            assert len(converted.sections) == len(expected.sections)
            assert len(converted.points) == len(expected.points)

    def test_uses_target_extensions_and_output_stem(self, tmp_path):
        input_file = self._input(tmp_path, ".swc")

        result = convert_morphology(
            input_file,
            output_dir=tmp_path,
            single_point_soma_by_ext=NO_SINGLE_POINT_SOMA,
            target_exts=[".h5"],
            output_stem="custom_stem",
        )

        assert result == {".h5": tmp_path / "custom_stem.h5"}
        assert sorted(path.name for path in tmp_path.iterdir()) == ["custom_stem.h5", "neuron.swc"]

    def test_single_point_soma_is_passed_per_extension(self, tmp_path):
        input_file = self._input(tmp_path, ".h5")

        with patch(_MORPH_TOOL, wraps=morph_tool.convert) as convert:
            convert_morphology(
                input_file, output_dir=tmp_path, single_point_soma_by_ext={".swc": True}
            )

        assert {
            Path(call.kwargs["output_file"]).suffix: call.kwargs["single_point_soma"]
            for call in convert.call_args_list
        } == {".swc": True, ".asc": False}

    def test_single_point_soma_in_asc_or_h5_is_not_read_back(self, tmp_path):
        """morphio cannot read a single-point soma from .asc or .h5, so the check is skipped."""
        input_file = self._input(tmp_path, ".swc")

        result = convert_morphology(
            input_file,
            output_dir=tmp_path,
            single_point_soma_by_ext={".asc": True, ".h5": True},
        )

        for path in result.values():
            with pytest.raises(morphio.RawDataError, match="contour with only a single point"):
                morphio.Morphology(path)

    def test_unloadable_input_is_a_file_error(self, tmp_path):
        input_file = tmp_path / "neuron.swc"
        input_file.write_text("not a morphology\n")

        with pytest.raises(MorphologyFileError, match="Failed to convert the file"):
            convert_morphology(
                input_file, output_dir=tmp_path, single_point_soma_by_ext=NO_SINGLE_POINT_SOMA
            )

    @pytest.mark.parametrize(
        "error",
        [
            morph_tool.exceptions.MorphToolException("conversion failed"),
            morphio.MorphioError("conversion failed"),
            ValueError("conversion failed"),
        ],
    )
    def test_conversion_error_is_a_file_error(self, tmp_path, error):
        """A file that loads but cannot be converted is the file's fault: MorphologyFileError."""
        input_file = self._input(tmp_path, ".swc")

        with (
            pytest.raises(MorphologyFileError, match="Failed to convert the file: conversion"),
            patch(_MORPH_TOOL, side_effect=error),
        ):
            convert_morphology(
                input_file, output_dir=tmp_path, single_point_soma_by_ext=NO_SINGLE_POINT_SOMA
            )

    def test_unexpected_conversion_error_propagates(self, tmp_path):
        """An error we do not attribute to the file (nor to the server) propagates unchanged."""
        input_file = self._input(tmp_path, ".swc")

        with (
            pytest.raises(KeyError, match="unexpected"),
            patch(_MORPH_TOOL, side_effect=KeyError("unexpected")),
        ):
            convert_morphology(
                input_file, output_dir=tmp_path, single_point_soma_by_ext=NO_SINGLE_POINT_SOMA
            )

    def test_system_error_during_conversion_propagates_oserror(self, tmp_path):
        """An OSError (disk full, permissions) is a server problem: it propagates unchanged."""
        input_file = self._input(tmp_path, ".swc")
        error = OSError(errno.EACCES, "Permission denied")

        with (
            pytest.raises(OSError, match="Permission denied") as excinfo,
            patch(_MORPH_TOOL, side_effect=error),
        ):
            convert_morphology(
                input_file, output_dir=tmp_path, single_point_soma_by_ext=NO_SINGLE_POINT_SOMA
            )

        assert excinfo.value is error

    @pytest.mark.parametrize(
        ("ext", "target"), [(".swc", ".asc"), (".swc", ".h5"), (".h5", ".swc")]
    )
    def test_failed_write_is_a_server_error(self, tmp_path, ext, target):
        """morph-tool leaves a truncated .swc or .asc and raises a RuntimeError for .h5."""
        input_file = self._input(tmp_path, ext)

        with (
            patch(_MORPH_TOOL, side_effect=failing_writes(morph_tool.convert)),
            pytest.raises(OSError, match=re.escape(f"Failed to write neuron{target}")) as excinfo,
        ):
            convert_morphology(
                input_file,
                output_dir=tmp_path,
                single_point_soma_by_ext=NO_SINGLE_POINT_SOMA,
                target_exts=[target],
            )

        assert excinfo.value.errno == errno.EIO

    def test_failed_write_on_a_full_disk_is_enospc(self, tmp_path, monkeypatch):
        input_file = self._input(tmp_path, ".swc")
        monkeypatch.setattr(
            "app.services.morphology.shutil.disk_usage", lambda _path: DiskUsage(1, 1, 0)
        )

        with (
            patch(_MORPH_TOOL, side_effect=failing_writes(morph_tool.convert)),
            pytest.raises(OSError, match=r"Failed to write neuron\.asc") as excinfo,
        ):
            convert_morphology(
                input_file,
                output_dir=tmp_path,
                single_point_soma_by_ext=NO_SINGLE_POINT_SOMA,
                target_exts=[".asc"],
            )

        assert excinfo.value.errno == errno.ENOSPC

    def test_converted_file_missing_points_is_a_server_error(self, tmp_path):
        """A write cut at a line boundary leaves a readable file without all the points."""
        input_file = tmp_path / "neuron.swc"
        input_file.write_text("1 1 0 0 0 1 -1\n2 3 0 0 1 0.5 1\n3 3 0 0 2 0.5 2\n4 3 0 0 3 0.5 3\n")

        def write_shorter(*, input_file, output_file, **_kwargs):
            content = Path(input_file).read_text(encoding="utf-8")
            Path(output_file).write_text(content.rsplit("4 3", 1)[0], encoding="utf-8")

        with (
            patch(_MORPH_TOOL, side_effect=write_shorter),
            pytest.raises(OSError, match="does not have the sections and points of the input"),
        ):
            convert_morphology(
                input_file,
                output_dir=tmp_path,
                single_point_soma_by_ext=NO_SINGLE_POINT_SOMA,
                target_exts=[".swc"],
                output_stem="converted",
            )


def _measurement_kind(pref_label, value):
    return {
        "pref_label": pref_label,
        "structural_domain": "soma",
        "measurement_items": [{"name": "raw", "unit": "μm", "value": value}],
    }


def test_run_morphology_analysis_success(monkeypatch):
    fake_neuron = MagicMock()
    monkeypatch.setattr(
        "obi_one.scientific.library.morphology_measurement_annotation.nm.load_morphology",
        MagicMock(return_value=fake_neuron),
    )
    monkeypatch.setattr(
        "obi_one.scientific.library.morphology_measurement_annotation.build_results_dict",
        MagicMock(return_value={}),
    )

    fake_filled = {"data": [{"measurement_kinds": [_measurement_kind("metric", 1.0)]}]}
    monkeypatch.setattr(
        "obi_one.scientific.library.morphology_measurement_annotation.fill_json",
        MagicMock(return_value=fake_filled),
    )

    monkeypatch.setattr(
        "obi_one.scientific.library.morphology_measurement_annotation.get_morphology_template",
        lambda: {"data": [{"measurement_kinds": []}]},
    )
    monkeypatch.setattr(
        "obi_one.scientific.library.morphology_measurement_annotation.get_morphology_analysis_dict",
        dict,
    )

    result = run_morphology_analysis(Path("some/path.h5"))
    assert len(result) == 1


def test_run_morphology_analysis_filters_none_values(monkeypatch):
    fake_neuron = MagicMock()
    monkeypatch.setattr(
        "obi_one.scientific.library.morphology_measurement_annotation.nm.load_morphology",
        MagicMock(return_value=fake_neuron),
    )
    monkeypatch.setattr(
        "obi_one.scientific.library.morphology_measurement_annotation.build_results_dict",
        MagicMock(return_value={}),
    )

    fake_filled = {
        "data": [
            {
                "measurement_kinds": [
                    _measurement_kind("null_metric", None),
                    _measurement_kind("valid_metric", 5.0),
                ]
            }
        ]
    }
    monkeypatch.setattr(
        "obi_one.scientific.library.morphology_measurement_annotation.fill_json",
        MagicMock(return_value=fake_filled),
    )

    monkeypatch.setattr(
        "obi_one.scientific.library.morphology_measurement_annotation.get_morphology_template",
        lambda: {"data": [{"measurement_kinds": []}]},
    )
    monkeypatch.setattr(
        "obi_one.scientific.library.morphology_measurement_annotation.get_morphology_analysis_dict",
        dict,
    )

    result = run_morphology_analysis(Path("some/path.h5"))
    assert len(result) == 1
    assert result[0].pref_label == "valid_metric"


@pytest.mark.parametrize("error", [NeuroMError("bad"), morphio.RawDataError("bad")])
def test_run_morphology_analysis_library_error_is_a_file_error(monkeypatch, error):
    monkeypatch.setattr("neurom.load_morphology", MagicMock(side_effect=error))

    with pytest.raises(MorphologyFileError, match="Morphology analysis failed: bad"):
        run_morphology_analysis(Path("bad/path.h5"))


@pytest.mark.parametrize("error", [RuntimeError("crash"), OSError(28, "No space left")])
def test_run_morphology_analysis_other_errors_propagate(monkeypatch, error):
    monkeypatch.setattr("neurom.load_morphology", MagicMock(side_effect=error))

    with pytest.raises(type(error)):
        run_morphology_analysis(Path("bad/path.h5"))


def test_load_neurom_morphology_library_error_is_a_file_error(tmp_path):
    path = tmp_path / "bad.swc"
    path.write_text("garbage (((")

    with pytest.raises(MorphologyFileError, match="Morphology could not be loaded"):
        load_neurom_morphology(path)


def _two_point_swc(tmp_path: Path) -> Path:
    path = tmp_path / "cell.swc"
    path.write_text("1 1 0 0 0 1 -1\n2 3 0 1 0 1 1\n")
    return path


def test_compute_morphology_metrics_library_error_is_a_file_error(monkeypatch, tmp_path):
    morphology = load_neurom_morphology(_two_point_swc(tmp_path))
    monkeypatch.setattr("neurom.get", MagicMock(side_effect=NeuroMError("bad")))

    with pytest.raises(MorphologyFileError, match="Morphology analysis failed: bad"):
        compute_morphology_metrics(morphology, ["total_length"])


def test_compute_morphology_metrics_other_errors_propagate(monkeypatch, tmp_path):
    morphology = load_neurom_morphology(_two_point_swc(tmp_path))
    monkeypatch.setattr("neurom.get", MagicMock(side_effect=RuntimeError("crash")))

    with pytest.raises(RuntimeError, match="crash"):
        compute_morphology_metrics(morphology, ["total_length"])


# A soma at the origin with one dendrite: along z (its points project onto a single xy point),
# in the xz plane (they project onto a line), or in the xy plane (they span an area).
COLLINEAR_SWC = "1 1 0 0 0 1 -1\n2 3 0 0 10 1 1\n3 3 0 0 20 1 2\n"
XZ_PLANE_SWC = "1 1 0 0 0 1 -1\n2 3 10 0 0 1 1\n3 3 10 0 10 1 2\n4 3 0 0 20 1 3\n"
XY_PLANE_SWC = "1 1 0 0 0 1 -1\n2 3 10 0 0 1 1\n3 3 10 10 0 1 2\n4 3 0 20 0 1 3\n"
NO_AREA_MESSAGE = (
    "The points of the morphology do not span an area on the xy plane, which circularity require."
)


def _load_swc(tmp_path: Path, content: str):
    path = tmp_path / "cell.swc"
    path.write_text(content)
    return load_neurom_morphology(path)


class TestHullMetrics:
    @pytest.mark.parametrize("content", [COLLINEAR_SWC, XZ_PLANE_SWC])
    @pytest.mark.parametrize("metrics", [["circularity"], ["total_length", "circularity"], None])
    def test_circularity_without_an_area_is_a_file_error(self, tmp_path, content, metrics):
        morphology = _load_swc(tmp_path, content)

        with pytest.raises(MorphologyFileError) as excinfo:
            compute_morphology_metrics(morphology, metrics)

        assert str(excinfo.value) == NO_AREA_MESSAGE

    @pytest.mark.parametrize("content", [COLLINEAR_SWC, XZ_PLANE_SWC])
    def test_other_metrics_of_a_morphology_without_an_area(self, tmp_path, content):
        morphology = _load_swc(tmp_path, content)

        result = compute_morphology_metrics(morphology, ["total_length", "number_of_sections"])

        # NeuroM measures a neurite from its first point, not from the soma.
        assert result.total_length == pytest.approx(
            10.0 if content == COLLINEAR_SWC else 10.0 + 10.0 * 2**0.5
        )
        assert result.number_of_sections == 1

    def test_circularity_of_a_flat_xy_morphology(self, tmp_path):
        morphology = _load_swc(tmp_path, XY_PLANE_SWC)

        result = compute_morphology_metrics(morphology, ["circularity"])

        # The hull of the neurite points (10, 0), (10, 10), (0, 20) is a triangle of area 50.
        perimeter = 10 + 10 * 2**0.5 + 10 * 5**0.5
        assert result.circularity == pytest.approx(4 * math.pi * 50 / perimeter**2)

    def test_other_attribute_errors_propagate(self, monkeypatch, tmp_path):
        morphology = _load_swc(tmp_path, XY_PLANE_SWC)
        monkeypatch.setattr("neurom.get", MagicMock(side_effect=AttributeError("unrelated")))

        with pytest.raises(AttributeError, match="unrelated"):
            compute_morphology_metrics(morphology, ["circularity"])

    def test_hull_errors_of_other_metrics_propagate(self, monkeypatch, tmp_path):
        morphology = _load_swc(tmp_path, XY_PLANE_SWC)
        hull_error = AttributeError("'NoneType' object has no attribute 'volume'", obj=None)
        hull_error.name = "volume"
        monkeypatch.setattr("neurom.get", MagicMock(side_effect=hull_error))

        with pytest.raises(AttributeError):
            compute_morphology_metrics(morphology, ["total_length"])


class TestDescribeError:
    def test_drops_colour_codes_server_paths_and_line_breaks(self, tmp_path):
        input_file, output_file = tmp_path / "input.swc", tmp_path / "out.h5"
        error = morphio.RawDataError(
            f"\n\x1b[1;31m{input_file}:1:error\x1b[0m\n\nUnable to parse {output_file}"
        )

        message = describe_error(error, input_file, output_file)

        assert message == "input.swc:1:error Unable to parse out.h5"

    def test_unparsable_file_is_named_by_its_base_name(self, tmp_path):
        path = tmp_path / "neuron.swc"
        path.write_text("not a morphology\n")

        with pytest.raises(MorphologyFileError) as excinfo:
            load_morphio_morphology(path, raise_warnings=False)

        assert str(excinfo.value) == (
            "Morphology validation failed: neuron.swc:1:error Unable to parse this line"
        )
