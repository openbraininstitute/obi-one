from typing import Annotated, Literal, get_args

from pydantic import BeforeValidator

# The morphology file formats, as extensions and as format names (the extension without the dot).
MorphologyExtension = Literal[".swc", ".h5", ".asc"]

MorphologyFormat = Annotated[
    Literal["swc", "h5", "asc"],
    BeforeValidator(lambda value: value.strip().lower() if isinstance(value, str) else value),
]

MORPHOLOGY_EXTENSIONS: frozenset[MorphologyExtension] = frozenset(get_args(MorphologyExtension))
