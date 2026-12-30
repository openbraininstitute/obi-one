from app.application import app


def test_brain_location_schema_shows_both_accepted_forms():
    schemas = app.openapi()["components"]["schemas"]

    assert schemas["MorphologyMetadata"]["properties"]["brain_location"]["anyOf"] == [
        {"$ref": "#/components/schemas/BrainLocation"},
        {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3},
        {"type": "null"},
    ]
    assert set(schemas["BrainLocation"]["required"]) == {"x", "y", "z"}
