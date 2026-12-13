import re

from obi_one.core.schema import SchemaKey


def order_schema_properties(schema: dict) -> dict:
    """Return a copy of `schema` with its `properties` ordered by priority.

    Properties are sorted by descending `SchemaKey.PARAMETER_ORDER_PRIORITY`
    (absent or falsy priorities default to 0, ties keep their original order).
    The input `schema` is not modified.
    """
    properties = schema.get("properties")
    if not properties:
        return dict(schema)

    def priority(prop_schema: dict) -> float:
        return prop_schema.get(SchemaKey.PARAMETER_ORDER_PRIORITY, 0) or 0

    ordered = dict(sorted(properties.items(), key=lambda item: -priority(item[1])))
    return {**schema, "properties": ordered}


MID_LINE_SPACES = re.compile(r"(?<=\S) {2,}")


def tidy_description(json_schema: dict) -> dict:
    """Trim a schema's description and collapse the runs of spaces inside its lines.

    A docstring continued with a backslash keeps the next line's indentation in the middle of the
    text; line breaks and indentation at the start of a line are left alone.
    """
    description = json_schema.get("description")
    if isinstance(description, str):
        json_schema["description"] = MID_LINE_SPACES.sub(" ", description).strip()
    return json_schema
