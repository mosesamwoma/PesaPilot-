#!/usr/bin/env bash
set -euo pipefail

LOCAL_PATH="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

read -rp "VPS username: " VPS_USER
read -rp "VPS host/IP: " VPS_HOST
read -rp "Remote project path, relative to the remote home [default: PesaPilot]: " VPS_PATH_INPUT
VPS_PATH="${VPS_PATH_INPUT:-PesaPilot}"
if ! printf '%s' "$VPS_PATH" | grep -Eq '^[A-Za-z0-9._/~-]+$'; then
    echo "Remote path may only contain letters, digits and . _ / ~ -"
    exit 1
fi

DO_BUILD=true
TAIL_LOGS=false

for arg in "$@"; do
  case "$arg" in
    --no-build) DO_BUILD=false ;;
    --logs)     TAIL_LOGS=true ;;
    *) echo "Unknown flag: $arg" && exit 1 ;;
  esac
done

echo "==> Deploying from $LOCAL_PATH to $VPS_USER@$VPS_HOST:$VPS_PATH"

echo "==> Syncing files..."
rsync -avz --progress --chmod=go-rwx \
  --exclude 'node_modules' \
  --exclude 'venv' \
  --exclude 'dist' \
  --exclude 'assets' \
  --exclude '.git' \
  --include '.env.example' \
  --exclude '.env' \
  --exclude '.env.*' \
  --exclude 'sessions' \
  --exclude 'data/raw' \
  --exclude '*.xml' \
  --exclude '.baileys_auth' \
  --exclude '*.log' \
  --exclude '__pycache__' \
  --exclude '.pytest_cache' \
  "$LOCAL_PATH"/ "$VPS_USER@$VPS_HOST:$VPS_PATH/"

if [ "$DO_BUILD" = true ]; then
  echo "==> Rebuilding and restarting container on VPS..."
  ssh "$VPS_USER@$VPS_HOST" "cd $VPS_PATH && docker compose up -d --build"
else
  echo "==> Restarting container on VPS (no rebuild)..."
  ssh "$VPS_USER@$VPS_HOST" "cd $VPS_PATH && docker compose restart"
fi

echo "==> Container status:"
ssh "$VPS_USER@$VPS_HOST" "cd $VPS_PATH && docker compose ps"

echo "==> Deploy complete."

if [ "$TAIL_LOGS" = true ]; then
  echo "==> Tailing logs (Ctrl+C to detach, container keeps running)..."
  ssh "$VPS_USER@$VPS_HOST" "cd $VPS_PATH && docker compose logs -f"
fi