"""Errores de dominio con un cuerpo JSON estable.

Todas las respuestas de error tienen la forma
`{"ok": false, "error": {"code", "message", "retryable"}}`. El `message` está
redactado para que el LLM del agente pueda decírselo al paciente tal cual.
"""

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)


class AppError(Exception):
    status_code = 400
    code = "bad_request"
    retryable = False

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code:
            self.code = code


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"


class ConflictError(AppError):
    status_code = 409
    code = "conflict"


class UnauthorizedError(AppError):
    status_code = 401
    code = "unauthorized"


class ExternalServiceError(AppError):
    """Falla (o timeout) de un sistema externo tras agotar reintentos."""

    status_code = 503
    code = "external_service_unavailable"
    retryable = True


def error_body(code: str, message: str, retryable: bool = False) -> dict[str, object]:
    return {"ok": False, "error": {"code": code, "message": message, "retryable": retryable}}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(error_body(exc.code, exc.message, exc.retryable), status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        fields = ", ".join(".".join(str(p) for p in e["loc"] if p != "body") for e in exc.errors())
        return JSONResponse(
            error_body("invalid_input", f"Faltan datos o no son válidos: {fields}."), status_code=422
        )

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error", exc_info=exc)
        return JSONResponse(
            error_body("internal_error", "Tuve un problema técnico. Intenta de nuevo en un momento.", True),
            status_code=500,
        )
