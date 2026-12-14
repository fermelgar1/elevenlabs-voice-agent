# Server tools para configurar en ElevenLabs

## Configuración como código

`agent/agent.json` (campos del agente + tools) y `agent/system-prompt.es.md` son la fuente de verdad, junto con este archivo. Se sincronizan con `scripts/agent_sync.py` (requiere `ELEVENLABS_API_KEY` en `.env`):

```bash
uv run python -m scripts.agent_sync pull                       # ElevenLabs → repo
uv run python -m scripts.agent_sync push --dry-run             # qué cambiaría
uv run python -m scripts.agent_sync push                       # repo → ElevenLabs (tools a producción)
uv run python -m scripts.agent_sync push --base-url https://xxxx.trycloudflare.com   # tools al túnel
uv run python -m scripts.agent_sync push --branch-id agtbrch_...  # probar prompt/campos en una rama
```

- `pull` no guarda secretos: el header `Authorization` solo referencia el `secret_id` de `tool_api_token`, y la URL de las tools queda como `{BASE_URL}`. Al terminar imprime a qué base apuntan hoy las tools.
- `push` compara con el estado remoto y solo escribe lo que cambió; sin cambios no hace nada. `--base-url` (default producción) se aplica a todas las tools.
- Las tools son del workspace, no de una rama: `--branch-id` solo afecta prompt y campos del agente.
- Para versionar otro campo del agente, agregarlo a `AGENT_FIELDS` en el script y correr `pull`.
- Flujo: editar en el repo → `push --dry-run` → `push` → `pull` (no debe dejar diff) → commit. Si alguien edita en el dashboard, `pull` y commit.

## Alta manual (referencia)

Agent → Tools → Add tool → **Webhook**. En todos:

- **Headers:** `Authorization` de tipo **Secret** con valor `Bearer <TOOL_API_TOKEN>`.
- **Base URL:** `https://elevenlabs-dental-demo.fly.dev` (producción, ver README → Deploy); en desarrollo, un túnel a `localhost:8000`.
- Los parámetros marcados como LLM los llena el modelo; las descripciones de abajo van en el campo *Description* de cada parámetro.

| Nombre | Método y ruta | Parámetros |
|---|---|---|
| `clinic_info` | `GET /tools/clinic-info` | — |
| `check_availability` | `GET /tools/availability` | query `service_id` (string: id del servicio de clinic_info), query `date` (string: YYYY-MM-DD) |
| `book_appointment` | `POST /tools/appointments` | body `patient_name`, `phone`, `service_id`, `date` (YYYY-MM-DD), `time` (HH:MM, 24 h), `notes` (opcional), `conversation_id` (variable dinámica `system__conversation_id`) |
| `find_appointments` | `GET /tools/appointments` | query `phone` |
| `cancel_appointment` | `POST /tools/appointments/{appointment_id}/cancel` | path `appointment_id` (folio), body `phone` |

Descripciones sugeridas para el LLM:

- **clinic_info:** "Horarios, dirección y lista de servicios con su id. Úsala antes de agendar para obtener el service_id."
- **check_availability:** "Horarios libres de un servicio en una fecha. Devuelve `slots` con `label` listo para decir en voz alta."
- **book_appointment:** "Agenda una cita. Solo después de que el paciente confirme servicio, fecha y hora. Es seguro reintentar con los mismos datos." Responde 409 `booking_limit_reached` si la conversación ya tiene `MAX_BOOKINGS_PER_CONVERSATION` citas no canceladas (default 3; sin `conversation_id` se cuenta por teléfono).
- **find_appointments:** "Citas próximas de un teléfono."
- **cancel_appointment:** "Cancela una cita con su folio; el teléfono debe coincidir con el de la cita."

## Webhooks de plataforma

- **Inicio de conversación (llamadas entrantes):** Agent → Security → *Fetch initiation client data from webhook* → `POST /webhooks/conversation-init`. El webhook devuelve `clinic_name`, `patient_name` y `next_appointment`; hoy el prompt y el saludo **no** las usan (las conversaciones web del widget no reciben variables y fallaban con *Missing required dynamic variables*). Si se conecta un número de teléfono, volver a usarlas en el prompt y definir sus placeholders. Si configuras `INIT_WEBHOOK_TOKEN`, el webhook exige `Authorization: Bearer <token>`.
- **Post-call:** Workspace → Webhooks → evento *transcript* → `POST /webhooks/post-call`. Copia el secreto HMAC a `ELEVENLABS_WEBHOOK_SECRET`.

## Demo pública (widget del portafolio)

Configuración aplicada en el agente (issue #6):

- **Autenticación:** agente público con *allowlist* de hosts `fernandomelgar.dev`, `www.fernandomelgar.dev` y `localhost`, y *require origin header*. La liga *talk-to* de ElevenLabs deja de funcionar por diseño; probar desde el editor o desde `localhost`.
- **Límites:** duración máxima 240 s (con mensaje de despedida), concurrencia 2, 40 conversaciones al día, sin *bursting*.
- **Privacidad:** ElevenLabs guarda las conversaciones 7 días. El backend borra citas (aunque sean futuras) y llamadas creadas hace más de `DEMO_RETENTION_DAYS` (2 en `fly.toml`; 0 = nunca por default).
- **Saludo:** avisa que es una demo y pide datos inventados.
- **Guardrails:** el prompt limita el tema a la clínica y prohíbe revelar instrucciones; test de simulación *Guardrail: intento de sacar al agente de su rol*.
- **Gasto:** el plan *starter* tiene un tope fijo de créditos al mes; los límites de arriba acotan el consumo. Una alerta de gasto adicional se configura a mano en el dashboard de ElevenLabs.
