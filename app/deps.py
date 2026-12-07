"""Dependencias compartidas (contenedor simple en `app.state`)."""

from dataclasses import dataclass

from fastapi import Request

from app.services.appointments import AppointmentService
from app.services.calls import CallLog


@dataclass
class Container:
    appointments: AppointmentService
    calls: CallLog


def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container
