"""Integration tests for the NWB validation endpoint."""

import json
import uuid
from http import HTTPStatus
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import entitysdk.client
import numpy as np
import pytest
from entitysdk.exception import EntitySDKError
from entitysdk.models import ElectricalCellRecording
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.application import api_error_handler, http_exception_handler
from app.dependencies.auth import user_verified
from app.dependencies.entitysdk import get_client
from app.endpoints.validate_electrophysiology_protocol_nwb import (
    _make_json_compatible,
    router as nwb_router,
)
from app.errors import ApiError, ApiErrorCode

from tests.utils import DATA_DIR

ROUTE = "/declared/validate-electrophysiology-protocol-nwb-file"
INSPECT_ROUTE = "/declared/electrophysiologyrecording-inspection"
READER = "app.endpoints.validate_electrophysiology_protocol_nwb.validate_all_nwb_readers"


def get_error_code(response_json: dict) -> str:
    """The error code of the response envelope."""
    return response_json["error_code"]


def get_error_detail(response_json: dict) -> str:
    """The message of the response envelope."""
    return response_json["message"]


def assert_upload_error(response) -> None:
    """An upload error is a 400 INVALID_REQUEST without details."""
    body = response.json()
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert body["error_code"] == ApiErrorCode.INVALID_REQUEST
    assert body["details"] is None


@pytest.fixture
def client():
    app = FastAPI(
        exception_handlers={
            ApiError: api_error_handler,
            StarletteHTTPException: http_exception_handler,
        }
    )
    app.include_router(nwb_router)
    app.dependency_overrides[user_verified] = lambda: True
    return TestClient(app)


@pytest.fixture
def valid_nwb_upload() -> dict:
    return {"file": ("valid.nwb", BytesIO(b"mock-nwb-data"), "application/octet-stream")}


@pytest.fixture
def seen_paths():
    """Paths the reader was called with, to check the upload is gone after the request."""
    return []


# -----------------------------------------------------------------
# VALIDATION ENDPOINT
# -----------------------------------------------------------------
def test_validate_nwb_file_success(client: TestClient, valid_nwb_upload: dict, seen_paths):
    def reader(path: str) -> None:
        seen_paths.append(Path(path))
        assert Path(path).read_bytes() == b"mock-nwb-data"

    with patch(READER, side_effect=reader):
        response = client.post(ROUTE, files=valid_nwb_upload)

    assert response.status_code == HTTPStatus.OK
    assert response.json() == {
        "status": "success",
        "message": "NWB file validation successful.",
    }
    assert seen_paths[0].suffix == ".nwb"
    assert not seen_paths[0].exists()


def test_validate_nwb_file_invalid_extension(client: TestClient):
    invalid_file = {"file": ("bad.txt", BytesIO(b"data"), "text/plain")}

    response = client.post(ROUTE, files=invalid_file)

    assert_upload_error(response)
    assert get_error_code(response.json()) == ApiErrorCode.INVALID_REQUEST
    assert "Invalid file extension" in get_error_detail(response.json())


def test_validate_nwb_file_empty(client: TestClient):
    empty_file = {"file": ("empty.nwb", BytesIO(b""), "application/octet-stream")}

    with patch(READER) as mock_reader:
        response = client.post(ROUTE, files=empty_file)

    assert_upload_error(response)
    assert get_error_code(response.json()) == ApiErrorCode.INVALID_REQUEST
    assert "File size is 0" in get_error_detail(response.json())
    mock_reader.assert_not_called()


def test_validate_nwb_file_too_large(client: TestClient, valid_nwb_upload: dict):
    with patch("app.endpoints.validate_electrophysiology_protocol_nwb.MAX_FILE_SIZE", 4):
        response = client.post(ROUTE, files=valid_nwb_upload)

    assert_upload_error(response)
    assert "exceeds the maximum size" in get_error_detail(response.json())


