#!/usr/bin/env bash
set -Eeuo pipefail

REMOTE_HOST="${REMOTE_HOST:-root@deploy.example.com}"
REMOTE_DIR="${REMOTE_DIR:-/opt/vonage-voice-bot}"
REMOTE_RUNTIME_DIR="${REMOTE_RUNTIME_DIR:-/docker/n8n}"
REMOTE_RUNTIME_SERVICE="${REMOTE_RUNTIME_SERVICE:-vonage-voice-bot}"
PROJECT_NAME="${PROJECT_NAME:-vonage-voice-bot}"
IMAGE_NAME="${IMAGE_NAME:-vonage-voice-bot:latest}"
REMOTE_DOCKER="${REMOTE_DOCKER:-docker}"
COPY_ENV="${COPY_ENV:-1}"
RUN_TESTS="${RUN_TESTS:-0}"

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]

Deploys this app to a remote Docker host and builds the image there.

Options:
  --host HOST          SSH target or host alias. Default: ${REMOTE_HOST}
  --dir PATH           Remote app directory. Default: ${REMOTE_DIR}
  --image NAME         Docker image name/tag. Default: ${IMAGE_NAME}
  --project NAME       Docker Compose project name. Default: ${PROJECT_NAME}
  --no-env             Do not upload local .env to the remote server.
  --tests              Run pytest inside a temporary image before starting.
  -h, --help           Show this help.

Environment overrides:
  REMOTE_HOST, REMOTE_DIR, PROJECT_NAME, IMAGE_NAME, REMOTE_DOCKER, COPY_ENV, RUN_TESTS
  REMOTE_RUNTIME_DIR, REMOTE_RUNTIME_SERVICE
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host)
      REMOTE_HOST="$2"
      shift 2
      ;;
    --dir)
      REMOTE_DIR="$2"
      shift 2
      ;;
    --image)
      IMAGE_NAME="$2"
      shift 2
      ;;
    --project)
      PROJECT_NAME="$2"
      shift 2
      ;;
    --no-env)
      COPY_ENV="0"
      shift
      ;;
    --tests)
      RUN_TESTS="1"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

require_local_command() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "Missing local command: $1" >&2
    exit 1
  fi
}

require_local_command ssh
require_local_command rsync

if [[ "${COPY_ENV}" == "1" && ! -f "${ROOT_DIR}/.env" ]]; then
  echo "COPY_ENV=1 but ${ROOT_DIR}/.env does not exist." >&2
  exit 1
fi

echo "Deploying to ${REMOTE_HOST}:${REMOTE_DIR}"
echo "Image: ${IMAGE_NAME}"

ssh "${REMOTE_HOST}" "mkdir -p '${REMOTE_DIR}'"

rsync -az --delete \
  --exclude ".git/" \
  --exclude ".venv/" \
  --exclude ".pytest_cache/" \
  --exclude "__pycache__/" \
  --exclude "*.pyc" \
  --exclude ".env" \
  "${ROOT_DIR}/" "${REMOTE_HOST}:${REMOTE_DIR}/"

if [[ "${COPY_ENV}" == "1" ]]; then
  rsync -az "${ROOT_DIR}/.env" "${REMOTE_HOST}:${REMOTE_DIR}/.env"
fi

ssh "${REMOTE_HOST}" \
  "cd '${REMOTE_DIR}' && \
   command -v '${REMOTE_DOCKER}' >/dev/null && \
   IMAGE_NAME='${IMAGE_NAME}' '${REMOTE_DOCKER}' compose -p '${PROJECT_NAME}' config >/dev/null && \
   IMAGE_NAME='${IMAGE_NAME}' '${REMOTE_DOCKER}' compose -p '${PROJECT_NAME}' build"

if [[ "${RUN_TESTS}" == "1" ]]; then
  ssh "${REMOTE_HOST}" \
    "cd '${REMOTE_DIR}' && \
     IMAGE_NAME='${IMAGE_NAME}' '${REMOTE_DOCKER}' compose -p '${PROJECT_NAME}' run --rm --no-deps voice-bot pytest -q"
fi

ssh "${REMOTE_HOST}" \
  "if [ -f '${REMOTE_RUNTIME_DIR}/docker-compose.yml' ] && \
      grep -qE '^[[:space:]]+${REMOTE_RUNTIME_SERVICE}:' '${REMOTE_RUNTIME_DIR}/docker-compose.yml'; then \
     cd '${REMOTE_RUNTIME_DIR}' && \
     IMAGE_NAME='${IMAGE_NAME}' '${REMOTE_DOCKER}' compose up -d --no-deps --force-recreate '${REMOTE_RUNTIME_SERVICE}' && \
     IMAGE_NAME='${IMAGE_NAME}' '${REMOTE_DOCKER}' compose ps '${REMOTE_RUNTIME_SERVICE}'; \
   else \
     cd '${REMOTE_DIR}' && \
     IMAGE_NAME='${IMAGE_NAME}' '${REMOTE_DOCKER}' compose -p '${PROJECT_NAME}' up -d --remove-orphans && \
     IMAGE_NAME='${IMAGE_NAME}' '${REMOTE_DOCKER}' compose -p '${PROJECT_NAME}' ps; \
   fi"

echo "Deploy finished."
