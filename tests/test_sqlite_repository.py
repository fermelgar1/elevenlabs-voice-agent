import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.adapters.calls import SQLiteCallRepository
from app.adapters.scheduling import SQLiteSchedulingRepository, new_appointment_id
from app.adapters.sqlite import MIGRATIONS, SQLiteDatabase
from app.errors import ConflictError
from app.models import Appointment, AppointmentStatus, CallRecord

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
    created = asyncio.run(SQLiteSchedulingRepository(SQLiteDatabase(db)).create(appt()))

    # Nueva instancia (= reinicio del servidor) sobre el mismo archivo.
    loaded = asyncio.run(SQLiteSchedulingRepository(SQLiteDatabase(db)).get(created.id.lower()))
    assert loaded == created
    assert loaded is not None and loaded.start == START and loaded.notes == "sensibilidad"


def test_migrations_are_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "a.db"
    SQLiteDatabase(db)
    SQLiteDatabase(db)
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)


def test_overlap_and_cancel(tmp_path: Path) -> None:
    repo = SQLiteSchedulingRepository(SQLiteDatabase(tmp_path / "a.db"))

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
    repos = [SQLiteSchedulingRepository(SQLiteDatabase(db)) for _ in range(2)]

    async def race() -> list[Appointment | BaseException]:
        tasks = [repos[i % 2].create(appt(phone=f"34800000{i:02d}")) for i in range(10)]
        return await asyncio.gather(*tasks, return_exceptions=True)

    results = asyncio.run(race())
    assert sum(isinstance(r, Appointment) for r in results) == 1
    assert all(isinstance(r, ConflictError) for r in results if not isinstance(r, Appointment))


def test_rejects_memory_path_and_naive_datetimes(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        SQLiteDatabase(":memory:")
    repo = SQLiteSchedulingRepository(SQLiteDatabase(tmp_path / "a.db"))
    with pytest.raises(ValueError):
        asyncio.run(repo.list_between(datetime(2026, 12, 8), datetime(2026, 12, 9)))


def call(conversation_id: str = "conv_abc", summary: str = "Agendó limpieza.") -> CallRecord:
    return CallRecord(
        conversation_id=conversation_id,
        agent_id="agent_1",
        received_at=START,
        call_successful="success",
        summary=summary,
        duration_secs=74.5,
        data_collection={"motivo_llamada": {"value": "agendar", "rationale": "lo pidió"}},
        call_reason="agendar",
        service="limpieza",
        evaluation={"solicitud_resuelta": {"result": "success", "rationale": "Se agendó."}},
    )


def test_calls_persist_and_are_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "a.db"
    repo = SQLiteCallRepository(SQLiteDatabase(db))

    stored, created = asyncio.run(repo.add_if_absent(call()))
    assert created and stored == call()
    # Reintento de ElevenLabs: conserva el primer registro.
    again, created = asyncio.run(repo.add_if_absent(call(summary="otro")))
    assert not created and again.summary == "Agendó limpieza."

    reloaded = asyncio.run(SQLiteCallRepository(SQLiteDatabase(db)).get("conv_abc"))
    assert reloaded == call()
    assert asyncio.run(repo.get("missing")) is None


def test_upgrade_from_v1_keeps_appointments(tmp_path: Path) -> None:
    """Una base creada antes de la tabla `calls` se migra sin perder citas."""
    db = tmp_path / "a.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(MIGRATIONS[0] + "PRAGMA user_version = 1;")
        conn.execute(
            "INSERT INTO appointments VALUES "
            "('OLD00001', 'Ana', '3481234567', 'limpieza', ?, ?, NULL, 'booked', NULL, 0, 0)",
            (int(START.timestamp()), int(START.timestamp()) + 3600),
        )
    database = SQLiteDatabase(db)
    assert asyncio.run(SQLiteSchedulingRepository(database).get("OLD00001")) is not None
    asyncio.run(SQLiteCallRepository(database).add_if_absent(call()))
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)


def test_migration_3_indexes_and_purge_by_created_at(tmp_path: Path) -> None:
    db = tmp_path / "a.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(MIGRATIONS[0] + MIGRATIONS[1] + "PRAGMA user_version = 2;")
        # Cita vieja (created_at = 0) que la purga debe borrar.
        conn.execute(
            "INSERT INTO appointments VALUES "
            "('OLD00001', 'Ana', '3481234567', 'limpieza', ?, ?, NULL, 'booked', 'conv_1', 0, 0)",
            (int(START.timestamp()), int(START.timestamp()) + 3600),
        )
    repo = SQLiteSchedulingRepository(SQLiteDatabase(db))
    fresh = asyncio.run(repo.create(appt(START + timedelta(days=1))))
    with sqlite3.connect(db) as conn:
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {"idx_appointments_conversation", "idx_appointments_created"} <= indexes

    assert asyncio.run(repo.count_by_conversation("conv_1")) == 2
    assert asyncio.run(repo.purge_created_before(datetime(2020, 1, 1, tzinfo=UTC))) == 1
    assert asyncio.run(repo.get("OLD00001")) is None
    assert asyncio.run(repo.get(fresh.id)) == fresh


def test_migration_4_adds_call_columns_and_lists_recent(tmp_path: Path) -> None:
    """Una base en v3 con llamadas viejas se migra; las columnas nuevas quedan vacías."""
    db = tmp_path / "a.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(MIGRATIONS[0] + MIGRATIONS[1] + MIGRATIONS[2] + "PRAGMA user_version = 3;")
        conn.execute(
            "INSERT INTO calls (conversation_id, received_at, summary) VALUES ('conv_old', ?, 'vieja')",
            (int(START.timestamp()) - 60,),
        )
    repo = SQLiteCallRepository(SQLiteDatabase(db))
    old = asyncio.run(repo.get("conv_old"))
    assert old is not None and (old.call_reason, old.service, old.evaluation) == (None, None, {})

    asyncio.run(repo.add_if_absent(call()))
    recent = asyncio.run(repo.list_recent(5))
    assert [r.conversation_id for r in recent] == ["conv_abc", "conv_old"]
    assert recent[0] == call()
    assert [r.conversation_id for r in asyncio.run(repo.list_recent(1))] == ["conv_abc"]


def test_recent_calls_script(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.recent_calls import main

    db = tmp_path / "a.db"
    assert main(["--db", str(db)]) == 1
    # Base vieja: no la migra (solo lectura) y avisa.
    with sqlite3.connect(db) as conn:
        conn.executescript(MIGRATIONS[0] + "PRAGMA user_version = 1;")
    assert main(["--db", str(db)]) == 1
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    db.unlink()
    asyncio.run(SQLiteCallRepository(SQLiteDatabase(db)).add_if_absent(call()))
    assert main(["--db", str(db), "-n", "3"]) == 0
    out = capsys.readouterr().out
    assert "motivo: agendar · servicio: limpieza · evaluación: solicitud_resuelta=success" in out
    assert "Agendó limpieza." in out
