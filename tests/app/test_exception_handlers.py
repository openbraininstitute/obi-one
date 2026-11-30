"""Tests for application-wide exception handlers."""

import errno
from http import HTTPStatus
from typing import Annotated
from unittest.mock import patch

import pytest
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request

from app.application import (
    DISK_FULL_MESSAGE,
    http_exception_handler,
    unhandled_exception_handler,
)
from app.errors import ApiErrorCode
from app.schemas.base import ErrorResponse


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "path": "/health",
            "raw_path": b"/health",
            "root_path": "",
            "scheme": "http",
            "query_string": b"",
            "headers": [],
            "client": ("testclient", 50000),
            "server": ("testserver", 80),
        }
    )


class TestHttpExceptionHandler:
    @pytest.mark.anyio
    async def test_structured_detail_preserves_error_code(self):
        response = await http_exception_handler(
            _request(),
            HTTPException(
                status_code=HTTPStatus.BAD_REQUEST,
                detail={"code": ApiErrorCode.INVALID_REQUEST, "detail": "bad file"},
            ),
        )

        assert response.status_code == HTTPStatus.BAD_REQUEST
        body = ErrorResponse.model_validate_json(bytes(response.body))
        assert body.error_code == ApiErrorCode.INVALID_REQUEST
        assert body.message == "bad file"
        assert body.details == {"code": ApiErrorCode.INVALID_REQUEST, "detail": "bad file"}

    @pytest.mark.anyio
    async def test_unknown_structured_code_falls_back_to_generic(self):
        detail = {"code": "NOT_AN_API_ERROR_CODE", "detail": "custom failure"}
        response = await http_exception_handler(
            _request(),
            HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=detail),
        )

        body = ErrorResponse.model_validate_json(bytes(response.body))
        assert body.error_code == ApiErrorCode.GENERIC_ERROR
        assert body.message == "custom failure"
        assert body.details == detail

    @pytest.mark.anyio
    async def test_structured_detail_without_message_uses_http_error(self):
        detail = {"code": ApiErrorCode.NOT_FOUND}
        response = await http_exception_handler(
            _request(),
            HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=detail),
        )

        body = ErrorResponse.model_validate_json(bytes(response.body))
        assert body.error_code == ApiErrorCode.NOT_FOUND
        assert body.message == "HTTP error"
        assert body.details == detail

    @pytest.mark.anyio
    async def test_plain_detail_uses_generic_error(self):
        response = await http_exception_handler(
            _request(),
            HTTPException(status_code=HTTPStatus.NOT_FOUND, detail="missing"),
        )

        assert response.status_code == HTTPStatus.NOT_FOUND
        body = ErrorResponse.model_validate_json(bytes(response.body))
        assert body.error_code == ApiErrorCode.GENERIC_ERROR
        assert body.message == "HTTP error"
        assert body.details == "missing"

    @pytest.mark.anyio
    async def test_disk_full_cause_returns_insufficient_storage(self):
        error = HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail="parse failed")
        error.__cause__ = OSError(errno.ENOSPC, "No space left on device")
        response = await http_exception_handler(_request(), error)

        assert response.status_code == HTTPStatus.INSUFFICIENT_STORAGE
        body = ErrorResponse.model_validate_json(bytes(response.body))
        assert body.error_code == ApiErrorCode.INTERNAL_ERROR
        assert body.message == DISK_FULL_MESSAGE


def test_full_disk_while_parsing_upload_returns_insufficient_storage():
    app = FastAPI(
        exception_handlers={
            StarletteHTTPException: http_exception_handler,
            Exception: unhandled_exception_handler,
        }
    )

    @app.post("/upload")
    def upload(file: Annotated[UploadFile, File()]) -> None:
        pass

    def full_disk(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    # Starlette spools parts over 1 MiB to a TemporaryFile while parsing the form.
    with patch("tempfile.TemporaryFile", side_effect=full_disk):
        response = TestClient(app).post(
            "/upload", files={"file": ("big.glb", b"x" * (2 * 1024 * 1024))}
        )

    assert response.status_code == HTTPStatus.INSUFFICIENT_STORAGE
    assert response.json()["message"] == DISK_FULL_MESSAGE


class TestUnhandledExceptionHandler:
    @pytest.mark.anyio
    async def test_returns_structured_internal_error(self):
        response = await unhandled_exception_handler(_request(), RuntimeError("boom"))

        assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
        body = ErrorResponse.model_validate_json(bytes(response.body))
        assert body.error_code == ApiErrorCode.INTERNAL_ERROR
        assert body.message == "boom"
        assert body.details[0]["msg"] == "boom"

    @pytest.mark.anyio
    async def test_empty_exception_message_uses_class_name(self):
        response = await unhandled_exception_handler(_request(), RuntimeError())

        body = ErrorResponse.model_validate_json(bytes(response.body))
        assert body.error_code == ApiErrorCode.INTERNAL_ERROR
        assert body.message == "RuntimeError"
        assert body.details[0]["msg"] == "RuntimeError"

    @pytest.mark.anyio
    async def test_disk_full_returns_insufficient_storage(self):
        error = OSError(errno.ENOSPC, "No space left on device")
        response = await unhandled_exception_handler(_request(), error)

        assert response.status_code == HTTPStatus.INSUFFICIENT_STORAGE
        body = ErrorResponse.model_validate_json(bytes(response.body))
        assert body.error_code == ApiErrorCode.INTERNAL_ERROR
        assert body.message == DISK_FULL_MESSAGE

    @pytest.mark.anyio
    async def test_other_os_error_stays_internal_error(self):
        error = OSError(errno.EACCES, "Permission denied")
        response = await unhandled_exception_handler(_request(), error)

        assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
        body = ErrorResponse.model_validate_json(bytes(response.body))
        assert "Permission denied" in body.message
