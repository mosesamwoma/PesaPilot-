#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -e .env ]; then
  echo "Refusing to overwrite existing .env. Move it away first." >&2
  exit 1
fi
command -v openssl >/dev/null || { echo "openssl is required" >&2; exit 1; }

hex() { openssl rand -hex 24; }
b64() { openssl rand -base64 32 | tr -d '\n'; }
token() { openssl rand -base64 48 | tr -d '\n=' | tr '+/' '-_'; }
join_code() { openssl rand -hex 8 | tr '[:lower:]' '[:upper:]'; }

umask 077
{
  while IFS= read -r line; do
    case "$line" in
      PP_DB_SUPERUSER_PASSWORD=*) echo "PP_DB_SUPERUSER_PASSWORD=$(hex)" ;;
      PP_API_DB_PASSWORD=*)       echo "PP_API_DB_PASSWORD=$(hex)" ;;
      PP_WORKER_DB_PASSWORD=*)    echo "PP_WORKER_DB_PASSWORD=$(hex)" ;;
      PP_CONTEXT_KEY=*)           echo "PP_CONTEXT_KEY=$(b64)" ;;
      PP_ENCRYPTION_KEY=*)        echo "PP_ENCRYPTION_KEY=$(b64)" ;;
      PP_HMAC_KEY=*)              echo "PP_HMAC_KEY=$(b64)" ;;
      PP_INTERNAL_TOKEN=*)        echo "PP_INTERNAL_TOKEN=$(token)" ;;
      PP_JOIN_CODE=*)             echo "PP_JOIN_CODE=$(join_code)" ;;
      *) echo "$line" ;;
    esac
  done < .env.example
} > .env
chmod 600 .env

echo ".env created (mode 600)."
echo "Next: set PP_DOMAIN, PP_PUBLIC_BASE_URL, PP_ALLOWED_HOSTS and PP_SUPPORT_CONTACT, then:"
echo "  docker compose up -d --build"
echo "Make the database accept the generated superuser password:"
echo "  sudo -u postgres psql -c \"ALTER USER postgres PASSWORD '\$(grep ^PP_DB_SUPERUSER_PASSWORD= .env | cut -d= -f2)'\""
echo "BACK UP PP_CONTEXT_KEY, PP_ENCRYPTION_KEY, PP_HMAC_KEY and PP_INTERNAL_TOKEN:"
echo "without them, RLS context cannot be signed, sessions cannot be resolved, users cannot be identified, and the bot cannot talk to core."
