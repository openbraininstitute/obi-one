from typing import Annotated

from pydantic import BeforeValidator

from obi_one.scientific.library.morphology_formats import MorphologyFormatName

# A format name in a request, accepted in any case and with surrounding whitespace.
MorphologyFormat = Annotated[
    MorphologyFormatName,
    BeforeValidator(lambda value: value.strip().lower() if isinstance(value, str) else value),
]
