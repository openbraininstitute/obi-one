import uuid
from unittest.mock import MagicMock

import pytest
from entitysdk.exception import EntitySDKError
from entitysdk.models import BrainRegion, CellMorphology, CellMorphologyProtocol, Subject
from entitysdk.models.cell_morphology_protocol import PlaceholderCellMorphologyProtocol
from entitysdk.types import EntityLifecycleStatus
from pydantic import ValidationError

from obi_one.db_sdk.registration.morphology.register import register_morphology

PROTOCOL = PlaceholderCellMorphologyProtocol(name="protocol", description="")


def make_client(found: dict[type, object] | None = None) -> MagicMock:
    """Client that echoes registered entities and resolves ids to the given entities by type."""
    found = found or {}
    client = MagicMock()
    client.register_entity.side_effect = lambda entity: entity

    def search_entity(entity_type, query):  # ruff: ignore[unused-function-argument]
        result = MagicMock()
        if entity_type in found:
            result.one.return_value = found[entity_type]
        else:
            result.one.side_effect = EntitySDKError("not found")
        return result

    client.search_entity.side_effect = search_entity
    return client


def make_payload(**overrides) -> dict:
    return {
        "name": "morphology",
        "description": "description",
        "authorized_public": False,
        "cell_morphology_protocol_id": str(uuid.uuid4()),
    } | overrides


def register(payload, **kwargs):
    client = make_client({CellMorphologyProtocol: PROTOCOL})
    return register_morphology(client, payload, **kwargs)


def test_registers_the_payload_as_a_cell_morphology():
    result = register(make_payload(published_in="a paper", authorized_public=True))

    assert isinstance(result, CellMorphology)
    assert result.name == "morphology"
    assert result.description == "description"
    assert result.published_in == "a paper"
    assert result.authorized_public is True
    assert result.cell_morphology_protocol is PROTOCOL
    assert result.lifecycle_status == EntityLifecycleStatus.active


def test_lifecycle_status_is_forwarded():
    result = register(make_payload(), lifecycle_status=EntityLifecycleStatus.disqualified)

    assert result.lifecycle_status == EntityLifecycleStatus.disqualified


def test_brain_location_is_converted():
    result = register(make_payload(brain_location=[1, 2.5, 3]))

    assert (result.location.x, result.location.y, result.location.z) == (1.0, 2.5, 3.0)


@pytest.mark.parametrize("brain_location", [[1.0], [], None, ["not", "a", "float"]])
def test_unusable_brain_location_is_ignored(brain_location):
    result = register(make_payload(brain_location=brain_location))

    assert result.location is None


def test_referenced_entities_are_resolved_by_id():
    subject = MagicMock(spec=Subject)
    region = MagicMock(spec=BrainRegion)
    client = make_client({CellMorphologyProtocol: PROTOCOL, Subject: subject, BrainRegion: region})

    result = register_morphology(
        client, make_payload(subject_id=str(uuid.uuid4()), brain_region_id=str(uuid.uuid4()))
    )

    assert result.subject is subject
    assert result.brain_region is region


def test_unresolvable_references_are_silently_dropped():
    """Current behavior: a failed lookup registers the entity without that reference."""
    client = make_client({CellMorphologyProtocol: PROTOCOL})

    result = register_morphology(
        client, make_payload(subject_id=str(uuid.uuid4()), brain_region_id=str(uuid.uuid4()))
    )

    assert result.subject is None
    assert result.brain_region is None


def test_missing_protocol_fails_validation():
    """Current behavior: entitysdk requires a protocol, so the lookup must succeed."""
    client = make_client()

    with pytest.raises(ValidationError, match="cell_morphology_protocol"):
        register_morphology(client, make_payload())


def test_registration_error_is_propagated():
    client = make_client({CellMorphologyProtocol: PROTOCOL})
    client.register_entity.side_effect = EntitySDKError("register failed")

    with pytest.raises(EntitySDKError, match="register failed"):
        register_morphology(client, make_payload())


@pytest.mark.parametrize("missing", ["name", "description"])
def test_name_and_description_are_required(missing):
    payload = make_payload()
    del payload[missing]

    with pytest.raises(ValueError, match="name and description are required"):
        register_morphology(make_client(), payload)
