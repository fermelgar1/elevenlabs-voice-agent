"""Repositorios de citas: en memoria (tests/demo) y SQLite (persistente)."""

import asyncio
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from app.errors import ConflictError
from app.models import Appointment, AppointmentStatus

SLOT_TAKEN = "Ese horario se acaba de ocupar. Te propongo otro."


def new_appointment_id() -> str:
    """Folio corto para dictarlo por teléfono."""
    return uuid4().hex[:8].upper()


class SchedulingRepository(Protocol):
    async def list_between(self, start: datetime, end: datetime) -> list[Appointment]: ...
    async def find_by_phone(self, phone: str, since: datetime) -> list[Appointment]: ...
    async def get(self, appointment_id: str) -> Appointment | None: ...
    async def create(self, appointment: Appointment) -> Appointment: ...
    async def update(self, appointment: Appointment) -> Appointment: ...


class InMemorySchedulingRepository:
    """Sin persistencia. El lock evita doble reserva del mismo horario."""

    def __init__(self) -> None:
        self._items: dict[str, Appointment] = {}
        self._lock = asyncio.Lock()

    def _active(self) -> list[Appointment]:
        return [a for a in self._items.values() if a.status is AppointmentStatus.BOOKED]

    async def list_between(self, start: datetime, end: datetime) -> list[Appointment]:
        return [a for a in self._active() if a.start < end and a.end > start]

    async def find_by_phone(self, phone: str, since: datetime) -> list[Appointment]:
        found = [a for a in self._active() if a.phone == phone and a.end > since]
        return sorted(found, key=lambda a: a.start)

    async def get(self, appointment_id: str) -> Appointment | None:
        return self._items.get(appointment_id.strip().upper())

    async def create(self, appointment: Appointment) -> Appointment:
        async with self._lock:
            if await self.list_between(appointment.start, appointment.end):
                raise ConflictError(SLOT_TAKEN, code="slot_taken")
            self._items[appointment.id] = appointment
            return appointment

    async def update(self, appointment: Appointment) -> Appointment:
        async with self._lock:
            self._items[appointment.id] = appointment
            return appointment


# --- SQLite --------------------------------------------------------------------

# Migraciones en orden; `PRAGMA user_version` guarda cuántas se aplicaron.
MIGRATIONS: list[str] = [
    """
    CREATE TABLE appointments (
        id              TEXT PRIMARY KEY,
        patient_name    TEXT NOT NULL,
        phone           TEXT NOT NULL,
        service_id      TEXT NOT NULL,
        start_ts        INTEGER NOT NULL,  -- epoch UTC (segundos)
        end_ts          INTEGER NOT NULL,
        notes           TEXT,
        status          TEXT NOT NULL CHECK (status IN ('booked', 'cancelled')),
        conversation_id TEXT,
        created_at      INTEGER NOT NULL,
        updated_at      INTEGER NOT NULL
    );
    CREATE INDEX idx_appointments_phone ON appointments (phone, end_ts) WHERE status = 'booked';
    CREATE INDEX idx_appointments_time ON appointments (start_ts, end_ts) WHERE status = 'booked';
    """,
]

_COLUMNS = "id, patient_name, phone, service_id, start_ts, end_ts, notes, status, conversation_id"


def _ts(dt: datetime) -> int:
    if dt.tzinfo is None:
        raise ValueError("se requieren datetimes con zona horaria")
    return int(dt.timestamp())


def _row_to_appointment(row: sqlite3.Row) -> Appointment:
    return Appointment(
        id=row["id"],
        patient_name=row["patient_name"],
        phone=row["phone"],
        service_id=row["service_id"],
        start=datetime.fromtimestamp(row["start_ts"], UTC),
        end=datetime.fromtimestamp(row["end_ts"], UTC),
        notes=row["notes"],
        status=AppointmentStatus(row["status"]),
        conversation_id=row["conversation_id"],
    )


