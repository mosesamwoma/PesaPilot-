#!/usr/bin/env python3
"""Check the single-schema migration and old split-ledger upgrades.

Usage:
    PP_DB_NAME=pp_schema_test PYTHONPATH=. .venv/bin/python tests/test_schema_consolidation.py

Only the throwaway database named by PP_DB_NAME is created or changed.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
    if "=" in line and not line.strip().startswith("#"):
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())

DB = os.getenv("PP_DB_NAME", "")
if DB in {"pesapilot-_db", "pesapilot_db", "pesapilot_local", "postgres"} or not DB:
    raise SystemExit("Refusing to run: set PP_DB_NAME to a scratch database")

os.environ["PP_DB_HOST"] = "127.0.0.1"
MIGRATION = "0001_init.sql"
LEGACY = "0002_multiuser.sql"
MARKER = "-- @consolidated-schema-upgrade-point"


def connect(dbname: str):
    import psycopg2

    return psycopg2.connect(
        connect_timeout=10,
        host="127.0.0.1",
        port=os.getenv("PP_DB_PORT", "5432"),
        dbname=dbname,
        user=os.getenv("PP_DB_SUPERUSER", "postgres"),
        password=os.getenv("PP_DB_SUPERUSER_PASSWORD", ""),
    )


def reset_database() -> None:
    conn = connect("postgres")
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", (DB,))
        cur.execute(f"DROP DATABASE IF EXISTS {DB}")
        cur.execute(f"CREATE DATABASE {DB}")
    conn.close()


def schema_parts() -> tuple[str, str]:
    text = (ROOT / "schema" / MIGRATION).read_text(encoding="utf-8")
    if text.count(MARKER) != 1:
        raise AssertionError("consolidated schema must contain exactly one upgrade marker")
    base, additive = text.split(MARKER, 1)
    return base, additive


def seed_legacy_state(base: str, additive: str, split: bool) -> None:
    sys.path.insert(0, str(ROOT))
    from scripts import migrate as migration  # type: ignore

    os.environ["PP_DB_NAME"] = DB
    conn = connect(DB)
    try:
        migration.prepare_roles(conn)
        with conn.cursor() as cur:
            cur.execute("SET search_path = app, pg_catalog, public")
            cur.execute(base)
            cur.execute(
                "INSERT INTO app.schema_migrations (name, checksum) VALUES (%s, %s)",
                (MIGRATION, "legacy-base-checksum"),
            )
            if split:
                cur.execute(additive)
                cur.execute(
                    "INSERT INTO app.schema_migrations (name, checksum) VALUES (%s, %s)",
                    (LEGACY, "legacy-additive-checksum"),
                )
        conn.commit()
    finally:
        conn.close()


def run_migration(force: bool = False) -> str:
    env = dict(os.environ, PP_DB_NAME=DB)
    command = [sys.executable, str(ROOT / "scripts/migrate.py")]
    if force:
        command.append("--force")
    result = subprocess.run(
        command,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AssertionError(f"migrate failed: {result.stdout}\n{result.stderr}")
    return result.stdout


def verify_final_state(output: str, expected_output: str) -> None:
    checksum = hashlib.sha256((ROOT / "schema" / MIGRATION).read_bytes()).hexdigest()
    conn = connect(DB)
    try:
        with conn.cursor() as cur:
            cur.execute("SET search_path = app, pg_catalog, public")
            cur.execute("SELECT name, checksum FROM app.schema_migrations ORDER BY name")
            rows = cur.fetchall()
            assert rows == [(MIGRATION, checksum)], rows
            cur.execute("SELECT to_regclass('app.context_key') IS NOT NULL")
            assert cur.fetchone()[0] is True, "multi-user schema was not installed"
            cur.execute(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema = 'app' AND table_name = 'users' AND column_name = 'pin_hash'"
            )
            assert cur.fetchone()[0] == 1, "per-user PIN column is missing"
            cur.execute(
                "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'app' AND p.proname = 'issue_upload_token'"
            )
            assert cur.fetchone()[0] == 1, "purpose-aware upload helper is missing"
            assert expected_output in output, (expected_output, output)
    finally:
        conn.close()


def main() -> None:
    base, additive = schema_parts()
    for split in (True, False):
        reset_database()
        seed_legacy_state(base, additive, split)
        output = run_migration()
        expected = "reconciled" if split else "upgraded"
        verify_final_state(output, expected)
        state = "split 0001+0002 ledger" if split else "old 0001-only ledger"
        print(f"PASS: consolidated schema handles {state}")

    conn = connect(DB)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE app.schema_migrations SET checksum = 'drift' WHERE name = %s", (MIGRATION,)
        )
    conn.close()
    output = run_migration(force=True)
    verify_final_state(output, "upgraded")
    print("PASS: --force repairs ledger drift without duplicating schema objects")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise
