"""Configuración por variables de entorno (ver `.env.example`)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    environment: str = "development"

    # Bearer token que ElevenLabs envía a los server tools (header tipo Secret en el dashboard).
    tool_api_token: SecretStr = SecretStr("")
    # Token opcional para el webhook de inicio de conversación (llamadas entrantes). Vacío = sin auth.
    init_webhook_token: SecretStr = SecretStr("")
    # Secreto HMAC de los post-call webhooks (Workspace → Webhooks en ElevenLabs).
    elevenlabs_webhook_secret: SecretStr = SecretStr("")
    # Ventana aceptada para el timestamp de la firma (el SDK oficial usa 30 min).
    webhook_tolerance_secs: int = Field(default=30 * 60, ge=60)

    # "sqlite" persiste en `database_path`; "memory" se borra al reiniciar (solo demos).
    storage_backend: Literal["sqlite", "memory"] = "sqlite"
    database_path: Path = Path("var/appointments.db")

    clinic_data_path: Path = Path("data/clinic.demo.json")
    clinic_timezone: str = "America/Mexico_City"

    # Demo pública: borra citas (aunque sean futuras) y llamadas creadas hace más de N días.
    # 0 = nunca (default); fly.toml lo activa para la demo.
    demo_retention_days: int = Field(default=0, ge=0)
    purge_interval_secs: int = Field(default=3600, ge=60)
    # Máximo de citas no canceladas por conversación (o por teléfono si no llega conversation_id),
    # para que nadie llene la agenda (0 = sin límite).
    max_bookings_per_conversation: int = Field(default=3, ge=0)

    # Resiliencia de llamadas salientes (adaptadores HTTP).
    external_timeout_secs: float = Field(default=4.0, gt=0)
    external_max_retries: int = Field(default=2, ge=0, le=5)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.clinic_timezone)


@lru_cache
def get_settings() -> Settings:
    return Settings()
