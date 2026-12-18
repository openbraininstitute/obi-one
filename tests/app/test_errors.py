from http import HTTPStatus

import pytest

from app.errors import (
    ApiError,
    ApiErrorCode,
    internal_error,
    invalid_config_error,
    not_found_error,
)


def test_api_error_repr_and_str():
    error = ApiError(message="bad", error_code=ApiErrorCode.INVALID_REQUEST, details={"a": 1})

    assert repr(error) == (
        "ApiError(message='bad', error_code=INVALID_REQUEST, http_status_code=400, "
        "details={'a': 1})"
    )
    assert str(error) == (
        "message='bad' error_code=INVALID_REQUEST http_status_code=400 details={'a': 1}"
    )


@pytest.mark.parametrize(
    ("factory", "error_code", "status"),
    [
        (not_found_error, ApiErrorCode.NOT_FOUND, HTTPStatus.NOT_FOUND),
        (invalid_config_error, ApiErrorCode.INVALID_REQUEST, HTTPStatus.UNPROCESSABLE_ENTITY),
        (internal_error, ApiErrorCode.INTERNAL_ERROR, HTTPStatus.INTERNAL_SERVER_ERROR),
    ],
)
def test_error_factories(factory, error_code, status):
    error = factory("message")

    assert error.message == "message"
    assert error.error_code == error_code
    assert error.http_status_code == status
    assert error.details == [{"type": "value_error", "loc": ["body"], "msg": "message"}]
