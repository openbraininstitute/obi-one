import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from entitysdk.models import BrainLocation, CellMorphologyProtocol, Subject
from entitysdk.models.cell_morphology_protocol import PlaceholderCellMorphologyProtocol
from entitysdk.types import EntityLifecycleStatus
from pydantic import ValidationError

from app.schemas.morphology_registration import MorphologyMetadata
from app.services.morphology_registration import _with_upload_names, build_morphology

PROTOCOL_ID = uuid.uuid4()
SUBJECT_ID = uuid.uuid4()


@pytest.fixture
def client():
    """Client finding every referenced entity."""

    def search_entity(*, entity_type, query):
        model = (
            PlaceholderCellMorphologyProtocol
            if entity_type is CellMorphologyProtocol
            else entity_type
        )
        return MagicMock(one_or_none=MagicMock(return_value=model.model_construct(id=query["id"])))

    client = MagicMock()
    client.search_entity.side_effect = search_entity
    return client


def metadata(**fields):
    return MorphologyMetadata(cell_morphology_protocol_id=PROTOCOL_ID, **fields)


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
                subject_id=SUBJECT_ID,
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
        assert morphology.brain_region is None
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
        ],
    )
    def test_non_numeric_coordinates_are_rejected(self, location):
        with pytest.raises(ValidationError, match="coordinates must be numbers"):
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


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("input.swc:1:error", "Cell.SWC:1:error"),
        ("Unable to read input.h5", "Unable to read Cell.h5"),
        ("input.asc and input.h5", "Cell.asc and Cell.h5"),
        ("nothing to rename", "nothing to rename"),
    ],
)
def test_messages_name_the_files_as_uploaded(tmp_path, message, expected):
    assert _with_upload_names(message, tmp_path / "input.swc", "Cell.SWC") == expected


@pytest.mark.parametrize(
    ("morphology_name", "message", "expected"),
    [
        ("input.swc.h5", "Could not open input.h5", "Could not open input.swc.h5"),
        ("input.asc.swc", "input.swc:2:error", "input.asc.swc:2:error"),
        ("input.asc.swc", "input.swc and input.asc", "input.asc.swc and input.asc.asc"),
    ],
)
def test_upload_names_containing_a_local_name_are_not_renamed_again(
    tmp_path, morphology_name, message, expected
):
    input_file = tmp_path / f"input{Path(morphology_name).suffix}"

    assert _with_upload_names(message, input_file, morphology_name) == expected
