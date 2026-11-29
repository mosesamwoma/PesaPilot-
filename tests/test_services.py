#!/usr/bin/env python3
"""End-to-end API/worker check against a throwaway database.

Usage:
    PYTHONPATH=/tmp/opencode/pydeps312:. \
      PP_DB_NAME=pp_services_test .venv/bin/python tests/test_services.py

The script refuses to run against the production or legacy databases.  It
creates and migrates the scratch database itself.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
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
os.environ.setdefault("PP_DB_ROLE", "pp_worker")
os.environ["PP_PUBLIC_BASE_URL"] = "https://example.test"
os.environ["PP_INBOUND_PER_MIN"] = "1000"
os.environ["PP_ALLOWED_HOSTS"] = ""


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


def prepare_database() -> None:
    conn = connect("postgres")
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", (DB,))
        cur.execute(f"DROP DATABASE IF EXISTS {DB}")
        cur.execute(f"CREATE DATABASE {DB}")
    conn.close()

    env = dict(os.environ, PP_DB_NAME=DB)
    subprocess.run([sys.executable, str(ROOT / "scripts/migrate.py")], env=env, check=True)


def seed_invite(code: str) -> None:
    conn = connect(DB)
    with conn.cursor() as cur:
        cur.execute("SET search_path = app, pg_catalog, public")
        cur.execute(
            "INSERT INTO app.join_codes (code_hash, label, max_uses, expires_at) "
            "VALUES (digest(%s, 'sha256'), 'service-test', 10, now() + interval '1 day')",
            (code,),
        )
    conn.commit()
    conn.close()


def main() -> None:
    prepare_database()
    code = "SERVICES-TEST-CODE"
    seed_invite(code)

    from fastapi.testclient import TestClient

    from app.api.internal import app as core_app
    from app.api.public import app as public_app
    from app.worker import process_import_batches

    internal_token = os.environ["PP_INTERNAL_TOKEN"]
    core_headers = {"Authorization": f"Bearer {internal_token}"}
    core = TestClient(core_app)
    public = TestClient(public_app)

    def inbound(text: str, seq: int, phone: str = "254712345678"):
        response = core.post(
            "/internal/inbound",
            headers=core_headers,
            json={
                "ids": [{"kind": "pn", "value": phone}],
                "reply_jid": f"{phone}@s.whatsapp.net",
                "message_id": f"service-test-{phone}-{seq}",
                "text": text,
            },
        )
        assert response.status_code == 200, (response.status_code, response.text)
        return response.json()["replies"]

    replies = inbound(code, 1)
    assert replies and "I AGREE" in replies[0], replies
    replies = inbound("I AGREE", 2)
    assert replies and "PIN" in replies[0], replies
    replies = inbound("1234", 3)
    assert replies and "all set" in replies[0].lower(), replies

    # PIN creation must not count as PIN verification.
    replies = inbound("upload", 4)
    assert replies and "PIN" in replies[0], replies
    replies = inbound("1234", 5)
    joined = " ".join(replies)
    match = re.search(r"/u/([A-Za-z0-9_-]{20,200})", joined)
    assert match, replies
    upload_token = match.group(1)

    form = public.get(f"/u/{upload_token}")
    assert form.status_code == 200, form.text
    assert "multipart/form-data" in form.text

    sample = ROOT / "data/raw/sms-20261119141547.xml"
    with sample.open("rb") as handle:
        uploaded = public.post(
            f"/u/{upload_token}",
            files={"file": ("sms.xml", handle, "text/xml")},
        )
    assert uploaded.status_code == 200, (uploaded.status_code, uploaded.text[:500])
    dash = re.search(r"/#t=([A-Za-z0-9_-]{20,200})", uploaded.text)
    assert dash, uploaded.text[:500]
    dashboard_token = dash.group(1)

    # A token from /u/ must never mint a dashboard session, and a dashboard
    # token must never open the upload form.
    wrong_session = public.post(
        "/v1/session/exchange", json={"token": upload_token}
    )
    assert wrong_session.status_code == 401, wrong_session.text
    wrong_upload = public.get(f"/u/{dashboard_token}")
    assert wrong_upload.status_code in (400, 404), wrong_upload.text[:500]

    for _ in range(3):
        if not process_import_batches():
            break

    session = public.post(
        "/v1/session/exchange", json={"token": dashboard_token}
    )
    assert session.status_code == 200, session.text
    session_token = session.json()["session_token"]
    headers = {"Authorization": f"Bearer {session_token}"}

    me = public.get("/v1/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["transactions"] == 3292, me.json()

    conn = connect(DB)
    with conn.cursor() as cur:
        cur.execute("SET search_path = app, pg_catalog, public")
        cur.execute("SELECT id FROM users WHERE status = 'active'")
        uid = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO outbox (user_id, kind, body, dedupe_key) "
            "VALUES (%s, 'summary', 'service-test-message', 'service-test-key')",
            (uid,),
        )
    conn.commit()
    conn.close()

    claimed = core.post(
        "/internal/outbox/claim", headers=core_headers, json={"limit": 10}
    )
    assert claimed.status_code == 200, claimed.text
    items = claimed.json()["items"]
    target = next((item for item in items if item["body"] == "service-test-message"), None)
    assert target, items
    assert target["jid"] == "254712345678@s.whatsapp.net"

    acked = core.post(
        f"/internal/outbox/{target['id']}/ack", headers=core_headers, json={"delivered": True}
    )
    assert acked.status_code == 200 and acked.json()["ok"], acked.text

    conn = connect(DB)
    with conn.cursor() as cur:
        cur.execute("SELECT status, inserted FROM app.imports WHERE user_id = %s", (uid,))
        row = cur.fetchone()
    conn.close()
    assert row and row[0] == "done" and row[1] == 3292, row

    # Fan-out dedupe and the per-user context gate on service helpers.
    raw_key = os.environ["PP_CONTEXT_KEY"].strip()
    key = (bytes.fromhex(raw_key) if len(raw_key) == 64
           else base64.b64decode(raw_key + "=" * (-len(raw_key) % 4)))
    signature = hmac.new(key, str(uid).encode(), hashlib.sha256).hexdigest()
    conn = connect(DB)
    with conn.cursor() as cur:
        cur.execute("SET search_path = app, pg_catalog, public")
        cur.execute("SELECT app.set_user_context(%s, %s)", (uid, signature))
        cur.execute(
            "SELECT app.enqueue_outbox(%s::uuid, 'test', 'dedupe', 'fanout-key', now())", (uid,)
        )
        cur.execute(
            "SELECT app.enqueue_outbox(%s::uuid, 'test', 'dedupe', 'fanout-key', now())", (uid,)
        )
        cur.execute(
            "SELECT count(*) FROM outbox WHERE user_id = %s AND dedupe_key = 'fanout-key'", (uid,)
        )
        assert cur.fetchone()[0] == 1, "fan-out dedupe must insert once"
        cur.execute("SAVEPOINT ctx_check")
        try:
            cur.execute(
                "SELECT app.enqueue_outbox(%s::uuid, 'test', 'wrong', 'wrong-key', now())",
                ("33333333-3333-4333-8333-333333333333",),
            )
        except Exception as exc:
            assert "user context mismatch" in str(exc).lower(), exc
        else:
            raise AssertionError("service helper accepted a foreign user id")
        cur.execute("ROLLBACK TO SAVEPOINT ctx_check")
    conn.commit()
    conn.close()

    # PIN lockout must be per user and must not be bypassed by the right PIN.
    lock_code = "LOCKOUT-TEST-CODE"
    seed_invite(lock_code)
    lock_phone = "254700000001"
    assert "I AGREE" in inbound(lock_code, 101, lock_phone)[0]
    assert "PIN" in inbound("I AGREE", 102, lock_phone)[0]
    assert "all set" in inbound("5678", 103, lock_phone)[0].lower()
    assert "PIN" in inbound("upload", 104, lock_phone)[0]
    for seq in range(105, 110):
        assert "Incorrect PIN" in inbound("0000", seq, lock_phone)[0]
    assert "later" in inbound("5678", 110, lock_phone)[0].lower()

    print(
        "PASS: onboarding, signed upload, worker import (3292 rows), session, "
        "outbox, fan-out dedupe, context gate, PIN lockout"
    )


if __name__ == "__main__":
    main()
