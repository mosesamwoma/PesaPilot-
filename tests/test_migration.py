#!/usr/bin/env python3
"""Integration checks for the consolidated schema/0001_init.sql on a scratch DB.

Run after scripts/migrate.py, with PP_DB_NAME pointing at a scratch DB:

    PP_DB_NAME=pp_step1_test PP_CONTEXT_KEY=<same key as migration> \
      .venv/bin/python tests/test_migration.py

The script only writes to the database named by PP_DB_NAME and refuses to run
against `pesapilot-_db`, `pesapilot_db` or `pesapilot_local`.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
    if "=" in line and not line.strip().startswith("#"):
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())

FORBIDDEN_DBS = {"pesapilot-_db", "pesapilot_db", "pesapilot_local", "postgres"}
DB = os.getenv("PP_DB_NAME", "")
if DB in FORBIDDEN_DBS or not DB:
    raise SystemExit("Refusing to run: set PP_DB_NAME to a scratch database")

KEY_RAW = os.getenv("PP_CONTEXT_KEY", "")
KEY = bytes.fromhex(KEY_RAW) if len(KEY_RAW) == 64 else __import__("base64").b64decode(KEY_RAW)
if len(KEY) != 32:
    raise SystemExit("PP_CONTEXT_KEY must decode to 32 bytes")

U1 = "11111111-1111-4111-8111-111111111111"
U2 = "22222222-2222-4222-8222-222222222222"
TX1 = "ABCDEFGH12"
TX2 = "KLMNOPQR34"


def connect(user: str, password: str):
    params = {
        "host": os.getenv("PP_DB_HOST", "127.0.0.1"),
        "port": os.getenv("PP_DB_PORT", os.getenv("POSTGRES_PORT", "5432")),
        "dbname": DB,
        "user": user,
        "password": password,
    }
    try:
        import psycopg2  # type: ignore

        return psycopg2.connect(connect_timeout=10, **params)
    except ImportError:
        import psycopg  # type: ignore

        return psycopg.connect(connect_timeout=10, **params)


def sig(user_id: str) -> str:
    return hmac.new(KEY, user_id.encode(), hashlib.sha256).hexdigest()


def one(cur, sql, params=()):
    cur.execute(sql, params)
    row = cur.fetchone()
    return None if row is None else row[0]


def denied(cur, sql, params=()):
    cur.execute("SAVEPOINT deny_check")
    try:
        cur.execute(sql, params)
        cur.fetchone()
    except Exception as exc:
        cur.execute("ROLLBACK TO SAVEPOINT deny_check")
        if "permission denied" in str(exc).lower():
            return
        raise
    cur.execute("ROLLBACK TO SAVEPOINT deny_check")
    raise AssertionError(f"expected permission denied for: {sql}")


def main() -> None:
    sql_files = sorted(p.name for p in (ROOT / "schema").glob("*.sql"))
    assert sql_files == ["0001_init.sql"], f"schema must be one file: {sql_files}"

    super_conn = connect(
        os.getenv("PP_DB_SUPERUSER", "postgres"), os.getenv("PP_DB_SUPERUSER_PASSWORD", "")
    )
    super_conn.autocommit = False
    with super_conn.cursor() as cur:
        cur.execute("SET search_path = app, pg_catalog, public")
        cur.execute("SELECT name FROM app.schema_migrations ORDER BY name")
        assert [row[0] for row in cur.fetchall()] == ["0001_init.sql"], "expected one consolidated migration"
        cur.execute("DELETE FROM users WHERE id IN (%s, %s)", (U1, U2))
        for uid in (U1, U2):
            cur.execute(
                "INSERT INTO users (id, wa_jid_enc, status) VALUES (%s, %s, 'active') "
                "ON CONFLICT (id) DO UPDATE SET status = 'active'",
                (uid, f"test-{uid}"),
            )
        cur.execute(
            "INSERT INTO transactions (user_id, transaction_id, occurred_at, type, amount, "
            "counterparty, category) VALUES (%s, %s, now(), 'payment', 100, 'Shop', 'shopping') "
            "ON CONFLICT (user_id, transaction_id) DO NOTHING",
            (U1, TX1),
        )
        cur.execute(
            "INSERT INTO transactions (user_id, transaction_id, occurred_at, type, amount, "
            "counterparty, category) VALUES (%s, %s, now(), 'payment', 200, 'Shop', 'shopping') "
            "ON CONFLICT (user_id, transaction_id) DO NOTHING",
            (U2, TX2),
        )
        cur.execute("DELETE FROM outbox WHERE user_id IN (%s, %s)", (U1, U2))
        cur.execute(
            "INSERT INTO outbox (user_id, kind, body) VALUES (%s, 'summary', 'hello')", (U1,)
        )
        code = "step1-test-code"
        cur.execute(
            "DELETE FROM join_codes WHERE code_hash = digest(%s, 'sha256')", (code,)
        )
        cur.execute(
            "INSERT INTO join_codes (code_hash, expires_at) "
            "VALUES (digest(%s, 'sha256'), now() + interval '1 day')",
            (code,),
        )
        cur.execute("SELECT id FROM transactions WHERE user_id = %s AND transaction_id = %s", (U1, TX1))
        tx_uuid = cur.fetchone()[0]
    super_conn.commit()

    api = connect("pp_api", os.getenv("PP_API_DB_PASSWORD", ""))
    with api.cursor() as cur:
        cur.execute("SET search_path = app, pg_catalog, public")
        cur.execute("SELECT app.set_user_context(%s, %s)", (U1, sig(U1)))
        assert one(cur, "SELECT count(*) FROM users") == 1, "signed context must see own user"
        assert one(cur, "SELECT count(*) FROM transactions") == 1, "signed context must see own rows"
        denied(cur, "SELECT count(*) FROM outbox")

        cur.execute("SAVEPOINT forged")
        try:
            cur.execute("SELECT app.set_user_context(%s, %s)", (U1, "0" * 64))
        except Exception as exc:
            assert "signature mismatch" in str(exc).lower(), exc
        else:
            raise AssertionError("a forged signature must be rejected")
        cur.execute("ROLLBACK TO SAVEPOINT forged")

        cur.execute("SELECT app.set_user_context(NULL, NULL)")
        assert one(cur, "SELECT count(*) FROM users") == 0, "no context must see no users"
        assert one(cur, "SELECT count(*) FROM transactions") == 0, "no context must see no rows"

        cur.execute("SELECT app.set_user_context(%s, %s)", (U1, sig(U1)))
        cur.execute("SET LOCAL ROLE pp_query")
        assert one(cur, "SELECT count(*) FROM transactions") == 1, "pp_query sees own transactions"
        denied(cur, "SELECT count(*) FROM users")
        denied(cur, "SELECT count(*) FROM outbox")
        denied(cur, "INSERT INTO transactions (user_id, transaction_id, occurred_at, type, amount, "
                    "counterparty, category) VALUES (%s, 'ZZZZZZZZ99', now(), 'debit', 1, 'x', 'other')", (U1,))
    api.rollback()
    api.close()

    worker = connect("pp_worker", os.getenv("PP_WORKER_DB_PASSWORD", ""))
    with worker.cursor() as cur:
        cur.execute("SET search_path = app, pg_catalog, public")
        cur.execute("SELECT app.set_user_context(NULL, NULL)")
        assert one(cur, "SELECT app.consume_join_code(%s)", (code,)) is True
        assert one(cur, "SELECT app.consume_join_code(%s)", (code,)) is False, "join code must be single-use"

        cur.execute("SELECT app.set_user_context(%s, %s)", (U1, sig(U1)))
        cur.execute(
            "INSERT INTO anomalies (user_id, tx_id, model, score, amount, recipient, "
            "merchant_category, occurred_at) VALUES (%s, %s, 'mad', 3.5, 100, 'Shop', "
            "'shopping', now()) ON CONFLICT DO NOTHING",
            (U1, tx_uuid),
        )
        cur.execute("SAVEPOINT fk_check")
        try:
            cur.execute(
                "INSERT INTO anomalies (user_id, tx_id, model, score, amount, recipient, "
                "merchant_category, occurred_at) VALUES (%s, %s, 'mad', 3.5, 100, 'Shop', "
                "'shopping', now())",
                (U1, "00000000-0000-4000-8000-000000000000"),
            )
        except Exception as exc:
            cur.execute("ROLLBACK TO SAVEPOINT fk_check")
            if "foreign key constraint" not in str(exc).lower():
                raise
        else:
            cur.execute("ROLLBACK TO SAVEPOINT fk_check")
            raise AssertionError("anomaly FK must reject a transaction from another user")
    worker.commit()

    with worker.cursor() as cur:
        cur.execute("SELECT id, user_id FROM app.claim_outbox(10)")
        claimed = cur.fetchall()
        assert claimed, "outbox claim must return a row"
        outbox_id, outbox_user = claimed[0]
        assert str(outbox_user) == U1
        assert one(cur, "SELECT app.ack_outbox(%s, %s)", (outbox_id, True)) is True
        assert one(cur, "SELECT status FROM outbox WHERE id = %s", (outbox_id,)) == "sent"
    worker.commit()
    worker.close()

    super_conn.close()
    print("PASS: signed RLS context, pp_query isolation, join code, anomaly FK, outbox claim/ack")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise
