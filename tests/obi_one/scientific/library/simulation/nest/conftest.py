"""Import PyNEST without its dlopen flags before any test module imports it."""

import fcntl
import os
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import pytest

from obi_one.scientific.library.simulation.nest.nest_import import nest  # ruff: ignore[unused-import]


@pytest.fixture(scope="session")
def nestml_cache_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A NESTML cache shared by the xdist workers of one run, so each model is built only once.

    Each build takes seconds and runs ``make -j<cpu count>``; building a model per test made the
    NESTML tests the critical path of the suite and starved the other workers of CPU.
    """
    root = tmp_path_factory.getbasetemp()
    if "PYTEST_XDIST_WORKER" in os.environ:
        root = root.parent
    cache_dir = root / "nestml_cache"
    cache_dir.mkdir(exist_ok=True)
    return cache_dir


@pytest.fixture
def nestml_build_lock(nestml_cache_dir: Path) -> Callable[[str], AbstractContextManager[None]]:
    """Serialise builds of one model across workers; different models still build in parallel."""

    @contextmanager
    def lock(model_name: str) -> Generator[None]:
        with (nestml_cache_dir / f"{model_name}.lock").open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    return lock
