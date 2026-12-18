"""The morphology file formats that can be registered, converted and analysed."""

from typing import Literal, get_args

# The formats as names (as in entitysdk's MORPHOLOGY_CONTENT_TYPES) and as file extensions.
MorphologyFormatName = Literal["swc", "h5", "asc"]
MorphologyExtension = Literal[".swc", ".h5", ".asc"]

MORPHOLOGY_EXTENSIONS: frozenset[MorphologyExtension] = frozenset(get_args(MorphologyExtension))
