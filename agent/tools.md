# Server tools para configurar en ElevenLabs

Agent → Tools → Add tool → **Webhook**. En todos:

- **Headers:** `Authorization` de tipo **Secret** con valor `Bearer <TOOL_API_TOKEN>`.
- **Base URL:** la URL pública del servicio (en desarrollo, un túnel a `localhost:8000`).
- Los parámetros marcados como LLM los llena el modelo; las descripciones de abajo van en el campo *Description* de cada parámetro.

| Nombre | Método y ruta | Parámetros |
|---|---|---|
| `clinic_info` | `GET /tools/clinic-info` | — |
| `check_availability` | `GET /tools/availability` | query `service_id` (string: id del servicio de clinic_info), query `date` (string: YYYY-MM-DD), query `after` (string opcional: HH:MM, solo horarios posteriores) |
| `book_appointment` | `POST /tools/appointments` | body `patient_name`, `phone`, `service_id`, `date` (YYYY-MM-DD), `time` (HH:MM, 24 h), `notes` (opcional), `conversation_id` (variable dinámica `system__conversation_id`) |
| `find_appointments` | `GET /tools/appointments` | query `phone` |
| `cancel_appointment` | `POST /tools/appointments/{appointment_id}/cancel` | path `appointment_id` (folio), body `phone` |

Descripciones sugeridas para el LLM:

- **clinic_info:** "Horarios, dirección y lista de servicios con su id. Úsala antes de agendar para obtener el service_id."
- **check_availability:** "Hasta 3 horarios libres de un servicio en una fecha, con `label` listo para decir en voz alta. Si `has_more` es true, pide los siguientes con `after` = el último horario ofrecido."
- **book_appointment:** "Agenda una cita. Solo después de que el paciente confirme servicio, fecha y hora. Es seguro reintentar con los mismos datos."
- **find_appointments:** "Citas próximas de un teléfono."
- **cancel_appointment:** "Cancela una cita con su folio; el teléfono debe coincidir con el de la cita."

## Webhooks de plataforma

- **Inicio de conversación (llamadas entrantes):** Agent → Security → *Fetch initiation client data from webhook* → `POST /webhooks/conversation-init`. Define en el agente las variables dinámicas `clinic_name`, `patient_name` y `next_appointment` (el webhook siempre devuelve las tres). Si configuras `INIT_WEBHOOK_TOKEN`, el webhook exige `Authorization: Bearer <token>`.
- **Post-call:** Workspace → Webhooks → evento *transcript* → `POST /webhooks/post-call`. Copia el secreto HMAC a `ELEVENLABS_WEBHOOK_SECRET`.
