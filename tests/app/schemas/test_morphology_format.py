from typing import get_args

from entitysdk.downloaders.cell_morphology import MORPHOLOGY_CONTENT_TYPES

from app.schemas.morphology_format import MorphologyFormat
from app.services.morphology import DEFAULT_SINGLE_POINT_SOMA_BY_EXT
from obi_one.db_sdk.registration.morphology.register import EXTENSION_CONTENT_TYPE_MAP
from obi_one.scientific.library.morphology_formats import (
    MORPHOLOGY_EXTENSIONS,
    MorphologyFormatName,
)


def test_formats_and_extensions_match():
    formats = set(get_args(MorphologyFormatName))

    assert {f".{file_format}" for file_format in formats} == MORPHOLOGY_EXTENSIONS
    assert set(MORPHOLOGY_CONTENT_TYPES) == formats
    assert get_args(MorphologyFormat)[0] is MorphologyFormatName


def test_extension_tables_cover_every_format():
    assert set(DEFAULT_SINGLE_POINT_SOMA_BY_EXT) == MORPHOLOGY_EXTENSIONS
    assert set(EXTENSION_CONTENT_TYPE_MAP) == MORPHOLOGY_EXTENSIONS
