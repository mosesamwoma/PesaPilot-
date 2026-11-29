import math
import re
import statistics
from collections import Counter
from datetime import date, datetime, timedelta

import psycopg

from app.mpesa.parser import SPENDING_TYPES

MICRO_SPEND_KES = 100
MIN_DAYS_FOR_HEALTH = 14
MAX_RECURRING_ROWS = 200_000

_KEY_STRIP_RE = re.compile(r"[^a-z0-9& ]+")
_SPACE_RE = re.compile(r"\s+")

_TIPS = {
    "cashflow": "Spend less than you receive: pick one category to trim this week and move the difference to an MMF.",
    "buffer": "Build a buffer: keep at least 7 days of spending (about {daily}) untouched in your wallet or an MMF.",
    "fees": "Cut fees: batch small sends into one larger transfer and use Lipa na M-Pesa where it is free of charge.",
    "stability": "Smooth your spending: set a weekly limit, for example: budget set food 2000 weekly.",
    "trend": "Your spending is climbing: set a budget for your biggest category.",
    "savings": "Start a small automatic saving (even KES 50/day) into a Sacco or Money Market Fund.",
}

_HEADLINES = {
    "A": "Excellent money habits",
    "B": "Healthy, with room to improve",
    "C": "Fair: a few things need attention",
    "D": "Under pressure: act on the tips below",
    "F": "Critical: your cash is stretched thin",
}


def kes_text(value: float) -> str:
    return f"KES {float(value):,.0f}"


def recipient_key(name: str | None) -> str:
    cleaned = _KEY_STRIP_RE.sub(" ", str(name or "").lower())
    return _SPACE_RE.sub(" ", cleaned).strip() or "unknown"


def _interp(value: float, xs: list[float], ys: list[float]) -> float:
    if value <= xs[0]:
        return float(ys[0])
    if value >= xs[-1]:
        return float(ys[-1])
    for i in range(1, len(xs)):
        if value <= xs[i]:
            span = xs[i] - xs[i - 1]
            return float(ys[i - 1] + (ys[i] - ys[i - 1]) * (value - xs[i - 1]) / span)
    return float(ys[-1])


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _sample_std(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = _mean(values)
    return math.sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1))


def load_days(conn: psycopg.Connection) -> dict[date, dict]:
    spending = list(SPENDING_TYPES)
    rows = conn.execute(
        "SELECT (occurred_at AT TIME ZONE 'Africa/Nairobi')::date AS day, "
        "coalesce(sum(amount) FILTER (WHERE type = ANY(%s)), 0) AS spend, "
        "coalesce(sum(amount) FILTER (WHERE type = 'credit'), 0) AS income, "
        "coalesce(sum(fee) FILTER (WHERE type = ANY(%s)), 0) AS fees, "
        "coalesce(sum(amount) FILTER (WHERE type = ANY(%s) AND category = 'savings'), 0) AS saved "
        "FROM transactions GROUP BY day ORDER BY day",
        (spending, spending, spending),
    ).fetchall()
    return {
        row["day"]: {
            "spend": float(row["spend"]),
            "income": float(row["income"]),
            "fees": float(row["fees"]),
            "saved": float(row["saved"]),
        }
        for row in rows
    }


def load_recurring_rows(conn: psycopg.Connection) -> list[dict]:
    return list(conn.execute(
        "SELECT (occurred_at AT TIME ZONE 'Africa/Nairobi')::date AS day, counterparty, category, amount::float8 AS amount "
        "FROM transactions WHERE type = ANY(%s) ORDER BY occurred_at LIMIT %s",
        (list(SPENDING_TYPES), MAX_RECURRING_ROWS),
    ).fetchall())


def load_spend_totals(conn: psycopg.Connection) -> dict:
    row = conn.execute(
        "SELECT count(*) AS n, coalesce(sum(amount), 0) AS total, coalesce(sum(fee), 0) AS fees, "
        "count(*) FILTER (WHERE amount < %s) AS micro_n, "
        "coalesce(sum(amount) FILTER (WHERE amount < %s), 0) AS micro_total "
        "FROM transactions WHERE type = ANY(%s)",
        (MICRO_SPEND_KES, MICRO_SPEND_KES, list(SPENDING_TYPES)),
    ).fetchone()
    top = conn.execute(
        "SELECT counterparty, sum(amount) AS total FROM transactions WHERE type = ANY(%s) "
        "GROUP BY counterparty ORDER BY total DESC, counterparty LIMIT 1",
        (list(SPENDING_TYPES),),
    ).fetchone()
    return {
        "n": int(row["n"]),
        "total": float(row["total"]),
        "fees": float(row["fees"]),
        "micro_n": int(row["micro_n"]),
        "micro_total": float(row["micro_total"]),
        "top_name": top["counterparty"] if top else None,
        "top_total": float(top["total"]) if top else 0.0,
    }


