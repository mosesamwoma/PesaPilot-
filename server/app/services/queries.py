from datetime import datetime
from decimal import Decimal

import psycopg

from app.mpesa.parser import SPENDING_TYPES


def period_summary(conn: psycopg.Connection, start: datetime, end: datetime) -> dict:
    row = conn.execute(
        "SELECT count(*) AS n, "
        "coalesce(sum(amount) FILTER (WHERE type = ANY(%s)), 0) AS spent, "
        "coalesce(sum(amount) FILTER (WHERE type = 'credit'), 0) AS received, "
        "coalesce(sum(fee), 0) AS fees "
        "FROM transactions WHERE occurred_at >= %s AND occurred_at < %s",
        (list(SPENDING_TYPES), start, end),
    ).fetchone()
    return dict(row)


def by_category(conn: psycopg.Connection, start: datetime, end: datetime, limit: int = 6) -> list[dict]:
    return list(conn.execute(
        "SELECT category, sum(amount) AS total, count(*) AS n FROM transactions "
        "WHERE type = ANY(%s) AND occurred_at >= %s AND occurred_at < %s "
        "GROUP BY category ORDER BY total DESC LIMIT %s",
        (list(SPENDING_TYPES), start, end, limit),
    ).fetchall())


def top_counterparties(conn: psycopg.Connection, start: datetime, end: datetime, limit: int = 5) -> list[dict]:
    return list(conn.execute(
        "SELECT counterparty, sum(amount) AS total, count(*) AS n FROM transactions "
        "WHERE type = ANY(%s) AND occurred_at >= %s AND occurred_at < %s AND counterparty <> 'Unknown' "
        "GROUP BY counterparty ORDER BY total DESC LIMIT %s",
        (list(SPENDING_TYPES), start, end, limit),
    ).fetchall())


def recent(conn: psycopg.Connection, limit: int = 5) -> list[dict]:
    return list(conn.execute(
        "SELECT occurred_at, type, amount, counterparty, category FROM transactions "
        "ORDER BY occurred_at DESC LIMIT %s",
        (limit,),
    ).fetchall())


def latest_balance(conn: psycopg.Connection) -> dict | None:
    row = conn.execute(
        "SELECT balance, occurred_at FROM transactions WHERE balance IS NOT NULL "
        "ORDER BY occurred_at DESC, id DESC LIMIT 1"
    ).fetchone()
    return dict(row) if row else None


def transaction_count(conn: psycopg.Connection) -> int:
    return int(conn.execute("SELECT count(*) AS n FROM transactions").fetchone()["n"])


def zero() -> Decimal:
    return Decimal("0")
