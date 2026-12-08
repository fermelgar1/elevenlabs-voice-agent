"""Datos efímeros de la demo pública: borra citas y llamadas viejas para que no se
acumulen teléfonos ni resúmenes de llamadas."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from app.deps import Container

logger = logging.getLogger(__name__)


async def purge_demo_data(
    container: Container, retention_days: int, now: datetime | None = None
) -> tuple[int, int]:
    """Borra lo creado hace más de `retention_days`. Devuelve (citas, llamadas) borradas."""
    cutoff = (now or datetime.now(UTC)) - timedelta(days=retention_days)
    appointments = await container.appointments.repo.purge_created_before(cutoff)
    calls = await container.calls.repo.purge_received_before(cutoff)
    if appointments or calls:
        logger.info(
            "demo purge: %d citas y %d llamadas anteriores a %s", appointments, calls, cutoff.isoformat()
        )
    return appointments, calls


async def purge_forever(container: Container, retention_days: int, interval_secs: float) -> None:
    """Corre al arrancar y luego cada `interval_secs`; un error no detiene el ciclo."""
    while True:
        try:
            await purge_demo_data(container, retention_days)
        except Exception:
            logger.exception("demo purge failed")
        await asyncio.sleep(interval_secs)
