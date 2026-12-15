"""Tests for mapping a recording's stimulus names to protocol classes."""

import pytest
from bluepyefe.ecode import eCodes

from obi_one.scientific.tasks.emodel_building.task1_efeature_extraction.protocols_and_features.protocols import (  # ruff: ignore[line-too-long]
    protocol_class_for,
    protocol_class_name_for,
)


@pytest.mark.parametrize("ecode_name", sorted(eCodes))
def test_every_bluepyefe_name_maps_to_a_protocol_of_its_ecode(ecode_name):
    """Every stimulus name bluepyefe reads maps to a protocol of the same eCode."""
    protocol_class = protocol_class_for(ecode_name)

    assert protocol_class is not None
    assert protocol_class.ecode_class == eCodes[ecode_name].__name__


@pytest.mark.parametrize(
    ("stimulus_name", "class_name"),
    [
        ("SponAPs", "SpontAPsProtocol"),
        ("SpontAPs", "SpontAPsProtocol"),
        ("IDthres_250", "IDThreshProtocol"),
        ("IDThreshold", "IDThreshProtocol"),
        ("APThresh", "APThresholdProtocol"),
        ("AP_thresh", "APThresholdProtocol"),
        ("SponHold30", "SpontaneousProtocol"),
        ("SpontNoHold30", "SpontaneousProtocol"),
        ("SpontaneousNoHold", "SpontaneousProtocol"),
        ("IDrest", "IDRestProtocol"),
        ("ResetITC", None),
    ],
)
def test_aliases_map_like_protocol_names(stimulus_name, class_name):
    assert protocol_class_name_for(stimulus_name) == class_name
