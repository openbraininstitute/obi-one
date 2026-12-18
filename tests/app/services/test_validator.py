"""Tests for the write-intercepting validation client."""

from unittest.mock import MagicMock
from uuid import UUID

import pytest
from entitysdk.models import Simulation

from app.services.validator import _WriteInterceptingClient, run_scan_validation
from obi_one.core.exception import ConfigValidationError
from obi_one.core.path import NamedPath
from obi_one.core.scan_generation import CoupledScanGenerationTask, GridScanGenerationTask
from obi_one.scientific.tasks.folder_compression.config import FolderCompressionScanConfig
from obi_one.types import ScanType


def test_register_entity_returns_simulation_mock_for_simulation():
    client = _WriteInterceptingClient(MagicMock())

    result = client.register_entity(MagicMock(spec=Simulation))

    assert isinstance(result.id, UUID)
    assert client.register_call_count == 1


def test_register_entity_returns_plain_mock_for_other_entities():
    client = _WriteInterceptingClient(MagicMock())

    result = client.register_entity(object())

    assert isinstance(result.id, UUID)
    assert client.register_call_count == 1


@pytest.mark.parametrize(
    ("scan_type", "used"),
    [
        (None, GridScanGenerationTask),
        (ScanType.grid, GridScanGenerationTask),
        (ScanType.coupled, CoupledScanGenerationTask),
    ],
)
def test_run_scan_validation_runs_the_task_of_the_config_s_scan_type(monkeypatch, scan_type, used):
    def _reject(*_args, **_kwargs):
        msg = f"{used.__name__} ran"
        raise ConfigValidationError(msg)

    monkeypatch.setattr(used, "execute", _reject)
    config = FolderCompressionScanConfig(
        initialize=FolderCompressionScanConfig.Initialize(
            folder_path=NamedPath(name="test", path="/data/test")
        ),
        scan_type=scan_type,
    )

    error = run_scan_validation(config, MagicMock(), execute_single_config_task=False)

    assert error == f"{used.__name__} ran"
