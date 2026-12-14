import asyncio
import json
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.deps import Container
from app.errors import UnauthorizedError
from app.security import sign_payload, verify_signature
from tests.conftest import WEBHOOK_SECRET

EVENT: dict[str, Any] = {
    "type": "post_call_transcription",
    "event_timestamp": 1765000000,
    "data": {
        "agent_id": "agent_123",
        "conversation_id": "conv_abc",
        "status": "done",
        "transcript": [{"role": "agent", "message": "Hola", "time_in_call_secs": 0}],
        "metadata": {"call_duration_secs": 74},
        "analysis": {
            "call_successful": "success",
            "transcript_summary": "Agendó limpieza.",
            "evaluation_criteria_results": {
                "solicitud_resuelta": {
                    "criteria_id": "solicitud_resuelta",
                    "result": "success",
                    "rationale": "Se agendó la cita.",
                }
            },
            "data_collection_results": {
                "motivo_llamada": {
                    "data_collection_id": "motivo_llamada",
                    "value": "agendar",
                    "rationale": "…",
                },
                "servicio": {"data_collection_id": "servicio", "value": " limpieza ", "rationale": "…"},
            },
        },
    },
}


def post_signed(client: TestClient, event: dict[str, Any], **sign_kwargs: Any) -> Any:
    raw = json.dumps(event).encode()
    header = sign_payload(raw, sign_kwargs.pop("secret", WEBHOOK_SECRET), **sign_kwargs)
    return client.post("/webhooks/post-call", content=raw, headers={"ElevenLabs-Signature": header})


def test_post_call_stores_once(client: TestClient, container: Container) -> None:
    first = post_signed(client, EVENT)
    assert first.status_code == 200 and first.json() == {"ok": True, "handled": True, "duplicate": False}
    again = post_signed(client, EVENT)
    assert again.json()["duplicate"] is True

    record = asyncio.run(container.calls.get("conv_abc"))
    assert record is not None
    assert (record.call_successful, record.summary, record.duration_secs) == (
        "success",
        "Agendó limpieza.",
        74,
    )
    assert (record.call_reason, record.service) == ("agendar", "limpieza")
    assert record.evaluation == {
        "solicitud_resuelta": {"result": "success", "rationale": "Se agendó la cita."}
    }
    assert record.data_collection["motivo_llamada"]["value"] == "agendar"
    assert asyncio.run(container.calls.recent(5)) == [record]


def test_post_call_tolerates_missing_analysis_fields(client: TestClient, container: Container) -> None:
    data = {**EVENT["data"], "conversation_id": "conv_min"}
    data["analysis"] = {
        "data_collection_results": {"servicio": {"value": "ninguno"}, "motivo_llamada": "raro"}
    }
    assert post_signed(client, {**EVENT, "data": data}).status_code == 200
    record = asyncio.run(container.calls.get("conv_min"))
    assert record is not None
    assert (record.call_reason, record.service, record.evaluation) == (None, None, {})


def test_post_call_rejects_bad_signatures(client: TestClient) -> None:
    assert client.post("/webhooks/post-call", json=EVENT).status_code == 401
    assert post_signed(client, EVENT, secret="otro").json()["error"]["code"] == "invalid_signature"
    stale = post_signed(client, EVENT, timestamp=int(time.time()) - 31 * 60)
    assert stale.status_code == 401 and stale.json()["error"]["code"] == "stale_signature"


def test_post_call_ignores_other_event_types(client: TestClient) -> None:
    r = post_signed(client, {"type": "post_call_audio", "data": {"conversation_id": "c"}})
    assert r.status_code == 200 and r.json()["handled"] is False


def test_signature_matches_official_sdk() -> None:
    """Contrato: lo que firma `sign_payload` lo acepta el SDK oficial, y viceversa."""
    sdk = pytest.importorskip("elevenlabs.webhooks_custom")
    raw = json.dumps(EVENT)
    header = sign_payload(raw.encode(), WEBHOOK_SECRET)
    webhooks = sdk.WebhooksClient(client_wrapper=None)
    assert (
        webhooks.construct_event(rawBody=raw, sig_header=header, secret=WEBHOOK_SECRET)["type"]
        == EVENT["type"]
    )
    verify_signature(raw.encode(), header, WEBHOOK_SECRET, tolerance_secs=1800)
    with pytest.raises(UnauthorizedError):
        verify_signature(raw.encode() + b" ", header, WEBHOOK_SECRET, tolerance_secs=1800)


def test_conversation_init_personalizes_known_caller(client: TestClient, auth: dict[str, str]) -> None:
    booking = {
        "patient_name": "Ana López",
        "phone": "3481234567",
        "service_id": "limpieza",
        "date": "2026-12-08",
        "time": "10:00",
    }
    client.post("/tools/appointments", json=booking, headers=auth)

    known = client.post("/webhooks/conversation-init", json={"caller_id": "+523481234567", "agent_id": "a"})
    body = known.json()
    assert body["type"] == "conversation_initiation_client_data"
    assert body["dynamic_variables"]["patient_name"] == "Ana"
    assert "martes 8 de diciembre" in body["dynamic_variables"]["next_appointment"]

    unknown = client.post("/webhooks/conversation-init", json={"caller_id": "anonymous"}).json()
    assert unknown["dynamic_variables"]["patient_name"] == ""
