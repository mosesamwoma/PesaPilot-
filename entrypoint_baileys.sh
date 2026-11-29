#!/usr/bin/env bash
# Container entrypoint for the Python services.
#
# Usage from Docker Compose:
#   command: ["migrate"]                 # python scripts/migrate.py
#   command: ["api"]                     # public API
#   command: ["core"]                    # WhatsApp-facing core API
#   command: ["worker"]                  # batch importer / outbox pump
#
# Extra arguments are passed through, e.g.:
#   docker compose run --rm migrate migrate --status

set -euo pipefail
umask 077

APP_DIR="${APP_DIR:-/app}"

log() { printf '[entrypoint] %s\n' "$*"; }
die() { printf '[entrypoint] ERROR: %s\n' "$*" >&2; exit 1; }

require_env() {
    local name
    for name in "$@"; do
        [ -n "${!name:-}" ] || die "$name is required"
    done
}

validate_context_key() {
    python - <<'PY'
import base64
import binascii
import os

raw = os.environ.get("PP_CONTEXT_KEY", "").strip()
if not raw:
    raise SystemExit(1)
try:
    if len(raw) == 64 and all(c in "0123456789abcdefABCDEF" for c in raw):
        key = bytes.fromhex(raw)
    else:
        key = base64.b64decode(raw + "=" * (-len(raw) % 4), validate=True)
except (ValueError, binascii.Error):
    raise SystemExit(1)
raise SystemExit(0 if len(key) == 32 else 1)
PY
}

wait_for_db() {
    local user="$1" password_var="$2" attempt

    require_env PP_DB_HOST PP_DB_PORT PP_DB_NAME
    export PP_ENTRYPOINT_DB_USER="$user"
    export PP_ENTRYPOINT_DB_PASSWORD="${!password_var:-}"

    for ((attempt = 1; attempt <= 30; attempt++)); do
        if python - <<'PY' >/dev/null 2>&1
import os
import psycopg2

conn = psycopg2.connect(
    host=os.environ["PP_DB_HOST"],
    port=int(os.environ["PP_DB_PORT"]),
    dbname=os.environ["PP_DB_NAME"],
    user=os.environ["PP_ENTRYPOINT_DB_USER"],
    password=os.environ["PP_ENTRYPOINT_DB_PASSWORD"],
    connect_timeout=3,
)
conn.close()
PY
        then
            log "database reachable as $user"
            unset PP_ENTRYPOINT_DB_USER PP_ENTRYPOINT_DB_PASSWORD
            return 0
        fi
        sleep 1
    done
    unset PP_ENTRYPOINT_DB_USER PP_ENTRYPOINT_DB_PASSWORD
    die "database not reachable as $user after 30s"
}

role="${1:-}"
case "$role" in
    migrate|api|core|worker)
        shift
        ;;
    python|scripts/migrate.py|-*)
        # Compatibility with older commands such as:
        #   docker compose run --rm migrate python scripts/migrate.py --status
        exec "$@"
        ;;
    "")
        die "missing role (expected migrate, api, core or worker)"
        ;;
    *)
        die "unknown role: $role"
        ;;
esac

require_env PP_CONTEXT_KEY
validate_context_key || die "PP_CONTEXT_KEY must decode to 32 bytes"

PP_DB_SUPERUSER="${PP_DB_SUPERUSER:-postgres}"
case "$role" in
    migrate)
        require_env PP_DB_SUPERUSER_PASSWORD PP_API_DB_PASSWORD PP_WORKER_DB_PASSWORD PP_JOIN_CODE
        wait_for_db "$PP_DB_SUPERUSER" PP_DB_SUPERUSER_PASSWORD
        ;;
    api)
        require_env PP_DB_ROLE PP_API_DB_PASSWORD PP_PUBLIC_BASE_URL PP_ALLOWED_HOSTS
        [ "$PP_DB_ROLE" = "pp_api" ] || die "api must use PP_DB_ROLE=pp_api"
        wait_for_db "$PP_DB_ROLE" PP_API_DB_PASSWORD
        ;;
    core)
        require_env PP_DB_ROLE PP_WORKER_DB_PASSWORD PP_ENCRYPTION_KEY PP_HMAC_KEY \
                    PP_INTERNAL_TOKEN PP_PUBLIC_BASE_URL
        [ "$PP_DB_ROLE" = "pp_worker" ] || die "core must use PP_DB_ROLE=pp_worker"
        wait_for_db "$PP_DB_ROLE" PP_WORKER_DB_PASSWORD
        ;;
    worker)
        require_env PP_DB_ROLE PP_WORKER_DB_PASSWORD PP_PUBLIC_BASE_URL
        [ "$PP_DB_ROLE" = "pp_worker" ] || die "worker must use PP_DB_ROLE=pp_worker"
        wait_for_db "$PP_DB_ROLE" PP_WORKER_DB_PASSWORD
        ;;
esac

cd "$APP_DIR"
export PYTHONPATH="$APP_DIR${PYTHONPATH:+:$PYTHONPATH}"
log "starting $role"

case "$role" in
    migrate)
        exec python scripts/migrate.py "$@"
        ;;
    api)
        exec uvicorn app.api.public:app_factory --factory \
            --host 0.0.0.0 --port 8000 --no-server-header --no-access-log \
            --proxy-headers "$@"
        ;;
    core)
        exec uvicorn app.api.internal:app_factory --factory \
            --host 0.0.0.0 --port 8000 --no-server-header --no-access-log "$@"
        ;;
    worker)
        exec python -m app.worker "$@"
        ;;
esac
