import asyncio

import httpx
import pytest

from app.adapters.http import ResilientClient
from app.errors import ExternalServiceError


def make_client(handler: httpx.MockTransport, retries: int = 2) -> ResilientClient:
    return ResilientClient(
        "https://clinic.example", timeout_secs=1, max_retries=retries, backoff_base_secs=0, transport=handler
    )


def test_retries_transient_errors_then_succeeds() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ReadTimeout("slow", request=request)
        if len(calls) == 2:
            return httpx.Response(503)
        return httpx.Response(200, json={"ok": True})

    client = make_client(httpx.MockTransport(handler))
    response = asyncio.run(client.request("GET", "/patients"))
    assert response.json() == {"ok": True} and len(calls) == 3


def test_gives_up_after_max_retries() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(502)

    with pytest.raises(ExternalServiceError) as exc:
        asyncio.run(make_client(httpx.MockTransport(handler), retries=1).request("GET", "/x"))
    assert exc.value.retryable and len(calls) == 2


def test_does_not_retry_client_errors() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(400)

    with pytest.raises(ExternalServiceError) as exc:
        asyncio.run(make_client(httpx.MockTransport(handler)).request("POST", "/x"))
    assert exc.value.code == "external_rejected" and len(calls) == 1
