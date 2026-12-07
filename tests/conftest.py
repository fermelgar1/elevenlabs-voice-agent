import os
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest

# `app.main` crea una app al importarse: que no toque disco durante los tests.
os.environ.setdefault("STORAGE_BACKEND", "memory")

from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.adapters.calls import CallRepository, InMemoryCallRepository, SQLiteCallRepository
from app.adapters.scheduling import (
    InMemorySchedulingRepository,
    SchedulingRepository,
    SQLiteSchedulingRepository,
)
from app.adapters.sqlite import SQLiteDatabase
from app.config import Settings, get_settings
from app.deps import Container
from app.main import create_app
from app.services.appointments import AppointmentService, load_clinic
from app.services.calls import CallLog

TOOL_TOKEN = "test-tool-token"
WEBHOOK_SECRET = "wsec_test"
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        tool_api_token=SecretStr(TOOL_TOKEN),
        elevenlabs_webhook_secret=SecretStr(WEBHOOK_SECRET),
        clinic_data_path=ROOT / "data/clinic.demo.json",
    )


@pytest.fixture
def now(settings: Settings) -> datetime:
    # Lunes 7 de diciembre de 2026, 08:00 hora de la clínica.
    return datetime(2026, 12, 7, 8, 0, tzinfo=settings.tz)


@pytest.fixture(params=["memory", "sqlite"])
def repos(request: pytest.FixtureRequest, tmp_path: Path) -> tuple[SchedulingRepository, CallRepository]:
    """Los tests de endpoints corren contra ambos backends (mismo contrato)."""
    if request.param == "memory":
        return InMemorySchedulingRepository(), InMemoryCallRepository()
    db = SQLiteDatabase(tmp_path / "test.db")
    return SQLiteSchedulingRepository(db), SQLiteCallRepository(db)


@pytest.fixture
def container(
    settings: Settings, now: datetime, repos: tuple[SchedulingRepository, CallRepository]
) -> Container:
    service = AppointmentService(
        clinic=load_clinic(settings.clinic_data_path),
        tz=settings.tz,
        repo=repos[0],
        now=lambda: now,
    )
    return Container(appointments=service, calls=CallLog(repos[1]))


@pytest.fixture
def client(settings: Settings, container: Container) -> Iterator[TestClient]:
    app = create_app(settings, container)
    app.dependency_overrides[get_settings] = lambda: settings
    with TestClient(app) as c:
        yield c


@pytest.fixture
def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOOL_TOKEN}"}
