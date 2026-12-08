# ElevenLabs Voice & API Integration Prototype

A conversational voice receptionist for a dental clinic. An **ElevenLabs Agent** handles the phone call and calls a **FastAPI** backend through webhook tools to check availability, book, look up, and cancel appointments in real time.

> Status: **In Progress**. Clinic data in `data/clinic.demo.json` is fictional.

## Architecture

```
Caller ──► ElevenLabs Agent (ASR · LLM · TTS)
              │  server tools (Bearer auth)              platform webhooks
              ▼                                            │
          /tools/*  ──► AppointmentService ──► SchedulingRepository (Protocol)
                                              ├─ SQLite (default, persistent) · InMemory (demos)
                                              └─ next: Google Calendar / clinic PMS
          /webhooks/conversation-init  ◄── inbound call: personalized greeting (dynamic variables)
          /webhooks/post-call          ◄── HMAC-signed transcript + analysis, idempotent → stored in SQLite
```

**Engineering focus**

- **Clean REST contracts:** Pydantic models for every request and response. Each tool response includes a short `message` the LLM can speak directly.
- **Structured errors:** every error has the shape `{"ok": false, "error": {"code", "message", "retryable"}}` and uses a real HTTP status (401/404/409/422/503).
- **Resilience:**
  - Bookings are idempotent, so the agent can retry after a timeout without double-booking.
  - A lock prevents two callers from taking the same slot at once.
  - `ResilientClient` uses per-attempt timeouts and exponential backoff with jitter, and retries only transient failures.
  - The call-start webhook falls back to a generic greeting instead of failing the call.
- **Security:**
  - Server tools need a Bearer token, compared in constant time.
  - Post-call webhooks are HMAC-SHA256 verified with a timestamp tolerance window. A contract test checks this against the official SDK.
  - Appointment lookups never reveal other patients' data.
- **Persistence:** appointments and call summaries (post-call) in SQLite via the stdlib, with versioned migrations (`PRAGMA user_version`) and WAL. The overlap check and insert run inside `BEGIN IMMEDIATE`, so two workers sharing the file can never double-book. Set `STORAGE_BACKEND=memory` for throwaway demos.
- **Public demo hardening:** when `DEMO_RETENTION_DAYS` is set (2 on Fly), appointments and call records created before that are purged on startup and every hour; each conversation can hold at most `MAX_BOOKINGS_PER_CONVERSATION` non-cancelled bookings; phone numbers are masked in log messages (including uvicorn's access log, URL-encoded or not).
- **Modular adapters:** services depend on small `Protocol`s, so swapping the in-memory store for a real calendar or CRM doesn't touch the endpoints.

## Run locally

```bash
uv sync
cp .env.example .env            # set TOOL_API_TOKEN and ELEVENLABS_WEBHOOK_SECRET
uv run uvicorn app.main:app --reload
# http://localhost:8000/docs
```

To connect a real agent, expose the port with a tunnel (e.g. `cloudflared tunnel --url http://localhost:8000`). Then follow:

- [`agent/tools.md`](agent/tools.md): tool and webhook configuration in ElevenLabs.
- [`agent/system-prompt.es.md`](agent/system-prompt.es.md): agent system prompt (Spanish).

## Checks

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy app && uv run pytest -q
```

## Deploy (Fly.io)

One machine with a volume mounted at `/data` (SQLite needs persistent disk), always on (`min_machines_running = 1`) so the first tool call of a conversation never waits on a cold start. Config lives in [`fly.toml`](fly.toml); the image is the multi-stage [`Dockerfile`](Dockerfile) (uv, non-root user, `ENVIRONMENT=production` hides `/docs`).

First deploy:

```bash
brew install flyctl && fly auth login
fly apps create elevenlabs-dental-demo
fly volumes create dental_data --region dfw --size 1
fly secrets set TOOL_API_TOKEN=... ELEVENLABS_WEBHOOK_SECRET=... INIT_WEBHOOK_TOKEN=...
fly deploy
curl https://elevenlabs-dental-demo.fly.dev/health
```

Then point the 5 tools, the post-call webhook and the conversation-init webhook in ElevenLabs at `https://elevenlabs-dental-demo.fly.dev` (see [`agent/tools.md`](agent/tools.md)).

**Rotating secrets:** generate a new value (`python3 -c "import secrets; print(secrets.token_urlsafe(32))"`), run `fly secrets set NAME=value` (this restarts the machine), then update the same value in ElevenLabs (`tool_api_token` secret, or the webhook HMAC secret). Calls in flight during the switch can fail with 401.

**Continuous deploy:** CI deploys on every push to `main` once the checks pass, if the repo has the `FLY_API_TOKEN` secret (`fly tokens create deploy -x 999999h`, then `gh secret set FLY_API_TOKEN`). Without it the deploy job is skipped.

## Roadmap

Open work is tracked in [GitHub issues](https://github.com/fermelgar1/elevenlabs-voice-agent/issues):

- [x] Deploy the backend with a stable URL (Fly.io + volume for SQLite): [#5](https://github.com/fermelgar1/elevenlabs-voice-agent/issues/5)
- [x] Harden the agent and backend for a public demo (widget): [#6](https://github.com/fermelgar1/elevenlabs-voice-agent/issues/6)
- [ ] Agent config as code, synced with the ElevenLabs API: [#7](https://github.com/fermelgar1/elevenlabs-voice-agent/issues/7)
- [ ] Post-call analysis in Spanish, data collection and name confirmation: [#8](https://github.com/fermelgar1/elevenlabs-voice-agent/issues/8)
- [ ] Google Calendar adapter on top of `ResilientClient`
- [ ] WhatsApp/SMS confirmation after booking
- [ ] Twilio phone number + end-to-end call test
