# Vonage Voice Bot

Python FastAPI service that bridges a Vonage Voice API WebSocket call to a
realtime voice LLM (OpenAI GPT Realtime or xAI Grok Voice), with emergency
human transfer, per-caller conversation memory, call persistence, live cost
tracking and a web dashboard.

The app exposes:

- `GET /health`
- `GET /metrics` (Prometheus)
- `GET|POST /webhooks/answer` (+ `/webhook/answer` compatibility alias)
- `POST /webhooks/event` (+ `/webhook/event` compatibility alias)
- `WS /voice`
- `GET /dashboard` — monitoring & configuration UI (token-gated)
- `GET /dashboard/api/calls` — current snapshot (JSON)
- `GET /dashboard/api/stream` — live snapshot stream (Server-Sent Events)
- `GET|PUT /dashboard/api/config` — runtime configuration
- `GET /dashboard/api/models` — realtime models available per provider

Audio path:

- Vonage: binary `audio/l16;rate=16000`, PCM16 little-endian.
- Realtime LLM: JSON events with base64 PCM16 at 24 kHz.
- Resampling: streaming `soxr` resamplers (16 kHz ↔ 24 kHz) that keep filter state across chunks, one per direction per call; the output resampler is flushed at the end of each response and reset on barge-in.
- Turn-taking and barge-in: OpenAI `semantic_vad` (Grok uses `server_vad`) with `interrupt_response=true`; on `input_audio_buffer.speech_started`, the app sends Vonage `{"action":"clear"}` only when assistant audio is actively queued or playing.
- Greeting: played instantly by Vonage TTS in the answer NCCO (`GREETING_TEXT`), before the WebSocket leg is even up, to mask realtime-session connect latency.
- Tools: optional remote MCP tools (`MCP_SERVERS`) plus two built-in function tools, `transfer_to_human` and `end_call`.
- Observability: Prometheus metrics at `/metrics`, structured JSON logs with per-call correlation ids (Loki-ready), optional OpenTelemetry traces (OTLP), and optional LangSmith traces.

## Run locally

Copy `.env.example` to `.env` and set at least:

```bash
OPENAI_API_KEY=sk-your-key
PUBLIC_BASE_URL=https://your-public-host.example
VONAGE_WS_AUTH_TOKEN=change-this-shared-token
```

Start the service:

```bash
docker compose up --build
```

Health check:

```bash
curl http://localhost:8000/health
```

## Configure Vonage

Configure the Voice application answer URL for the number `+17607090100`:

```text
https://your-public-host.example/webhooks/answer
```

Configure the event URL:

```text
https://your-public-host.example/webhooks/event
```

The singular paths `/webhook/answer` and `/webhook/event` are also accepted
for compatibility with older Vonage application settings. The answer webhook
accepts both `GET` and `POST`.

The answer webhook returns an NCCO that first plays the greeting (TTS) and then
connects the call to:

```text
wss://your-public-host.example/voice
```

with `content-type: audio/l16;rate=16000`. If `VONAGE_WS_AUTH_TOKEN` is set, the
NCCO includes custom WebSocket authorization (`Bearer <token>`); if unset,
`/voice` accepts unauthenticated connections and logs a warning at startup.

## LLM provider (GPT Realtime or Grok Voice)

Set `LLM_PROVIDER=openai` (default) or `LLM_PROVIDER=xai`. Both speak the OpenAI
Realtime protocol, so the whole audio/tool/transfer/memory path is identical.

| | OpenAI (`openai`) | xAI (`xai`) |
|---|---|---|
| Key | `OPENAI_API_KEY` | `XAI_API_KEY` |
| Model | `OPENAI_REALTIME_MODEL` (`gpt-realtime-2`) | `XAI_REALTIME_MODEL` (`grok-voice-think-fast-1.0`) |
| Voice | `OPENAI_VOICE` (`marin`) | `XAI_VOICE` (`ara`) |
| Turn detection | `semantic_vad` | `server_vad` |
| Billing | per token (detailed) | per minute (`XAI_PRICE_PER_MINUTE`, $0.05) |

The provider, model and voice can also be switched at runtime from the
dashboard. Switching to `xai` requires `XAI_API_KEY` to be present.

## Agent prompt

The agent system prompt defaults to `app/prompts.py` and can be overridden with
the `AGENT_PROMPT` env var or edited live from the dashboard (applies to the
next call; reverts to the env/default on restart).

## Emergency transfer & ending calls

Two built-in function tools let the agent act on the call:

- **`transfer_to_human`** — hands the live call to a human operator. The agent
  calls it on emergencies/danger or when the caller asks for a person. It uses
  the Vonage Voice API (`PUT /v1/calls/{uuid}`, JWT auth) to transfer the
  inbound leg to an NCCO that connects to `EMERGENCY_TRANSFER_NUMBER`. The
  destination can be on any carrier (it is a normal PSTN dial).
