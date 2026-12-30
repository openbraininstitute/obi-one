import math
import uuid
from unittest.mock import MagicMock

import pytest
from entitysdk.models import BrainLocation, CellMorphologyProtocol, Subject
from entitysdk.models.cell_morphology_protocol import PlaceholderCellMorphologyProtocol
from entitysdk.types import EntityLifecycleStatus
from pydantic import ValidationError

from app.schemas.morphology_registration import MorphologyMetadata
from app.services.morphology_registration import build_morphology

PROTOCOL_ID = uuid.uuid4()
SUBJECT_ID = uuid.uuid4()
BRAIN_REGION_ID = uuid.uuid4()


@pytest.fixture
def client():
    """Client finding every referenced entity."""

    def get_entity(*, entity_id, entity_type):
        model = (
            PlaceholderCellMorphologyProtocol
            if entity_type is CellMorphologyProtocol
            else entity_type
        )
        return model.model_construct(id=entity_id)

    client = MagicMock()
    client.get_entity.side_effect = get_entity
    return client


def metadata(**fields):
    return MorphologyMetadata(
        **{
            "cell_morphology_protocol_id": PROTOCOL_ID,
            "subject_id": SUBJECT_ID,
            "brain_region_id": BRAIN_REGION_ID,
        }
        | fields
    )


class TestBuildMorphology:
    def test_default_name_is_taken_from_the_file(self, client):
        morphology = build_morphology(client, metadata(), "my_cell.swc")

        assert morphology.name == "Morphology: my_cell"
        assert morphology.description == ""  # ruff: ignore[compare-to-empty-string]

    @pytest.mark.parametrize("name", ["My morphology", "test"])
    def test_custom_name_is_kept(self, client, name):
        assert build_morphology(client, metadata(name=name), "my_cell.swc").name == name

    def test_entity_fields_are_copied(self, client):
        morphology = build_morphology(
            client,
            metadata(
                description="description",
                authorized_public=True,
                brain_location=[1, 2, 3],
                published_in="a paper",
                repair_pipeline_state="raw",
            ),
            "cell.swc",
        )

        assert morphology.description == "description"
        assert morphology.authorized_public is True
        assert morphology.location == BrainLocation(x=1, y=2, z=3)
        assert morphology.published_in == "a paper"
        assert morphology.repair_pipeline_state == "raw"
        assert morphology.cell_morphology_protocol.id == PROTOCOL_ID
        assert isinstance(morphology.subject, Subject)
        assert morphology.subject.id == SUBJECT_ID
        assert morphology.brain_region.id == BRAIN_REGION_ID
        assert morphology.license is None

    def test_morphology_is_active_and_unregistered(self, client):
        morphology = build_morphology(client, metadata(), "cell.swc")

        assert morphology.lifecycle_status == EntityLifecycleStatus.active
        assert morphology.id is None
        client.register_entity.assert_not_called()

    @pytest.mark.parametrize("fields", [{}, {"cell_morphology_protocol_id": None}])
    def test_protocol_is_required(self, fields):
        with pytest.raises(ValidationError, match="cell_morphology_protocol_id"):
            MorphologyMetadata(**fields)


class TestBrainLocation:
    def test_position_is_converted(self):
        parsed = metadata(brain_location=[1, 2.5, 3])

        assert parsed.brain_location == BrainLocation(x=1.0, y=2.5, z=3.0)

    @pytest.mark.parametrize("position", [[], [1.0, 2.0], [1.0, 2.0, 3.0, 4.0]])
    def test_position_needs_three_coordinates(self, position):
        with pytest.raises(ValidationError, match="3 coordinates"):
            metadata(brain_location=position)

    @pytest.mark.parametrize(
        "location",
        [
            ["a", "b", "c"],
            [True, False, 1],
            ["1", 2, 3],
            [1, 2, None],
            {"x": True, "y": 2, "z": 3},
            {"x": 1, "y": "2", "z": 3},
            {"x": 1, "y": 2, "z": None},
            [math.nan, 1, 2],
            [1, math.inf, 2],
            {"x": 1, "y": 2, "z": -math.inf},
        ],
    )
    def test_non_numeric_coordinates_are_rejected(self, location):
        with pytest.raises(ValidationError, match="coordinates must be finite numbers"):
            metadata(brain_location=location)

    @pytest.mark.parametrize("location", [{"x": 1, "y": 2}, {"x": 1, "y": 2, "z": 3, "w": 4}])
    def test_object_needs_exactly_x_y_z(self, location):
        with pytest.raises(ValidationError):
            metadata(brain_location=location)

    def test_integer_and_float_coordinates_are_accepted(self):
        parsed = metadata(brain_location=(1, -2.5, 0))

        assert parsed.brain_location == BrainLocation(x=1.0, y=-2.5, z=0.0)

    def test_brain_location_is_optional(self):
        assert metadata().brain_location is None
        assert metadata(brain_location=None).brain_location is None

    def test_brain_location_object_is_accepted(self):
        parsed = metadata(brain_location={"x": 1, "y": 2, "z": 3})

        assert parsed.brain_location == BrainLocation(x=1, y=2, z=3)
