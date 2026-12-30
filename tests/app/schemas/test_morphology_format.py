import pytest
from entitysdk.downloaders.cell_morphology import MORPHOLOGY_CONTENT_TYPES
from entitysdk.types import MorphologyFormat
from pydantic import TypeAdapter, ValidationError

from app.schemas.morphology_format import MorphologyFormatInput
from app.services.morphology import DEFAULT_SINGLE_POINT_SOMA_BY_EXT
from obi_one.db_sdk.registration.morphology.register import EXTENSION_CONTENT_TYPE_MAP
from obi_one.scientific.library.morphology_formats import MORPHOLOGY_EXTENSIONS


def test_extensions_are_the_entitysdk_formats():
    assert {f".{morphology_format}" for morphology_format in MorphologyFormat} == (
        MORPHOLOGY_EXTENSIONS
    )
    assert set(MORPHOLOGY_CONTENT_TYPES) == set(MorphologyFormat)


def test_extension_tables_cover_every_format():
    assert set(DEFAULT_SINGLE_POINT_SOMA_BY_EXT) == MORPHOLOGY_EXTENSIONS
    assert set(EXTENSION_CONTENT_TYPE_MAP) == MORPHOLOGY_EXTENSIONS


@pytest.mark.parametrize(
    ("value", "expected"),
    [("swc", MorphologyFormat.swc), (" H5 ", MorphologyFormat.h5), ("Asc", MorphologyFormat.asc)],
)
def test_morphology_format_is_normalized(value, expected):
    assert TypeAdapter(MorphologyFormatInput).validate_python(value) is expected


@pytest.mark.parametrize("value", ["foo", "", None, 1])
def test_morphology_format_rejects_unsupported_values(value):
    with pytest.raises(ValidationError):
        TypeAdapter(MorphologyFormatInput).validate_python(value)
