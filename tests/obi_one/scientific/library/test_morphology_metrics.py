import neurom
import pytest

from obi_one.scientific.library.morphology_metrics import (
    MORPHOLOGY_METRICS,
    MorphologyMetricsOutput,
)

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