def history_days(days: dict[date, dict]) -> int:
    if not days:
        return 0
    return (max(days) - min(days)).days + 1


def _window_sum(days: dict[date, dict], start: date, end: date, key: str) -> float:
    return sum(v[key] for d, v in days.items() if start <= d <= end)


def _has_spend(days: dict[date, dict]) -> bool:
    return any(v["spend"] > 0 for v in days.values())


def _spend_series(days: dict[date, dict], start: date, end: date) -> list[float]:
    if end < start or not _has_spend(days):
        return []
    return [days[d]["spend"] if d in days else 0.0 for d in (start + timedelta(i) for i in range((end - start).days + 1))]


def runway(days: dict[date, dict], balance: float | None, today: date) -> dict:
    span = max(min(30, history_days(days)), 1)
    spend_daily = _window_sum(days, today - timedelta(days=29), today, "spend") / span
    income_daily = _window_sum(days, today - timedelta(days=29), today, "income") / span
    cover = (balance / spend_daily) if (balance is not None and spend_daily > 0) else None
    status = "unknown"
    if cover is not None:
        status = "critical" if cover < 1 else "low" if cover < 3 else "ok" if cover < 14 else "strong"
    return {
        "balance": balance,
        "avg_daily_spend": round(spend_daily, 2),
        "avg_daily_income": round(income_daily, 2),
        "net_daily": round(income_daily - spend_daily, 2),
        "days_of_cover": None if cover is None else round(cover, 1),
        "status": status,
    }