class SQLiteSchedulingRepository:
    """Persistencia en un archivo SQLite (stdlib, sin dependencias).

    - Las consultas corren en un hilo (`asyncio.to_thread`) para no bloquear el event loop.
    - La reserva verifica traslapes e inserta dentro de `BEGIN IMMEDIATE`: SQLite
      serializa a los escritores, así que no hay doble reserva aunque haya varios
      workers o procesos usando el mismo archivo.
    - WAL + busy_timeout: lecturas concurrentes y espera corta en vez de "database is locked".
    """

    def __init__(self, path: Path | str, busy_timeout_ms: int = 5000) -> None:
        if str(path) == ":memory:":
            # Cada operación abre su propia conexión: ":memory:" perdería los datos.
            raise ValueError("usa InMemorySchedulingRepository en lugar de SQLite ':memory:'")
        self._path = str(path)
        self._busy_timeout_ms = busy_timeout_ms
        Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._migrate()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._path, isolation_level=None, timeout=self._busy_timeout_ms / 1000)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
            conn.execute("PRAGMA journal_mode = WAL")
            yield conn
        finally:
            conn.close()

    def _migrate(self) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
                    for statement in filter(str.strip, sql.split(";")):
                        conn.execute(statement)
                    conn.execute(f"PRAGMA user_version = {i}")
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def _query(self, sql: str, params: tuple[object, ...]) -> list[Appointment]:
        with self._connect() as conn:
            return [_row_to_appointment(r) for r in conn.execute(sql, params).fetchall()]

    async def list_between(self, start: datetime, end: datetime) -> list[Appointment]:
        sql = (
            f"SELECT {_COLUMNS} FROM appointments "
            "WHERE status = 'booked' AND start_ts < ? AND end_ts > ? ORDER BY start_ts"
        )
        return await asyncio.to_thread(self._query, sql, (_ts(end), _ts(start)))

    async def find_by_phone(self, phone: str, since: datetime) -> list[Appointment]:
        sql = (
            f"SELECT {_COLUMNS} FROM appointments "
            "WHERE status = 'booked' AND phone = ? AND end_ts > ? ORDER BY start_ts"
        )
        return await asyncio.to_thread(self._query, sql, (phone, _ts(since)))

    async def get(self, appointment_id: str) -> Appointment | None:
        sql = f"SELECT {_COLUMNS} FROM appointments WHERE id = ?"
        rows = await asyncio.to_thread(self._query, sql, (appointment_id.strip().upper(),))
        return rows[0] if rows else None

    def _create_sync(self, a: Appointment) -> Appointment:
        now = int(datetime.now(UTC).timestamp())
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                overlap = conn.execute(
                    "SELECT 1 FROM appointments "
                    "WHERE status = 'booked' AND start_ts < ? AND end_ts > ? LIMIT 1",
                    (_ts(a.end), _ts(a.start)),
                ).fetchone()
                if overlap:
                    raise ConflictError(SLOT_TAKEN, code="slot_taken")
                conn.execute(
                    f"INSERT INTO appointments ({_COLUMNS}, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        a.id, a.patient_name, a.phone, a.service_id, _ts(a.start), _ts(a.end),
                        a.notes, a.status.value, a.conversation_id, now, now,
                    ),
                )  # fmt: skip
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return a

    async def create(self, appointment: Appointment) -> Appointment:
        return await asyncio.to_thread(self._create_sync, appointment)

    def _update_sync(self, a: Appointment) -> Appointment:
        now = int(datetime.now(UTC).timestamp())
        with self._connect() as conn:
            conn.execute(
                "UPDATE appointments SET patient_name = ?, phone = ?, service_id = ?, start_ts = ?, "
                "end_ts = ?, notes = ?, status = ?, conversation_id = ?, updated_at = ? WHERE id = ?",
                (
                    a.patient_name, a.phone, a.service_id, _ts(a.start), _ts(a.end),
                    a.notes, a.status.value, a.conversation_id, now, a.id,
                ),
            )  # fmt: skip
        return a

    async def update(self, appointment: Appointment) -> Appointment:
        return await asyncio.to_thread(self._update_sync, appointment)
