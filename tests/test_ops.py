from fastapi.testclient import TestClient

from app.config import Settings
from app.deps import Container
from app.main import create_app


def test_health_ok(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_health_503_when_storage_fails(settings: Settings, container: Container) -> None:
    async def boom(conversation_id: str) -> None:
        raise OSError("unable to open database file")

    container.calls.get = boom  # type: ignore[method-assign]
    with TestClient(create_app(settings, container)) as c:
        r = c.get("/health")
    assert r.status_code == 503


def test_production_hides_docs_and_schema(settings: Settings, container: Container) -> None:
    prod = settings.model_copy(update={"environment": "production"})
    with TestClient(create_app(prod, container)) as c:
        assert c.get("/docs").status_code == 404
        assert c.get("/openapi.json").status_code == 404
