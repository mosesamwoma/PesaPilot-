#!/usr/bin/env python3
"""Apply the consolidated PesaPilot schema.

Usage:
    python scripts/migrate.py            # apply or upgrade the schema
    python scripts/migrate.py --status   # show the migration ledger
    python scripts/migrate.py --force    # re-apply a drifted schema

Runs as a database superuser.  Runtime roles, the app schema, the RLS context
key and a checksum ledger are created here so the SQL stays portable.  Databases
that recorded the old split 0001+0002 migrations are reconciled or upgraded
automatically; there is no down migration.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import os
import sys
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_DIR = ROOT / "schema"
MIGRATION_FILE = "0001_init.sql"
LEGACY_MIGRATION_FILE = "0002_multiuser.sql"
UPGRADE_MARKER = "-- @consolidated-schema-upgrade-point"


def load_dotenv_file(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key and key not in os.environ:
            os.environ[key] = value.strip()


def env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def decode_context_key(raw: str) -> bytes:
    value = raw.strip()
    if not value:
        raise ValueError("PP_CONTEXT_KEY is required (32 random bytes, base64 or hex)")
    try:
        if len(value) == 64 and all(c in "0123456789abcdefABCDEF" for c in value):
            key = bytes.fromhex(value)
        else:
            key = base64.b64decode(value + "=" * (-len(value) % 4), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("PP_CONTEXT_KEY must be valid base64 or hex") from exc
    if len(key) != 32:
        raise ValueError(f"PP_CONTEXT_KEY must decode to 32 bytes (got {len(key)})")
    return key


def db_host() -> str:
    import socket

    host = env("PP_DB_HOST", env("POSTGRES_HOST", "auto")).lower()
    if host in ("", "auto"):
        if Path("/.dockerenv").exists():
            try:
                socket.gethostbyname("host.docker.internal")
                return "host.docker.internal"
            except OSError:
                return "172.17.0.1"
        return "127.0.0.1"
    if host == "db" and not Path("/.dockerenv").exists():
        try:
            socket.gethostbyname("db")
        except OSError:
            return "127.0.0.1"
    return host


def connect() -> Any:
    dsn = {
        "host": db_host(),
        "port": env("PP_DB_PORT", env("POSTGRES_PORT", "5432")),
        "dbname": env("PP_DB_NAME", env("POSTGRES_DB", "pesapilot-_db")),
        "user": env("PP_DB_SUPERUSER", "postgres"),
        "password": env("PP_DB_SUPERUSER_PASSWORD", env("POSTGRES_PASSWORD", "")),
    }
    try:
        import psycopg2  # type: ignore

        conn = psycopg2.connect(connect_timeout=10, **dsn)
    except ImportError:
        import psycopg  # type: ignore

        conn = psycopg.connect(connect_timeout=10, **dsn)
    conn.autocommit = False
    return conn


def scalar(cur: Any, sql: str, params: tuple = ()) -> Any:
    cur.execute(sql, params)
    row = cur.fetchone()
    return None if row is None else row[0]


def prepare_roles(conn: Any) -> None:
    api_pw = env("PP_API_DB_PASSWORD")
    worker_pw = env("PP_WORKER_DB_PASSWORD")
    with conn.cursor() as cur:
        cur.execute(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pp_owner') THEN
                    CREATE ROLE pp_owner NOLOGIN NOBYPASSRLS;
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pp_api') THEN
                    CREATE ROLE pp_api LOGIN NOBYPASSRLS;
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pp_worker') THEN
                    CREATE ROLE pp_worker LOGIN NOBYPASSRLS;
                END IF;
            END
            $$;
            """
        )
        cur.execute(
            "ALTER ROLE pp_api NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
        )
        cur.execute(
            "ALTER ROLE pp_worker NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
        )
        if api_pw:
            cur.execute(f"ALTER ROLE pp_api WITH LOGIN PASSWORD '{_literal(api_pw)}'")
        if worker_pw:
            cur.execute(f"ALTER ROLE pp_worker WITH LOGIN PASSWORD '{_literal(worker_pw)}'")
        cur.execute(
            f'GRANT CONNECT ON DATABASE "{_ident(env("PP_DB_NAME", env("POSTGRES_DB", "pesapilot-_db")))}" TO pp_api, pp_worker'
        )
        cur.execute("CREATE SCHEMA IF NOT EXISTS app AUTHORIZATION CURRENT_USER")
        cur.execute("GRANT USAGE ON SCHEMA app TO pp_api, pp_worker")
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS app.schema_migrations (
                name text PRIMARY KEY,
                checksum text NOT NULL,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
    conn.commit()


def _ident(name: str) -> str:
    return name.replace('"', '""')


def _literal(value: str) -> str:
    return value.replace("'", "''")


def ledger_checksum(cur: Any, name: str) -> Optional[str]:
    cur.execute("SELECT checksum FROM app.schema_migrations WHERE name = %s", (name,))
    row = cur.fetchone()
    return None if row is None else str(row[0])


def write_ledger(cur: Any, checksum: str) -> None:
    cur.execute(
        "INSERT INTO app.schema_migrations (name, checksum) VALUES (%s, %s) "
        "ON CONFLICT (name) DO UPDATE SET checksum = excluded.checksum, applied_at = now()",
        (MIGRATION_FILE, checksum),
    )


def final_schema_present(cur: Any) -> bool:
    cur.execute(
        """
        SELECT to_regclass('app.context_key') IS NOT NULL
           AND EXISTS (
               SELECT 1 FROM information_schema.columns
                WHERE table_schema = 'app' AND table_name = 'users'
                  AND column_name = 'pin_hash'
           )
        """
    )
    return bool(cur.fetchone()[0])


def schema_sql(path: Path, upgrade_only: bool) -> str:
    text = path.read_text(encoding="utf-8")
    if not upgrade_only:
        return text
    if UPGRADE_MARKER not in text:
        raise RuntimeError(f"{UPGRADE_MARKER} is missing from {path.name}")
    return text.split(UPGRADE_MARKER, 1)[1]


def apply_schema(conn: Any, path: Path, checksum: str, force: bool) -> str:
    """Apply the single schema file, upgrading old split-migration databases."""
    with conn.cursor() as cur:
        applied = ledger_checksum(cur, MIGRATION_FILE)
        legacy = ledger_checksum(cur, LEGACY_MIGRATION_FILE)
        had_legacy = legacy is not None

        if had_legacy:
            cur.execute(
                "DELETE FROM app.schema_migrations WHERE name = %s", (LEGACY_MIGRATION_FILE,)
            )
            if not final_schema_present(cur):
                raise RuntimeError(
                    f"{LEGACY_MIGRATION_FILE} is recorded but its schema is missing; "
                    "restore from a snapshot or use --force"
                )
            if applied == checksum:
                conn.commit()
                return "already applied"
            if not force:
                # 0001 + 0002 already produced this exact final state.
                write_ledger(cur, checksum)
                conn.commit()
                return "reconciled from split migrations"

        if applied == checksum:
            return "already applied"
        if applied is not None and not force:
            if final_schema_present(cur):
                raise RuntimeError(
                    f"{MIGRATION_FILE} is recorded with checksum {applied}, but the file hashes "
                    f"to {checksum}. Investigate the drift before re-applying, or use --force."
                )
            # Only the old 0001 ran here; the additive half of this same file
            # upgrades it to the final schema.

        upgrade_only = applied is not None or had_legacy
        cur.execute("SET LOCAL search_path = app, pg_catalog, public")
        cur.execute(schema_sql(path, upgrade_only))
        write_ledger(cur, checksum)
    conn.commit()
    return "upgraded" if upgrade_only else "applied"


def seed_secrets(conn: Any) -> None:
    key = decode_context_key(env("PP_CONTEXT_KEY"))
    join_code = env("PP_JOIN_CODE")
    join_days = env("PP_JOIN_CODE_TTL_DAYS", "30")
    try:
        days = max(1, min(int(join_days), 365))
    except ValueError:
        days = 30
    with conn.cursor() as cur:
        cur.execute("SET LOCAL search_path = app, pg_catalog, public")
        cur.execute(
            "INSERT INTO app.context_key (singleton, key) VALUES (true, %s) "
            "ON CONFLICT (singleton) DO NOTHING",
            (key,),
        )
        stored = scalar(cur, "SELECT key FROM app.context_key WHERE singleton", ())
        if bytes(stored) != key:
            raise RuntimeError(
                "PP_CONTEXT_KEY does not match the key stored in app.context_key. "
                "Rotation requires an explicit re-signing procedure; refusing to continue."
            )
        if join_code:
            code_hash = hashlib.sha256(join_code.encode("utf-8")).digest()
            cur.execute(
                "INSERT INTO app.join_codes (code_hash, label, expires_at) "
                "VALUES (%s, %s, now() + make_interval(days => %s)) "
                "ON CONFLICT (code_hash) DO NOTHING",
                (code_hash, "bootstrap", days),
            )
    conn.commit()


def status(conn: Any) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT name, applied_at FROM app.schema_migrations ORDER BY name")
        rows = cur.fetchall()
    if not rows:
        print("No migrations applied.")
        return
    for name, applied_at in rows:
        print(f"{name}  {applied_at}")


def main() -> int:
    load_dotenv_file(ROOT / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", action="store_true", help="show the migration ledger")
    parser.add_argument("--force", action="store_true", help="re-apply a drifted schema")
    args = parser.parse_args()

    if args.status:
        conn = connect()
        try:
            status(conn)
        finally:
            conn.close()
        return 0

    stray = sorted(p.name for p in SCHEMA_DIR.glob("*.sql") if p.name != MIGRATION_FILE)
    if stray:
        raise RuntimeError(f"Unexpected SQL files in schema/: {', '.join(stray)}")
    path = SCHEMA_DIR / MIGRATION_FILE
    if not path.exists():
        raise FileNotFoundError(path)

    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    conn = connect()
    try:
        prepare_roles(conn)
        result = apply_schema(conn, path, checksum, args.force)
        print(f"{path.name}: {result}")
        seed_secrets(conn)
        print("Migrations complete; context key verified.")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"migrate: {exc}", file=sys.stderr)
        sys.exit(1)
