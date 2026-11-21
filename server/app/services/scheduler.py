import logging
import random
import time
from datetime import datetime, timedelta

from app.db import Database
from app.services import budgets, clock, outbox, queries
from app.services.formatting import esc, kes

logger = logging.getLogger(__name__)


def weekly_summary_text(conn, now: datetime | None = None) -> str:
    start, end = clock.last_full_week(now)
    total = queries.period_summary(conn, start, end)
    label = f"{start.strftime('%d %b')} – {(end.replace(hour=0) - timedelta(days=1)).strftime('%d %b')}"
    if total["n"] == 0:
        return f"📅 *Weekly summary ({label})*\nNo transactions recorded last week."
    cats = queries.by_category(conn, start, end, 3)
    net = total["received"] - total["spent"]
    lines = [
        f"📅 *Weekly summary ({label})*",
        f"Spent: {kes(total['spent'])}",
        f"Received: {kes(total['received'])}",
        f"Net: {'+' if net >= 0 else '-'}{kes(abs(net))}",
        f"M-Pesa fees: {kes(total['fees'])}",
    ]
    if cats:
        lines.append("Top categories: " + ", ".join(f"{esc(c['category'])} {kes(c['total'])}" for c in cats))
    lines.append("Send *weekly off* to stop these.")
    return "\n".join(lines)


def enqueue_weekly_summaries(db: Database, jitter_minutes: int, now: datetime | None = None) -> int:
    local = clock.now_nairobi(now)
    iso = local.isocalendar()
    key = f"weekly:{iso[0]}-W{iso[1]:02d}"
    with db.tx() as conn:
        user_ids = [row["user_id"] for row in conn.execute("SELECT user_id FROM list_users_for('weekly')").fetchall()]
    queued = 0
    for user_id in user_ids:
        with db.tx(user_id) as conn:
            body = weekly_summary_text(conn, now)
            delay = random.randint(0, max(0, jitter_minutes) * 60)
            if outbox.enqueue(conn, user_id, "weekly_summary", body, dedupe_key=key, delay_seconds=delay):
                queued += 1
    return queued


def evaluate_all_budgets(db: Database, now: datetime | None = None) -> int:
    with db.tx() as conn:
        user_ids = [row["user_id"] for row in conn.execute("SELECT user_id FROM list_users_for('budgets')").fetchall()]
    queued = 0
    for user_id in user_ids:
        with db.tx(user_id) as conn:
            queued += budgets.evaluate_alerts(conn, user_id, now)
    return queued


class Scheduler:
    def __init__(self, db: Database, jitter_minutes: int):
        self.db = db
        self.jitter_minutes = jitter_minutes
        self._last_housekeeping = 0.0
        self._last_budget_eval = 0.0
        self._last_weekly_key: str | None = None

    def tick(self, now: datetime | None = None) -> None:
        mono = time.monotonic()
        if mono - self._last_housekeeping >= 300:
            self._last_housekeeping = mono
            with self.db.tx() as conn:
                conn.execute("SELECT purge_expired()")
        if mono - self._last_budget_eval >= 3600:
            self._last_budget_eval = mono
            try:
                evaluate_all_budgets(self.db, now)
            except Exception:
                logger.exception("budget evaluation failed")
        local = clock.now_nairobi(now)
        iso = local.isocalendar()
        key = f"{iso[0]}-W{iso[1]:02d}"
        if local.weekday() == 0 and 8 <= local.hour < 10 and self._last_weekly_key != key:
            try:
                enqueue_weekly_summaries(self.db, self.jitter_minutes, now)
                self._last_weekly_key = key
            except Exception:
                logger.exception("weekly summary enqueue failed")
