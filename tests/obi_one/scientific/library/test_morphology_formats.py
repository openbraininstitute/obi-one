import re

import pytest
from entitysdk.types import MorphologyFormat

from obi_one.scientific.library.morphology_formats import (
    MORPHOLOGY_EXTENSIONS,
    check_single_point_soma_extensions,
)


def test_extensions_are_the_entitysdk_formats():
    assert frozenset({".swc", ".h5", ".asc"}) == MORPHOLOGY_EXTENSIONS
    assert {f".{morphology_format}" for morphology_format in MorphologyFormat} == (
        MORPHOLOGY_EXTENSIONS
    )


@pytest.mark.parametrize(
    ("single_point_soma_by_ext", "refused"),
    [({".h5": True}, ".h5"), ({".asc": True, ".h5": True, ".swc": True}, ".asc, .h5")],
)
def test_single_point_soma_is_refused_for_formats_that_cannot_hold_one(
    single_point_soma_by_ext, refused
):
    message = f"A single-point soma can only be written to .swc, not {refused}"
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        check_single_point_soma_extensions(single_point_soma_by_ext)


@pytest.mark.parametrize(
    "single_point_soma_by_ext", [{}, {".swc": True}, {".asc": False, ".h5": False, ".swc": False}]
)
def test_single_point_soma_is_accepted_for_swc(single_point_soma_by_ext):
    check_single_point_soma_extensions(single_point_soma_by_ext)
