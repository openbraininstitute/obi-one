import json

import jsonschema
import pytest

VALIDATOR_CLASSES = (
    jsonschema.Draft3Validator,
    jsonschema.Draft4Validator,
    jsonschema.Draft6Validator,
    jsonschema.Draft7Validator,
    jsonschema.Draft201909Validator,
    jsonschema.Draft202012Validator,
)

# Schemas a validator class has already checked against its metaschema, as canonical JSON.
VALID_SCHEMAS: set[tuple[type, str]] = set()


def remember_valid_schemas(cls: type) -> classmethod:
    check_schema = cls.check_schema

    def cached_check_schema(cls_, schema, *args, **kwargs):  # ruff: ignore[unused-function-argument]
        key = (cls, json.dumps(schema, sort_keys=True, default=repr))
        if key not in VALID_SCHEMAS:
            check_schema(schema, *args, **kwargs)
            VALID_SCHEMAS.add(key)

    return classmethod(cached_check_schema)


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def _check_each_schema_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check each validator schema against the metaschema once instead of on every validation.

    ``jsonschema.validate`` re-checks its schema on every call; the validators call it with the
    same schemas thousands of times, which made the metaschema check almost all of their run time.
    A schema that fails the check is not remembered, so it still raises on every call.
    """
    for cls in VALIDATOR_CLASSES:
        monkeypatch.setattr(cls, "check_schema", remember_valid_schemas(cls))
