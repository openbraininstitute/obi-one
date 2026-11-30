"""Api exceptions."""

import dataclasses
import errno
from enum import StrEnum
from http import HTTPStatus
from typing import Any

from fastapi import HTTPException


class AuthErrorReason(StrEnum):
    """Authentication and authorization errors."""

    AUTH_TOKEN_MISSING = "The authorization token is missing"  # ruff: ignore[hardcoded-password-string]
    AUTH_TOKEN_INVALID = "The authorization token is invalid"  # ruff: ignore[hardcoded-password-string]
    AUTH_TOKEN_EXPIRED = "The authorization token is expired"  # ruff: ignore[hardcoded-password-string]
    NOT_AUTHENTICATED_USER = "User not authenticated"
    NOT_AUTHORIZED_USER = "User not authorized"
    NOT_AUTHORIZED_PROJECT = "User not authorized for the given virtual-lab-id or project-id"
    PROJECT_REQUIRED = "The headers virtual-lab-id and project-id are required"
    ADMIN_REQUIRED = "Service admin role required"
    UNKNOWN = "Unknown reason"


class ApiErrorCode(StrEnum):
    """API Error codes."""

    GENERIC_ERROR = "GENERIC_ERROR"
    NOT_AUTHENTICATED = "NOT_AUTHENTICATED"
    NOT_AUTHORIZED = "NOT_AUTHORIZED"
    INVALID_REQUEST = "INVALID_REQUEST"
    NOT_FOUND = "NOT_FOUND"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    ACCOUNTING_INSUFFICIENT_FUNDS_ERROR = "ACCOUNTING_INSUFFICIENT_FUNDS_ERROR"
    ACCOUNTING_GENERIC_ERROR = "ACCOUNTING_GENERIC_ERROR"
    DATABASE_CLIENT_ERROR = "DATABASE_CLIENT_ERROR"
    RESOURCE_ESTIMATION_ERROR = "RESOURCE_ESTIMATION_ERROR"
    INVALID_CONFIG_FORMAT = "INVALID_CONFIG_FORMAT"
    ENTITYSDK_API_FAILURE = "ENTITYSDK_API_FAILURE"


@dataclasses.dataclass(kw_only=True)
class ApiError(Exception):
    """API Error."""

    message: str
    error_code: ApiErrorCode
    http_status_code: HTTPStatus | int = HTTPStatus.BAD_REQUEST
    details: Any = None

    def __repr__(self) -> str:
        """Return the repr of the error."""
        return (
            f"{self.__class__.__name__}("
            f"message={self.message!r}, "
            f"error_code={self.error_code}, "
            f"http_status_code={self.http_status_code}, "
            f"details={self.details!r})"
        )

    def __str__(self) -> str:
        """Return the str representation."""
        return (
            f"message={self.message!r} "
            f"error_code={self.error_code} "
            f"http_status_code={self.http_status_code} "
            f"details={self.details!r}"
        )


def _as_details(message: str) -> list[dict[str, Any]]:
    """Put the message in the same details shape as a pydantic validation error."""
    return [{"type": "value_error", "loc": ["body"], "msg": message}]


def invalid_config_error(message: str) -> ApiError:
    """A request body that parsed but cannot be used."""
    return ApiError(
        message=message,
        error_code=ApiErrorCode.INVALID_REQUEST,
        http_status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
        details=_as_details(message),
    )


def internal_error(message: str) -> ApiError:
    """A server-side failure."""
    return ApiError(
        message=message,
        error_code=ApiErrorCode.INTERNAL_ERROR,
        http_status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
        details=_as_details(message),
    )


def file_system_http_error(error: OSError) -> HTTPException:
    """A file system failure while handling an upload; a full disk is a 507, not a generic 500."""
    if error.errno == errno.ENOSPC:
        return HTTPException(
            status_code=HTTPStatus.INSUFFICIENT_STORAGE,
            detail={
                "code": ApiErrorCode.INTERNAL_ERROR,
                "detail": "The server has no space left to check this file. Try again later.",
            },
        )
    return HTTPException(
        status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
        detail={"code": ApiErrorCode.INTERNAL_ERROR, "detail": f"Internal Server Error: {error!s}"},
    )
