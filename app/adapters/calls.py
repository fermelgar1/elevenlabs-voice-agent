"""Repositorios del registro de llamadas: en memoria (demos) y SQLite (persistente)."""

import asyncio
import json
import sqlite3
from datetime import datetime
from typing import Protocol

from app.adapters.sqlite import SQLiteDatabase, from_epoch, to_epoch
from app.models import CallRecord


class CallRepository(Protocol):
    async def add_if_absent(self, record: CallRecord) -> tuple[CallRecord, bool]:
        """Guarda la llamada si no existe. Devuelve (registro guardado, creado)."""
        ...

    async def get(self, conversation_id: str) -> CallRecord | None: ...
    async def list_recent(self, limit: int) -> list[CallRecord]:
        """Las últimas `limit` llamadas, de la más reciente a la más vieja."""
        ...

    async def purge_received_before(self, cutoff: datetime) -> int:
        """Borra los registros recibidos antes de `cutoff`. Devuelve cuántos."""
        ...


class InMemoryCallRepository:
    def __init__(self) -> None:
        self._records: dict[str, CallRecord] = {}
        self._lock = asyncio.Lock()

    async def add_if_absent(self, record: CallRecord) -> tuple[CallRecord, bool]:
        async with self._lock:
            if existing := self._records.get(record.conversation_id):
                return existing, False
            self._records[record.conversation_id] = record
            return record, True

    async def get(self, conversation_id: str) -> CallRecord | None:
        return self._records.get(conversation_id)

    async def list_recent(self, limit: int) -> list[CallRecord]:
        async with self._lock:
            # Más nueva primero; en empate gana la insertada después (igual que SQLite con rowid).
            newest_first = list(reversed(self._records.values()))
        return sorted(newest_first, key=lambda r: r.received_at, reverse=True)[:limit]

    async def purge_received_before(self, cutoff: datetime) -> int:
        async with self._lock:
            old = [k for k, r in self._records.items() if r.received_at < cutoff]
            for conversation_id in old:
                del self._records[conversation_id]
            return len(old)


_COLUMNS = (
    "conversation_id, agent_id, received_at, call_successful, summary, duration_secs,"
    " data_collection_json, call_reason, service, evaluation_json"
)


def _row_to_record(row: sqlite3.Row) -> CallRecord:
    return CallRecord(
        conversation_id=row["conversation_id"],
        agent_id=row["agent_id"],
        received_at=from_epoch(row["received_at"]),
        call_successful=row["call_successful"],
        summary=row["summary"],
        duration_secs=row["duration_secs"],
        data_collection=json.loads(row["data_collection_json"]),
        call_reason=row["call_reason"],
        service=row["service"],
        evaluation=json.loads(row["evaluation_json"]),
    )


class SQLiteCallRepository:
    """Idempotente por `conversation_id` (PRIMARY KEY + INSERT OR IGNORE): los
    reintentos de ElevenLabs traen el mismo payload y no duplican el registro."""

    def __init__(self, db: SQLiteDatabase) -> None:
        self._db = db

    def _get_sync(self, conn: sqlite3.Connection, conversation_id: str) -> CallRecord | None:
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM calls WHERE conversation_id = ?", (conversation_id,)
        ).fetchone()
        return _row_to_record(row) if row else None

    def _add_sync(self, r: CallRecord) -> tuple[CallRecord, bool]:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                f"INSERT OR IGNORE INTO calls ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    r.conversation_id, r.agent_id, to_epoch(r.received_at), r.call_successful,
                    r.summary, r.duration_secs, json.dumps(r.data_collection, ensure_ascii=False),
                    r.call_reason, r.service, json.dumps(r.evaluation, ensure_ascii=False),
                ),
            )  # fmt: skip
            if cursor.rowcount == 1:
                return r, True
            existing = self._get_sync(conn, r.conversation_id)
            assert existing is not None
            return existing, False

    async def add_if_absent(self, record: CallRecord) -> tuple[CallRecord, bool]:
        return await asyncio.to_thread(self._add_sync, record)

    def _get_one(self, conversation_id: str) -> CallRecord | None:
        with self._db.connect() as conn:
            return self._get_sync(conn, conversation_id)

    async def get(self, conversation_id: str) -> CallRecord | None:
        return await asyncio.to_thread(self._get_one, conversation_id)

    def _list_recent_sync(self, limit: int) -> list[CallRecord]:
        with self._db.connect() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM calls ORDER BY received_at DESC, rowid DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    async def list_recent(self, limit: int) -> list[CallRecord]:
        return await asyncio.to_thread(self._list_recent_sync, limit)

    def _purge_sync(self, cutoff: datetime) -> int:
        with self._db.transaction() as conn:
            return conn.execute("DELETE FROM calls WHERE received_at < ?", (to_epoch(cutoff),)).rowcount

    async def purge_received_before(self, cutoff: datetime) -> int:
        return await asyncio.to_thread(self._purge_sync, cutoff)
