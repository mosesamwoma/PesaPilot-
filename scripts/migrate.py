from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_FILE = ROOT / "schema" / "0001_init.sql"
MIGRATION_NAME = "0001_init.sql"
MIN_SERVER_VERSION = 130000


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


def decode_key(name: str, raw: str) -> bytes:
    value = raw.strip()
    if not value:
        raise ValueError(f"{name} is required (32 random bytes, base64 or hex)")
    try:
        if len(value) == 64 and all(c in "0123456789abcdefABCDEF" for c in value):
            key = bytes.fromhex(value)
        else:
            padded = value + "=" * (-len(value) % 4)
            try:
                key = base64.b64decode(padded, validate=True)
            except (ValueError, binascii.Error):
                key = base64.urlsafe_b64decode(padded)
    except (ValueError, binascii.Error) as exc:
        raise ValueError(f"{name} must be valid base64 or hex") from exc
    if len(key) != 32:
        raise ValueError(f"{name} must decode to 32 bytes (got {len(key)})")
    return key


def db_name() -> str:
    return env("PP_DB_NAME", env("POSTGRES_DB", "pesapilot-_db"))


def db_host() -> str:
    host = env("PP_DB_HOST", env("POSTGRES_HOST", "auto")).lower()
    in_docker = Path("/.dockerenv").exists()
    if host in ("", "auto"):
        if in_docker:
            try:
                socket.gethostbyname("host.docker.internal")
                return "host.docker.internal"
            except OSError:
                return "172.17.0.1"
        return "127.0.0.1"
    if host == "db" and not in_docker:
        try:
            socket.gethostbyname("db")
        except OSError:
            return "127.0.0.1"
    return host


def connect() -> Any:
    import psycopg2

    sslmode = env("PP_DB_SSLMODE", env("POSTGRES_SSLMODE", "require")).lower()
    sslrootcert = env("PP_DB_SSLROOTCERT", env("PGSSLROOTCERT", ""))
    valid_ssl_modes = {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
    if sslmode not in valid_ssl_modes:
        raise RuntimeError("Invalid PP_DB_SSLMODE")
    if sslmode in {"verify-ca", "verify-full"} and not sslrootcert:
        raise RuntimeError(f"{sslmode} requires PP_DB_SSLROOTCERT or PGSSLROOTCERT")

    ssl_kwargs = {"sslmode": sslmode}
    if sslrootcert:
        ssl_kwargs["sslrootcert"] = sslrootcert

    deadline = time.monotonic() + 30
    while True:
        try:
            conn = psycopg2.connect(
                connect_timeout=10,
                host=db_host(),
                port=env("PP_DB_PORT", env("POSTGRES_PORT", "5432")),
                dbname=db_name(),
                user=env("PP_DB_SUPERUSER", "postgres"),
                password=env("PP_DB_SUPERUSER_PASSWORD", env("POSTGRES_PASSWORD", "")),
                **ssl_kwargs,
            )
            break
        except psycopg2.OperationalError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)
    conn.autocommit = False
    return conn


def ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def prepare(conn: Any) -> None:
    api_pw = env("PP_API_DB_PASSWORD")
    worker_pw = env("PP_WORKER_DB_PASSWORD")
    if len(api_pw) < 20 or len(worker_pw) < 20:
        raise RuntimeError("PP_API_DB_PASSWORD and PP_WORKER_DB_PASSWORD must be at least 20 characters")
    if api_pw == worker_pw:
        raise RuntimeError("PP_API_DB_PASSWORD and PP_WORKER_DB_PASSWORD must differ")
    with conn.cursor() as cur:
        cur.execute("SHOW server_version_num")
        if int(cur.fetchone()[0]) < MIN_SERVER_VERSION:
            raise RuntimeError("PostgreSQL 13 or newer is required")
        cur.execute(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pp_owner') THEN
                    CREATE ROLE pp_owner NOLOGIN;
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pp_query') THEN
                    CREATE ROLE pp_query NOLOGIN;
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pp_api') THEN
                    CREATE ROLE pp_api LOGIN;
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pp_worker') THEN
                    CREATE ROLE pp_worker LOGIN;
                END IF;
            END
            $$
            """
        )
        for role in ("pp_owner", "pp_query", "pp_api", "pp_worker"):
            cur.execute(
                f"ALTER ROLE {role} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
            )
        cur.execute(f"ALTER ROLE pp_api WITH LOGIN PASSWORD {literal(api_pw)}")
        cur.execute(f"ALTER ROLE pp_worker WITH LOGIN PASSWORD {literal(worker_pw)}")
        cur.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        cur.execute(f"REVOKE TEMPORARY ON DATABASE {ident(db_name())} FROM PUBLIC")
        cur.execute(f"GRANT CONNECT ON DATABASE {ident(db_name())} TO pp_api, pp_worker")
        cur.execute("CREATE SCHEMA IF NOT EXISTS app AUTHORIZATION pp_owner")
        cur.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA app")
        cur.execute(
            "CREATE TABLE IF NOT EXISTS app.schema_migrations ("
            "name text PRIMARY KEY, checksum text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        cur.execute("ALTER TABLE app.schema_migrations OWNER TO pp_owner")
        cur.execute("SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid "
                    "JOIN pg_roles g ON g.oid = m.member WHERE r.rolname = 'pp_query' AND g.rolname = 'pp_api'")
        if cur.fetchone() is None:
            cur.execute("GRANT pp_query TO pp_api")
        cur.execute("SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid "
                    "JOIN pg_roles g ON g.oid = m.member WHERE r.rolname = 'pp_query' AND g.rolname = 'pp_worker'")
        if cur.fetchone() is None:
            cur.execute("GRANT pp_query TO pp_worker")
    conn.commit()


def apply_schema(conn: Any, checksum: str) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT checksum FROM app.schema_migrations WHERE name = %s", (MIGRATION_NAME,))
        row = cur.fetchone()
        upgrade = row is not None
        if upgrade and row[0] == checksum:
            conn.rollback()
            return "already applied"
        if not upgrade:
            cur.execute("SELECT to_regclass('app.users') IS NOT NULL")
            if cur.fetchone()[0]:
                raise RuntimeError("app.users exists but no migration is recorded; refusing to continue")
        cur.execute("SET LOCAL ROLE pp_owner")
        cur.execute("SET LOCAL search_path = app, pg_catalog")
        cur.execute(SCHEMA_FILE.read_text(encoding="utf-8"))
        cur.execute("RESET ROLE")
        if upgrade:
            cur.execute(
                "UPDATE app.schema_migrations SET checksum = %s, applied_at = now() WHERE name = %s",
                (checksum, MIGRATION_NAME),
            )
        else:
            cur.execute(
                "INSERT INTO app.schema_migrations (name, checksum) VALUES (%s, %s)", (MIGRATION_NAME, checksum)
            )
    conn.commit()
    return "upgraded" if upgrade else "applied"


def fix_categories(conn: Any) -> int:
    with conn.cursor() as cur:
        cur.execute("UPDATE app.transactions SET category = 'merchants' WHERE type = 'payment' AND category = 'other'")
        changed = cur.rowcount
    conn.commit()
    return int(changed)


def seed(conn: Any) -> None:
    key = decode_key("PP_CONTEXT_KEY", env("PP_CONTEXT_KEY"))
    code = env("PP_JOIN_CODE").upper()
    try:
        days = max(1, min(int(env("PP_JOIN_CODE_TTL_DAYS", "30")), 365))
    except ValueError:
        days = 30
    try:
        uses = max(1, min(int(env("PP_JOIN_CODE_MAX_USES", "1")), 1000))
    except ValueError:
        uses = 1
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO app.context_key (singleton, key) VALUES (true, %s) ON CONFLICT (singleton) DO NOTHING",
            (key,),
        )
        cur.execute("SELECT key FROM app.context_key WHERE singleton")
        if bytes(cur.fetchone()[0]) != key:
            raise RuntimeError(
                "PP_CONTEXT_KEY does not match the key stored in app.context_key; refusing to continue"
            )
        if code:
            if len(code) < 8:
                raise RuntimeError("PP_JOIN_CODE must be at least 8 characters")
            cur.execute(
                "INSERT INTO app.join_codes (code_hash, label, max_uses, expires_at) "
                "VALUES (%s, 'bootstrap', %s, now() + make_interval(days => %s)) ON CONFLICT (code_hash) DO NOTHING",
                (hashlib.sha256(code.encode("utf-8")).digest(), uses, days),
            )
    conn.commit()


def show_status(conn: Any) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT name, applied_at FROM app.schema_migrations ORDER BY name")
        rows = cur.fetchall()
    if not rows:
        print("No migrations applied.")
    for name, applied_at in rows:
        print(f"{name}  {applied_at}")


def main() -> int:
    load_dotenv_file(ROOT / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    conn = connect()
    try:
        if args.status:
            show_status(conn)
            return 0
        keys = [decode_key(n, env(n)) for n in ("PP_CONTEXT_KEY", "PP_ENCRYPTION_KEY", "PP_HMAC_KEY")]
        if len(set(keys)) != 3:
            raise RuntimeError("PP_CONTEXT_KEY, PP_ENCRYPTION_KEY and PP_HMAC_KEY must all be different")
        prepare(conn)
        result = apply_schema(conn, hashlib.sha256(SCHEMA_FILE.read_bytes()).hexdigest())
        print(f"{MIGRATION_NAME}: {result}")
        moved = fix_categories(conn)
        if moved:
            print(f"Re-sorted {moved} till payments from 'other' to 'merchants'.")
        seed(conn)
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
