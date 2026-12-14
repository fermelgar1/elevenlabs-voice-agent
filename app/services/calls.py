"""Registro de llamadas terminadas (post-call webhooks)."""

from datetime import UTC, datetime
from typing import Any

from app.adapters.calls import CallRepository
from app.models import CallRecord

# IDs de los campos de data collection definidos en `agent/agent.json`.
REASON_FIELD = "motivo_llamada"
SERVICE_FIELD = "servicio"
NO_SERVICE = "ninguno"  # valor del enum de `servicio` cuando no se habló de ninguno


def _collected_value(results: dict[str, Any], field: str) -> str | None:
    """Valor de un campo de data collection; None si falta o vino vacío."""
    entry = results.get(field)
    value = entry.get("value") if isinstance(entry, dict) else None
    if value is None or not str(value).strip():
        return None
    return str(value).strip()


def _evaluation(results: dict[str, Any]) -> dict[str, Any]:
    """Se queda con el resultado y la justificación de cada criterio."""
    return {
        criterion: {"result": entry.get("result"), "rationale": entry.get("rationale")}
        for criterion, entry in results.items()
        if isinstance(entry, dict)
    }


class CallLog:
    def __init__(self, repo: CallRepository) -> None:
        self.repo = repo

    async def record_transcription(self, data: dict[str, Any]) -> tuple[CallRecord, bool]:
        """Extrae el resumen del payload `post_call_transcription` y lo guarda una sola vez."""
        conversation_id = str(data.get("conversation_id") or "")
        if not conversation_id:
            raise ValueError("payload sin conversation_id")
        analysis = data.get("analysis") or {}
        metadata = data.get("metadata") or {}
        collected = analysis.get("data_collection_results") or {}
        record = CallRecord(
            conversation_id=conversation_id,
            agent_id=data.get("agent_id"),
            received_at=datetime.now(UTC),
            call_successful=analysis.get("call_successful"),
            summary=analysis.get("transcript_summary"),
            duration_secs=metadata.get("call_duration_secs"),
            data_collection=collected,
            call_reason=_collected_value(collected, REASON_FIELD),
            service=None if (svc := _collected_value(collected, SERVICE_FIELD)) == NO_SERVICE else svc,
            evaluation=_evaluation(analysis.get("evaluation_criteria_results") or {}),
        )
        return await self.repo.add_if_absent(record)

    async def get(self, conversation_id: str) -> CallRecord | None:
        return await self.repo.get(conversation_id)

    async def recent(self, limit: int = 10) -> list[CallRecord]:
        return await self.repo.list_recent(limit)
