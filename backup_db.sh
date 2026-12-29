#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$ROOT/.env"

env_value() {
  local name="$1" fallback="${2:-}" value=""
  if [ -f "$ENV_FILE" ]; then
    value="$(grep -m1 "^${name}=" "$ENV_FILE" | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//' || true)"
  fi
  printf '%s' "${value:-$fallback}"
}

BACKUP_DIR="${PP_BACKUP_DIR:-$HOME/pesapilot-backups}"
KEEP="${PP_BACKUP_KEEP:-14}"
DB_NAME="${PP_DB_NAME:-$(env_value PP_DB_NAME 'pesapilot-_db')}"
DB_PORT="${PP_DB_PORT:-$(env_value PP_DB_PORT 5432)}"
DB_USER="${PP_DB_SUPERUSER:-$(env_value PP_DB_SUPERUSER postgres)}"
DB_HOST="${PP_BACKUP_DB_HOST:-127.0.0.1}"
DB_PASSWORD="${PP_DB_SUPERUSER_PASSWORD:-$(env_value PP_DB_SUPERUSER_PASSWORD)}"
DB_SSLMODE="${PP_DB_SSLMODE:-$(env_value PP_DB_SSLMODE require)}"
DB_SSLROOTCERT="${PP_DB_SSLROOTCERT:-$(env_value PP_DB_SSLROOTCERT)}"
REMOTE="${PP_BACKUP_REMOTE:-}"

if [ -z "$DB_PASSWORD" ]; then
  echo "backup: PP_DB_SUPERUSER_PASSWORD is not set" >&2
  exit 1
fi

umask 077
mkdir -p "$BACKUP_DIR"
STAMP="$(date +%Y-%m-%d-%H%M)"
TARGET="$BACKUP_DIR/pesapilot-$STAMP.dump"
PARTIAL="$TARGET.partial"
trap 'rm -f "$PARTIAL"' EXIT

PG_ENV=(PGPASSWORD="$DB_PASSWORD" PGSSLMODE="$DB_SSLMODE")
if [ -n "$DB_SSLROOTCERT" ]; then
  PG_ENV+=(PGSSLROOTCERT="$DB_SSLROOTCERT")
fi
env "${PG_ENV[@]}" pg_dump -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -Fc --no-owner "$DB_NAME" > "$PARTIAL"
pg_restore --list "$PARTIAL" > /dev/null
mv "$PARTIAL" "$TARGET"
chmod 600 "$TARGET"

ls -1t "$BACKUP_DIR"/pesapilot-*.dump 2>/dev/null | tail -n +"$((KEEP + 1))" | xargs -r rm -f --

if [ -n "$REMOTE" ]; then
  rsync -a --chmod=F600 "$TARGET" "$REMOTE"
fi

echo "backup: wrote $TARGET ($(du -h "$TARGET" | cut -f1)), keeping the newest $KEEP"
