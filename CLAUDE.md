# ElevenLabs Voice Agent · recepcionista dental

Agente de voz de ElevenLabs (Agents) que llama por webhook a un backend FastAPI para consultar disponibilidad, agendar, buscar y cancelar citas de una clínica dental ficticia. Python 3.12 + uv. Repo: `fermelgar1/elevenlabs-voice-agent` (cuenta personal; nunca `fernandomelgar1`).

## Comandos
- `uv sync`
- `cp .env.example .env` y llenar `TOOL_API_TOKEN` y `ELEVENLABS_WEBHOOK_SECRET`
- `uv run uvicorn app.main:app --reload` → http://localhost:8000/docs
- Túnel para probar con el agente real: `cloudflared tunnel --url http://localhost:8000`
- Deploy: Fly.io (`fly.toml`, `Dockerfile`, volumen en `/data`); `fly deploy`. CI despliega en push a `main` si existe el secret `FLY_API_TOKEN`.
- **Checks** (los mismos que el CI en `.github/workflows/ci.yml`):
  `uv run ruff check . && uv run ruff format --check . && uv run mypy app scripts && uv run pytest -q`

## Arquitectura
- `app/routers/` → `app/services/` → `app/adapters/`. Los routers solo validan y delegan; la lógica vive en services; los services dependen de `Protocol`s (`SchedulingRepository` en `adapters/scheduling.py`, `CallRepository` en `adapters/calls.py`), así que cambiar de almacenamiento no toca los endpoints.
- `routers/tools.py` — server tools del agente bajo `/tools/*` (Bearer `TOOL_API_TOKEN`, comparado en tiempo constante): `clinic-info`, `availability` (máx. 3 horarios, `after=HH:MM` para paginar, `has_more`), `appointments` (POST agenda idempotente, GET busca por teléfono), `appointments/{id}/cancel`.
- `routers/webhooks.py` — `/webhooks/conversation-init` (saludo personalizado con variables dinámicas; nunca falla la llamada) y `/webhooks/post-call` (firma HMAC-SHA256 con ventana de tolerancia, idempotente, guarda en SQLite).
- `adapters/sqlite.py` — SQLite de la stdlib con WAL; migraciones en orden, `PRAGMA user_version` = cuántas se aplicaron (agregar una migración nueva al final, nunca editar las viejas). El chequeo de traslape + insert va dentro de `BEGIN IMMEDIATE`. `STORAGE_BACKEND=memory` para demos desechables.
- `adapters/http.py` — `ResilientClient`: timeout por intento, backoff exponencial con jitter, reintenta solo fallas transitorias.
- `app/errors.py` — todo error sale como `{"ok": false, "error": {"code", "message", "retryable"}}` con status HTTP real (401/404/409/422/503/500).
- `app/config.py` — settings por env (ver `.env.example`). `data/clinic.demo.json` = datos ficticios de la clínica.
- `agent/system-prompt.es.md` (prompt), `agent/agent.json` (campos + tools) y `agent/tools.md` (doc); se sincronizan con ElevenLabs vía `uv run python -m scripts.agent_sync pull|push [--base-url] [--branch-id] [--dry-run]` (requiere `ELEVENLABS_API_KEY`).
- `scripts/recent_calls.py` — `uv run python -m scripts.recent_calls [-n 10]` muestra las últimas llamadas (resumen, motivo, servicio, evaluación); abre la base en solo lectura (no migra). En Fly, como `app` y desde `/app`: `fly ssh console -C "setpriv --reuid=app --regid=app --init-groups sh -c 'cd /app && python -m scripts.recent_calls'"`. El análisis post-call (idioma `es`, criterio `solicitud_resuelta`, data collection `motivo_llamada`/`servicio`) vive en `agent/agent.json`; `services/calls.py` copia esos campos a columnas de `calls`.
- Tests en `tests/` con `TestClient` (fixtures en `conftest.py`); `test_webhooks.py` valida la firma contra el SDK oficial `elevenlabs` (solo dev).

## Reglas
- Ningún secreto en el repo (`.env` está ignorado; solo `.env.example` con valores vacíos).
- Contratos de request/response siempre con modelos Pydantic (`app/models.py`); mypy en modo `strict`.
- Cada tool regresa un `message` corto que el LLM pueda decir en voz alta tal cual (español de México, sin listas largas). Los mensajes de error también.
- Si cambia una tool (ruta, parámetros o respuesta): actualizar `agent/agent.json` y `agent/tools.md` (y el prompt si aplica) y correr `agent_sync push`.
- Las búsquedas de citas nunca revelan datos de otros pacientes.

## Datos del agente (no son secretos)
- `agent_id`: `agent_8001m991ge2rfpgbeayyxt1nhaxd` — "Recepcionista Dental (demo)", idioma `es`
- Voz: `Gv4qRuow0ThL6P26RNii` · LLM: `deepseek-v41-flash`
- Tools: `clinic_info`, `check_availability`, `book_appointment`, `find_appointments`, `cancel_appointment`; 7 tests adjuntos (incl. confirmación de apellido)
- El Bearer de las tools vive en el secret de ElevenLabs `tool_api_token`
- Para inspeccionarlo usar el MCP de ElevenLabs (`agents_get_config_summary`) antes que `agents_get` completo.

## Eficiencia de tokens (obligatorio)
- **Agentes/subagentes: NO usar** salvo que el usuario lo pida. El repo es pequeño; buscar con `grep`/`find` directo. Si se pide uno, usar `model: haiku` para búsquedas y darle un prompt cerrado con el formato de respuesta esperado.
- **Leer lo mínimo:** `grep -n` antes de `Read`; usar `offset/limit` en archivos largos; no releer un archivo tras editarlo.
- **No leer:** `.venv/`, `uv.lock`, `var/` (bases SQLite), cachés (`.mypy_cache`, `.ruff_cache`, `.pytest_cache`).
- **Salidas de comandos recortadas:** `uv run pytest -q 2>&1 | tail -15`, `uv run ruff check . 2>&1 | tail -5`, `git log --oneline -5`.
- **Paralelizar** llamadas independientes en un solo turno; agrupar ediciones mecánicas en un solo comando.
- **No re-verificar** lo ya establecido: la cuenta `fermelgar1` y las credenciales están configuradas en `.git/config` (solo revisar si un push falla).
- **Preguntar solo si bloquea**; si hay un default razonable, aplicarlo y mencionarlo.
- **Respuestas cortas:** qué cambió, resultado de los checks y siguiente paso. Sin repetir código en el chat.
- Al terminar un issue, sugerir `/clear` antes del siguiente.

## Flujo de trabajo
- Trabajo por issues de GitHub, uno por sesión, gastando los mínimos tokens: `gh issue view N`, leer solo los archivos necesarios.
- Rama `issue-N-slug`; commit en español con `Closes #N`; correr los checks antes de commit.
- Si cambia el esquema de SQLite: nueva migración al final de la lista en `adapters/sqlite.py` + test en `tests/test_sqlite_repository.py`.
- Si cambia la config (`app/config.py`): actualizar `.env.example`.
