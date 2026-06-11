# Vonage Voice Bot

Python FastAPI service that bridges a Vonage Voice API WebSocket call to the OpenAI Realtime API.

The app exposes:

- `GET /health`
- `GET|POST /webhooks/answer`
- `POST /webhooks/event`
- `GET|POST /webhook/answer` (compatibility alias)
- `POST /webhook/event` (compatibility alias)
- `WS /voice`

Audio path:

- Vonage: binary `audio/l16;rate=16000`, PCM16 little-endian.
- OpenAI Realtime: JSON events with base64 PCM16 at 24 kHz.
- Resampling: streaming `soxr` resamplers (16 kHz ↔ 24 kHz) that keep filter state across chunks, one per direction per call; the output resampler is flushed at the end of each response and reset on barge-in.
- Turn-taking and barge-in: OpenAI Server VAD with `interrupt_response=true`; on `input_audio_buffer.speech_started`, the app sends Vonage `{"action":"clear"}` only when assistant audio is actively queued or playing.
- Tools: optional OpenAI Realtime MCP tools configured with `MCP_SERVERS`.
- Observability: Prometheus metrics at `/metrics`, structured JSON logs with per-call correlation ids (Loki-ready), optional OpenTelemetry traces (OTLP), and optional LangSmith traces for LLM-level inspection.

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
accepts both `GET` and `POST`, because Vonage can be configured to call either
method. If Vonage logs show `404 Not Found` or `405 Method Not Allowed` for
`/webhook/answer`, deploy the compatibility aliases and POST handler.

The answer webhook returns an NCCO that connects the call to:

```text
wss://your-public-host.example/voice
```

with `content-type: audio/l16;rate=16000`.

If `VONAGE_WS_AUTH_TOKEN` is set, the NCCO includes custom WebSocket authorization:

```json
{"type":"custom","value":"Bearer change-this-shared-token"}
```

If the token is unset, `/voice` accepts unauthenticated connections (each one
opens a paid OpenAI Realtime session); the app logs a warning at startup.

## Resilience

- `MAX_CONCURRENT_CALLS` (default 20): additional calls are rejected with
  WebSocket close code 1013 before any OpenAI session is opened.
- `MAX_CALL_DURATION_SECONDS` (default 3600): hard cap per call.
- `OPENAI_RECONNECT_ATTEMPTS` (default 2): if the OpenAI Realtime socket drops
  or closes mid-call, the bridge reconnects and starts a fresh session while
  keeping the caller on the line. The new session does not retain prior
  conversation context.
- Invalid `MCP_SERVERS` JSON fails at startup instead of on the first call.
- `GET /health` reports `active_calls` alongside `status`.
- `GET /metrics` exposes Prometheus metrics (see Observability).
- The container shuts down gracefully: uvicorn drains calls for up to 30s
  (`--timeout-graceful-shutdown`) and Docker Compose waits 45s
  (`stop_grace_period`) before SIGKILL.

## MCP servers

Set `MCP_SERVERS` to a JSON list of remote MCP servers or OpenAI-managed connectors.
These are passed to OpenAI Realtime as `session.tools`, so the Realtime API calls
the MCP server directly during the voice conversation.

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
  - `voice_barge_ins_total`, `voice_mcp_calls_total{status}`.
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

When enabled, the app creates:

- one trace per `/voice` WebSocket call;
- short spans for `/webhooks/answer` and `/webhooks/event`;
- child spans for OpenAI Realtime session setup and MCP list/call events;
- aggregate counters for audio chunks, bytes, output frames, barge-in events, and OpenAI event types.

The app does not send raw audio, base64 audio payloads, OpenAI API keys, Vonage auth tokens, or MCP authorization values to LangSmith. Phone numbers are masked by default; set `LANGSMITH_INCLUDE_PII=true` only if full caller/called numbers are acceptable in your LangSmith project.

## Development

Install dependencies and run tests:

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

The deploy script syncs this directory to `n8nserver`, builds the Docker image on that server, and starts the Compose service.

```bash
chmod +x scripts/deploy-n8nserver.sh
scripts/deploy-n8nserver.sh
```

Defaults:

```text
REMOTE_HOST=root@n8n.ee.dev.br
REMOTE_DIR=/opt/vonage-voice-bot
IMAGE_NAME=vonage-voice-bot:latest
PROJECT_NAME=vonage-voice-bot
```

By default, the script uploads local `.env` to the remote app directory without printing it. To skip that:

```bash
scripts/deploy-n8nserver.sh --no-env
```
