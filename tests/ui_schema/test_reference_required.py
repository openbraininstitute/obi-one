import copy

import pytest
from jsonschema import ValidationError

from .validators.reference_required import validate_reference_required
from .validators.shared import openapi_schema

INITIALIZE = (
    "obi_one__scientific__tasks__circuit_extraction__config__"
    "CircuitExtractionScanConfig__Initialize"
)


def _neuron_set_schema() -> dict:
    """A deep copy of the real `reference_required` field of the circuit extraction."""
    return copy.deepcopy(
        openapi_schema["components"]["schemas"][INITIALIZE]["properties"]["neuron_set"]
    )


class TestValidateReferenceRequired:
    def test_circuit_extraction_neuron_set_is_valid(self):
        validate_reference_required(_neuron_set_schema(), "neuron_set", "Initialize")

    def test_circuit_extraction_neuron_set_is_required(self):
        assert "neuron_set" in openapi_schema["components"]["schemas"][INITIALIZE]["required"]

    def test_null_is_rejected(self):
        schema = _neuron_set_schema()
        schema["anyOf"].append({"type": "null"})
        with pytest.raises(ValidationError, match="must not accept null"):
            validate_reference_required(schema, "neuron_set", "Initialize")

    def test_default_is_rejected(self):
        schema = _neuron_set_schema()
        schema["default"] = None
        with pytest.raises(ValidationError, match="must not have a default"):
            validate_reference_required(schema, "neuron_set", "Initialize")

    def test_reference_types_must_match_the_union(self):
        schema = _neuron_set_schema()
        schema["reference_types"] = schema["reference_types"][:-1]
        with pytest.raises(ValidationError, match="reference_types"):
            validate_reference_required(schema, "neuron_set", "Initialize")
