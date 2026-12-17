"""Import PyNEST without its dlopen flags before any test module imports it."""

import os
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
from pathlib import Path

import pytest

from obi_one.scientific.library.simulation.nest.nest_import import nest  # ruff: ignore[unused-import]

from tests.obi_one.scientific.library.simulation.nest import prebuild_nestml

NESTML_TESTS = "test_nestml.py"
PREBUILD = pytest.StashKey[subprocess.Popen]()


def shared_nestml_cache_dir(basetemp: Path) -> Path:
    """A NESTML cache shared by the xdist workers of one run, so each model is built only once.

    Each build takes seconds and runs ``make -j<cpu count>``; building a model per test made the
    NESTML tests the critical path of the suite and starved the other workers of CPU.
    """
    root = basetemp.parent if "PYTEST_XDIST_WORKER" in os.environ else basetemp
    cache_dir = root / "nestml_cache"
    cache_dir.mkdir(exist_ok=True)
    return cache_dir


def pytest_collection_finish(session: pytest.Session) -> None:
    """Start building the NESTML test models in the background as soon as they are collected.

    The first worker to get here starts the build; the tests then find the models in the cache, or
    wait on a model's lock while it is still being built.
    """
    if not any(item.path.name == NESTML_TESTS for item in session.items):
        return
    cache_dir = shared_nestml_cache_dir(session.config._tmp_path_factory.getbasetemp())
    try:
        log = (cache_dir / "prebuild.log").open("x")
    except FileExistsError:
        return  # another worker started it
    with log:
        session.config.stash[PREBUILD] = subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true]
            [sys.executable, "-m", prebuild_nestml.__name__, str(cache_dir)],
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def pytest_sessionfinish(session: pytest.Session) -> None:
    """Stop the background build with the session: no test is left to use what it still builds.

    It runs in a session of its own, so its ``make`` children are stopped with it.
    """
    if (build := session.config.stash.get(PREBUILD, None)) is not None and build.poll() is None:
        os.killpg(build.pid, signal.SIGTERM)
        build.wait()


@pytest.fixture(scope="session")
def nestml_cache_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return shared_nestml_cache_dir(tmp_path_factory.getbasetemp())
