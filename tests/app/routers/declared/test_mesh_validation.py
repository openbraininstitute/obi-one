"""Integration tests for the MESH validation endpoint."""

from http import HTTPStatus
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.application import api_error_handler, http_exception_handler
from app.dependencies.auth import user_verified
from app.endpoints.mesh_validation import (
    VALID_MESH_EXTENSIONS,
    ValidationStatus,
    router as mesh_router,
    validate_mesh_reader,
)
from app.errors import ApiError, ApiErrorCode

ROUTE = "/declared/test-mesh-file"
READER = "app.endpoints.mesh_validation.validate_mesh_reader"
VALID_EXTENSIONS = sorted(VALID_MESH_EXTENSIONS)


def get_error(response) -> dict:
    """The error code and message of the response envelope."""
    body = response.json()
    return {"code": body["error_code"], "detail": body["message"]}


def assert_upload_error(response) -> None:
    """An upload error is a 400 INVALID_REQUEST without details."""
    body = response.json()
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert body["error_code"] == ApiErrorCode.INVALID_REQUEST
    assert body["details"] is None


def mesh_upload(filename: str, content: bytes = b"mesh-data") -> dict:
    return {"file": (filename, BytesIO(content), "application/octet-stream")}


@pytest.fixture
def client():
    app = FastAPI(
        exception_handlers={
            ApiError: api_error_handler,
            StarletteHTTPException: http_exception_handler,
        }
    )
    app.include_router(mesh_router)
    app.dependency_overrides[user_verified] = lambda: True
    return TestClient(app)


@pytest.fixture
def seen_paths():
    """Paths the reader was called with, to check the upload is gone after the request."""
    return []


@pytest.mark.parametrize("extension", VALID_EXTENSIONS)
def test_validate_mesh_file_success(client, seen_paths, extension):
    def reader(path: str) -> None:
        seen_paths.append(Path(path))
        assert Path(path).read_bytes() == b"mesh-data"

    with patch(READER, side_effect=reader):
        response = client.post(ROUTE, files=mesh_upload(f"cell{extension}"))

    assert response.status_code == HTTPStatus.OK
    assert response.json()["status"] == ValidationStatus.SUCCESS
    assert response.json()["message"] == "MESH file validation successful."
    assert seen_paths[0].suffix == extension
    assert not seen_paths[0].exists()


def test_validate_mesh_file_upper_case_extension(client, seen_paths):
    with patch(READER, side_effect=lambda path: seen_paths.append(Path(path))):
        response = client.post(ROUTE, files=mesh_upload("CELL.OBJ"))

    assert response.status_code == HTTPStatus.OK
    assert seen_paths[0].suffix == ".obj"


def test_validate_mesh_file_invalid_extension(client):
    response = client.post(ROUTE, files=mesh_upload("bad.txt"))

    assert_upload_error(response)
    assert get_error(response)["code"] == ApiErrorCode.INVALID_REQUEST
    assert "Invalid file extension" in get_error(response)["detail"]


def test_validate_mesh_file_empty(client):
    response = client.post(ROUTE, files=mesh_upload("empty.obj", b""))

    assert_upload_error(response)
    assert "File size is 0" in get_error(response)["detail"]


def test_validate_mesh_file_too_large(client):
    with patch("app.endpoints.mesh_validation.MAX_FILE_SIZE", 4):
        response = client.post(ROUTE, files=mesh_upload("big.glb", b"12345"))

    assert_upload_error(response)
    assert "exceeds the maximum size" in get_error(response)["detail"]


def test_validate_mesh_file_reader_fails_removes_upload(client, seen_paths):
    def reader(path: str) -> None:
        seen_paths.append(Path(path))
        msg = "pylmesh load error"
        raise RuntimeError(msg)

    with patch(READER, side_effect=reader):
        response = client.post(ROUTE, files=mesh_upload("broken.obj"))

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert "MESH validation failed" in get_error(response)["detail"]
    assert not seen_paths[0].exists()


def test_validate_mesh_file_unexpected_error_removes_upload(client, seen_paths):
    def reader(path: str) -> None:
        seen_paths.append(Path(path))
        raise MemoryError

    with patch(READER, side_effect=reader), pytest.raises(MemoryError):
        client.post(ROUTE, files=mesh_upload("huge.glb"))

    assert not seen_paths[0].exists()


def test_validate_mesh_reader_raises_on_value_error():
    with (
        patch("app.endpoints.mesh_validation.pylmesh.load_mesh", side_effect=ValueError("bad")),
        pytest.raises(ValueError, match="Failed to load MESH file"),
    ):
        validate_mesh_reader("dummy.obj")


def test_validate_mesh_reader_raises_on_os_error():
    with (
        patch("app.endpoints.mesh_validation.pylmesh.load_mesh", side_effect=OSError("missing")),
        pytest.raises(ValueError, match="Failed to load MESH file"),
    ):
        validate_mesh_reader("dummy.glb")


def test_validate_mesh_reader_raises_on_empty_mesh():
    mock_mesh = MagicMock()
    mock_mesh.is_empty.return_value = True

    with (
        patch("app.endpoints.mesh_validation.pylmesh.load_mesh", return_value=mock_mesh),
        pytest.raises(ValueError, match="contains no geometry"),
    ):
        validate_mesh_reader("dummy.obj")


def test_validate_mesh_reader_returns_mesh_on_success():
    mock_mesh = MagicMock()
    mock_mesh.is_empty.return_value = False

    with patch("app.endpoints.mesh_validation.pylmesh.load_mesh", return_value=mock_mesh):
        result = validate_mesh_reader("dummy.glb")

    assert result is mock_mesh
