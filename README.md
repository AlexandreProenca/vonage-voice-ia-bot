# Vonage Voice Bot

Python FastAPI service that bridges a Vonage Voice API WebSocket call to the OpenAI Realtime API.

The app exposes:

- `GET /health`
- `GET /webhooks/answer`
- `POST /webhooks/event`
- `GET /webhook/answer` (compatibility alias)
- `POST /webhook/event` (compatibility alias)
- `WS /voice`

Audio path:

- Vonage: binary `audio/l16;rate=16000`, PCM16 little-endian.
- OpenAI Realtime: JSON events with base64 PCM16 at 24 kHz.
- Resampling: `scipy.signal.resample_poly` with 3:2 from Vonage to OpenAI, and 2:3 from OpenAI to Vonage.
- Turn-taking and barge-in: OpenAI Server VAD with `interrupt_response=true`; on `input_audio_buffer.speech_started`, the app sends Vonage `{"action":"clear"}`.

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
for compatibility with older Vonage application settings. If Vonage logs show
`404 Not Found` for `/webhook/answer` or `/webhook/event`, the app is receiving
the singular path and these aliases must be deployed.

The answer webhook returns an NCCO that connects the call to:

```text
wss://your-public-host.example/voice
```

with `content-type: audio/l16;rate=16000`.

If `VONAGE_WS_AUTH_TOKEN` is set, the NCCO includes custom WebSocket authorization:

```json
{"type":"custom","value":"Bearer change-this-shared-token"}
```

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
