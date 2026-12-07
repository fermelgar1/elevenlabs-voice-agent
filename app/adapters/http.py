"""Cliente HTTP resiliente para adaptadores que hablan con APIs externas.

- Timeout corto por intento: el agente está en una llamada de voz en vivo y no
  puede quedarse callado esperando.
- Reintentos con backoff exponencial + jitter solo para fallas transitorias
  (timeouts, errores de conexión, 429 y 5xx). Los 4xx restantes no se reintentan.
- Cualquier falla final se convierte en `ExternalServiceError` (503, retryable),
  que el agente traduce en un mensaje amable.
"""

import asyncio
import logging
import random
from typing import Any

import httpx

from app.errors import ExternalServiceError

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class ResilientClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout_secs: float,
        max_retries: int,
        headers: dict[str, str] | None = None,
        backoff_base_secs: float = 0.2,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url, timeout=timeout_secs, headers=headers, transport=transport
        )
        self._max_retries = max_retries
        self._backoff = backoff_base_secs

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        last_error = "unknown"
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._client.request(method, url, **kwargs)
                if response.status_code not in RETRYABLE_STATUS:
                    response.raise_for_status()
                    return response
                last_error = f"HTTP {response.status_code}"
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = type(exc).__name__
            except httpx.HTTPStatusError as exc:
                # 4xx no transitorio: no tiene caso reintentar.
                raise ExternalServiceError(
                    "El sistema de la clínica rechazó la solicitud.", code="external_rejected"
                ) from exc

            if attempt < self._max_retries:
                delay = self._backoff * 2**attempt * (1 + random.random() * 0.1)
                logger.warning(
                    "%s %s failed (%s); retry %d in %.2fs", method, url, last_error, attempt + 1, delay
                )
                await asyncio.sleep(delay)

        logger.error("%s %s failed after %d attempts: %s", method, url, self._max_retries + 1, last_error)
        raise ExternalServiceError("El sistema de la clínica no responde en este momento.")

    async def aclose(self) -> None:
        await self._client.aclose()
