"""Muestra las últimas llamadas guardadas por el post-call webhook (útil para enseñar la demo).

    uv run python -m scripts.recent_calls [-n 10] [--db var/appointments.db]

Abre la base en solo lectura: no migra ni crea archivos. En Fly.io, como el usuario `app`:
    fly ssh console -C "setpriv --reuid=app --regid=app --init-groups \\
        sh -c 'cd /app && python -m scripts.recent_calls'"
"""

import argparse
import asyncio
from pathlib import Path
from zoneinfo import ZoneInfo

from app.adapters.calls import SQLiteCallRepository
from app.adapters.sqlite import SQLiteDatabase
from app.config import get_settings
from app.models import CallRecord


def render(record: CallRecord, tz: ZoneInfo) -> str:
    when = record.received_at.astimezone(tz).strftime("%Y-%m-%d %H:%M")
    duration = f"{record.duration_secs:.0f}s" if record.duration_secs is not None else "?"
    results = ", ".join(f"{name}={e.get('result')}" for name, e in record.evaluation.items()) or "—"
    lines = [
        f"{when} · {record.conversation_id} · {duration} · {record.call_successful or '—'}",
        f"  motivo: {record.call_reason or '—'} · servicio: {record.service or '—'} · evaluación: {results}",
        f"  {record.summary or '(sin resumen)'}",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("-n", type=int, default=10, help="cuántas llamadas mostrar (default 10)")
    parser.add_argument("--db", type=Path, default=None, help="ruta de la base (default: DATABASE_PATH)")
    args = parser.parse_args(argv)

    settings = get_settings()
    path: Path = args.db or settings.database_path
    if not path.exists():
        print(f"No existe la base {path}")
        return 1
    try:
        db = SQLiteDatabase(path, read_only=True)
    except RuntimeError as exc:
        print(f"No se puede leer {path}: {exc}")
        return 1
    records = asyncio.run(SQLiteCallRepository(db).list_recent(max(args.n, 1)))
    print("\n\n".join(render(r, settings.tz) for r in records) if records else "Sin llamadas registradas.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