def financial_health(days: dict[date, dict], balance: float | None, today: date) -> dict:
    if not days or history_days(days) < MIN_DAYS_FOR_HEALTH:
        return {"sufficient": False, "min_days": MIN_DAYS_FOR_HEALTH}

    d89, d29, d119, d30 = (today - timedelta(days=n) for n in (89, 29, 119, 30))
    spend90 = _window_sum(days, d89, today, "spend")
    income90 = _window_sum(days, d89, today, "income")
    fees90 = _window_sum(days, d89, today, "fees")
    spend30 = _window_sum(days, d29, today, "spend")
    prior_spend = _window_sum(days, d119, d30, "spend")
    saved = _window_sum(days, d89, today, "saved")

    components: list[dict] = []

    net = income90 - spend90 - fees90
    if income90 > 0:
        savings_rate = net / income90
    else:
        savings_rate = -1.0 if spend90 > 0 else 0.0
    components.append({
        "key": "cashflow", "name": "Cash flow", "weight": 30,
        "score": _interp(savings_rate, [-0.5, 0.0, 0.2], [0, 60, 100]),
        "value": f"{savings_rate * 100:+.0f}% of income kept",
    })

    span30 = max(min(30, history_days(days)), 1)
    daily30 = spend30 / span30
    cover = (balance / daily30) if (balance is not None and daily30 > 0) else None
    components.append({
        "key": "buffer", "name": "Cash buffer", "weight": 20,
        "score": _interp(cover, [0, 3, 7, 14, 30], [0, 20, 45, 70, 100]) if cover is not None else 50.0,
        "value": f"{cover:.0f} days of cover" if cover is not None else "n/a",
    })

    fee_pct = (fees90 / spend90 * 100) if spend90 > 0 else 0.0
    components.append({
        "key": "fees", "name": "Fee efficiency", "weight": 15,
        "score": _interp(fee_pct, [0, 0.3, 1, 2, 4], [100, 100, 70, 40, 0]),
        "value": f"{fee_pct:.2f}% lost to fees",
    })

    end_week = today - timedelta(days=today.weekday() + 1)
    series = _spend_series(days, end_week - timedelta(days=12 * 7 - 1), end_week)
    cv = None
    if len(series) >= 28:
        totals = [sum(series[i:i + 7]) for i in range(0, len(series), 7)]
        if len(totals) >= 4 and _mean(totals) > 0:
            cv = _sample_std(totals) / _mean(totals)
    components.append({
        "key": "stability", "name": "Spending stability", "weight": 15,
        "score": _interp(cv, [0, 0.3, 1.0, 1.5], [100, 100, 40, 0]) if cv is not None else 60.0,
        "value": f"weekly variation {cv * 100:.0f}%" if cv is not None else "n/a",
    })

    recent_daily = spend30 / 30
    prior_daily = prior_spend / 90
    ratio = (recent_daily / prior_daily) if prior_daily > 0 else None
    components.append({
        "key": "trend", "name": "Spending trend", "weight": 10,
        "score": _interp(ratio, [0.0, 0.9, 1.0, 1.3, 1.6], [100, 100, 70, 30, 0]) if ratio is not None else 60.0,
        "value": f"{(ratio - 1) * 100:+.0f}% vs prior 3 months" if ratio is not None else "n/a",
    })

    save_ratio = (saved / income90) if income90 > 0 else 0.0
    components.append({
        "key": "savings", "name": "Saving habit", "weight": 10,
        "score": _interp(save_ratio, [0, 0.05, 0.1], [25, 70, 100]),
        "value": f"{save_ratio * 100:.1f}% of income to Sacco/MMF",
    })

    for comp in components:
        comp["score"] = round(max(0.0, min(100.0, comp["score"])), 1)
    total_weight = sum(c["weight"] for c in components)
    score = round(sum(c["score"] * c["weight"] for c in components) / total_weight)
    grade = "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 55 else "D" if score >= 40 else "F"
    weakest = sorted(components, key=lambda c: (100 - c["score"]) * c["weight"], reverse=True)[:3]
    tips = [_TIPS[c["key"]].format(daily=kes_text(daily30 * 7)) for c in weakest if c["score"] < 75]

    return {
        "sufficient": True,
        "score": int(score),
        "grade": grade,
        "headline": _HEADLINES[grade],
        "components": components,
        "tips": tips,
        "income_90d": round(income90, 2),
        "spend_90d": round(spend90, 2),
        "fees_90d": round(fees90, 2),
        "balance": balance,
        "days_of_cover": None if cover is None else round(cover, 1),
    }


def _cadence(median_gap: float) -> str:
    if median_gap <= 1.5:
        return "daily"
    if median_gap <= 4.5:
        return "every few days"
    if median_gap <= 8.5:
        return "weekly"
    if median_gap <= 16:
        return "fortnightly"
    if median_gap <= 35:
        return "monthly"
    return "occasional"


def _mode(values: list[str]) -> str:
    counts = Counter(values)
    best = max(counts.values())
    return min(v for v, c in counts.items() if c == best)


def detect_recurring(rows: list[dict], today: date, include_lapsed: bool = False, limit: int = 25) -> list[dict]:
    if not rows:
        return []
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(recipient_key(row["counterparty"]), []).append(row)
    end = max(today, max(row["day"] for row in rows))
    cutoff90 = end - timedelta(days=89)
    results: list[dict] = []

    for key, group in groups.items():
        distinct = sorted({row["day"] for row in group})
        if len(distinct) < 3 or key == "unknown":
            continue
        gaps = [float((b - a).days) for a, b in zip(distinct, distinct[1:], strict=False)]
        gaps = [g for g in gaps if g > 0]
        if len(gaps) < 2:
            continue
        median_gap = float(statistics.median(gaps))
        mad = float(statistics.median([abs(g - median_gap) for g in gaps]))
        gap_cv = (1.4826 * mad / median_gap) if median_gap > 0 else 9.9
        amounts = [float(row["amount"]) for row in group]
        mean_amount = _mean(amounts)
        amount_cv = _sample_std(amounts) / mean_amount if mean_amount > 0 and len(amounts) > 1 else 0.0
        span_days = max((distinct[-1] - distinct[0]).days, 1)
        per_week = len(distinct) / (span_days / 7)

        subscription = len(distinct) >= 3 and median_gap >= 5 and gap_cv <= 0.35 and amount_cv <= 0.2
        habit = len(distinct) >= 8 and per_week >= 1.0
        if not (subscription or habit):
            continue

        last_day = distinct[-1]
        active = (end - last_day).days <= max(median_gap * 2.5, 7)
        if not active and not include_lapsed:
            continue
        recent_total = sum(float(row["amount"]) for row in group if row["day"] >= cutoff90)
        monthly = recent_total / 3.0 if active else 0.0
        results.append({
            "recipient": _mode([row["counterparty"] for row in group]),
            "kind": "subscription" if subscription else "habit",
            "cadence": _cadence(median_gap),
            "payments": len(group),
            "per_week": round(per_week, 1),
            "median_amount": round(float(statistics.median(amounts)), 2),
            "total": round(sum(amounts), 2),
            "monthly_estimate": round(monthly, 2),
            "median_gap_days": round(median_gap, 1),
            "last_paid": last_day.isoformat(),
            "next_expected": (last_day + timedelta(days=round(median_gap))).isoformat(),
            "active": bool(active),
        })

    results.sort(key=lambda r: (r["monthly_estimate"], r["total"]), reverse=True)
    return results[:limit]


