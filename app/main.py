"""Punto de entrada: `uv run uvicorn app.main:app --reload`."""

import logging

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.adapters.calls import CallRepository, InMemoryCallRepository, SQLiteCallRepository
from app.adapters.scheduling import (
    InMemorySchedulingRepository,
    SchedulingRepository,
    SQLiteSchedulingRepository,
)
from app.adapters.sqlite import SQLiteDatabase
from app.config import Settings, get_settings
from app.deps import Container
from app.errors import install_error_handlers
from app.routers import tools, webhooks
from app.services.appointments import AppointmentService, load_clinic
from app.services.calls import CallLog


def build_repositories(settings: Settings) -> tuple[SchedulingRepository, CallRepository]:
    if settings.storage_backend == "memory":
        return InMemorySchedulingRepository(), InMemoryCallRepository()
    db = SQLiteDatabase(settings.database_path)
    return SQLiteSchedulingRepository(db), SQLiteCallRepository(db)


def build_container(settings: Settings) -> Container:
    appointments_repo, calls_repo = build_repositories(settings)
    return Container(
        appointments=AppointmentService(
            clinic=load_clinic(settings.clinic_data_path),
            tz=settings.tz,
            repo=appointments_repo,
        ),
        calls=CallLog(calls_repo),
    )


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    app = FastAPI(
        title="ElevenLabs Voice Receptionist",
        version="0.1.0",
        description="Server tools y webhooks para un agente de voz de recepción dental (ElevenLabs Agents).",
        docs_url="/docs" if settings.environment != "production" else None,
        openapi_url="/openapi.json" if settings.environment != "production" else None,
        redoc_url=None,
    )
    app.state.container = container or build_container(settings)
    install_error_handlers(app)
    app.include_router(tools.router)
    app.include_router(webhooks.router)

    @app.get("/health", tags=["ops"], response_model=None)
    async def health() -> dict[str, str] | JSONResponse:
        # Toca el almacenamiento: si la base no abre (volumen ausente, permisos), el health check falla.
        try:
            await app.state.container.calls.get("__health__")
        except Exception:
            logging.getLogger(__name__).exception("health check: storage unavailable")
            return JSONResponse(status_code=503, content={"status": "storage_unavailable"})
        return {"status": "ok"}

    return app


app = create_app()
