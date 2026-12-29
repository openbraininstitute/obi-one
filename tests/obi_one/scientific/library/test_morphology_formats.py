from entitysdk.types import MorphologyFormat

from obi_one.scientific.library.morphology_formats import MORPHOLOGY_EXTENSIONS


def test_extensions_are_the_entitysdk_formats():
    assert frozenset({".swc", ".h5", ".asc"}) == MORPHOLOGY_EXTENSIONS
    assert {f".{morphology_format}" for morphology_format in MorphologyFormat} == (
        MORPHOLOGY_EXTENSIONS
    )