def period_comparison(days: dict[date, dict], span: int, today: date) -> dict:
    if not days:
        return {"sufficient": False}
    cur_start = today - timedelta(days=span - 1)
    prev_start = today - timedelta(days=2 * span - 1)
    prev_end = today - timedelta(days=span)
    cur_spend = _window_sum(days, cur_start, today, "spend")
    prev_spend = _window_sum(days, prev_start, prev_end, "spend")
    cur_income = _window_sum(days, cur_start, today, "income")
    prev_income = _window_sum(days, prev_start, prev_end, "income")

    series = _spend_series(days, min(days), today)
    percentile = None
    if len(series) >= span * 3:
        prefix = [0.0]
        for value in series:
            prefix.append(prefix[-1] + value)
        rolling = [prefix[i + span] - prefix[i] for i in range(0, len(series) - span + 1)][::7]
        if len(rolling) >= 5:
            percentile = sum(1 for r in rolling if r <= cur_spend + 1e-6) / len(rolling) * 100

    def pct(a: float, b: float) -> float | None:
        return round((a - b) / b * 100, 1) if b > 0 else None

    return {
        "sufficient": True,
        "span": span,
        "spend": round(cur_spend, 2),
        "prev_spend": round(prev_spend, 2),
        "spend_change_pct": pct(cur_spend, prev_spend),
        "income": round(cur_income, 2),
        "prev_income": round(prev_income, 2),
        "income_change_pct": pct(cur_income, prev_income),
        "spend_percentile": None if percentile is None else round(percentile),
    }


def smart_alerts(days: dict[date, dict], balance: float | None, totals: dict, today: date) -> list[dict]:
    alerts: list[dict] = []
    if not days:
        return alerts

    run = runway(days, balance, today)
    if run["days_of_cover"] is not None and run["status"] in ("critical", "low"):
        alerts.append({
            "level": "warning", "title": "Low cash buffer",
            "detail": (
                f"Your balance of {kes_text(run['balance'])} covers only {run['days_of_cover']:.1f} days at your "
                f"recent spending of {kes_text(run['avg_daily_spend'])}/day."
            ),
        })

    series = _spend_series(days, min(days), today)
    if len(series) >= 56:
        first = min(days)
        buckets: dict[date, float] = {}
        for offset, value in enumerate(series):
            day = first + timedelta(days=offset)
            week_end = day + timedelta(days=6 - day.weekday())
            buckets[week_end] = buckets.get(week_end, 0.0) + value
        weekly = [buckets[k] for k in sorted(buckets)]
        completed = weekly[:-1]
        last7 = sum(series[-7:])
        typical = float(statistics.median(completed[-12:])) if completed else 0.0
        if typical > 0 and last7 > typical * 1.5 and last7 - typical >= 500:
            alerts.append({
                "level": "warning", "title": "Spending spike",
                "detail": f"The last 7 days cost {kes_text(last7)}, {last7 / typical:.1f}x your typical week of {kes_text(typical)}.",
            })

    if totals["n"] > 0 and totals["total"] > 0:
        span = max(history_days(days), 1)
        fees_pct = totals["fees"] / totals["total"] * 100
        if fees_pct >= 1.5:
            alerts.append({
                "level": "info", "title": "Fees are adding up",
                "detail": f"M-Pesa fees total {kes_text(totals['fees'])} ({fees_pct:.1f}% of spending).",
            })
        micro_pct = totals["micro_n"] / totals["n"] * 100
        micro_monthly = totals["micro_total"] / max(span / 30.44, 1)
        if micro_pct >= 50 and micro_monthly >= 300:
            alerts.append({
                "level": "info", "title": "Small payments add up",
                "detail": (
                    f"{micro_pct:.0f}% of your payments are under KES {MICRO_SPEND_KES}, "
                    f"about {kes_text(micro_monthly)} a month."
                ),
            })
        if totals["top_name"] and totals["top_total"] / totals["total"] >= 0.25:
            alerts.append({
                "level": "info", "title": "One recipient dominates",
                "detail": (
                    f"{totals['top_total'] / totals['total'] * 100:.0f}% of all spending "
                    f"({kes_text(totals['top_total'])}) went to {totals['top_name'][:40]}."
                ),
            })
    return alerts[:6]


