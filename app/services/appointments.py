"""Reglas de negocio de la agenda: disponibilidad, reservas y cancelaciones."""

import json
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app.adapters.scheduling import SchedulingRepository, new_appointment_id
from app.errors import AppError, ConflictError, NotFoundError
from app.models import (
    WEEKDAYS,
    Appointment,
    AppointmentOut,
    AppointmentStatus,
    BookRequest,
    Clinic,
    Service,
    Slot,
)

DAY_NAMES = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MONTH_NAMES = [
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
]


def load_clinic(path: Path) -> Clinic:
    return Clinic.model_validate(json.loads(path.read_text(encoding="utf-8")))


def spoken_label(dt: datetime) -> str:
    """'martes 9 de diciembre a las 10:30' — pensado para TTS."""
    return f"{DAY_NAMES[dt.weekday()]} {dt.day} de {MONTH_NAMES[dt.month - 1]} a las {dt:%H:%M}"


class AppointmentService:
    def __init__(
        self,
        clinic: Clinic,
        tz: ZoneInfo,
        repo: SchedulingRepository,
        now: Callable[[], datetime] | None = None,
        max_per_conversation: int = 3,
    ) -> None:
        self.clinic = clinic
        self.tz = tz
        self.repo = repo
        self.max_per_conversation = max_per_conversation
        self._now = now or (lambda: datetime.now(tz))

    def now(self) -> datetime:
        return self._now().astimezone(self.tz)

    def _service(self, service_id: str) -> Service:
        service = self.clinic.service(service_id)
        if not service:
            ids = ", ".join(s.id for s in self.clinic.services)
            raise NotFoundError(f"No reconozco ese servicio. Opciones: {ids}.", code="unknown_service")
        return service

    def _earliest(self) -> datetime:
        return self.now() + timedelta(minutes=self.clinic.min_notice_minutes)

    def _check_horizon(self, day: date) -> None:
        today = self.now().date()
        if day < today:
            raise AppError("Esa fecha ya pasó. ¿Qué otro día te acomoda?", code="date_in_past")
        if day > today + timedelta(days=self.clinic.booking_horizon_days):
            raise AppError(
                f"Solo agendamos con hasta {self.clinic.booking_horizon_days} días de anticipación.",
                code="date_too_far",
            )

    def _candidate_starts(self, day: date, service: Service) -> list[datetime]:
        step = timedelta(minutes=self.clinic.slot_step_minutes)
        duration = timedelta(minutes=service.duration_minutes)
        starts: list[datetime] = []
        for open_t, close_t in self.clinic.hours.get(WEEKDAYS[day.weekday()], []):
            cursor = datetime.combine(day, open_t, self.tz)
            close = datetime.combine(day, close_t, self.tz)
            while cursor + duration <= close:
                starts.append(cursor)
                cursor += step
        return starts

    async def availability(self, service_id: str, day: date, limit: int = 6) -> list[Slot]:
        service = self._service(service_id)
        self._check_horizon(day)
        duration = timedelta(minutes=service.duration_minutes)
        day_start = datetime.combine(day, time.min, self.tz)
        booked = await self.repo.list_between(day_start, day_start + timedelta(days=1))
        earliest = self._earliest()

        slots = [
            Slot(date=day, time=f"{start:%H:%M}", label=spoken_label(start))
            for start in self._candidate_starts(day, service)
            if start >= earliest and not any(a.start < start + duration and a.end > start for a in booked)
        ]
        return slots[:limit]

    async def book(self, req: BookRequest) -> tuple[Appointment, bool]:
        """Devuelve (cita, creada). Idempotente: si el agente reintenta tras un timeout
        con los mismos datos, regresa la cita existente en vez de fallar o duplicar."""
        service = self._service(req.service_id)
        self._check_horizon(req.date)
        start = datetime.combine(req.date, req.time, self.tz)

        for existing in await self.repo.find_by_phone(req.phone, since=self.now()):
            if existing.start == start and existing.service_id == service.id:
                return existing, False

        if start not in self._candidate_starts(req.date, service):
            raise ConflictError("La clínica no atiende en ese horario.", code="outside_hours")
        if start < self._earliest():
            raise ConflictError("Ese horario ya no está disponible por anticipación mínima.", code="too_soon")
        await self._check_booking_limit(req.conversation_id, req.phone)

        appointment = Appointment(
            id=new_appointment_id(),
            patient_name=req.patient_name.strip(),
            phone=req.phone,
            service_id=service.id,
            start=start,
            end=start + timedelta(minutes=service.duration_minutes),
            notes=req.notes,
            conversation_id=req.conversation_id,
        )
        return await self.repo.create(appointment), True

    async def _check_booking_limit(self, conversation_id: str | None, phone: str) -> None:
        # Freno contra abuso en la demo pública, no una garantía transaccional: dos reservas
        # simultáneas de la misma conversación podrían pasar ambas (el agente agenda una a la vez).
        # Sin conversation_id (tool mal configurada o el LLM lo omitió) se limita por teléfono.
        if not self.max_per_conversation:
            return
        if conversation_id:
            count = await self.repo.count_by_conversation(conversation_id)
        else:
            count = len(await self.repo.find_by_phone(phone, since=self.now()))
        if count >= self.max_per_conversation:
            raise ConflictError(
                f"En esta llamada ya se agendaron {self.max_per_conversation} citas, que es el máximo. "
                "Para más citas hay que llamar de nuevo.",
                code="booking_limit_reached",
            )

    async def upcoming_for(self, phone: str) -> list[Appointment]:
        return await self.repo.find_by_phone(phone, since=self.now())

    async def cancel(self, appointment_id: str, phone: str) -> Appointment:
        appointment = await self.repo.get(appointment_id)
        # Mismo error si no existe o si el teléfono no coincide: no revelar citas ajenas.
        if not appointment or appointment.phone != phone:
            raise NotFoundError(
                "No encontré una cita con ese folio y teléfono.", code="appointment_not_found"
            )
        if appointment.status is AppointmentStatus.CANCELLED:
            return appointment
        cancelled = appointment.model_copy(update={"status": AppointmentStatus.CANCELLED})
        return await self.repo.update(cancelled)

    def to_out(self, a: Appointment) -> AppointmentOut:
        start = a.start.astimezone(self.tz)
        service = self.clinic.service(a.service_id)
        return AppointmentOut(
            id=a.id,
            patient_name=a.patient_name,
            service_id=a.service_id,
            service_name=service.name if service else a.service_id,
            date=start.date(),
            time=f"{start:%H:%M}",
            status=a.status,
            label=spoken_label(start),
        )
