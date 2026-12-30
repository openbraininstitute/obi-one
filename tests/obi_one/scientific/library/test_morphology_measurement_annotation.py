"""Edge cases of the morphometrics helpers, on hand-built inputs with known results."""

from unittest.mock import MagicMock

import neurom
import pytest

from obi_one.scientific.library import morphology_measurement_annotation as module

# A basal dendrite with an axon branching off it: an axon-carrying dendrite when NeuroM is asked
# to process subtrees.
MIXED_SUBTREE_SWC = (
    "1 1 0 0 0 1 -1\n2 3 0 1 0 0.5 1\n3 3 0 2 0 0.5 2\n4 3 1 3 0 0.5 3\n5 2 -1 3 0 0.5 3\n"
)
# A basal dendrite of a 1 um section on the y axis that bifurcates into sections of 1 um and 2 um.
Y_SWC = (
    "1 1 0 0 0 1 -1\n2 3 0 1 0 0.5 1\n3 3 0 2 0 0.5 2\n4 3 1 2 0 0.5 3\n5 3 -1 2 0 0.5 3\n"
    "6 3 -2 2 0 0.5 5\n"
)


def test_analysis_dict_skips_kinds_without_measurement_items():
    template = {
        "data": [
            {"pref_label": "a", "structural_domain": "soma", "measurement_items": [{"unit": "μm"}]},
            {"pref_label": "b", "structural_domain": "soma"},
            {"pref_label": "c", "structural_domain": "soma", "measurement_items": []},
        ]
    }

    assert module.create_analysis_dict(template) == {"soma": [["a", "μm"]]}


class TestPathLengthCache:
    @pytest.fixture
    def mixed_subtree_morphology(self, tmp_path):
        path = tmp_path / "cell.swc"
        path.write_text(MIXED_SUBTREE_SWC, encoding="utf-8")
        return neurom.load_morphology(path, process_subtrees=True)

    def test_mixed_subtrees_are_not_cached(self, mixed_subtree_morphology):
        cache = {}

        assert (
            module._path_length_cache_for_neurite_type(mixed_subtree_morphology, None, cache)
            is None
        )
        assert cache == {}

    def test_mixed_subtrees_fall_back_to_neurom(self, mixed_subtree_morphology):
        result = module._cached_path_length_measurement(
            "section_path_distances", mixed_subtree_morphology, None, {}
        )

        assert result is module._CACHE_MISS

    def test_partition_asymmetry_length_is_computed_from_the_cache(self, tmp_path):
        """A 1 um section bifurcating into 1 um and 2 um: |1 - 2| / 4 at its one bifurcation."""
        path = tmp_path / "cell.swc"
        path.write_text(Y_SWC, encoding="utf-8")
        morphology = neurom.load_morphology(path)

        result = module._cached_path_length_measurement(
            "partition_asymmetry_length", morphology, neurom.BASAL_DENDRITE, {}
        )

        assert result == pytest.approx([0.25])
        assert result == pytest.approx(
            neurom.get("partition_asymmetry_length", morphology, neurite_type=neurom.BASAL_DENDRITE)
        )

    def test_cached_labels_without_a_cached_value_fall_back_to_neurom(self, tmp_path, monkeypatch):
        path = tmp_path / "cell.swc"
        path.write_text(Y_SWC, encoding="utf-8")
        morphology = neurom.load_morphology(path)
        monkeypatch.setattr(
            module,
            "CACHED_PATH_LENGTH_METRICS",
            module.CACHED_PATH_LENGTH_METRICS | {"new_path_length_metric"},
        )

        result = module._cached_path_length_measurement(
            "new_path_length_metric", morphology, neurom.BASAL_DENDRITE, {}
        )

        assert result is module._CACHE_MISS

    def test_all_neurites_are_matched_without_a_type(self, mixed_subtree_morphology):
        assert module._matching_neurites(mixed_subtree_morphology, None) == list(
            mixed_subtree_morphology.neurites
        )


