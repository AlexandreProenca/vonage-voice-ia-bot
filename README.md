# Vonage Voice Bot

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.100%2B-009688.svg)](https://fastapi.tiangolo.com/)
[![Docker](https://img.shields.io/badge/Docker-ready-blue.svg)](Dockerfile)
[![CI](https://github.com/your-org/vonage-voice-bot/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)

Python FastAPI service that bridges a Vonage Voice API WebSocket call to a realtime voice LLM (OpenAI GPT Realtime or xAI Grok Voice), with emergency human transfer, per-caller conversation memory, call persistence, live cost tracking, and a web dashboard.

---

## Architecture Overview

```mermaid
flowchart TD
    subgraph Vonage ["Vonage Voice API"]
        Caller["Caller (PSTN/Mobile)"]
        AnswerWH["Answer Webhook"]
        VWS["Vonage WebSocket Leg"]
    end

    subgraph App ["Vonage Voice Bot Service (FastAPI)"]
        HTTP["HTTP Endpoints (/webhooks, /dashboard)"]
        Bridge["Voice Bridge (/voice WS)"]
        Resampler["Audio Resampler (16kHz PCM <-> 24kHz Base64)"]
        Worker["Background Call Persistence Worker"]
    end

    subgraph LLM ["Realtime LLM Provider"]
        OpenAI["OpenAI GPT Realtime"]
        xAI["xAI Grok Voice"]
    end

    subgraph Data ["State & Storage"]
        Redis[("Redis (Conversation Memory)")]
        Postgres[("PostgreSQL (Call Records & Cost)")]
    end

    subgraph Observability ["Observability & Admin"]
        Dashboard["Web Dashboard (/dashboard)"]
        Prometheus["Prometheus Metrics (/metrics)"]
        OTel["OpenTelemetry / LangSmith"]
    end

    Caller -->|Inbound Call| AnswerWH
    AnswerWH -->|Returns NCCO| Caller
    Caller -->|Audio Stream PCM16| VWS
    VWS <-->|Binary WS| Bridge
    Bridge <--> Resampler
    Resampler <-->|JSON Base64 PCM16| LLM
    Bridge <--> Redis
    Bridge --> Worker
    Worker --> Postgres
    HTTP --> Dashboard
    HTTP --> Prometheus
    Bridge --> OTel
```

---

## Features

- **Realtime Voice Bridge**: Seamless low-latency streaming between Vonage Voice WebSocket (PCM16 16 kHz) and OpenAI / xAI Realtime API (PCM16 24 kHz) with custom streaming `soxr` resamplers.
- **Dual LLM Provider Support**: Choice of OpenAI (`gpt-realtime-2`) or xAI (`grok-voice-think-fast-1.0`) with instant runtime switching from the web dashboard.
- **Barge-in & VAD Handling**: Realtime turn-taking using `semantic_vad` or `server_vad` with immediate audio queue clearance on barge-in.
- **Instant Greeting**: Zero connect-latency perception using instant Vonage TTS in the answer NCCO before WebSocket handshake completes.
- **Emergency Human Transfer & Hangup**: Built-in function tools (`transfer_to_human` via Vonage Voice API JWT call control, and `end_call`).
- **Per-Caller Memory (Redis)**: Optional persistent multi-turn history across calls per phone number.
- **Call Records & Cost Tracking (PostgreSQL)**: Non-blocking call persistence with granular token breakdown, audio transcription tracking, and live USD cost computation.
- **Live Admin Dashboard**: Token-gated SSE web interface for real-time call monitoring, cost analytics, and live config updates.
- **MCP Integration**: Connect remote Model Context Protocol (MCP) servers directly to the realtime voice model.
- **Enterprise Observability**: Native Prometheus metrics, structured JSON logs (Loki-ready), OpenTelemetry (OTLP/Tempo), and LangSmith tracing.

---

## Exposed Endpoints

- `GET /health` — Health check and active call count
- `GET /metrics` — Prometheus metrics
- `GET|POST /webhooks/answer` — Vonage Voice answer webhook (+ `/webhook/answer` alias)
- `POST /webhooks/event` — Vonage Voice status event webhook (+ `/webhook/event` alias)
- `WS /voice` — Binary WebSocket audio bridge endpoint
- `GET /dashboard` — Monitoring & configuration UI (token-gated)
- `GET /dashboard/api/calls` — Current snapshot (JSON)
- `GET /dashboard/api/stream` — Live snapshot stream (Server-Sent Events)
- `GET|PUT /dashboard/api/config` — Live runtime configuration
- `GET /dashboard/api/models` — Realtime models available per provider

---

## Quickstart

### 1. Run Locally with Docker Compose

Copy `.env.example` to `.env` and set required variables:

```bash
cp .env.example .env
```

Set key settings in `.env`:
```bash
OPENAI_API_KEY=sk-your-openai-api-key
PUBLIC_BASE_URL=https://your-public-host.example
VONAGE_WS_AUTH_TOKEN=change-this-shared-token
DASHBOARD_TOKEN=change-this-secret-token
```

Start the service:

```bash
docker compose up --build
```

Verify health:

```bash
curl http://localhost:8000/health
```

---

## Vonage Configuration

1. In your [Vonage Developer Dashboard](https://dashboard.nexmo.com/), set your Voice Application URLs:

   - **Answer URL**: `https://your-public-host.example/webhooks/answer` (HTTP GET/POST)
   - **Event URL**: `https://your-public-host.example/webhooks/event` (HTTP POST)

2. Link a Vonage Virtual Number to your application.

3. The answer webhook returns an NCCO that first plays the greeting (TTS) and connects the audio stream to:
   ```text
   wss://your-public-host.example/voice
   ```
   with `content-type: audio/l16;rate=16000`.

---

## Provider Comparison

| Feature | OpenAI (`openai`) | xAI (`xai`) |
|---|---|---|
| Environment Key | `OPENAI_API_KEY` | `XAI_API_KEY` |
| Default Model | `gpt-realtime-2` | `grok-voice-think-fast-1.0` |
| Default Voice | `marin` | `ara` |
| Turn Detection | `semantic_vad` | `server_vad` |
| Pricing Model | Detailed per-token | Per minute (`XAI_PRICE_PER_MINUTE`) |

---

## Call Control Tools

Two built-in function tools let the agent act on the call:

- **`transfer_to_human`**: Hands the live call over to a human operator via Vonage Voice API (`PUT /v1/calls/{uuid}` with JWT auth).
  ```env
  VONAGE_APPLICATION_ID=your-app-id
  VONAGE_PRIVATE_KEY=/app/vonage-private.key
  EMERGENCY_TRANSFER_NUMBER=15551234567 # E.164 format without '+'
  ```
- **`end_call`**: Gracefully hangs up after waiting for the agent's goodbye audio to complete.

---

## Storage & Observability

### Memory (Redis)
```env
REDIS_URL=redis://redis:6379/0
MEMORY_TTL_DAYS=90
```

### Persistence (PostgreSQL)
```env
DATABASE_URL=postgresql://user:pass@postgresql:5432/voicebot_db
```

### Observability Stack (Grafana / Prometheus / Loki / Tempo)
Run the full local observability stack:

```bash
make obs-up      # Starts app + Prometheus + Loki + Tempo + Grafana
# Grafana:    http://localhost:3000  (Dashboard: "Vonage Voice Bot")
# Prometheus: http://localhost:9090
make obs-down
```

---

## Remote Deployment

Use the deployment script or Makefile target to sync and build on a remote host:

```bash
make deploy            # Build and recreate container on remote host
make deploy-no-env     # Deploy without copying local .env
make deploy-tests      # Run tests on remote host before deployment
```

Configuration defaults:
```text
REMOTE_HOST=root@deploy.example.com
REMOTE_DIR=/opt/vonage-voice-bot
IMAGE_NAME=vonage-voice-bot:latest
```

---

## Community & Contributing

We welcome contributions from the community!

- **Bug Reports & Feature Requests**: Please use our [Issue Templates](.github/ISSUE_TEMPLATE/).
- **Contributing Code**: Read our [Contributing Guide](CONTRIBUTING.md) for details on setup, style, and testing.
- **Code of Conduct**: All participants must follow our [Code of Conduct](CODE_OF_CONDUCT.md).
- **Security Vulnerabilities**: Review our [Security Policy](SECURITY.md) for private vulnerability reporting.

---

## License

This project is licensed under the [MIT License](LICENSE).
