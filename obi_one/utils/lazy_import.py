"""Import modules and classes only when they are first used.

Registries refer to classes as ``(module, class name)`` pairs, so a class's module is imported
only when the class is needed. ``import_optional`` does the same for optional dependencies:
code that uses them still imports without the extra, and fails only when the feature runs.
"""

from functools import cache
from importlib import import_module
from types import ModuleType

type ClassRef = tuple[str, str]
"""A reference to a class as ``(module path, class name)``."""


def class_name(class_ref: ClassRef) -> str:
    """Return the class name of ``class_ref`` without importing it."""
    return class_ref[1]


def module_name(class_ref: ClassRef) -> str:
    """Return the module path of ``class_ref`` without importing it."""
    return class_ref[0]


@cache
def import_class(class_ref: ClassRef) -> type:
    """Import and return the class named by ``class_ref``.

    Results are cached, so repeated lookups of the same reference are free.
    """
    module, name = class_ref
    return getattr(import_module(module), name)


def import_optional(module: str, *, extra: str) -> ModuleType:
    """Import ``module``, which is provided by the obi-one ``extra``.

    Raises:
        ImportError: If the module is not installed. The message names the extra to install.
    """
    try:
        return import_module(module)
    except ImportError as err:
        package = module.split(".", maxsplit=1)[0]
        msg = (
            f"This feature requires '{package}', which is not installed. "
            f"Install with: pip install 'obi-one[{extra}]'"
        )
        raise ImportError(msg) from err
