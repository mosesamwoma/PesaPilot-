import hashlib
import logging
import os
import sys
from pathlib import Path

import psycopg
from psycopg import sql

logger = logging.getLogger("migrate")

SCHEMA = "app"


def _role_sql(name: str, password: str | None) -> sql.Composable:
    if password is None:
        return sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(name))
    return sql.SQL(
        "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}"
    ).format(sql.Identifier(name), sql.Literal(password))


def _ensure_role(conn: psycopg.Connection, name: str, password: str | None) -> None:
    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchone()
    if not exists:
        conn.execute(_role_sql(name, password))
    elif password is not None:
        conn.execute(
            sql.SQL("ALTER ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD {}").format(
                sql.Identifier(name), sql.Literal(password)
            )
        )


def run(admin_conninfo: str, dbname: str, api_password: str, worker_password: str, migrations_dir: Path) -> int:
    if len(api_password) < 24 or len(worker_password) < 24 or api_password == worker_password:
        raise SystemExit("api and worker database passwords must be distinct and at least 24 characters")

    applied_now = 0
    with psycopg.connect(admin_conninfo, autocommit=True) as conn:
        _ensure_role(conn, "pp_owner", None)
        _ensure_role(conn, "pp_api", api_password)
        _ensure_role(conn, "pp_worker", worker_password)
        for role in ("pp_api", "pp_worker"):
            conn.execute(sql.SQL("ALTER ROLE {} SET search_path = app, pg_catalog").format(sql.Identifier(role)))
            conn.execute(sql.SQL("ALTER ROLE {} SET statement_timeout = '30s'").format(sql.Identifier(role)))
            conn.execute(
                sql.SQL("ALTER ROLE {} SET idle_in_transaction_session_timeout = '30s'").format(sql.Identifier(role))
            )
        conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(dbname)))
        conn.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO pp_api, pp_worker, pp_owner").format(sql.Identifier(dbname))
        )
        conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {} AUTHORIZATION pp_owner").format(sql.Identifier(SCHEMA)))
        conn.execute(
            sql.SQL(
                "CREATE TABLE IF NOT EXISTS {}.schema_migrations ("
                "name text PRIMARY KEY, checksum text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())"
            ).format(sql.Identifier(SCHEMA))
        )
        conn.execute(sql.SQL("ALTER TABLE {}.schema_migrations OWNER TO pp_owner").format(sql.Identifier(SCHEMA)))

        applied = {
            row[0]: row[1]
            for row in conn.execute(
                sql.SQL("SELECT name, checksum FROM {}.schema_migrations").format(sql.Identifier(SCHEMA))
            ).fetchall()
        }

        for path in sorted(migrations_dir.glob("*.sql")):
            text = path.read_text(encoding="utf-8")
            checksum = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if path.name in applied:
                if applied[path.name] != checksum:
                    raise SystemExit(f"migration {path.name} was modified after being applied")
                continue
            logger.info("applying %s", path.name)
            with conn.transaction():
                conn.execute("SET LOCAL ROLE pp_owner")
                conn.execute("SET LOCAL search_path = app, pg_catalog")
                conn.execute(text.encode("utf-8"))
                conn.execute("RESET ROLE")
                conn.execute(
                    sql.SQL("INSERT INTO {}.schema_migrations (name, checksum) VALUES (%s, %s)").format(
                        sql.Identifier(SCHEMA)
                    ),
                    (path.name, checksum),
                )
            applied_now += 1
    return applied_now


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    host = os.environ.get("PP_DB_HOST", "db")
    port = os.environ.get("PP_DB_PORT", "5432")
    name = os.environ.get("PP_DB_NAME", "pesapilot-_db")
    user = os.environ.get("PP_DB_SUPERUSER", "postgres")
    password = os.environ.get("PP_DB_SUPERUSER_PASSWORD", "")
    api_pw = os.environ.get("PP_API_DB_PASSWORD", "")
    worker_pw = os.environ.get("PP_WORKER_DB_PASSWORD", "")
    if not password or not api_pw or not worker_pw:
        sys.exit("PP_DB_SUPERUSER_PASSWORD, PP_API_DB_PASSWORD and PP_WORKER_DB_PASSWORD are required")
    conninfo = psycopg.conninfo.make_conninfo(
        host=host, port=port, dbname=name, user=user, password=password, connect_timeout="10"
    )
    directory = Path(os.environ.get("PP_MIGRATIONS_DIR", "/app/schema"))
    count = run(conninfo, name, api_pw, worker_pw, directory)
    logger.info("migrations applied: %d", count)


if __name__ == "__main__":
    main()
