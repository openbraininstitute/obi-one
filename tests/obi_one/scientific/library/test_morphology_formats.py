from typing import get_args

from entitysdk.downloaders.cell_morphology import MORPHOLOGY_CONTENT_TYPES

from obi_one.scientific.library.morphology_formats import (
    MORPHOLOGY_EXTENSIONS,
    MorphologyFormatName,
)


def test_extensions_are_the_supported_formats():
    assert frozenset({".swc", ".h5", ".asc"}) == MORPHOLOGY_EXTENSIONS


def test_format_names_match_the_extensions_and_entitysdk_content_types():
    names = set(get_args(MorphologyFormatName))

    assert {f".{name}" for name in names} == MORPHOLOGY_EXTENSIONS
    assert names == set(MORPHOLOGY_CONTENT_TYPES)
