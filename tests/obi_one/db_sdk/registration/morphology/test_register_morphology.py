from unittest.mock import MagicMock

import pytest
from entitysdk.exception import EntitySDKError
from entitysdk.models import BrainLocation, BrainRegion, CellMorphology, License, Subject
from entitysdk.models.cell_morphology_protocol import PlaceholderCellMorphologyProtocol
from entitysdk.types import EntityLifecycleStatus
from pydantic import ValidationError

from obi_one.db_sdk.registration.morphology.register import register_morphology

PROTOCOL = PlaceholderCellMorphologyProtocol(name="protocol", description="")


def make_client() -> MagicMock:
    client = MagicMock()
    client.register_entity.side_effect = lambda entity: entity
    return client


def register(**kwargs):
    fields = {"name": "morphology", "description": "description"}
    fields |= {"cell_morphology_protocol": PROTOCOL}
    return register_morphology(make_client(), **fields | kwargs)


def test_registers_a_cell_morphology():
    result = register(published_in="a paper", authorized_public=True)

    assert isinstance(result, CellMorphology)
    assert result.name == "morphology"
    assert result.description == "description"
    assert result.published_in == "a paper"
    assert result.authorized_public is True
    assert result.cell_morphology_protocol is PROTOCOL
    assert result.lifecycle_status == EntityLifecycleStatus.active


def test_optional_fields_default_to_unset():
    result = register()

    assert result.authorized_public is False
    assert result.location is None
    assert result.subject is None
    assert result.brain_region is None
    assert result.license is None
    assert result.repair_pipeline_state is None


def test_entities_are_forwarded():
    subject = MagicMock(spec=Subject)
    region = MagicMock(spec=BrainRegion)
    license_ = MagicMock(spec=License)
    location = BrainLocation(x=1.0, y=2.5, z=3.0)

    result = register(
        subject=subject, brain_region=region, license=license_, brain_location=location
    )

    assert result.subject is subject
    assert result.brain_region is region
    assert result.license is license_
    assert result.location == location


def test_lifecycle_status_is_forwarded():
    result = register(lifecycle_status=EntityLifecycleStatus.disqualified)

    assert result.lifecycle_status == EntityLifecycleStatus.disqualified


def test_missing_protocol_fails_validation():
    """Current behavior: entitysdk requires a protocol."""
    with pytest.raises(ValidationError, match="cell_morphology_protocol"):
        register(cell_morphology_protocol=None)


def test_registration_error_is_propagated():
    client = make_client()
    client.register_entity.side_effect = EntitySDKError("register failed")

    with pytest.raises(EntitySDKError, match="register failed"):
        register_morphology(
            client, name="morphology", description="", cell_morphology_protocol=PROTOCOL
        )


def test_disqualified_status_is_supported_by_entitysdk():
    """Guard the contract the disqualified registration depends on across entitysdk upgrades."""
    assert EntityLifecycleStatus.disqualified.value == "disqualified"
    assert "lifecycle_status" in CellMorphology.model_fields
