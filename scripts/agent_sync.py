"""Sincroniza la configuración del agente de ElevenLabs con el repo.

    uv run python -m scripts.agent_sync pull
    uv run python -m scripts.agent_sync push [--base-url URL] [--dry-run]

- `pull` escribe `agent/agent.json` (campos administrados del agente + tools) y el cuerpo de
  `agent/system-prompt.es.md`. No guarda secretos: los headers de las tools solo referencian
  el `secret_id` del workspace, y la URL de las tools se guarda como `{BASE_URL}`.
- `push` aplica al agente lo que haya cambiado respecto al estado remoto (prompt, campos y
  tools) y apunta las tools a `--base-url`. Sin cambios no hace ninguna escritura.

Las tools son objetos del workspace, no de una rama: `--branch-id` solo afecta al agente.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent
AGENT_JSON = ROOT / "agent" / "agent.json"
PROMPT_MD = ROOT / "agent" / "system-prompt.es.md"
PROMPT_HEADER = "# Prompt del agente (generado por `scripts/agent_sync.py pull`; editar aquí y correr `push`)"

DEFAULT_AGENT_ID = "agent_8001m991ge2rfpgbeayyxt1nhaxd"
DEFAULT_BASE_URL = "https://elevenlabs-dental-demo.fly.dev"
BASE_URL_PLACEHOLDER = "{BASE_URL}"

PROMPT_PATH = "conversation_config.agent.prompt.prompt"
TOOL_IDS_PATH = "conversation_config.agent.prompt.tool_ids"
# Campos del agente que viven en el repo. Agregar aquí para versionar uno más.
AGENT_FIELDS = (
    "name",
    "tags",
    "conversation_config.agent.first_message",
    "conversation_config.agent.language",
    "conversation_config.agent.dynamic_variables",
    "conversation_config.agent.prompt.llm",
    "conversation_config.agent.prompt.temperature",
    "conversation_config.tts.model_id",
    "conversation_config.tts.voice_id",
    "conversation_config.tts.stability",
    "conversation_config.tts.speed",
    "conversation_config.tts.similarity_boost",
    "conversation_config.conversation.max_duration_seconds",
    "platform_settings.auth",
    "platform_settings.call_limits",
    "platform_settings.summary_language",
    "platform_settings.evaluation",
    "platform_settings.data_collection",
)

Json = dict[str, Any]


class SyncSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    elevenlabs_api_key: str = ""
    elevenlabs_agent_id: str = DEFAULT_AGENT_ID
    elevenlabs_api_url: str = "https://api.elevenlabs.io"


class SyncError(Exception):
    pass


# --- helpers puros (los prueba tests/test_agent_sync.py) ---------------------------------


def get_path(data: Json, path: str) -> Any:
    cur: Any = data
    for key in path.split("."):
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur


def set_path(data: Json, path: str, value: Any) -> None:
    *parents, last = path.split(".")
    cur = data
    for key in parents:
        cur = cur.setdefault(key, {})
    cur[last] = value


def split_base_url(url: str) -> tuple[str, str]:
    """`https://host/tools/x` → (`https://host`, `/tools/x`)."""
    scheme, sep, rest = url.partition("://")
    if not sep:
        raise SyncError(f"URL de tool sin esquema: {url}")
    host, slash, path = rest.partition("/")
    return f"{scheme}://{host}", f"{slash}{path}"


def tool_to_repo(tool: Json) -> tuple[Json, str]:
    """Tool de la API → entrada de agent.json (sin metadatos) y la base URL a la que apunta."""
    config = copy.deepcopy(tool["tool_config"])
    base = ""
    schema = config.get("api_schema") or {}
    if "url" in schema:
        base, path = split_base_url(schema["url"])
        schema["url"] = BASE_URL_PLACEHOLDER + path
    return {"id": tool["id"], "tool_config": config}, base


def tool_from_repo(entry: Json, base_url: str) -> Json:
    config = copy.deepcopy(entry["tool_config"])
    schema = config.get("api_schema") or {}
    if "url" in schema:
        schema["url"] = schema["url"].replace(BASE_URL_PLACEHOLDER, base_url.rstrip("/"))
    return dict(config)


def build_repo_state(agent: Json, tools: list[Json]) -> tuple[Json, str, set[str]]:
    """Estado remoto → (contenido de agent.json, prompt, base URLs encontradas)."""
    entries, bases = [], set()
    for tool in tools:
        entry, base = tool_to_repo(tool)
        entries.append(entry)
        if base:
            bases.add(base)
    state = {
        "agent_id": agent["agent_id"],
        "config": {path: get_path(agent, path) for path in AGENT_FIELDS},
        "tools": sorted(entries, key=lambda e: e["tool_config"]["name"]),
    }
    return state, get_path(agent, PROMPT_PATH) or "", bases


def dump_json(state: Json) -> str:
    return json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def render_prompt_md(prompt: str) -> str:
    return f"{PROMPT_HEADER}\n\n{prompt.rstrip()}\n"


def parse_prompt_md(text: str) -> str:
    header, sep, body = text.partition("\n\n")
    if not sep or not header.startswith("# "):
        raise SyncError(f"{PROMPT_MD.name} debe empezar con un título '# ...' y una línea en blanco")
    return body.rstrip()


def plan_push(
    local: Json,
    prompt: str,
    remote: Json,
    remote_prompt: str,
    remote_tool_ids: list[str],
    remote_tools: dict[str, Json],
    base_url: str,
) -> tuple[Json, dict[str, Json], list[str]]:
    """Calcula qué escribir: (PATCH del agente, PATCH por tool_id, descripción de cambios)."""
    agent_patch: Json = {}
    changes: list[str] = []
    for path in AGENT_FIELDS:
        value = local["config"].get(path)
        if value != remote["config"].get(path):
            set_path(agent_patch, path, value)
            changes.append(path)
    if prompt != remote_prompt.rstrip():
        set_path(agent_patch, PROMPT_PATH, prompt)
        changes.append("prompt")
    tool_ids = [entry["id"] for entry in local["tools"]]
    if sorted(tool_ids) != sorted(remote_tool_ids):  # el orden no importa
        set_path(agent_patch, TOOL_IDS_PATH, tool_ids)
        changes.append("tool_ids")

    tool_patches: dict[str, Json] = {}
    for entry in local["tools"]:
        wanted = tool_from_repo(entry, base_url)
        current = remote_tools.get(entry["id"])
        if current is None:
            raise SyncError(f"La tool {entry['id']} no existe en el workspace; créala y vuelve a hacer pull")
        if wanted != current["tool_config"]:
            tool_patches[entry["id"]] = {"tool_config": wanted}
            changes.append(f"tool {wanted['name']}")
    return agent_patch, tool_patches, changes


# --- cliente de la API -----------------------------------------------------------------------


class ElevenLabsAPI:
    def __init__(self, client: httpx.Client, agent_id: str, branch_id: str | None = None) -> None:
        self.client = client
        self.agent_id = agent_id
        self.params = {"branch_id": branch_id} if branch_id else {}

    def _send(self, method: str, url: str, **kwargs: Any) -> Json:
        response = self.client.request(method, url, **kwargs)
        if response.is_error:
            raise SyncError(f"{method} {url} → {response.status_code}: {response.text[:300]}")
        data: Json = response.json()
        return data

    def get_agent(self) -> Json:
        return self._send("GET", f"/v1/convai/agents/{self.agent_id}", params=self.params)

    def patch_agent(self, body: Json) -> None:
        self._send("PATCH", f"/v1/convai/agents/{self.agent_id}", params=self.params, json=body)

    def get_tool(self, tool_id: str) -> Json:
        return self._send("GET", f"/v1/convai/tools/{tool_id}")

    def patch_tool(self, tool_id: str, body: Json) -> None:
        self._send("PATCH", f"/v1/convai/tools/{tool_id}", json=body)

    def fetch(self) -> tuple[Json, list[Json]]:
        agent = self.get_agent()
        tool_ids = get_path(agent, TOOL_IDS_PATH) or []
        return agent, [self.get_tool(tool_id) for tool_id in tool_ids]


# --- comandos --------------------------------------------------------------------------------


def pull(api: ElevenLabsAPI, agent_json: Path = AGENT_JSON, prompt_md: Path = PROMPT_MD) -> list[str]:
    agent, tools = api.fetch()
    state, prompt, bases = build_repo_state(agent, tools)
    agent_json.write_text(dump_json(state), encoding="utf-8")
    prompt_md.write_text(render_prompt_md(prompt), encoding="utf-8")
    return sorted(bases)


def push(
    api: ElevenLabsAPI,
    base_url: str,
    *,
    dry_run: bool = False,
    agent_json: Path = AGENT_JSON,
    prompt_md: Path = PROMPT_MD,
) -> list[str]:
    local = json.loads(agent_json.read_text(encoding="utf-8"))
    if local["agent_id"] != api.agent_id:
        raise SyncError(f"agent.json es de {local['agent_id']}, no de {api.agent_id}")
    prompt = parse_prompt_md(prompt_md.read_text(encoding="utf-8"))

    agent, tools = api.fetch()
    remote, remote_prompt, _ = build_repo_state(agent, tools)
    remote_tools = {tool["id"]: tool for tool in tools}
    for entry in local["tools"]:
        if entry["id"] not in remote_tools:
            remote_tools[entry["id"]] = api.get_tool(entry["id"])
    agent_patch, tool_patches, changes = plan_push(
        local, prompt, remote, remote_prompt, get_path(agent, TOOL_IDS_PATH) or [], remote_tools, base_url
    )
    if not dry_run:
        # Primero las tools: si el agente falla después, las tools ya apuntan a la base correcta.
        for tool_id, body in tool_patches.items():
            api.patch_tool(tool_id, body)
        if agent_patch:
            api.patch_agent(agent_patch)
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", choices=["pull", "push"])
    parser.add_argument(
        "--base-url", default=DEFAULT_BASE_URL, help=f"URL del backend (default {DEFAULT_BASE_URL})"
    )
    parser.add_argument("--branch-id", help="rama del agente (default: main)")
    parser.add_argument("--dry-run", action="store_true", help="push: solo muestra qué cambiaría")
    args = parser.parse_args(argv)

    settings = SyncSettings()
    if not settings.elevenlabs_api_key:
        print("Falta ELEVENLABS_API_KEY en .env", file=sys.stderr)
        return 2
    client = httpx.Client(
        base_url=settings.elevenlabs_api_url,
        headers={"xi-api-key": settings.elevenlabs_api_key},
        timeout=20,
    )
    api = ElevenLabsAPI(client, settings.elevenlabs_agent_id, args.branch_id)
    try:
        if args.command == "pull":
            bases = pull(api)
            print(f"OK: {AGENT_JSON.relative_to(ROOT)} y {PROMPT_MD.relative_to(ROOT)} actualizados")
            print(f"Las tools apuntan a: {', '.join(bases) or '—'}")
        else:
            changes = push(api, args.base_url, dry_run=args.dry_run)
            verb = "Cambiaría" if args.dry_run else "Aplicado"
            print(f"{verb}: {', '.join(changes)}" if changes else "Sin cambios")
    except SyncError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
