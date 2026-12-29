from typing import Annotated

from entitysdk.types import MorphologyFormat
from pydantic import BeforeValidator

# A format in a request, accepted in any case and with surrounding whitespace.
MorphologyFormatInput = Annotated[
    MorphologyFormat,
    BeforeValidator(lambda value: value.strip().lower() if isinstance(value, str) else value),
]
