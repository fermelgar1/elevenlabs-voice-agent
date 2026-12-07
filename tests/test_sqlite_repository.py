import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.adapters.scheduling import MIGRATIONS, SQLiteSchedulingRepository, new_appointment_id
from app.errors import ConflictError
from app.models import Appointment, AppointmentStatus

START = datetime(2026, 12, 8, 16, 0, tzinfo=UTC)


def appt(start: datetime = START, phone: str = "3481234567", minutes: int = 60) -> Appointment:
    return Appointment(
        id=new_appointment_id(),
        patient_name="Ana López",
        phone=phone,
        service_id="limpieza",
        start=start,
        end=start + timedelta(minutes=minutes),
        notes="sensibilidad",
        conversation_id="conv_1",
    )


def test_persists_across_instances(tmp_path: Path) -> None:
    db = tmp_path / "a.db"
    created = asyncio.run(SQLiteSchedulingRepository(db).create(appt()))

    # Nueva instancia (= reinicio del servidor) sobre el mismo archivo.
    loaded = asyncio.run(SQLiteSchedulingRepository(db).get(created.id.lower()))
    assert loaded == created
    assert loaded is not None and loaded.start == START and loaded.notes == "sensibilidad"


def test_migrations_are_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "a.db"
    SQLiteSchedulingRepository(db)
    SQLiteSchedulingRepository(db)
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)


def test_overlap_and_cancel(tmp_path: Path) -> None:
    repo = SQLiteSchedulingRepository(tmp_path / "a.db")

    async def scenario() -> None:
        first = await repo.create(appt())
        with pytest.raises(ConflictError):
            await repo.create(appt(START + timedelta(minutes=30), phone="3480000000"))
        # Contiguo (empieza cuando termina el otro): permitido.
        await repo.create(appt(START + timedelta(minutes=60), phone="3480000000"))

        assert len(await repo.list_between(START, START + timedelta(hours=2))) == 2
        assert [a.id for a in await repo.find_by_phone("3481234567", since=START)] == [first.id]

        await repo.update(first.model_copy(update={"status": AppointmentStatus.CANCELLED}))
        assert await repo.find_by_phone("3481234567", since=START) == []
        stored = await repo.get(first.id)
        assert stored is not None and stored.status is AppointmentStatus.CANCELLED
        # El horario cancelado queda libre.
        await repo.create(appt(START + timedelta(minutes=15), phone="3489999999", minutes=30))

    asyncio.run(scenario())


def test_concurrent_bookings_from_two_processes_never_double_book(tmp_path: Path) -> None:
    """Dos instancias sobre el mismo archivo simulan dos workers: solo una reserva gana."""
    db = tmp_path / "a.db"
    repos = [SQLiteSchedulingRepository(db) for _ in range(2)]

    async def race() -> list[Appointment | BaseException]:
        tasks = [repos[i % 2].create(appt(phone=f"34800000{i:02d}")) for i in range(10)]
        return await asyncio.gather(*tasks, return_exceptions=True)

    results = asyncio.run(race())
    assert sum(isinstance(r, Appointment) for r in results) == 1
    assert all(isinstance(r, ConflictError) for r in results if not isinstance(r, Appointment))


def test_rejects_memory_path_and_naive_datetimes(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        SQLiteSchedulingRepository(":memory:")
    repo = SQLiteSchedulingRepository(tmp_path / "a.db")
    with pytest.raises(ValueError):
        asyncio.run(repo.list_between(datetime(2026, 12, 8), datetime(2026, 12, 9)))
