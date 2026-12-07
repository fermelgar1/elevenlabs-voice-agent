"""Server tools que el agente de ElevenLabs invoca durante la llamada.

Cada respuesta incluye un `message` corto en español que el LLM puede usar
directamente; los datos estructurados van al lado para que no tenga que inferirlos.
"""

from datetime import date as Date
from datetime import time as Time
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.config import Settings, get_settings
from app.deps import Container, get_container
from app.models import (
    AvailabilityOut,
    BookOut,
    BookRequest,
    CancelOut,
    CancelRequest,
    ClinicInfoOut,
    LookupOut,
    Phone,
    ServiceOut,
)
from app.security import require_tool_token

router = APIRouter(prefix="/tools", tags=["tools"], dependencies=[Depends(require_tool_token)])

ContainerDep = Annotated[Container, Depends(get_container)]


@router.get("/clinic-info", response_model=ClinicInfoOut)
async def clinic_info(c: ContainerDep, settings: Annotated[Settings, Depends(get_settings)]) -> ClinicInfoOut:
    """Horarios, dirección y servicios (con su `id`, necesario para agendar)."""
    clinic = c.appointments.clinic
    return ClinicInfoOut(
        name=clinic.name,
        address=clinic.address,
        phone=clinic.phone,
        timezone=settings.clinic_timezone,
        hours={day: [f"{a:%H:%M}-{b:%H:%M}" for a, b in ranges] for day, ranges in clinic.hours.items()},
        services=[ServiceOut.model_validate(s.model_dump()) for s in clinic.services],
    )


@router.get("/availability", response_model=AvailabilityOut)
async def availability(
    c: ContainerDep,
    service_id: Annotated[str, Query(description="id del servicio (ver clinic-info)")],
    date: Annotated[Date, Query(description="YYYY-MM-DD")],
    after: Annotated[
        Time | None,
        Query(description="HH:MM. Solo horarios posteriores: para más opciones o para la tarde."),
    ] = None,
) -> AvailabilityOut:
    slots, has_more = await c.appointments.availability(service_id, date, after=after)
    if slots:
        message = "Horarios disponibles: " + "; ".join(s.label for s in slots) + "."
        if has_more:
            message += " Hay más horarios más tarde ese día si ninguno le acomoda."
    elif after:
        message = f"No hay horarios libres después de las {after:%H:%M} ese día. Sugiere otra fecha."
    else:
        message = "No hay horarios libres ese día. Sugiere consultar otra fecha."
    return AvailabilityOut(service_id=service_id, slots=slots, has_more=has_more, message=message)


@router.post("/appointments", response_model=BookOut, status_code=status.HTTP_201_CREATED)
async def book_appointment(c: ContainerDep, body: BookRequest, response: Response) -> BookOut:
    appointment, created = await c.appointments.book(body)
    if not created:
        response.status_code = status.HTTP_200_OK
    out = c.appointments.to_out(appointment)
    return BookOut(
        appointment=out,
        message=f"Cita confirmada: {out.service_name} el {out.label}. Folio {out.id}.",
    )


@router.get("/appointments", response_model=LookupOut)
async def lookup_appointments(
    c: ContainerDep, phone: Annotated[Phone, Query(description="Teléfono del paciente")]
) -> LookupOut:
    found = [c.appointments.to_out(a) for a in await c.appointments.upcoming_for(phone)]
    message = (
        "Citas próximas: " + "; ".join(f"{a.service_name} el {a.label} (folio {a.id})" for a in found) + "."
        if found
        else "No hay citas próximas registradas con ese teléfono."
    )
    return LookupOut(appointments=found, message=message)


@router.post("/appointments/{appointment_id}/cancel", response_model=CancelOut)
async def cancel_appointment(c: ContainerDep, appointment_id: str, body: CancelRequest) -> CancelOut:
    out = c.appointments.to_out(await c.appointments.cancel(appointment_id, body.phone))
    return CancelOut(appointment=out, message=f"Cita del {out.label} cancelada.")
