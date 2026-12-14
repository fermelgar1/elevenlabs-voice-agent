"""Modelos de dominio y contratos de la API (lo que ve el LLM del agente)."""

import re
from datetime import date, datetime, time
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WEEKDAYS: tuple[Weekday, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def normalize_phone(value: str) -> str:
    """Deja solo dígitos y conserva los últimos 10 (número nacional MX/US) para comparar."""
    digits = re.sub(r"\D", "", value)
    if len(digits) < 10:
        raise ValueError("el teléfono debe tener al menos 10 dígitos")
    return digits[-10:]


Phone = Annotated[str, AfterValidator(normalize_phone)]


# --- Clínica -----------------------------------------------------------------


class Service(BaseModel):
    id: str
    name: str
    duration_minutes: int = Field(gt=0)
    description: str


class Clinic(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    address: str
    phone: str
    slot_step_minutes: int = Field(gt=0)
    min_notice_minutes: int = Field(ge=0)
    booking_horizon_days: int = Field(gt=0)
    hours: dict[Weekday, list[tuple[time, time]]]
    services: list[Service]

    def service(self, service_id: str) -> Service | None:
        return next((s for s in self.services if s.id == service_id), None)


# --- Citas -------------------------------------------------------------------


class AppointmentStatus(StrEnum):
    BOOKED = "booked"
    CANCELLED = "cancelled"


class Appointment(BaseModel):
    id: str
    patient_name: str
    phone: str
    service_id: str
    start: datetime
    end: datetime
    notes: str | None = None
    status: AppointmentStatus = AppointmentStatus.BOOKED
    conversation_id: str | None = None


class CallRecord(BaseModel):
    """Resumen de una llamada terminada (post-call webhook). No guarda el transcript completo."""

    conversation_id: str
    agent_id: str | None = None
    received_at: datetime
    call_successful: str | None = None
    summary: str | None = None
    duration_secs: float | None = None
    data_collection: dict[str, Any] = Field(default_factory=dict)
    # Campos de data collection del agente que se guardan en columnas propias.
    call_reason: str | None = None
    service: str | None = None
    # Resultado por criterio de evaluación: {"solicitud_resuelta": {"result": "success", "rationale": "…"}}
    evaluation: dict[str, Any] = Field(default_factory=dict)


# --- Contratos de los tools ----------------------------------------------------


class Ok(BaseModel):
    ok: Literal[True] = True


class ServiceOut(BaseModel):
    id: str
    name: str
    duration_minutes: int
    description: str


class ClinicInfoOut(Ok):
    name: str
    address: str
    phone: str
    timezone: str
    hours: dict[Weekday, list[str]] = Field(description='Rangos "HH:MM-HH:MM" por día; vacío = cerrado.')
    services: list[ServiceOut]


class Slot(BaseModel):
    date: date
    time: str = Field(description="HH:MM, hora local de la clínica")
    label: str = Field(description="Texto listo para decir en voz alta")


class AvailabilityOut(Ok):
    service_id: str
    slots: list[Slot]
    message: str


class BookRequest(BaseModel):
    patient_name: str = Field(min_length=2, max_length=80)
    phone: Phone
    service_id: str
    date: date
    time: time
    notes: str | None = Field(default=None, max_length=500)
    conversation_id: str | None = Field(
        default=None, description="system__conversation_id, para trazabilidad"
    )


class AppointmentOut(BaseModel):
    id: str
    patient_name: str
    service_id: str
    service_name: str
    date: date
    time: str
    status: AppointmentStatus
    label: str


class BookOut(Ok):
    appointment: AppointmentOut
    message: str


class LookupOut(Ok):
    appointments: list[AppointmentOut]
    message: str


class CancelRequest(BaseModel):
    phone: Phone = Field(description="Teléfono del paciente, para verificar que la cita es suya")


class CancelOut(Ok):
    appointment: AppointmentOut
    message: str
