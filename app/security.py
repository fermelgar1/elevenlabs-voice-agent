"""Autenticación de las llamadas que llegan desde ElevenLabs."""

import hashlib
import hmac
import secrets
import time
from typing import Annotated

from fastapi import Depends, Header

from app.config import Settings, get_settings
from app.errors import UnauthorizedError


def _check_bearer(authorization: str | None, expected: str) -> None:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(token.encode(), expected.encode()):
        raise UnauthorizedError("Credenciales inválidas.")


def require_tool_token(
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """Server tools: `Authorization: Bearer <TOOL_API_TOKEN>`. Sin token configurado, se rechaza todo."""
    expected = settings.tool_api_token.get_secret_value()
    if not expected:
        raise UnauthorizedError("TOOL_API_TOKEN no está configurado.", code="not_configured")
    _check_bearer(authorization, expected)


def require_init_token(
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    expected = settings.init_webhook_token.get_secret_value()
    if expected:
        _check_bearer(authorization, expected)


def sign_payload(raw_body: bytes, secret: str, timestamp: int | None = None) -> str:
    """Genera un header `ElevenLabs-Signature` (útil en tests y para pruebas locales)."""
    ts = str(timestamp if timestamp is not None else int(time.time()))
    digest = hmac.new(secret.encode(), f"{ts}.".encode() + raw_body, hashlib.sha256).hexdigest()
    return f"t={ts},v0={digest}"


def verify_signature(raw_body: bytes, header: str | None, secret: str, tolerance_secs: int) -> None:
    """Valida `ElevenLabs-Signature: t=<unix>,v0=<hex hmac-sha256(secret, "<t>.<body>")>`.

    Mismo esquema que `construct_event` del SDK oficial, pero también rechaza
    timestamps en el futuro y compara en tiempo constante.
    """
    if not secret:
        raise UnauthorizedError("ELEVENLABS_WEBHOOK_SECRET no está configurado.", code="not_configured")
    if not header:
        raise UnauthorizedError("Falta la firma del webhook.", code="missing_signature")

    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    ts, received = parts.get("t", ""), parts.get("v0", "")
    if not ts.isdigit() or not received:
        raise UnauthorizedError("Firma con formato inválido.", code="invalid_signature")
    if abs(time.time() - int(ts)) > tolerance_secs:
        raise UnauthorizedError("Firma fuera de la ventana de tiempo.", code="stale_signature")

    expected = sign_payload(raw_body, secret, int(ts)).split("v0=", 1)[1]
    if not hmac.compare_digest(expected, received):
        raise UnauthorizedError("Firma inválida.", code="invalid_signature")
