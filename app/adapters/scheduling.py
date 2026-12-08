"""Repositorios de citas: en memoria (demos) y SQLite (persistente)."""

import asyncio
import sqlite3
from datetime import UTC, datetime
from typing import Protocol
from uuid import uuid4

from app.adapters.sqlite import SQLiteDatabase, from_epoch, to_epoch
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
    async def count_by_conversation(self, conversation_id: str) -> int: ...
    async def purge_created_before(self, cutoff: datetime) -> int:
        """Borra las citas (de cualquier estado) creadas antes de `cutoff`. Devuelve cuántas."""
        ...


class InMemorySchedulingRepository:
    """Sin persistencia. El lock evita doble reserva del mismo horario."""

    def __init__(self) -> None:
        self._items: dict[str, Appointment] = {}
        self._created: dict[str, datetime] = {}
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
            self._created[appointment.id] = datetime.now(UTC)
            return appointment

    async def update(self, appointment: Appointment) -> Appointment:
        async with self._lock:
            self._items[appointment.id] = appointment
            return appointment

    async def count_by_conversation(self, conversation_id: str) -> int:
        return sum(1 for a in self._active() if a.conversation_id == conversation_id)

    async def purge_created_before(self, cutoff: datetime) -> int:
        async with self._lock:
            old = [i for i, created in self._created.items() if created < cutoff]
            for appointment_id in old:
                del self._items[appointment_id], self._created[appointment_id]
            return len(old)


# --- SQLite --------------------------------------------------------------------

_COLUMNS = "id, patient_name, phone, service_id, start_ts, end_ts, notes, status, conversation_id"


def _row_to_appointment(row: sqlite3.Row) -> Appointment:
    return Appointment(
        id=row["id"],
        patient_name=row["patient_name"],
        phone=row["phone"],
        service_id=row["service_id"],
        start=from_epoch(row["start_ts"]),
        end=from_epoch(row["end_ts"]),
        notes=row["notes"],
        status=AppointmentStatus(row["status"]),
        conversation_id=row["conversation_id"],
    )


class SQLiteSchedulingRepository:
    """Citas en SQLite. La verificación de traslape y el INSERT van en la misma
    transacción `BEGIN IMMEDIATE`: no hay doble reserva aunque haya varios workers."""

    def __init__(self, db: SQLiteDatabase) -> None:
        self._db = db

    def _query(self, sql: str, params: tuple[object, ...]) -> list[Appointment]:
        with self._db.connect() as conn:
            return [_row_to_appointment(r) for r in conn.execute(sql, params).fetchall()]

    async def list_between(self, start: datetime, end: datetime) -> list[Appointment]:
        sql = (
            f"SELECT {_COLUMNS} FROM appointments "
            "WHERE status = 'booked' AND start_ts < ? AND end_ts > ? ORDER BY start_ts"
        )
        return await asyncio.to_thread(self._query, sql, (to_epoch(end), to_epoch(start)))

    async def find_by_phone(self, phone: str, since: datetime) -> list[Appointment]:
        sql = (
            f"SELECT {_COLUMNS} FROM appointments "
            "WHERE status = 'booked' AND phone = ? AND end_ts > ? ORDER BY start_ts"
        )
        return await asyncio.to_thread(self._query, sql, (phone, to_epoch(since)))

    async def get(self, appointment_id: str) -> Appointment | None:
        sql = f"SELECT {_COLUMNS} FROM appointments WHERE id = ?"
        rows = await asyncio.to_thread(self._query, sql, (appointment_id.strip().upper(),))
        return rows[0] if rows else None

    def _create_sync(self, a: Appointment) -> Appointment:
        now = to_epoch(datetime.now(UTC))
        with self._db.transaction() as conn:
            overlap = conn.execute(
                "SELECT 1 FROM appointments WHERE status = 'booked' AND start_ts < ? AND end_ts > ? LIMIT 1",
                (to_epoch(a.end), to_epoch(a.start)),
            ).fetchone()
            if overlap:
                raise ConflictError(SLOT_TAKEN, code="slot_taken")
            conn.execute(
                f"INSERT INTO appointments ({_COLUMNS}, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    a.id, a.patient_name, a.phone, a.service_id, to_epoch(a.start), to_epoch(a.end),
                    a.notes, a.status.value, a.conversation_id, now, now,
                ),
            )  # fmt: skip
        return a

    async def create(self, appointment: Appointment) -> Appointment:
        return await asyncio.to_thread(self._create_sync, appointment)

    def _update_sync(self, a: Appointment) -> Appointment:
        with self._db.connect() as conn:
            conn.execute(
                "UPDATE appointments SET patient_name = ?, phone = ?, service_id = ?, start_ts = ?, "
                "end_ts = ?, notes = ?, status = ?, conversation_id = ?, updated_at = ? WHERE id = ?",
                (
                    a.patient_name, a.phone, a.service_id, to_epoch(a.start), to_epoch(a.end),
                    a.notes, a.status.value, a.conversation_id, to_epoch(datetime.now(UTC)), a.id,
                ),
            )  # fmt: skip
        return a

    async def update(self, appointment: Appointment) -> Appointment:
        return await asyncio.to_thread(self._update_sync, appointment)

    def _scalar(self, sql: str, params: tuple[object, ...]) -> int:
        with self._db.connect() as conn:
            return int(conn.execute(sql, params).fetchone()[0])

    async def count_by_conversation(self, conversation_id: str) -> int:
        sql = "SELECT COUNT(*) FROM appointments WHERE status = 'booked' AND conversation_id = ?"
        return await asyncio.to_thread(self._scalar, sql, (conversation_id,))

    def _purge_sync(self, cutoff: datetime) -> int:
        with self._db.transaction() as conn:
            return conn.execute("DELETE FROM appointments WHERE created_at < ?", (to_epoch(cutoff),)).rowcount

    async def purge_created_before(self, cutoff: datetime) -> int:
        return await asyncio.to_thread(self._purge_sync, cutoff)
