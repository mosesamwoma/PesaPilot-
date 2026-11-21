from datetime import datetime, timedelta, timezone
from uuid import UUID

import psycopg

MAX_ATTEMPTS = 6


def enqueue(conn: psycopg.Connection, user_id: UUID, kind: str, body: str,
            dedupe_key: str | None = None, delay_seconds: int = 0) -> bool:
    available_at = datetime.now(timezone.utc) + timedelta(seconds=max(0, delay_seconds))
    row = conn.execute(
        "INSERT INTO outbox (user_id, kind, body, dedupe_key, available_at) VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (user_id, dedupe_key) DO NOTHING RETURNING id",
        (str(user_id), kind, body[:3500], dedupe_key, available_at),
    ).fetchone()
    return row is not None


def claim(conn: psycopg.Connection, limit: int, lease_seconds: int) -> list[dict]:
    conn.execute(
        "UPDATE outbox SET status = 'failed' WHERE attempts >= %s AND status IN ('pending', 'sending') "
        "AND (status = 'pending' OR lease_until < now())",
        (MAX_ATTEMPTS,),
    )
    rows = conn.execute(
        "UPDATE outbox SET status = 'sending', attempts = attempts + 1, "
        "lease_until = now() + make_interval(secs => %s) "
        "WHERE id IN ("
        "  SELECT id FROM outbox "
        "  WHERE ((status = 'pending' AND available_at <= now()) OR (status = 'sending' AND lease_until < now())) "
        "  AND attempts < %s ORDER BY available_at LIMIT %s FOR UPDATE SKIP LOCKED"
        ") RETURNING id, user_id, body, attempts",
        (lease_seconds, MAX_ATTEMPTS, limit),
    ).fetchall()
    return list(rows)


def acknowledge(conn: psycopg.Connection, outbox_id: int, delivered: bool) -> bool:
    if delivered:
        row = conn.execute(
            "UPDATE outbox SET status = 'sent', sent_at = now(), lease_until = NULL "
            "WHERE id = %s AND status = 'sending' RETURNING id",
            (outbox_id,),
        ).fetchone()
    else:
        row = conn.execute(
            "UPDATE outbox SET status = 'pending', lease_until = NULL, "
            "available_at = now() + make_interval(secs => least(60 * power(2, attempts), 3600)) "
            "WHERE id = %s AND status = 'sending' RETURNING id",
            (outbox_id,),
        ).fetchone()
    return row is not None
