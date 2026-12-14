import copy
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from scripts import agent_sync as sync

AGENT_ID = "agent_test"
PROD = "https://prod.example"


def _tool(tool_id: str, name: str, path: str) -> dict[str, Any]:
    return {
        "id": tool_id,
        "tool_config": {
            "type": "webhook",
            "name": name,
            "description": f"desc {name}",
            "api_schema": {
                "url": PROD + path,
                "method": "GET",
                "request_headers": {"Authorization": {"secret_id": "sec_123"}},
            },
        },
        "access_info": {"creator_email": "alguien@example.com"},
        "usage_stats": {"total_calls": 3},
    }


def _merge(dst: dict[str, Any], src: dict[str, Any]) -> None:
    for key, value in src.items():
        if isinstance(value, dict) and isinstance(dst.get(key), dict):
            _merge(dst[key], value)
        else:
            dst[key] = value


class FakeElevenLabs:
    def __init__(self) -> None:
        self.agent: dict[str, Any] = {
            "agent_id": AGENT_ID,
            "name": "Demo",
            "tags": ["demo"],
            "version_id": "v1",
            "conversation_config": {
                "agent": {
                    "first_message": "Hola",
                    "language": "es",
                    "prompt": {"prompt": "Eres la recepcionista.\n", "llm": "m1", "tool_ids": ["t2", "t1"]},
                },
                "tts": {"voice_id": "voz1", "stability": 0.5},
            },
            "platform_settings": {"call_limits": {"daily_limit": 40}},
        }
        self.tools = {"t1": _tool("t1", "clinic_info", "/tools/clinic-info"), "t2": _tool("t2", "zeta", "/z")}
        self.writes: list[tuple[str, str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "PATCH":
            body = json.loads(request.content)
            self.writes.append((path, request.url.params.get("branch_id", ""), body))
            target = (
                self.agent if path.startswith("/v1/convai/agents/") else self.tools[path.rsplit("/", 1)[1]]
            )
            _merge(target, body)
            return httpx.Response(200, json={})
        if path == f"/v1/convai/agents/{AGENT_ID}":
            return httpx.Response(200, json=self.agent)
        tool_id = path.rsplit("/", 1)[1]
        if tool_id in self.tools:
            return httpx.Response(200, json=self.tools[tool_id])
        return httpx.Response(404, json={"detail": "not found"})


@pytest.fixture
def fake() -> FakeElevenLabs:
    return FakeElevenLabs()


@pytest.fixture
def api(fake: FakeElevenLabs) -> sync.ElevenLabsAPI:
    client = httpx.Client(base_url="https://api.test", transport=httpx.MockTransport(fake.handler))
    return sync.ElevenLabsAPI(client, AGENT_ID)


@pytest.fixture
def files(tmp_path: Path) -> dict[str, Path]:
    return {"agent_json": tmp_path / "agent.json", "prompt_md": tmp_path / "prompt.md"}


def test_pull_exports_managed_fields_without_metadata(
    api: sync.ElevenLabsAPI, files: dict[str, Path]
) -> None:
    bases = sync.pull(api, **files)
    state = json.loads(files["agent_json"].read_text())

    assert bases == [PROD]
    assert state["agent_id"] == AGENT_ID
    assert state["config"]["conversation_config.tts.voice_id"] == "voz1"
    assert sync.PROMPT_PATH not in state["config"]
    assert [t["tool_config"]["name"] for t in state["tools"]] == ["clinic_info", "zeta"]
    tool = state["tools"][0]
    assert tool["tool_config"]["api_schema"]["url"] == "{BASE_URL}/tools/clinic-info"
    raw = files["agent_json"].read_text()
    assert "alguien@example.com" not in raw and "version_id" not in raw and "usage_stats" not in raw
    assert sync.parse_prompt_md(files["prompt_md"].read_text()) == "Eres la recepcionista."


def test_pull_is_stable(api: sync.ElevenLabsAPI, files: dict[str, Path]) -> None:
    sync.pull(api, **files)
    first = {name: path.read_text() for name, path in files.items()}
    sync.pull(api, **files)
    assert {name: path.read_text() for name, path in files.items()} == first


def test_push_without_changes_writes_nothing(
    api: sync.ElevenLabsAPI, fake: FakeElevenLabs, files: dict[str, Path]
) -> None:
    sync.pull(api, **files)
    assert sync.push(api, PROD, **files) == []
    assert fake.writes == []


def test_push_applies_prompt_field_and_tool_changes(
    api: sync.ElevenLabsAPI, fake: FakeElevenLabs, files: dict[str, Path]
) -> None:
    sync.pull(api, **files)
    files["prompt_md"].write_text("# Prompt\n\nNuevo prompt.\n")
    state = json.loads(files["agent_json"].read_text())
    state["config"]["conversation_config.tts.voice_id"] = "voz2"
    state["tools"][0]["tool_config"]["description"] = "nueva"
    files["agent_json"].write_text(json.dumps(state))

    changes = sync.push(api, PROD, **files)

    assert changes == ["conversation_config.tts.voice_id", "prompt", "tool clinic_info"]
    assert fake.agent["conversation_config"]["agent"]["prompt"]["prompt"] == "Nuevo prompt."
    assert fake.agent["conversation_config"]["tts"] == {"voice_id": "voz2", "stability": 0.5}
    assert fake.tools["t1"]["tool_config"]["description"] == "nueva"
    assert [path for path, _, _ in fake.writes] == ["/v1/convai/tools/t1", f"/v1/convai/agents/{AGENT_ID}"]
    # Después del push, pull deja el repo igual.
    before = files["agent_json"].read_text()
    sync.pull(api, **files)
    assert json.loads(files["agent_json"].read_text()) == json.loads(before)


def test_push_base_url_repoints_every_tool(
    api: sync.ElevenLabsAPI, fake: FakeElevenLabs, files: dict[str, Path]
) -> None:
    sync.pull(api, **files)
    changes = sync.push(api, "https://tunel.example/", **files)

    assert changes == ["tool clinic_info", "tool zeta"]
    assert fake.tools["t1"]["tool_config"]["api_schema"]["url"] == "https://tunel.example/tools/clinic-info"
    assert fake.tools["t1"]["tool_config"]["api_schema"]["request_headers"] == {
        "Authorization": {"secret_id": "sec_123"}
    }
    assert sync.pull(api, **files) == ["https://tunel.example"]


def test_dry_run_does_not_write(
    api: sync.ElevenLabsAPI, fake: FakeElevenLabs, files: dict[str, Path]
) -> None:
    sync.pull(api, **files)
    before = copy.deepcopy(fake.tools)
    assert sync.push(api, "https://otra.example", dry_run=True, **files) == ["tool clinic_info", "tool zeta"]
    assert fake.writes == [] and fake.tools == before


def test_push_rejects_other_agent(api: sync.ElevenLabsAPI, files: dict[str, Path]) -> None:
    sync.pull(api, **files)
    state = json.loads(files["agent_json"].read_text())
    state["agent_id"] = "agent_otro"
    files["agent_json"].write_text(json.dumps(state))
    with pytest.raises(sync.SyncError, match="agent_otro"):
        sync.push(api, PROD, **files)


def test_push_sends_branch_id(fake: FakeElevenLabs, files: dict[str, Path]) -> None:
    client = httpx.Client(base_url="https://api.test", transport=httpx.MockTransport(fake.handler))
    api = sync.ElevenLabsAPI(client, AGENT_ID, branch_id="agtbrch_x")
    sync.pull(api, **files)
    files["prompt_md"].write_text("# Prompt\n\nOtro.\n")
    sync.push(api, PROD, **files)
    assert fake.writes == [(f"/v1/convai/agents/{AGENT_ID}", "agtbrch_x", fake.writes[0][2])]


def test_main_requires_api_key(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(
        sync.SyncSettings, "model_config", {**sync.SyncSettings.model_config, "env_file": None}
    )
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    assert sync.main(["pull"]) == 2
    assert "ELEVENLABS_API_KEY" in capsys.readouterr().err