def period_report(conn: psycopg.Connection, start: datetime, end: datetime, top_n: int = 5) -> dict:
    spending = list(SPENDING_TYPES)
    total = conn.execute(
        "SELECT count(*) AS n, count(*) FILTER (WHERE type = ANY(%s)) AS debit_count, "
        "coalesce(sum(amount) FILTER (WHERE type = ANY(%s)), 0) AS spent, "
        "coalesce(sum(amount) FILTER (WHERE type = 'credit'), 0) AS received, "
        "coalesce(sum(fee) FILTER (WHERE type = ANY(%s)), 0) AS fees "
        "FROM transactions WHERE occurred_at >= %s AND occurred_at < %s",
        (spending, spending, spending, start, end),
    ).fetchone()
    report = {
        "total_transactions": int(total["n"]),
        "debit_count": int(total["debit_count"]),
        "total_spent": float(total["spent"]),
        "total_received": float(total["received"]),
        "total_fees": float(total["fees"]),
        "days": (end - start).days,
        "closing_balance": None,
        "categories": [],
        "merchants": [],
        "biggest_expense": None,
        "busiest_day": None,
    }
    if report["total_transactions"] == 0:
        return report
    balance = conn.execute(
        "SELECT balance FROM transactions WHERE occurred_at >= %s AND occurred_at < %s AND balance IS NOT NULL "
        "ORDER BY occurred_at DESC, id DESC LIMIT 1",
        (start, end),
    ).fetchone()
    if balance:
        report["closing_balance"] = float(balance["balance"])
    if report["debit_count"] == 0:
        return report
    report["categories"] = [
        {"category": r["category"], "total": float(r["total"]), "n": int(r["n"])}
        for r in conn.execute(
            "SELECT category, sum(amount) AS total, count(*) AS n FROM transactions "
            "WHERE type = ANY(%s) AND occurred_at >= %s AND occurred_at < %s "
            "GROUP BY category ORDER BY total DESC, category LIMIT %s",
            (spending, start, end, top_n),
        ).fetchall()
    ]
    report["merchants"] = [
        {"recipient": r["counterparty"], "total": float(r["total"]), "n": int(r["n"])}
        for r in conn.execute(
            "SELECT counterparty, sum(amount) AS total, count(*) AS n FROM transactions "
            "WHERE type = ANY(%s) AND occurred_at >= %s AND occurred_at < %s "
            "GROUP BY counterparty ORDER BY total DESC, counterparty LIMIT %s",
            (spending, start, end, top_n),
        ).fetchall()
    ]
    biggest = conn.execute(
        "SELECT amount, counterparty FROM transactions WHERE type = ANY(%s) AND occurred_at >= %s AND occurred_at < %s "
        "ORDER BY amount DESC, occurred_at LIMIT 1",
        (spending, start, end),
    ).fetchone()
    report["biggest_expense"] = {"amount": float(biggest["amount"]), "recipient": biggest["counterparty"]}
    busiest = conn.execute(
        "SELECT (occurred_at AT TIME ZONE 'Africa/Nairobi')::date AS day, sum(amount) AS total FROM transactions "
        "WHERE type = ANY(%s) AND occurred_at >= %s AND occurred_at < %s GROUP BY day ORDER BY total DESC, day LIMIT 1",
        (spending, start, end),
    ).fetchone()
    report["busiest_day"] = {"date": busiest["day"], "total": float(busiest["total"])}
    return report
