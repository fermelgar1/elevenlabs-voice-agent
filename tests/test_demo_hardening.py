import asyncio
import logging
from datetime import UTC, datetime, timedelta

from app.deps import Container
from app.models import Appointment, CallRecord
from app.privacy import PhoneMaskFilter, mask_phone
from app.services.retention import purge_demo_data


def test_mask_phone_keeps_ids_and_last_digits() -> None:
    line = (
        'GET /tools/appointments?phone=%2B52%20348%20123%204567 "conv_8201k3" folio A1B2C3D4 +52 348-123-4567'
    )
    masked = mask_phone(line)
    assert "348" not in masked and "%2B52" not in masked
    assert "********67" in masked
    assert "conv_8201k3" in masked and "A1B2C3D4" in masked
    assert mask_phone("phone=5512345678 status 200") == "phone=********78 status 200"
    assert mask_phone("phone=%2B5215512345678") == "phone=********78"
    # Fechas, horas y números cortos quedan intactos.
    assert (
        mask_phone("date=2026-12-08&after=14:00 took 1234567 us")
        == "date=2026-12-08&after=14:00 took 1234567 us"
    )


def test_filter_masks_access_log_args() -> None:
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4:5", "GET", "/tools/appointments?phone=5512345678", "1.1", 200), None,
    )  # fmt: skip
    assert PhoneMaskFilter().filter(record)
    assert record.args is not None and len(record.args) == 5  # el AccessFormatter de uvicorn los lee
    assert "5512345678" not in record.getMessage() and "********78" in record.getMessage()


def _appointment(conversation_id: str) -> Appointment:
    start = datetime(2026, 12, 8, 16, 0, tzinfo=UTC)
    return Appointment(
        id=conversation_id.upper()[:8], patient_name="Ana", phone="3481234567", service_id="limpieza",
        start=start, end=start + timedelta(hours=1), conversation_id=conversation_id,
    )  # fmt: skip


def test_purge_removes_only_old_data(container: Container) -> None:
    repo, calls = container.appointments.repo, container.calls.repo
    asyncio.run(repo.create(_appointment("conv_old")))
    asyncio.run(calls.add_if_absent(CallRecord(conversation_id="conv_old", received_at=datetime.now(UTC))))
    assert asyncio.run(repo.count_by_conversation("conv_old")) == 1

    # Todo se creó "ahora": con 2 días de retención no se borra nada.
    assert asyncio.run(purge_demo_data(container, retention_days=2)) == (0, 0)
    # Tres días después, sí.
    later = datetime.now(UTC) + timedelta(days=3)
    assert asyncio.run(purge_demo_data(container, retention_days=2, now=later)) == (1, 1)
    assert asyncio.run(repo.count_by_conversation("conv_old")) == 0
    assert asyncio.run(calls.get("conv_old")) is None
