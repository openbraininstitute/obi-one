"""Tests for the extraction settings block."""

from obi_one.core.schema import SchemaKey
from obi_one.scientific.tasks.emodel_building.task1_efeature_extraction.blocks.settings import (
    Settings,
)

RELATIVE_MODE_SETTINGS = {
    "amplitude_mode",
    "rheobase_protocols",
    "rmp_protocol",
    "rmp_amplitude",
    "rin_protocol",
    "rin_amplitude",
    "relative_amplitude_tolerance",
}


def test_relative_mode_settings_are_hidden_and_default_to_absolute():
    """The web app's amplitude picker offers nA only: it must not offer relative mode yet."""
    properties = Settings.model_json_schema()["properties"]

    hidden = {name for name, schema in properties.items() if schema.get(SchemaKey.UI_HIDDEN)}

    assert hidden == RELATIVE_MODE_SETTINGS
    assert all("default" in properties[name] for name in hidden)
    assert properties["amplitude_mode"]["default"] == "absolute"