- **`end_call`** — hangs up. After a short goodbye the agent calls it; the
  bridge waits a short grace period for the goodbye audio to play out, then
  closes the WebSocket leg so Vonage drops the call.

Transfer requires JWT credentials:

```env
VONAGE_APPLICATION_ID=your-app-id
VONAGE_PRIVATE_KEY=/app/vonage-private.key   # file path OR the PEM contents
EMERGENCY_TRANSFER_NUMBER=18578881057        # E.164 without '+'
```

Credentials are validated at startup (a missing/unreadable key logs an error
loudly instead of failing mid-emergency). If any are unset the tool is disabled
and the agent is told transfer is unavailable.

## Conversation memory (Redis)

Set `REDIS_URL` to give the agent long-term, per-caller memory. Each caller
number maps to a Redis list of transcript lines shared across calls; on connect
the recent history is injected into the session instructions so the agent
remembers names, vehicles, addresses and pending requests.

```env
REDIS_URL=redis://redis:6379/5
MEMORY_TTL_DAYS=90
MEMORY_MAX_MESSAGES=400        # stored per caller (trimmed)
MEMORY_CONTEXT_MESSAGES=30     # injected into each session
```

Redis failures degrade to "no memory" and never break a live call. Pending
writes are drained at call end so the last turns are not lost.

## Call persistence & cost tracking (PostgreSQL)

Set `DATABASE_URL` to persist every finished call to a `calls` table for later
reporting. Records go through a bounded in-memory queue consumed by a background
worker, so a slow or unavailable database never blocks call handling (saves are
retried, then dropped with a warning and the `voice_call_store_saves_total`
metric).

```env
DATABASE_URL=postgresql://user:pass@postgresql:5432/voicebot_db
```

Each row captures: caller/called, timestamps, duration, who hung up, Vonage
price, transfer flag/reason, tools used (JSONB), full token breakdown
(input/output/cached/audio/text + transcription) and computed **cost in USD**.

Cost is computed per call from the realtime `usage` events plus the input
transcription usage, priced via the `OPENAI_PRICE_*` env vars (defaults match
`gpt-realtime`); with `LLM_PROVIDER=xai` cost is computed per minute instead.

Example report:

```sql
SELECT started_at::date AS day, count(*) AS calls,
       sum(duration_seconds) AS seconds,
       sum(total_tokens) AS tokens,
       round(sum(cost_usd), 4) AS openai_usd,
       round(sum(transcription_cost_usd), 4) AS transcription_usd,
       round(sum(price::numeric), 4) AS vonage_usd
FROM calls GROUP BY 1 ORDER BY 1 DESC;
```

## Dashboard

`GET /dashboard` serves a single-page monitoring & configuration UI, gated by
`DASHBOARD_TOKEN` (the API is disabled if the token is unset). Open it with the
token, which is stored in the browser.

It shows, in real time (via Server-Sent Events — no polling): active calls with
origin/destination/status/live duration, recent call history, today's totals
(calls, transfers, average duration, **tokens and USD cost**), per-call cost and
tools used, and an aggregate of tools the agent has called.

The configuration panel edits runtime settings (LLM provider/model/voice,
greeting, agent prompt, emergency number, concurrency/duration caps, MCP
options). Changes apply to new calls and revert to the env values on restart.

```env
DASHBOARD_TOKEN=generate-a-long-random-token
```

## Resilience

- `MAX_CONCURRENT_CALLS` (default 20): additional calls are rejected with
  WebSocket close code 1013 before any LLM session is opened.
- `MAX_CALL_DURATION_SECONDS` (default 3600): hard cap per call.
- `OPENAI_RECONNECT_ATTEMPTS` (default 2): if the realtime socket drops or
  closes mid-call, the bridge reconnects and starts a fresh session while
  keeping the caller on the line. On reconnect, conversation memory (if enabled)
  is replayed so context survives.
- Invalid `MCP_SERVERS` JSON fails at startup instead of on the first call.
- Transfer credentials are validated at startup.
- Orphaned active-call records (missed `completed` webhook) are swept so the
  in-memory call map cannot grow without bound.
- Call persistence and conversation memory both fail open: their errors are
  logged and never drop the caller; pending memory writes are drained at call end.
- `GET /health` reports `active_calls`; `GET /metrics` exposes Prometheus metrics.
- The container shuts down gracefully: uvicorn drains calls
  (`--timeout-graceful-shutdown`) and the call-store queue is flushed.

## MCP servers

Set `MCP_SERVERS` to a JSON list of remote MCP servers or OpenAI-managed
connectors. These are passed to the Realtime API as `session.tools`, so the
Realtime API calls the MCP server directly during the voice conversation.

