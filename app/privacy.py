"""Logs sin datos personales: enmascara teléfonos antes de escribir cualquier línea.

El access log de uvicorn incluye la query string (`GET /tools/appointments?phone=...`),
así que el filtro va en ese logger y en los handlers raíz de la app.
"""

import logging
import re

# 10+ dígitos (con `+`, espacios o guiones, también URL-encoded como `%2B` y `%20`), sin
# pegarse a letras: no toca ids como `conv_8201k…` ni fechas como `2026-12-08`.
_PHONE = re.compile(r"(?<![\w+%])(?:\+|%2B)?\d(?:(?:[\s-]|%20)?\d){9,}(?!\w)", re.IGNORECASE)


def mask_phone(text: str) -> str:
    """'5512345678' → '********78'."""
    return _PHONE.sub(
        lambda m: "*" * 8 + re.sub(r"%2B|%20|\D", "", m.group(), flags=re.IGNORECASE)[-2:], text
    )


def _mask_value(value: object) -> object:
    return mask_phone(value) if isinstance(value, str) else value


class PhoneMaskFilter(logging.Filter):
    """Enmascara el mensaje y cada argumento por separado: el formatter de acceso de
    uvicorn lee `record.args` como tupla, así que no se puede colapsar en `msg`."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = mask_phone(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_mask_value(a) for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: _mask_value(v) for k, v in record.args.items()}
        return True


def install_phone_masking() -> None:
    phone_filter = PhoneMaskFilter()
    for name in ("uvicorn.access", "uvicorn.error"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, PhoneMaskFilter) for f in logger.filters):
            logger.addFilter(phone_filter)
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, PhoneMaskFilter) for f in handler.filters):
            handler.addFilter(phone_filter)
