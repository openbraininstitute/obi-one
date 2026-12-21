"""Validator for the `reference_required` block UI element."""

from jsonschema import ValidationError

from .reference import validate_reference
from .shared import accepts_null


def validate_reference_required(schema: dict, param: str, ref: str) -> None:
    if accepts_null(schema):
        msg = f"Validation error at {ref}: 'reference_required' param {param} must not accept null"
        raise ValidationError(msg)
    if "default" in schema:
        msg = (
            f"Validation error at {ref}: 'reference_required' param {param} must not have a default"
        )
        raise ValidationError(msg)
    validate_reference(schema, param, ref)
