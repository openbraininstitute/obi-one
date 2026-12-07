import uuid
from unittest.mock import MagicMock

import pytest
from entitysdk.exception import EntitySDKError
from entitysdk.models import (
    BrainLocation,
    BrainRegion,
    CellMorphology,
    CellMorphologyProtocol,
    Subject,
)
from entitysdk.models.cell_morphology_protocol import PlaceholderCellMorphologyProtocol
from entitysdk.types import EntityLifecycleStatus
from pydantic import ValidationError

from obi_one.db_sdk.registration.morphology.register import register_morphology

PROTOCOL = PlaceholderCellMorphologyProtocol(name="protocol", description="")


def make_client(found: dict[type, object] | None = None) -> MagicMock:
    """Client that echoes registered entities and resolves ids to the given entities by type.

    Types missing from ``found`` are not found (``one_or_none`` returns None).
    """
    found = found or {}
    client = MagicMock()
    client.register_entity.side_effect = lambda entity: entity

    def search_entity(entity_type, query):  # ruff: ignore[unused-function-argument]
        result = MagicMock()
        result.one_or_none.return_value = found.get(entity_type)
        return result

    client.search_entity.side_effect = search_entity
    return client


def register(**kwargs):
    client = make_client({CellMorphologyProtocol: PROTOCOL})
    return register_morphology(client, **make_fields() | kwargs)


def make_fields() -> dict:
    return {
        "name": "morphology",
        "description": "description",
        "cell_morphology_protocol_id": uuid.uuid4(),
    }


def test_registers_a_cell_morphology():
    result = register(published_in="a paper", authorized_public=True, repair_pipeline_state=None)

    assert isinstance(result, CellMorphology)
    assert result.name == "morphology"
    assert result.description == "description"
    assert result.published_in == "a paper"
    assert result.authorized_public is True
    assert result.cell_morphology_protocol is PROTOCOL
    assert result.lifecycle_status == EntityLifecycleStatus.active


def test_authorized_public_defaults_to_false():
    assert register().authorized_public is False


def test_lifecycle_status_is_forwarded():
    result = register(lifecycle_status=EntityLifecycleStatus.disqualified)

    assert result.lifecycle_status == EntityLifecycleStatus.disqualified


def test_brain_location_is_forwarded():
    location = BrainLocation(x=1.0, y=2.5, z=3.0)

    assert register(brain_location=location).location == location


def test_brain_location_defaults_to_none():
    assert register().location is None


def test_referenced_entities_are_resolved_by_id():
    subject = MagicMock(spec=Subject)
    region = MagicMock(spec=BrainRegion)
    client = make_client({CellMorphologyProtocol: PROTOCOL, Subject: subject, BrainRegion: region})

    result = register_morphology(
        client, **make_fields(), subject_id=uuid.uuid4(), brain_region_id=str(uuid.uuid4())
    )

    assert result.subject is subject
    assert result.brain_region is region


def test_missing_references_are_left_unset():
    result = register(subject_id=uuid.uuid4(), brain_region_id=uuid.uuid4())

    assert result.subject is None
    assert result.brain_region is None


def test_lookup_error_is_propagated():
    client = make_client({CellMorphologyProtocol: PROTOCOL})
    client.search_entity.side_effect = EntitySDKError("lookup failed")

    with pytest.raises(EntitySDKError, match="lookup failed"):
        register_morphology(client, **make_fields(), subject_id=uuid.uuid4())

    client.register_entity.assert_not_called()


def test_missing_protocol_fails_validation():
    """Current behavior: entitysdk requires a protocol, so the lookup must succeed."""
    fields = make_fields() | {"cell_morphology_protocol_id": None}

    with pytest.raises(ValidationError, match="cell_morphology_protocol"):
        register_morphology(make_client(), **fields)


def test_registration_error_is_propagated():
    client = make_client({CellMorphologyProtocol: PROTOCOL})
    client.register_entity.side_effect = EntitySDKError("register failed")

    with pytest.raises(EntitySDKError, match="register failed"):
        register_morphology(client, **make_fields())
