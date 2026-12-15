"""Tests for the benchmark tracking of the circuit validation and asset-generation jobs."""

import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from entitysdk.types import EntityLifecycleStatus

from obi_one.utils.benchmark import BenchmarkTracker

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _load(script: str):
    path = _REPO_ROOT / "launch_scripts" / script / "main.py"
    spec = importlib.util.spec_from_file_location(f"{script}_main", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def tracker():
    """A clean, disabled tracker before, and the previous state restored after."""
    was_enabled = BenchmarkTracker.is_enabled()
    BenchmarkTracker.reset()
    BenchmarkTracker.disable()
    yield BenchmarkTracker
    BenchmarkTracker.reset()
    if was_enabled:
        BenchmarkTracker.enable()
    else:
        BenchmarkTracker.disable()


@pytest.fixture
def job_env():
    with patch.dict(os.environ, {"PERSISTENT_TOKEN_ID": "token", "DEPLOYMENT": "staging"}):
        os.environ.pop("LOCAL_STORE_PREFIX", None)
        yield


def _argv(circuit_id) -> list[str]:
    return [
        "main.py",
        "--circuit_id",
        str(circuit_id),
        "--virtual_lab_id",
        str(uuid4()),
        "--project_id",
        str(uuid4()),
    ]


@pytest.mark.usefixtures("job_env")
class TestValidationJob:
    def test_records_validation_and_prints_summary(self, tracker):
        module = _load("launch_circuit_validation")
        db_client = MagicMock()
        db_client.get_entity.return_value = MagicMock(lifecycle_status=EntityLifecycleStatus.draft)

        with (
            patch.object(sys, "argv", _argv(uuid4())),
            patch.object(module, "Client", return_value=db_client),
            patch.object(
                module, "run_circuit_validation", return_value={"valid": True, "errors": []}
            ),
            patch.object(tracker, "print_summary") as mock_summary,
        ):
            assert module.main() == 0

        assert tracker.is_enabled()
        assert "run_circuit_validation" in tracker._benchmarks
        mock_summary.assert_called_once()

    def test_prints_summary_when_validation_fails(self, tracker):
        module = _load("launch_circuit_validation")
        db_client = MagicMock()
        db_client.get_entity.return_value = MagicMock(lifecycle_status=EntityLifecycleStatus.draft)

        with (
            patch.object(sys, "argv", _argv(uuid4())),
            patch.object(module, "Client", return_value=db_client),
            patch.object(module, "run_circuit_validation", side_effect=RuntimeError("boom")),
            patch.object(module, "_update_lifecycle_status"),
            patch.object(tracker, "print_summary") as mock_summary,
        ):
            assert module.main() == 1

        mock_summary.assert_called_once()


@pytest.mark.usefixtures("job_env")
class TestAssetGenerationJob:
    def _run(self, module, tracker, generate):
        with (
            patch.object(sys, "argv", _argv(uuid4())),
            patch.object(module, "Client"),
            patch.object(module, "stage_circuit", return_value=Path("/staged/circuit_config.json")),
            patch.object(module, "OBICircuit"),
            patch.object(module, "generate_additional_circuit_assets", generate),
            patch.object(tracker, "print_summary") as mock_summary,
        ):
            return module.main(), mock_summary

    def test_records_staging_and_prints_summary(self, tracker):
        module = _load("launch_circuit_asset_generation")

        result, mock_summary = self._run(module, tracker, MagicMock())

        assert result == 0
        assert tracker.is_enabled()
        assert "stage_circuit" in tracker._benchmarks
        mock_summary.assert_called_once()

    def test_prints_summary_when_generation_fails(self, tracker):
        module = _load("launch_circuit_asset_generation")

        result, mock_summary = self._run(module, tracker, MagicMock(side_effect=OSError("boom")))

        assert result == 1
        mock_summary.assert_called_once()
