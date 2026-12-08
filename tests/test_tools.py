from typing import Any

from fastapi.testclient import TestClient

BOOKING: dict[str, Any] = {
    "patient_name": "Ana López",
    "phone": "+52 (348) 123-4567",
    "service_id": "limpieza",
    "date": "2026-12-08",
    "time": "10:00",
}


def test_tools_require_bearer_token(client: TestClient) -> None:
    assert client.get("/tools/clinic-info").status_code == 401
    r = client.get("/tools/clinic-info", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthorized"


def test_clinic_info(client: TestClient, auth: dict[str, str]) -> None:
    body = client.get("/tools/clinic-info", headers=auth).json()
    assert body["ok"] is True
    assert body["hours"]["sun"] == []
    assert body["hours"]["mon"] == ["09:00-14:00", "16:00-19:00"]
    assert {s["id"] for s in body["services"]} >= {"valoracion", "limpieza"}


def test_availability_respects_hours_and_min_notice(client: TestClient, auth: dict[str, str]) -> None:
    # Hoy 08:00 + 120 min de anticipación → primer horario 10:00.
    r = client.get(
        "/tools/availability", params={"service_id": "valoracion", "date": "2026-12-07"}, headers=auth
    )
    slots = r.json()["slots"]
    assert slots[0]["time"] == "10:00"
    assert slots[0]["label"] == "lunes 7 de diciembre a las 10:00"


def test_availability_closed_day_and_bad_inputs(client: TestClient, auth: dict[str, str]) -> None:
    sunday = client.get(
        "/tools/availability", params={"service_id": "limpieza", "date": "2026-12-13"}, headers=auth
    ).json()
    assert sunday["slots"] == [] and "otra fecha" in sunday["message"]

    past = client.get(
        "/tools/availability", params={"service_id": "limpieza", "date": "2026-12-01"}, headers=auth
    )
    assert past.status_code == 400 and past.json()["error"]["code"] == "date_in_past"

    unknown = client.get(
        "/tools/availability", params={"service_id": "x", "date": "2026-12-08"}, headers=auth
    )
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "unknown_service"


def test_book_is_idempotent_and_blocks_slot(client: TestClient, auth: dict[str, str]) -> None:
    first = client.post("/tools/appointments", json=BOOKING, headers=auth)
    assert first.status_code == 201
    appt = first.json()["appointment"]
    assert appt["label"] == "martes 8 de diciembre a las 10:00"

    # Reintento del agente tras un timeout: misma cita, sin duplicar.
    retry = client.post("/tools/appointments", json=BOOKING, headers=auth)
    assert retry.status_code == 200 and retry.json()["appointment"]["id"] == appt["id"]

    # Otro paciente, horario que se traslapa (10:30 dentro de 10:00–11:00).
    other = {**BOOKING, "phone": "3480000000", "service_id": "valoracion", "time": "10:30"}
    taken = client.post("/tools/appointments", json=other, headers=auth)
    assert taken.status_code == 409 and taken.json()["error"]["code"] == "slot_taken"

    times = [
        s["time"]
        for s in client.get(
            "/tools/availability", params={"service_id": "valoracion", "date": "2026-12-08"}, headers=auth
        ).json()["slots"]
    ]
    assert "10:00" not in times and "10:30" not in times and "11:00" in times


def test_book_rejects_outside_hours_and_bad_phone(client: TestClient, auth: dict[str, str]) -> None:
    lunch = client.post("/tools/appointments", json={**BOOKING, "time": "14:00"}, headers=auth)
    assert lunch.status_code == 409 and lunch.json()["error"]["code"] == "outside_hours"

    bad = client.post("/tools/appointments", json={**BOOKING, "phone": "123"}, headers=auth)
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "invalid_input" and "phone" in bad.json()["error"]["message"]


def test_lookup_and_cancel(client: TestClient, auth: dict[str, str]) -> None:
    appt_id = client.post("/tools/appointments", json=BOOKING, headers=auth).json()["appointment"]["id"]

    found = client.get("/tools/appointments", params={"phone": "3481234567"}, headers=auth).json()
    assert [a["id"] for a in found["appointments"]] == [appt_id]

    wrong = client.post(f"/tools/appointments/{appt_id}/cancel", json={"phone": "3480000000"}, headers=auth)
    assert wrong.status_code == 404

    ok = client.post(
        f"/tools/appointments/{appt_id.lower()}/cancel", json={"phone": "3481234567"}, headers=auth
    )
    assert ok.status_code == 200 and ok.json()["appointment"]["status"] == "cancelled"

    empty = client.get("/tools/appointments", params={"phone": "3481234567"}, headers=auth).json()
    assert empty["appointments"] == []


def test_book_limit_per_conversation(client: TestClient, auth: dict[str, str]) -> None:
    days = ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"]
    booked = [
        client.post(
            "/tools/appointments", json={**BOOKING, "date": d, "conversation_id": "conv_x"}, headers=auth
        )
        for d in days[:3]
    ]
    assert [r.status_code for r in booked] == [201, 201, 201]

    # El reintento idempotente de una cita ya hecha no cuenta como nueva.
    retry = client.post("/tools/appointments", json={**BOOKING, "conversation_id": "conv_x"}, headers=auth)
    assert retry.status_code == 200

    extra = {**BOOKING, "date": days[3], "conversation_id": "conv_x"}
    blocked = client.post("/tools/appointments", json=extra, headers=auth)
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "booking_limit_reached"

    # Cancelar libera el cupo; otra conversación tiene su propio límite.
    appt_id = booked[0].json()["appointment"]["id"]
    client.post(f"/tools/appointments/{appt_id}/cancel", json={"phone": BOOKING["phone"]}, headers=auth)
    assert client.post("/tools/appointments", json=extra, headers=auth).status_code == 201
    other = {**BOOKING, "date": "2026-12-14", "conversation_id": "conv_y"}
    assert client.post("/tools/appointments", json=other, headers=auth).status_code == 201


def test_book_limit_falls_back_to_phone_without_conversation(
    client: TestClient, auth: dict[str, str]
) -> None:
    for d in ["2026-12-08", "2026-12-09", "2026-12-10"]:
        assert (
            client.post("/tools/appointments", json={**BOOKING, "date": d}, headers=auth).status_code == 201
        )
    blocked = client.post("/tools/appointments", json={**BOOKING, "date": "2026-12-11"}, headers=auth)
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "booking_limit_reached"
