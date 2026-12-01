"""Validator for the `block_info` root UI element."""

from obi_one.core.schema import SchemaKey, UIElement

from .block_single import validate_block_single

# The UI shows these when the campaign is generated and writes what is entered into them.
INFO_PROPERTIES = ("campaign_name", "campaign_description")


def validate_block_info(schema: dict, key: str, ref: str, config_ref: str, form: dict) -> None:
    """A `block_single` whose name and description are string inputs the schema still requires."""
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        validate_block_single(schema, key, ref, config_ref, form)
        return

    for name in INFO_PROPERTIES:
        ui_element = properties.get(name, {}).get(SchemaKey.UI_ELEMENT)
        if ui_element != UIElement.STRING_INPUT:
            msg = (
                f"Validation error at {ref}: block_info {key} must have a '{name}' property"
                f" with ui_element '{UIElement.STRING_INPUT}'. Got: {ui_element}"
            )
            raise ValueError(msg)

    missing = [name for name in INFO_PROPERTIES if name not in schema.get("required", [])]
    if missing:
        msg = (
            f"Validation error at {ref}: block_info {key} must keep {missing} in 'required';"
            " the UI does not flag them while editing, so the schema is what refuses them"
        )
        raise ValueError(msg)

    validate_block_single(schema, key, ref, config_ref, form)
