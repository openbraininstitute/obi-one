from typing import get_args

from entitysdk.downloaders.cell_morphology import MORPHOLOGY_CONTENT_TYPES

from app.schemas.morphology_format import MORPHOLOGY_EXTENSIONS, MorphologyFormat
from app.services.morphology import ALLOWED_EXTENSIONS, DEFAULT_SINGLE_POINT_SOMA_BY_EXT
from obi_one.db_sdk.registration.morphology.register import EXTENSION_CONTENT_TYPE_MAP


def test_formats_and_extensions_match():
    formats = set(get_args(get_args(MorphologyFormat)[0]))

    assert {f".{file_format}" for file_format in formats} == MORPHOLOGY_EXTENSIONS
    assert set(MORPHOLOGY_CONTENT_TYPES) == formats


def test_extension_tables_cover_every_format():
    assert ALLOWED_EXTENSIONS == MORPHOLOGY_EXTENSIONS
    assert set(DEFAULT_SINGLE_POINT_SOMA_BY_EXT) == MORPHOLOGY_EXTENSIONS
    assert set(EXTENSION_CONTENT_TYPE_MAP) == MORPHOLOGY_EXTENSIONS