> Remote MCP `server_url` values must be **HTTPS** — the Realtime API rejects
> plain `http://` endpoints.

Example remote MCP server:

```env
MCP_SERVERS=[{"server_label":"openai_docs","server_url":"https://developers.openai.com/mcp","allowed_tools":["search_openai_docs","fetch_openai_doc"],"require_approval":"never"}]
MCP_TOOL_CHOICE=auto
MCP_AUTO_APPROVE=false
```

Example with a token stored in another env var:

```env
PRIVATE_MCP_TOKEN=Bearer replace-me
MCP_SERVERS=[{"server_label":"private","server_url":"https://mcp.example.com","authorization_env":"PRIVATE_MCP_TOKEN","allowed_tools":["lookup_customer"],"require_approval":"never"}]
```

Supported fields per MCP entry:

- `server_label`
- exactly one of `server_url` or `connector_id`
- `allowed_tools`
- `require_approval`
- `authorization` or `authorization_env`
- `headers`
- `server_description`

If an MCP server requests approval, the app rejects it by default to avoid
hanging the phone call. Set `MCP_AUTO_APPROVE=true` only for tool surfaces that
are safe to run without a human approval step.

## Observability (Prometheus / Loki / Tempo / Grafana)

The app instruments itself natively:

- **Metrics** (`GET /metrics`, Prometheus format):
  - `voice_active_calls`, `voice_calls_total{status}` (completed/error/timeout/rejected_capacity), `voice_call_duration_seconds`;
  - `voice_time_to_first_audio_seconds` — latency from the caller going silent to the first assistant audio delta (the key realtime UX metric);
  - `voice_openai_connect_seconds`, `voice_openai_reconnects_total`, `voice_openai_error_events_total`;
  - `voice_barge_ins_total`, `voice_mcp_calls_total{status}`;
  - `voice_call_transfers_total{status}` — emergency transfers (completed/failed/unavailable);
  - `voice_call_store_saves_total{status}` — Postgres persistence (saved/failed/dropped).
- **Logs**: set `LOG_FORMAT=json` for structured JSON logs; every line carries the
  `call_id` (Vonage call uuid) so concurrent calls can be filtered in Loki.
  Logging is non-blocking (queue + writer thread) so stdout never stalls the audio loop.
- **Traces**: set `OTEL_ENABLED=true` plus the standard `OTEL_EXPORTER_OTLP_ENDPOINT`
  to export OpenTelemetry traces (FastAPI auto-instrumentation + a `voice.call`
  span per bridged call) to any OTLP backend, e.g. Tempo.

A ready-to-run local stack lives in `docker-compose.observability.yml`
(Prometheus, Loki + Promtail, Tempo, Grafana with provisioned datasources and a
voice-bot dashboard):

```bash
make obs-up      # app + observability stack
# Grafana:    http://localhost:3000  (anonymous admin, dashboard "Vonage Voice Bot")
# Prometheus: http://localhost:9090
make obs-down
```

The overlay file switches the app to `LOG_FORMAT=json` and `OTEL_ENABLED=true`
automatically. Production deploys that use only `docker-compose.yml` are unaffected.

## LangSmith observability

Enable LangSmith by setting:

```env
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=lsv2-your-langsmith-api-key
LANGSMITH_PROJECT=vonage-voice-bot
LANGSMITH_ENDPOINT=https://api.smith.langchain.com
LANGSMITH_INCLUDE_PII=false
```

When enabled, the app creates one trace per `/voice` call, short spans for the
webhooks, and child spans for session setup, MCP events, transfer and end_call.
It never sends raw audio, API keys, auth tokens or MCP authorization values.
Phone numbers are masked unless `LANGSMITH_INCLUDE_PII=true`.

## Development

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
pytest
```

Validate Compose:

```bash
docker compose config
```

## Deploy to n8nserver

`scripts/deploy-n8nserver.sh` (or `make deploy`) syncs this directory to the
server, builds the Docker image there, and recreates the Compose service.

```bash
make deploy            # build + recreate vonage-voice-bot
make deploy-no-env     # same, without uploading local .env
make deploy-tests      # run pytest in a temp image before starting
```

Defaults:

```text
REMOTE_HOST=root@n8n.ee.dev.br
REMOTE_DIR=/opt/vonage-voice-bot
IMAGE_NAME=vonage-voice-bot:latest
PROJECT_NAME=vonage-voice-bot
```

On the production host the runtime Compose lives in `/docker/n8n/`. Secrets are
read from `/docker/n8n/.env` (referenced as `${VAR}` in the Compose file); the
MCP servers and the voice bot are exposed publicly only through Traefik (HTTPS),
not via host port mappings.
