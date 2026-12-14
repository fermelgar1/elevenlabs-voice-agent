"""Base de datos SQLite compartida por los repositorios (stdlib, sin dependencias).

- Una conexión por operación; las llamadas async la usan vía `asyncio.to_thread`.
- WAL + busy_timeout: lecturas concurrentes y espera corta en vez de "database is locked".
- `transaction()` abre `BEGIN IMMEDIATE`: SQLite serializa a los escritores, lo que
  hace atómicos los "verificar y luego insertar" aun con varios procesos.
- Migraciones en orden; `PRAGMA user_version` guarda cuántas se aplicaron.
  Solo se agregan al final, nunca se editan las ya publicadas.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

MIGRATIONS: list[str] = [
    # 1 — citas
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
    # 2 — llamadas terminadas (post-call webhooks)
    """
    CREATE TABLE calls (
        conversation_id      TEXT PRIMARY KEY,
        agent_id             TEXT,
        received_at          INTEGER NOT NULL,  -- epoch UTC (segundos)
        call_successful      TEXT,
        summary              TEXT,
        duration_secs        REAL,
        data_collection_json TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX idx_calls_received ON calls (received_at);
    """,
    # 3 — demo pública: límite de citas por conversación y purga de datos viejos
    """
    CREATE INDEX idx_appointments_conversation ON appointments (conversation_id) WHERE status = 'booked';
    CREATE INDEX idx_appointments_created ON appointments (created_at);
    """,
    # 4 — post-call: motivo y servicio (data collection) y resultado de la evaluación
    """
    ALTER TABLE calls ADD COLUMN call_reason TEXT;
    ALTER TABLE calls ADD COLUMN service TEXT;
    ALTER TABLE calls ADD COLUMN evaluation_json TEXT NOT NULL DEFAULT '{}';
    """,
]


def to_epoch(dt: datetime) -> int:
    if dt.tzinfo is None:
        raise ValueError("se requieren datetimes con zona horaria")
    return int(dt.timestamp())


def from_epoch(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, UTC)


class SQLiteDatabase:
    def __init__(self, path: Path | str, busy_timeout_ms: int = 5000, read_only: bool = False) -> None:
        """`read_only=True` (scripts de inspección): no crea ni migra nada y exige el esquema actual."""
        if str(path) == ":memory:":
            # Cada operación abre su propia conexión: ":memory:" perdería los datos.
            raise ValueError("usa los repositorios en memoria en lugar de SQLite ':memory:'")
        self.path = Path(path)
        self._busy_timeout_ms = busy_timeout_ms
        self._read_only = read_only
        if read_only:
            self._check_version()
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._migrate()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        timeout = self._busy_timeout_ms / 1000
        if self._read_only:
            uri = f"{self.path.resolve().as_uri()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=timeout)
        else:
            conn = sqlite3.connect(self.path, isolation_level=None, timeout=timeout)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
            if not self._read_only:
                conn.execute("PRAGMA journal_mode = WAL")
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def _check_version(self) -> None:
        with self.connect() as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version != len(MIGRATIONS):
            raise RuntimeError(f"la base está en la versión {version} y el código espera {len(MIGRATIONS)}")

    def _migrate(self) -> None:
        with self.transaction() as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
                for statement in filter(str.strip, sql.split(";")):
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {i}")
