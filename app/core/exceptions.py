"""Unified domain and HTTP exception definitions."""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.logging import get_logger

logger = get_logger(__name__)


class AppError(Exception):
    """Base application error carrying stable error code and HTTP status."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "APP_ERROR",
        status_code: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.details = details or {}


class ValidationError(AppError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            message,
            code="VALIDATION_ERROR",
            status_code=400,
            details=details,
        )


class AuthenticationError(AppError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            message,
            code="AUTHENTICATION_ERROR",
            status_code=401,
            details=details,
        )


class PermissionDeniedError(AppError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            message,
            code="PERMISSION_DENIED",
            status_code=403,
            details=details,
        )


class NotFoundError(AppError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            message,
            code="NOT_FOUND",
            status_code=404,
            details=details,
        )


class ConflictError(AppError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            message,
            code="CONFLICT",
            status_code=409,
            details=details,
        )


class IdempotencyConflictError(ConflictError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        AppError.__init__(
            self,
            message,
            code="IDEMPOTENCY_CONFLICT",
            status_code=409,
            details=details,
        )


class InsufficientBalanceError(AppError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            message,
            code="INSUFFICIENT_BALANCE",
            status_code=400,
            details=details,
        )


class AccountFrozenError(AppError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            message,
            code="ACCOUNT_FROZEN",
            status_code=403,
            details=details,
        )


class InvalidStateTransitionError(ConflictError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        AppError.__init__(
            self,
            message,
            code="INVALID_STATE_TRANSITION",
            status_code=409,
            details=details,
        )


class ConfigurationError(AppError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            message,
            code="CONFIGURATION_ERROR",
            status_code=500,
            details=details,
        )


def register_exception_handlers(app: FastAPI) -> None:
    """Register unified JSON exception handlers on the FastAPI app."""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        logger.warning(
            "app_error",
            code=exc.code,
            status_code=exc.status_code,
            path=request.url.path,
            message=exc.message,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "details": exc.details,
                }
            },
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unexpected_error", path=request.url.path)
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "INTERNAL_SERVER_ERROR",
                    "message": "Internal server error",
                    "details": {},
                }
            },
        )
