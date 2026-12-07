"""Repositorio de citas."""

import asyncio
from datetime import datetime
from typing import Protocol
from uuid import uuid4

from app.errors import ConflictError
from app.models import Appointment, AppointmentStatus


class SchedulingRepository(Protocol):
    async def list_between(self, start: datetime, end: datetime) -> list[Appointment]: ...
    async def find_by_phone(self, phone: str, since: datetime) -> list[Appointment]: ...
    async def get(self, appointment_id: str) -> Appointment | None: ...
    async def create(self, appointment: Appointment) -> Appointment: ...
    async def update(self, appointment: Appointment) -> Appointment: ...


class InMemorySchedulingRepository:
    """Implementación de prototipo. El lock evita doble reserva del mismo horario."""

    def __init__(self) -> None:
        self._items: dict[str, Appointment] = {}
        self._lock = asyncio.Lock()

    @staticmethod
    def new_id() -> str:
        return uuid4().hex[:8].upper()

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
                raise ConflictError("Ese horario se acaba de ocupar. Te propongo otro.", code="slot_taken")
            self._items[appointment.id] = appointment
            return appointment

    async def update(self, appointment: Appointment) -> Appointment:
        async with self._lock:
            self._items[appointment.id] = appointment
            return appointment
