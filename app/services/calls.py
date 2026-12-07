"""Registro de llamadas terminadas (post-call webhooks)."""

import asyncio
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel


class CallRecord(BaseModel):
    conversation_id: str
    agent_id: str | None
    received_at: datetime
    call_successful: str | None = None
    summary: str | None = None
    duration_secs: float | None = None
    data_collection: dict[str, Any] = {}


class CallLog:
    """Idempotente por `conversation_id`: ElevenLabs reintenta con el mismo payload."""

    def __init__(self) -> None:
        self._records: dict[str, CallRecord] = {}
        self._lock = asyncio.Lock()

    async def record_transcription(self, data: dict[str, Any]) -> tuple[CallRecord, bool]:
        conversation_id = str(data.get("conversation_id") or "")
        if not conversation_id:
            raise ValueError("payload sin conversation_id")
        async with self._lock:
            if existing := self._records.get(conversation_id):
                return existing, False
            analysis = data.get("analysis") or {}
            metadata = data.get("metadata") or {}
            record = CallRecord(
                conversation_id=conversation_id,
                agent_id=data.get("agent_id"),
                received_at=datetime.now(UTC),
                call_successful=analysis.get("call_successful"),
                summary=analysis.get("transcript_summary"),
                duration_secs=metadata.get("call_duration_secs"),
                data_collection=analysis.get("data_collection_results") or {},
            )
            self._records[conversation_id] = record
            return record, True

    def get(self, conversation_id: str) -> CallRecord | None:
        return self._records.get(conversation_id)
