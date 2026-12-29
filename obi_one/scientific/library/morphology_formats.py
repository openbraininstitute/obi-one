"""The morphology file formats that can be registered, converted and analysed."""

from typing import Literal, get_args

# The formats as names (as in entitysdk's MORPHOLOGY_CONTENT_TYPES) and as file extensions.
MorphologyFormatName = Literal["swc", "h5", "asc"]
MorphologyExtension = Literal[".swc", ".h5", ".asc"]

MORPHOLOGY_EXTENSIONS: frozenset[MorphologyExtension] = frozenset(get_args(MorphologyExtension))
# The formats a single-point soma can be written to: morphio takes a soma contour of one point,
# which is what .asc and .h5 would hold, as invalid.
SINGLE_POINT_SOMA_EXTENSIONS: frozenset[MorphologyExtension] = frozenset({".swc"})
