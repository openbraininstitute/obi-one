"""The morphology file formats that can be registered, converted and analysed."""

from collections.abc import Mapping
from typing import Literal, get_args

# The formats of entitysdk.types.MorphologyFormat as file extensions, as a Literal so that type
# checkers and pydantic know the values. Tests check that the two match.
MorphologyExtension = Literal[".swc", ".h5", ".asc"]

MORPHOLOGY_EXTENSIONS: frozenset[MorphologyExtension] = frozenset(get_args(MorphologyExtension))
# The formats a single-point soma can be written to: morphio takes a soma contour of one point,
# which is what .asc and .h5 would hold, as invalid.
SINGLE_POINT_SOMA_EXTENSIONS: frozenset[MorphologyExtension] = frozenset({".swc"})


def check_single_point_soma_extensions(
    single_point_soma_by_ext: Mapping[MorphologyExtension, bool],
) -> None:
    """Check that a single-point soma is only asked for formats that can hold one.

    Raises:
        ValueError: when it is asked for another format.
    """
    if unsupported := sorted(
        ext
        for ext, single in single_point_soma_by_ext.items()
        if single and ext not in SINGLE_POINT_SOMA_EXTENSIONS
    ):
        msg = (
            "A single-point soma can only be written to "
            f"{', '.join(sorted(SINGLE_POINT_SOMA_EXTENSIONS))}, not {', '.join(unsupported)}"
        )
        raise ValueError(msg)