def test_values_that_cannot_be_aggregated_are_dropped(monkeypatch):
    """Ragged lists cannot be reduced by numpy, which raises a ValueError."""
    monkeypatch.setattr(module.nm, "get", MagicMock(return_value=[[1.0], [1.0, 2.0]]))

    assert module._process_measurement("section_lengths", "μm", MagicMock()) == [
        "section_lengths",
        None,
        "μm",
    ]


class TestUpdateMeasurementItems:
    def test_short_aggregate_entries_are_skipped(self):
        items = [{"name": "mean", "value": 0}]

        module.update_measurement_items(items, [["mean"], ["maximum", 3.0]])

        assert items == [{"name": "mean", "value": 0}, {"name": "maximum", "value": 3.0}]

    def test_aggregate_fills_an_unnamed_item(self):
        items = [{"name": "", "value": None}]

        module.update_measurement_items(items, [["mean", 2.0, "μm"]])

        assert items == [{"name": "", "value": 2.0, "unit": "μm"}]

    def test_aggregate_fills_an_unnamed_item_without_a_unit(self):
        items = [{"value": None, "unit": "μm"}]

        module.update_measurement_items(items, [["mean", 2.0]])

        assert items == [{"value": 2.0, "unit": "μm"}]

    def test_aggregate_adds_unknown_items(self):
        items = [{"name": "mean", "value": 1.0}]

        module.update_measurement_items(items, [["maximum", 3.0, "μm"], ["minimum", 0.5]])

        assert items == [
            {"name": "mean", "value": 1.0},
            {"name": "maximum", "value": 3.0, "unit": "μm"},
            {"name": "minimum", "value": 0.5},
        ]

    def test_scalar_fills_the_first_item_without_a_raw_one(self):
        items = [{"name": "value", "value": None}, {"name": "other", "value": None}]

        module.update_measurement_items(items, (4.0, "μm"))

        assert items == [
            {"name": "value", "value": 4.0, "unit": "μm"},
            {"name": "other", "value": None},
        ]

    @pytest.mark.parametrize(
        ("entry", "expected"),
        [
            ((4.0, "μm"), {"name": "raw", "value": 4.0, "unit": "μm"}),
            (4.0, {"name": "raw", "value": 4.0}),
        ],
    )
    def test_scalar_adds_a_raw_item_to_empty_items(self, entry, expected):
        items = []

        module.update_measurement_items(items, entry)

        assert items == [expected]


@pytest.mark.parametrize("entry", [[], ["label"]])
def test_entries_without_a_value_have_no_payload(entry):
    assert module._get_payload(entry) is None


def test_kinds_without_a_domain_or_label_are_left_unfilled():
    template = {
        "data": [
            {
                "measurement_kinds": [
                    {"pref_label": "total_length", "measurement_items": []},
                    {"structural_domain": "soma", "measurement_items": []},
                ]
            }
        ]
    }
    values = {"soma": [["total_length", 10.0, "μm"]]}

    filled = module.fill_json(template, values, entity_id="id")

    assert filled["data"][0]["measurement_kinds"] == [
        {"pref_label": "total_length", "measurement_items": []},
        {"structural_domain": "soma", "measurement_items": []},
    ]


def test_analysis_dict_without_the_default_neurite_domain_is_not_extended(monkeypatch):
    template = {
        "pref_label": "soma_radius",
        "structural_domain": "soma",
        "measurement_items": [{"unit": "μm"}],
    }
    monkeypatch.setattr(module, "get_morphology_template", lambda: template)
    module.get_morphology_analysis_dict.cache_clear()
    try:
        assert module.get_morphology_analysis_dict() == {"soma": [["soma_radius", "μm"]]}
    finally:
        module.get_morphology_analysis_dict.cache_clear()


def test_aggregate_updates_a_named_item_without_a_unit():
    items = [{"name": "mean", "value": 0, "unit": "μm"}]

    module.update_measurement_items(items, [["mean", 2.0]])

    assert items == [{"name": "mean", "value": 2.0, "unit": "μm"}]


def test_scalar_updates_the_raw_item_without_a_unit():
    items = [{"name": "raw", "value": None, "unit": "μm"}]

    module.update_measurement_items(items, 4.0)

    assert items == [{"name": "raw", "value": 4.0, "unit": "μm"}]