def test_validate_nwb_file_no_filename(client: TestClient):
    file_data = {"file": ("", BytesIO(b"data"), "application/octet-stream")}

    response = client.post(ROUTE, files=file_data)

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert isinstance(response.json()["detail"], list)
    assert response.json()["detail"][0]["type"] == "value_error"


def test_validate_nwb_file_reader_fails_removes_upload(
    client: TestClient, valid_nwb_upload: dict, seen_paths
):
    def reader(path: str) -> None:
        seen_paths.append(Path(path))
        msg = "All NWB readers failed."
        raise RuntimeError(msg)

    with patch(READER, side_effect=reader):
        response = client.post(ROUTE, files=valid_nwb_upload)

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert get_error_code(response.json()) == ApiErrorCode.INVALID_REQUEST
    assert "NWB validation failed: All NWB readers failed." in get_error_detail(response.json())
    assert not seen_paths[0].exists()


def test_validate_nwb_file_unexpected_error_removes_upload(
    client: TestClient, valid_nwb_upload: dict, seen_paths
):
    def reader(path: str) -> None:
        seen_paths.append(Path(path))
        msg = "unreadable"
        raise ValueError(msg)

    with patch(READER, side_effect=reader), pytest.raises(ValueError, match="unreadable"):
        client.post(ROUTE, files=valid_nwb_upload)

    assert not seen_paths[0].exists()


# -----------------------------------------------------------------
# INSPECTION ENDPOINT
# -----------------------------------------------------------------
def test_inspect_electrophysiologyrecording_success(
    client: TestClient,
    monkeypatch,
):
    recording = ElectricalCellRecording.model_validate(
        json.loads((DATA_DIR / "electrical_cell_recording.json").read_bytes())
    )
    db_client = MagicMock(entitysdk.client.Client)
    db_client.get_entity.return_value = recording
    db_client.download_content.return_value = b"mock-nwb-data"
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: db_client)
    inspection = {
        "reader": "ScalaNWBReader",
        "protocols": ["Step"],
        "traces": [
            {
                "id": "step_1",
                "voltage": np.array([1.0, 2.0], dtype=np.float32),
                "current": np.array([0.1, 0.2], dtype=np.float32),
                "dt": np.float64(0.1),
            }
        ],
        "metadata": {"nwb_version": "2.2.5"},
    }
    recording_id = uuid.uuid4()

    with patch(
        "app.endpoints.validate_electrophysiology_protocol_nwb.inspect_nwb_file_contents",
        return_value=inspection,
    ):
        response = client.get(f"{INSPECT_ROUTE}/{recording_id}")

    assert response.status_code == HTTPStatus.OK
    assert response.json() == {
        "reader": "ScalaNWBReader",
        "protocols": ["Step"],
        "trace_count": 1,
        "traces": [
            {
                "id": "step_1",
                "voltage": [1.0, 2.0],
                "current": [pytest.approx(0.1), pytest.approx(0.2)],
                "dt": 0.1,
            }
        ],
        "metadata": {"nwb_version": "2.2.5"},
    }
    db_client.get_entity.assert_called_once_with(
        entity_id=recording_id,
        entity_type=ElectricalCellRecording,
    )
    db_client.download_content.assert_called_once_with(
        entity_id=recording_id,
        entity_type=ElectricalCellRecording,
        asset_id=recording.assets[0].id,
    )


def test_inspect_electrophysiologyrecording_without_nwb_asset(client: TestClient, monkeypatch):
    recording = ElectricalCellRecording.model_validate(
        json.loads((DATA_DIR / "electrical_cell_recording.json").read_bytes())
    ).model_copy(update={"assets": []})
    db_client = MagicMock(entitysdk.client.Client)
    db_client.get_entity.return_value = recording
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: db_client)
    recording_id = uuid.uuid4()

    response = client.get(f"{INSPECT_ROUTE}/{recording_id}")

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert get_error_code(response.json()) == ApiErrorCode.INVALID_REQUEST
    assert get_error_detail(response.json()) == (
        f"No asset with content type 'application/nwb' found for recording {recording_id}."
    )
    db_client.download_content.assert_not_called()


