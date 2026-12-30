import math
from unittest.mock import MagicMock

import neurom
import pytest
from neurom.exceptions import NeuroMError

from obi_one.core.exception import OBIONEError
from obi_one.scientific.library.morphology_metrics import (
    MORPHOLOGY_METRICS,
    MorphologyMetricError,
    MorphologyMetricsOutput,
)

from tests.utils import COLLINEAR_SWC

# A basal dendrite of a 1 um section on the y axis that bifurcates into sections of 1 um and 2 um.
Y_SWC = (
    "1 1 0 0 0 1 -1\n"
    "2 3 0 1 0 0.5 1\n"
    "3 3 0 2 0 0.5 2\n"
    "4 3 1 2 0 0.5 3\n"
    "5 3 -1 2 0 0.5 3\n"
    "6 3 -2 2 0 0.5 5\n"
)


@pytest.fixture
def y_morphology(tmp_path):
    path = tmp_path / "cell.swc"
    path.write_text(Y_SWC, encoding="utf-8")
    return neurom.load_morphology(path)


def test_only_the_requested_metrics_are_computed(y_morphology):
    output = MorphologyMetricsOutput.from_morphology(
        y_morphology, ["total_length", "number_of_sections"]
    )

    assert output.model_dump(exclude_none=True) == {
        "total_length": pytest.approx(4.0),
        "number_of_sections": 3,
    }


def test_all_metrics_are_computed_without_a_selection(y_morphology):
    output = MorphologyMetricsOutput.from_morphology(y_morphology)

    assert set(output.model_dump(exclude_none=True)) == set(MORPHOLOGY_METRICS)
    assert output.number_of_neurites == 1
    assert output.total_length == pytest.approx(4.0)
    assert output.section_lengths == pytest.approx([1.0, 1.0, 2.0])


def _load_swc(tmp_path, content):
    path = tmp_path / "cell.swc"
    path.write_text(content, encoding="utf-8")
    return neurom.load_morphology(path)


# A soma at the origin with one dendrite in the xz plane (its points project onto a line), or in
# the xy plane (they span an area).
XZ_PLANE_SWC = "1 1 0 0 0 1 -1\n2 3 10 0 0 1 1\n3 3 10 0 10 1 2\n4 3 0 0 20 1 3\n"
XY_PLANE_SWC = "1 1 0 0 0 1 -1\n2 3 10 0 0 1 1\n3 3 10 10 0 1 2\n4 3 0 20 0 1 3\n"
SOMALESS_SWC = "1 3 0 0 0 1 -1\n2 3 0 10 0 1 1\n3 3 0 20 0 1 2\n"
NO_AREA_MESSAGE = (
    "Cannot compute circularity: the points of the morphology do not span an area on the xy plane."
)


class TestSomaMetrics:
    @pytest.mark.parametrize(
        ("metrics", "missing"),
        [
            (["circularity"], "circularity"),
            (["total_length", "length_fraction_above_soma"], "length_fraction_above_soma"),
            (None, "circularity, length_fraction_above_soma"),
        ],
    )
    def test_soma_metrics_of_a_morphology_without_soma(self, tmp_path, metrics, missing):
        morphology = _load_swc(tmp_path, SOMALESS_SWC)

        with pytest.raises(MorphologyMetricError) as excinfo:
            MorphologyMetricsOutput.from_morphology(morphology, metrics)

        assert str(excinfo.value) == f"Cannot compute {missing}: the morphology has no soma."

    def test_other_metrics_of_a_morphology_without_soma(self, tmp_path):
        morphology = _load_swc(tmp_path, SOMALESS_SWC)

        output = MorphologyMetricsOutput.from_morphology(morphology, ["total_length"])

        assert output.total_length == pytest.approx(20.0)


class TestHullMetrics:
    @pytest.mark.parametrize("content", [COLLINEAR_SWC, XZ_PLANE_SWC])
    @pytest.mark.parametrize("metrics", [["circularity"], ["total_length", "circularity"], None])
    def test_circularity_without_an_area(self, tmp_path, content, metrics):
        morphology = _load_swc(tmp_path, content)

        with pytest.raises(MorphologyMetricError) as excinfo:
            MorphologyMetricsOutput.from_morphology(morphology, metrics)

        assert str(excinfo.value) == NO_AREA_MESSAGE

    @pytest.mark.parametrize("content", [COLLINEAR_SWC, XZ_PLANE_SWC])
    def test_other_metrics_of_a_morphology_without_an_area(self, tmp_path, content):
        morphology = _load_swc(tmp_path, content)

        output = MorphologyMetricsOutput.from_morphology(
            morphology, ["total_length", "number_of_sections"]
        )

        # NeuroM measures a neurite from its first point, not from the soma.
        assert output.total_length == pytest.approx(
            10.0 if content == COLLINEAR_SWC else 10.0 + 10.0 * 2**0.5
        )
        assert output.number_of_sections == 1

    def test_circularity_of_a_flat_xy_morphology(self, tmp_path):
        morphology = _load_swc(tmp_path, XY_PLANE_SWC)

        output = MorphologyMetricsOutput.from_morphology(morphology, ["circularity"])

        # The hull of the neurite points (10, 0), (10, 10), (0, 20) is a triangle of area 50.
        perimeter = 10 + 10 * 2**0.5 + 10 * 5**0.5
        assert output.circularity == pytest.approx(4 * math.pi * 50 / perimeter**2)

    def test_other_attribute_errors_propagate(self, monkeypatch, y_morphology):
        monkeypatch.setattr("neurom.get", MagicMock(side_effect=AttributeError("unrelated")))

        with pytest.raises(AttributeError, match="unrelated"):
            MorphologyMetricsOutput.from_morphology(y_morphology, ["circularity"])

    def test_hull_errors_of_other_metrics_propagate(self, monkeypatch, y_morphology):
        hull_error = AttributeError("'NoneType' object has no attribute 'volume'", obj=None)
        hull_error.name = "volume"
        monkeypatch.setattr("neurom.get", MagicMock(side_effect=hull_error))

        with pytest.raises(AttributeError) as excinfo:
            MorphologyMetricsOutput.from_morphology(y_morphology, ["total_length"])

        assert excinfo.value is hull_error


def test_neurom_errors_are_metric_errors(monkeypatch, y_morphology):
    monkeypatch.setattr("neurom.get", MagicMock(side_effect=NeuroMError("bad")))

    with pytest.raises(MorphologyMetricError, match=r"^Morphology analysis failed: bad$"):
        MorphologyMetricsOutput.from_morphology(y_morphology, ["total_length"])


def test_metric_errors_are_obi_one_and_value_errors():
    assert issubclass(MorphologyMetricError, OBIONEError)
    assert issubclass(MorphologyMetricError, ValueError)
