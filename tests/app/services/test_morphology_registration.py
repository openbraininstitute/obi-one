import uuid

import pytest
from entitysdk.models import BrainLocation
from pydantic import ValidationError

from app.schemas.morphology_registration import (
    MorphologyEntityPayload,
    MorphologyMetadata,
)
from app.services.morphology_registration import prepare_entity_payload

SUBJECT_ID = uuid.uuid4()


class TestPrepareEntityPayload:
    def test_default_name_is_taken_from_the_file(self):
        payload = prepare_entity_payload(MorphologyMetadata(), "my_cell.swc")

        assert payload.name == "Morphology: my_cell"
        assert payload.description == ""  # ruff: ignore[compare-to-empty-string]

    def test_missing_name_is_replaced(self):
        payload = prepare_entity_payload(MorphologyMetadata(name=None), "neuron.asc")

        assert payload.name == "Morphology: neuron"

    @pytest.mark.parametrize("name", ["My morphology", "test"])
    def test_custom_name_is_kept(self, name):
        payload = prepare_entity_payload(MorphologyMetadata(name=name), "my_cell.swc")

        assert payload.name == name

    def test_request_controls_are_not_part_of_the_payload(self):
        metadata = MorphologyMetadata(
            store_if_invalid=True, single_point_soma_by_ext={".swc": True}
        )

        payload = prepare_entity_payload(metadata, "cell.swc")

        assert not hasattr(payload, "store_if_invalid")
        assert not hasattr(payload, "single_point_soma_by_ext")

    def test_entity_fields_are_copied(self):
        metadata = MorphologyMetadata(
            description="description",
            authorized_public=True,
            subject_id=SUBJECT_ID,
            brain_location=[1, 2, 3],
            published_in="a paper",
        )

        payload = prepare_entity_payload(metadata, "cell.swc")

        assert (
            payload.model_dump()
            == MorphologyEntityPayload(
                name="Morphology: cell",
                description="description",
                authorized_public=True,
                subject_id=SUBJECT_ID,
                brain_location=[1, 2, 3],
                published_in="a paper",
            ).model_dump()
        )


class TestBrainLocation:
    def test_position_is_converted(self):
        metadata = MorphologyMetadata(brain_location=[1, 2.5, 3])

        assert metadata.brain_location == BrainLocation(x=1.0, y=2.5, z=3.0)

    @pytest.mark.parametrize("position", [[], [1.0, 2.0], [1.0, 2.0, 3.0, 4.0]])
    def test_position_needs_three_coordinates(self, position):
        with pytest.raises(ValidationError, match="3 coordinates"):
            MorphologyMetadata(brain_location=position)

    def test_non_numeric_position_is_rejected(self):
        with pytest.raises(ValidationError):
            MorphologyMetadata(brain_location=["a", "b", "c"])

    def test_brain_location_is_optional(self):
        assert MorphologyMetadata().brain_location is None
