import gc
import sys
from collections.abc import Generator

import pytest

from obi_one.config import settings
from obi_one.utils.benchmark import BenchmarkTracker

from tests.httpx_mock import HTTPXMock, mock_httpx


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def _disable_task_benchmarking(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep production defaults on; tests must not pay BenchmarkTracker section overhead.

    Task modules enable the tracker at import when settings say so. Force it off for the suite
    unless a test re-enables (e.g. utils/test_benchmark.py, recording-array phase coverage).
    """
    monkeypatch.setattr(settings.circuit_extraction, "benchmarking_enabled", False)
    monkeypatch.setattr(settings.synapse_parameterization, "benchmarking_enabled", False)
    monkeypatch.setattr(settings.extracellular_recording_weights, "benchmarking_enabled", False)
    BenchmarkTracker.disable()


@pytest.fixture
def httpx_mock() -> Generator[HTTPXMock, None, None]:
    with mock_httpx() as mock:
        yield mock


def pytest_collection_finish(session: pytest.Session) -> None:  # ruff: ignore[unused-function-argument]
    """Prepare the session once every test module is imported.

    - Exclude the modules and test items loaded so far from garbage collection. Every full
      collection otherwise walks this large, long-lived heap, which is slow; Brian2 alone collects
      before each run, and tests trigger automatic collections throughout the session.
    - Run Brian2 on numpy unless a test asks for Cython. Brian2 compiles each code object with
      Cython by default, about 2 s each into an empty cache, as on every CI run. Both targets run
      the same model; ``test_brian2.py`` compares them. Brian2's test modules import it during
      collection, so the target is set before any run.
    """
    if (brian2 := sys.modules.get("brian2")) is not None:
        brian2.prefs.codegen.target = "numpy"
    gc.freeze()
