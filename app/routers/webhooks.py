"""Webhooks de plataforma de ElevenLabs (no los invoca el LLM)."""

import json
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel

from app.config import Settings, get_settings
from app.deps import Container, get_container
from app.errors import AppError
from app.models import normalize_phone
from app.security import require_init_token, verify_signature

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhooks", tags=["webhooks"])

ContainerDep = Annotated[Container, Depends(get_container)]


class ConversationInitRequest(BaseModel):
    caller_id: str | None = None
    called_number: str | None = None
    agent_id: str | None = None
    call_sid: str | None = None
    conversation_id: str | None = None


@router.post("/conversation-init", dependencies=[Depends(require_init_token)])
async def conversation_init(c: ContainerDep, body: ConversationInitRequest) -> dict[str, Any]:
    """Llamada entrante: si el número ya tiene citas, personaliza el saludo.

    Responde rápido y nunca falla por datos del paciente: si este webhook falla
    o tarda, ElevenLabs puede no iniciar la llamada.
    """
    patient_name, next_appointment = "", ""
    try:
        if body.caller_id:
            upcoming = await c.appointments.upcoming_for(normalize_phone(body.caller_id))
            if upcoming:
                first = c.appointments.to_out(upcoming[0])
                patient_name = first.patient_name.split()[0]
                next_appointment = f"{first.service_name} el {first.label} (folio {first.id})"
    except Exception:  # degradar a saludo genérico, nunca tumbar la llamada
        logger.exception("conversation-init lookup failed")

    return {
        "type": "conversation_initiation_client_data",
        # Deben existir TODAS las variables dinámicas que define el agente.
        "dynamic_variables": {
            "clinic_name": c.appointments.clinic.name,
            "patient_name": patient_name,
            "next_appointment": next_appointment,
        },
    }


@router.post("/post-call")
async def post_call(
    request: Request,
    c: ContainerDep,
    settings: Annotated[Settings, Depends(get_settings)],
    elevenlabs_signature: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    raw = await request.body()
    verify_signature(
        raw,
        elevenlabs_signature,
        settings.elevenlabs_webhook_secret.get_secret_value(),
        settings.webhook_tolerance_secs,
    )
    try:
        event = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AppError("JSON inválido.", code="invalid_json") from exc

    event_type = event.get("type")
    if event_type != "post_call_transcription":
        # post_call_audio, call_initiation_failure, …: aceptar (200) para que no se reintenten.
        return {"ok": True, "handled": False, "type": event_type}

    try:
        record, created = await c.calls.record_transcription(event.get("data") or {})
    except ValueError as exc:
        raise AppError(str(exc), code="invalid_payload") from exc
    logger.info(
        "post-call %s stored=%s successful=%s", record.conversation_id, created, record.call_successful
    )
    return {"ok": True, "handled": True, "duplicate": not created}
