from datetime import datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

import psycopg

from app.mpesa.parser import CATEGORIES, SPENDING_TYPES
from app.services import clock, outbox
from app.services.formatting import kes

MAX_BUDGET = Decimal("1000000000")


def parse_amount(raw: str) -> Decimal | None:
    try:
        value = Decimal(raw.replace(",", ""))
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0 or value > MAX_BUDGET:
        return None
    rounded = value.quantize(Decimal("0.01"))
    if rounded <= 0:
        return None
    return rounded


def set_budget(conn: psycopg.Connection, user_id: UUID, category: str, limit: Decimal,
               period: str, alert_pct: int = 80) -> tuple[bool, str]:
    category = category.strip().lower()
    if category not in CATEGORIES:
        return False, "Unknown category. Choose one of: " + ", ".join(CATEGORIES)
    if period not in ("weekly", "monthly"):
        return False, "Period must be weekly or monthly."
    conn.execute(
        "INSERT INTO budgets (user_id, category, period, limit_amount, alert_pct) VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (user_id, category, period) DO UPDATE SET limit_amount = EXCLUDED.limit_amount, "
        "alert_pct = EXCLUDED.alert_pct",
        (str(user_id), category, period, limit, alert_pct),
    )
    return True, f"Budget set: {category} {period} limit {kes(limit)}."


def remove_budget(conn: psycopg.Connection, category: str) -> int:
    return conn.execute("DELETE FROM budgets WHERE category = %s", (category.strip().lower(),)).rowcount


def list_with_spend(conn: psycopg.Connection, now: datetime | None = None) -> list[dict]:
    week_start, week_end = clock.period_bounds("weekly", now)
    month_start, month_end = clock.period_bounds("monthly", now)
    rows = conn.execute(
        "SELECT b.id, b.category, b.period, b.limit_amount, b.alert_pct, coalesce(("
        "  SELECT sum(t.amount) FROM transactions t WHERE t.category = b.category AND t.type = ANY(%s) "
        "  AND t.occurred_at >= CASE b.period WHEN 'weekly' THEN %s::timestamptz ELSE %s::timestamptz END "
        "  AND t.occurred_at < CASE b.period WHEN 'weekly' THEN %s::timestamptz ELSE %s::timestamptz END"
        "), 0) AS spent FROM budgets b ORDER BY b.category, b.period",
        (list(SPENDING_TYPES), week_start, month_start, week_end, month_end),
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["pct"] = int(item["spent"] * 100 / item["limit_amount"]) if item["limit_amount"] else 0
        start = week_start if item["period"] == "weekly" else month_start
        item["period_start"] = start.date()
        result.append(item)
    return result


def evaluate_alerts(conn: psycopg.Connection, user_id: UUID, now: datetime | None = None) -> int:
    queued = 0
    for item in list_with_spend(conn, now):
        if item["pct"] >= 100:
            level = "over"
        elif item["pct"] >= item["alert_pct"]:
            level = "warning"
        else:
            continue
        inserted = conn.execute(
            "INSERT INTO budget_alerts (user_id, budget_id, period_start, level) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (budget_id, period_start, level) DO NOTHING RETURNING id",
            (str(user_id), str(item["id"]), item["period_start"], level),
        ).fetchone()
        if not inserted:
            continue
        label = "over" if level == "over" else "close to"
        body = (
            f"{'🚨' if level == 'over' else '⚠️'} Your *{item['category']}* {item['period']} budget: you are "
            f"{label} the limit. Spent {kes(item['spent'])} of {kes(item['limit_amount'])} ({item['pct']}%)."
        )
        if outbox.enqueue(conn, user_id, "budget_alert", body,
                          dedupe_key=f"budget:{item['id']}:{item['period_start']}:{level}"):
            queued += 1
    return queued