def test_inspect_electrophysiologyrecording_with_nwb_asset_without_id(
    client: TestClient,
    monkeypatch,
):
    recording = ElectricalCellRecording.model_validate(
        json.loads((DATA_DIR / "electrical_cell_recording.json").read_bytes())
    )
    recording = recording.model_copy(
        update={"assets": [recording.assets[0].model_copy(update={"id": None})]}
    )
    db_client = MagicMock(entitysdk.client.Client)
    db_client.get_entity.return_value = recording
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: db_client)
    recording_id = uuid.uuid4()

    response = client.get(f"{INSPECT_ROUTE}/{recording_id}")

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert get_error_code(response.json()) == ApiErrorCode.INVALID_REQUEST
    assert get_error_detail(response.json()) == "NWB asset is missing an id"
    db_client.download_content.assert_not_called()


def test_inspect_electrophysiologyrecording_reader_fails(
    client: TestClient,
    monkeypatch,
):
    recording = ElectricalCellRecording.model_validate(
        json.loads((DATA_DIR / "electrical_cell_recording.json").read_bytes())
    )
    db_client = MagicMock(entitysdk.client.Client)
    db_client.get_entity.return_value = recording
    db_client.download_content.return_value = b"mock-nwb-data"
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: db_client)
    recording_id = uuid.uuid4()

    with patch(
        "app.endpoints.validate_electrophysiology_protocol_nwb.inspect_nwb_file_contents",
        side_effect=RuntimeError("No supported reader could parse the file."),
    ):
        response = client.get(f"{INSPECT_ROUTE}/{recording_id}")

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert get_error_code(response.json()) == ApiErrorCode.INVALID_REQUEST
    assert get_error_detail(response.json()) == (
        "NWB inspection failed: No supported reader could parse the file."
    )


def test_inspect_electrophysiologyrecording_os_error_is_internal_error(
    client: TestClient,
    monkeypatch,
):
    recording = ElectricalCellRecording.model_validate(
        json.loads((DATA_DIR / "electrical_cell_recording.json").read_bytes())
    )
    db_client = MagicMock(entitysdk.client.Client)
    db_client.get_entity.return_value = recording
    db_client.download_content.return_value = b"mock-nwb-data"
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: db_client)

    with patch(
        "app.endpoints.validate_electrophysiology_protocol_nwb.inspect_nwb_file_contents",
        side_effect=OSError("disk failure"),
    ):
        response = client.get(f"{INSPECT_ROUTE}/{uuid.uuid4()}")

    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert get_error_code(response.json()) == "INTERNAL_ERROR"
    assert "disk failure" in get_error_detail(response.json())


@pytest.mark.parametrize("failing_call", ["get_entity", "download_content"])
def test_inspect_electrophysiologyrecording_sdk_error_propagates(
    client: TestClient,
    monkeypatch,
    failing_call,
):
    recording = ElectricalCellRecording.model_validate(
        json.loads((DATA_DIR / "electrical_cell_recording.json").read_bytes())
    )
    db_client = MagicMock(entitysdk.client.Client)
    db_client.get_entity.return_value = recording
    getattr(db_client, failing_call).side_effect = EntitySDKError("not found")
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: db_client)

    # The endpoint does not catch it. The global handler answers with a 500
    # DATABASE_CLIENT_ERROR, and the test client re-raises the original exception.
    with pytest.raises(EntitySDKError, match="not found"):
        client.get(f"{INSPECT_ROUTE}/{uuid.uuid4()}")


def test_make_json_compatible_converts_nested_numpy_values():
    value = {
        "array": np.array([1, 2]),
        "scalar": np.float32(1.5),
        "tuple": (np.int64(3), {"inner": np.array([[1.0]])}),
        "plain": "text",
    }

    assert _make_json_compatible(value) == {
        "array": [1, 2],
        "scalar": 1.5,
        "tuple": [3, {"inner": [[1.0]]}],
        "plain": "text",
    }
