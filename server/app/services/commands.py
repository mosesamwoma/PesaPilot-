import re
from dataclasses import dataclass
from decimal import Decimal
from collections.abc import Callable
from uuid import UUID

import httpx

from app.config import InternalSettings
from app.db import Database, audit
from app.security import hash_token, new_token
from datetime import datetime, timedelta, timezone

from app.mpesa.parser import parse_message
from app.services import analytics, budgets, clock, insights, llm, queries
from app.services.formatting import clip, esc, kes

HELP_TEXT = (
    "*PesaPilot-* commands\n"
    "• *upload* — get a private link to import your M-Pesa SMS history\n"
    "• *summary* — also: summary today / week / month / 30 days\n"
    "• *categories* — spending by category\n"
    "• *top* — who you pay most\n"
    "• *recent* — latest transactions\n"
    "• *balance* — your last known M-Pesa balance\n"
    "• *forecast* — expected spending; also: forecast 14 / forecast 30\n"
    "• *unusual* — payments much larger than your normal\n"
    "• *health* — your financial health score and tips\n"
    "• *runway* — how many days your balance will last\n"
    "• *recurring* — subscriptions and regular payments\n"
    "• *compare* — last 30 days vs the 30 before\n"
    "• *alerts* — things worth your attention\n"
    "• *add <paste an M-Pesa SMS>* — record one message you did not upload\n"
    "• *weekly report* / *monthly report* — last full week or month vs the one before\n"
    "• *budget set food 5000 monthly* — set a limit; *budgets* to see them\n"
    "• *weekly on* / *weekly off* — Monday summary message\n"
    "• *delete my data* — erase everything we hold about you"
)

NO_DATA = "No transactions found for {label}. Send *upload* to import your M-Pesa SMS history."


@dataclass
class Context:
    db: Database
    settings: InternalSettings
    user_id: UUID
    llm_client: httpx.Client | None = None
    route_fn: Callable = llm.route


def _normalize(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", text.strip().lower())
    return cleaned.strip(" .!?")


def parse_window(text: str):
    if "today" in text:
        return "today", None
    match = re.search(r"\b(\d{1,3})\s*(?:days?|d)\b", text)
    if match:
        days = int(match.group(1))
        if 1 <= days <= 365:
            return "days", days
    if "week" in text:
        return "week", None
    if "month" in text:
        return "month", None
    return "days", 30


def _summary(ctx: Context, kind: str, days: int | None) -> str:
    start, end, label = clock.window_for(kind, days)
    with ctx.db.tx(ctx.user_id) as conn:
        total = queries.period_summary(conn, start, end)
        cats = queries.by_category(conn, start, end, 3)
    if total["n"] == 0:
        return NO_DATA.format(label=label)
    net = total["received"] - total["spent"]
    lines = [
        f"📊 *Summary — {label}*",
        f"Spent: {kes(total['spent'])}",
        f"Received: {kes(total['received'])}",
        f"Net: {'+' if net >= 0 else '-'}{kes(abs(net))}",
        f"M-Pesa fees: {kes(total['fees'])}",
        f"Transactions: {total['n']}",
    ]
    if cats:
        lines.append("Top categories: " + ", ".join(f"{esc(c['category'])} {kes(c['total'])}" for c in cats))
    return "\n".join(lines)


def _categories(ctx: Context, kind: str, days: int | None) -> str:
    start, end, label = clock.window_for(kind, days)
    with ctx.db.tx(ctx.user_id) as conn:
        rows = queries.by_category(conn, start, end, 8)
    if not rows:
        return NO_DATA.format(label=label)
    lines = [f"🗂️ *Spending by category — {label}*"]
    lines += [f"• {esc(r['category'])}: {kes(r['total'])} ({r['n']})" for r in rows]
    return "\n".join(lines)


def _top(ctx: Context, kind: str, days: int | None) -> str:
    start, end, label = clock.window_for(kind, days)
    with ctx.db.tx(ctx.user_id) as conn:
        rows = queries.top_counterparties(conn, start, end, 5)
    if not rows:
        return NO_DATA.format(label=label)
    lines = [f"🏆 *Top payees — {label}*"]
    lines += [f"{i}. {esc(r['counterparty'])}: {kes(r['total'])} ({r['n']}×)" for i, r in enumerate(rows, 1)]
    return "\n".join(lines)


def _recent(ctx: Context) -> str:
    with ctx.db.tx(ctx.user_id) as conn:
        rows = queries.recent(conn, 5)
    if not rows:
        return NO_DATA.format(label="your account")
    lines = ["🧾 *Latest transactions*"]
    for r in rows:
        when = clock.now_nairobi(r["occurred_at"]).strftime("%d %b %H:%M")
        sign = "+" if r["type"] == "credit" else "-"
        lines.append(f"• {when} {sign}{kes(r['amount'])} {esc(r['counterparty'])}")
    return "\n".join(lines)


def _forecast_horizon(text: str) -> int | None:
    match = re.search(r"\b(\d{1,3})\b", text)
    if match:
        value = int(match.group(1))
        return value if value in insights.ALLOWED_HORIZONS else None
    if "month" in text:
        return 30
    return 7


def _forecast(ctx: Context, text: str) -> str:
    horizon = _forecast_horizon(text)
    if horizon is None:
        return "Forecasts cover 7, 14 or 30 days. Example: *forecast 30*."
    today_start = clock.day_start(clock.now_nairobi())
    with ctx.db.tx(ctx.user_id) as conn:
        daily, last_day = insights.daily_spend_history(conn, today_start)
    if daily and not any(daily):
        return "No spending found in the last 180 days, so there is nothing to forecast yet."
    result = insights.forecast(daily, last_day, horizon)
    if not result["sufficient"]:
        return (
            f"Only {result['history_days']} day(s) of spending history found. At least {result['min_days']} days "
            "are needed for a forecast. Send *upload* to import more of your M-Pesa SMS history."
        )
    error = f", past forecasts were off by about {result['error_pct']}%" if result["error_pct"] is not None else ""
    return "\n".join([
        f"📈 *Spending forecast — next {result['horizon']} days*",
        f"Expected: {kes(Decimal(str(result['total'])))} "
        f"(likely {kes(Decimal(str(result['lower'])))} – {kes(Decimal(str(result['upper'])))})",
        f"Daily average: {kes(Decimal(str(result['average'])))} "
        f"(last 28 days: {kes(Decimal(str(result['recent_average'])))})",
        f"Trend: {result['trend']} · Risk: {result['risk']} · Confidence: {result['confidence']}{error}",
        f"Based on your last {result['history_days']} days of spending.",
    ])


def _unusual(ctx: Context) -> str:
    now = clock.now_nairobi()
    since = clock.day_start(now) - timedelta(days=insights.ANOMALY_WINDOW_DAYS)
    with ctx.db.tx(ctx.user_id) as conn:
        rows = insights.unusual_payments(conn, since)
        total = queries.period_summary(conn, since, now + timedelta(minutes=1))
    label = f"the last {insights.ANOMALY_WINDOW_DAYS} days"
    if total["n"] == 0:
        return NO_DATA.format(label=label)
    if not rows:
        return f"🔎 No unusual payments found in {label}."
    lines = [f"🔎 *Unusual payments — {label}*"]
    for r in rows:
        when = clock.now_nairobi(r["occurred_at"]).strftime("%d %b %H:%M")
        lines.append(
            f"• {when} {kes(Decimal(str(r['amount'])))} {esc(r['counterparty'])} "
            f"({esc(r['category'])}, usually about {kes(Decimal(str(round(r['median'], 2))))})"
        )
    return "\n".join(lines)


def _k(value: float) -> str:
    return kes(Decimal(str(round(value, 2))))


def _today(ctx: Context):
    return clock.now_nairobi().date()


def _health(ctx: Context) -> str:
    with ctx.db.tx(ctx.user_id) as conn:
        days = analytics.load_days(conn)
        row = queries.latest_balance(conn)
    balance = float(row["balance"]) if row else None
    result = analytics.financial_health(days, balance, _today(ctx))
    if not result["sufficient"]:
        return (
            f"I need at least {result['min_days']} days of M-Pesa history to score your financial health. "
            "Send *upload* to import your M-Pesa SMS history."
        )
    lines = [
        f"🩺 *Financial health: {result['score']}/100 (grade {result['grade']})*",
        result["headline"],
    ]
    lines += [f"• {c['name']}: {c['score']:.0f}/100 — {c['value']}" for c in result["components"]]
    lines += [f"💡 {tip}" for tip in result["tips"][:2]]
    return "\n".join(lines)


def _runway(ctx: Context) -> str:
    with ctx.db.tx(ctx.user_id) as conn:
        days = analytics.load_days(conn)
        row = queries.latest_balance(conn)
    if not days:
        return NO_DATA.format(label="your account")
    balance = float(row["balance"]) if row else None
    result = analytics.runway(days, balance, _today(ctx))
    if balance is None:
        return "No balance on record yet. Send *upload* to import your M-Pesa SMS history."
    lines = [
        "⏳ *Cash runway*",
        f"Balance: {_k(balance)}",
        f"Spending: {_k(result['avg_daily_spend'])}/day · Income: {_k(result['avg_daily_income'])}/day",
    ]
    if result["days_of_cover"] is None:
        lines.append("No spending in the last 30 days, so your balance is not being drawn down.")
    else:
        lines.append(f"Your balance covers about {result['days_of_cover']:.1f} days ({result['status']}).")
    return "\n".join(lines)


def _recurring(ctx: Context) -> str:
    with ctx.db.tx(ctx.user_id) as conn:
        rows = analytics.load_recurring_rows(conn)
    if not rows:
        return NO_DATA.format(label="your account")
    items = analytics.detect_recurring(rows, _today(ctx))[:5]
    if not items:
        return "No recurring payments found yet. I look for payments you repeat on a steady schedule."
    lines = ["🔁 *Recurring payments*"]
    for item in items:
        lines.append(
            f"• {esc(item['recipient'])} — {item['cadence']}, about {_k(item['monthly_estimate'])}/month "
            f"(last paid {item['last_paid']}, next around {item['next_expected']})"
        )
    return "\n".join(lines)


def _compare(ctx: Context) -> str:
    with ctx.db.tx(ctx.user_id) as conn:
        days = analytics.load_days(conn)
    result = analytics.period_comparison(days, 30, _today(ctx))
    if not result["sufficient"]:
        return NO_DATA.format(label="your account")

    def change(value: float | None) -> str:
        return "no earlier period" if value is None else f"{value:+.0f}%"

    lines = [
        "📊 *Last 30 days vs the 30 before*",
        f"Spending: {_k(result['spend'])} vs {_k(result['prev_spend'])} ({change(result['spend_change_pct'])})",
        f"Received: {_k(result['income'])} vs {_k(result['prev_income'])} ({change(result['income_change_pct'])})",
    ]
    if result["spend_percentile"] is not None:
        lines.append(f"This is higher than {result['spend_percentile']}% of your past 30-day periods.")
    return "\n".join(lines)


def _alerts(ctx: Context) -> str:
    with ctx.db.tx(ctx.user_id) as conn:
        days = analytics.load_days(conn)
        row = queries.latest_balance(conn)
        totals = analytics.load_spend_totals(conn)
    if not days:
        return NO_DATA.format(label="your account")
    balance = float(row["balance"]) if row else None
    alerts = analytics.smart_alerts(days, balance, totals, _today(ctx))
    if not alerts:
        return "✅ No alerts. Nothing unusual in your spending right now."
    lines = ["🚨 *Worth your attention*"]
    lines += [f"{'⚠️' if a['level'] == 'warning' else 'ℹ️'} *{a['title']}* — {esc(a['detail'])}" for a in alerts]
    return "\n".join(lines)


def _change_line(label: str, current: float, previous: float, previous_name: str) -> str:
    if current <= 0 and previous <= 0:
        return f"{label}: none in either period"
    if previous <= 0:
        return f"{label}: {_k(current)} (nothing recorded {previous_name})"
    diff = current - previous
    pct = diff / previous * 100
    if abs(pct) < 0.5:
        return f"{label}: about the same as {previous_name} ({_k(current)})"
    return (
        f"{label}: {'up' if diff > 0 else 'down'} {abs(pct):.0f}% "
        f"({_k(abs(diff))} {'more' if diff > 0 else 'less'} than {previous_name})"
    )


def _report_windows(kind: str):
    now = clock.now_nairobi()
    if kind == "weekly":
        start, end = clock.last_full_week(now)
        return start, end, start - timedelta(days=7), start
    end = clock.month_start(now)
    start = clock.month_start(end - timedelta(days=1))
    return start, end, clock.month_start(start - timedelta(days=1)), start


def _period_report(ctx: Context, kind: str) -> str:
    start, end, prev_start, prev_end = _report_windows(kind)
    with ctx.db.tx(ctx.user_id) as conn:
        current = analytics.period_report(conn, start, end)
        previous = analytics.period_report(conn, prev_start, prev_end)
        category_rows = queries.by_category(conn, start, end, 20)
        budget_rows = conn.execute(
            "SELECT category, limit_amount FROM budgets WHERE period = %s", (kind,)
        ).fetchall()
    title = "Weekly" if kind == "weekly" else "Monthly"
    unit = "week" if kind == "weekly" else "month"
    previous_name = f"the {unit} before"
    if kind == "weekly":
        label = f"{start.strftime('%a %d %b')} - {(end - timedelta(days=1)).strftime('%a %d %b')}"
    else:
        label = start.strftime("%B %Y")
    heading = f"📅 *{title} report ({label})*"
    if current["total_transactions"] == 0:
        return f"{heading}\nNo transactions were recorded for this {unit}."
    spent = current["total_spent"]
    received = current["total_received"]
    net = received - spent
    days = max(current["days"], 1)
    lines = [
        heading,
        f"Transactions: {current['total_transactions']}",
        f"Spent: {_k(spent)} · Received: {_k(received)} · Net: {'+' if net >= 0 else '-'}{_k(abs(net))}",
        f"M-Pesa fees: {_k(current['total_fees'])}",
    ]
    if current["closing_balance"] is not None:
        lines.append(f"Closing balance: {_k(current['closing_balance'])}")
    lines += [
        f"*Compared with {previous_name}:*",
        f"• {_change_line('Spending', spent, previous['total_spent'], previous_name)}",
        f"• {_change_line('Income', received, previous['total_received'], previous_name)}",
        "*Highlights:*",
        f"• Per day: {_k(spent / days)} · Per payment: {_k(spent / max(current['debit_count'], 1))}",
    ]
    if current["busiest_day"]:
        busiest = current["busiest_day"]
        lines.append(f"• Busiest day: {busiest['date'].strftime('%a %d %b')} ({_k(busiest['total'])})")
    if current["biggest_expense"]:
        biggest = current["biggest_expense"]
        lines.append(f"• Biggest expense: {_k(biggest['amount'])} to {esc(biggest['recipient'])}")
    if current["categories"] and spent > 0:
        lines.append("*Top categories:*")
        for index, row in enumerate(current["categories"], 1):
            lines.append(f"{index}. {esc(row['category']).title()} - {_k(row['total'])} ({row['total'] / spent * 100:.0f}%)")
    if current["merchants"]:
        lines.append("*Top recipients:*")
        for index, row in enumerate(current["merchants"], 1):
            lines.append(f"{index}. {esc(row['recipient'])} - {_k(row['total'])} ({row['n']}x)")
    spent_by_category = {r["category"]: float(r["total"]) for r in category_rows}
    budget_lines = []
    for row in budget_rows:
        limit = float(row["limit_amount"])
        if limit <= 0:
            continue
        used = spent_by_category.get(row["category"], 0.0)
        pct = used / limit * 100
        icon = "🔴" if pct >= 100 else "🟡" if pct >= 80 else "🟢"
        budget_lines.append((pct, f"{icon} {esc(row['category']).title()}: {_k(used)} / {_k(limit)} ({pct:.0f}%)"))
    if budget_lines:
        lines.append(f"*Budgets ({kind}):*")
        lines += [text for _, text in sorted(budget_lines, key=lambda item: item[0], reverse=True)[:8]]
    return "\n".join(lines)


_ADD_RE = re.compile(r"^(?:add|log|paste)\s+(.{20,1000})$", re.IGNORECASE | re.DOTALL)
_RAW_SMS_RE = re.compile(r"^\W*(?:(?i:congratulations)\W+)?[A-Z0-9]{10}\s+(?i:confirmed)\b")


def _add_sms(ctx: Context, sms: str) -> str:
    now = datetime.now(timezone.utc)
    tx = parse_message(sms, int(now.timestamp() * 1000), now)
    if tx is None:
        return (
            "That doesn't look like an M-Pesa confirmation message. "
            "Paste the full SMS after *add*, for example: add ABC1DE2FGH Confirmed. Ksh100.00 paid to ..."
        )
    with ctx.db.tx(ctx.user_id) as conn:
        stored = conn.execute("SELECT count(*) AS n FROM transactions").fetchone()["n"]
        if stored >= ctx.settings.limits.max_transactions_per_user:
            return "You have reached the maximum number of stored transactions. Send *delete my data* to start fresh."
        row = conn.execute(
            "INSERT INTO transactions (user_id, transaction_id, occurred_at, type, amount, balance, fee, "
            "counterparty, counterparty_phone_masked, category) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (user_id, transaction_id) DO NOTHING RETURNING id",
            (
                str(ctx.user_id), tx.transaction_id, tx.occurred_at, tx.type, tx.amount, tx.balance, tx.fee,
                tx.counterparty, tx.counterparty_phone_masked, tx.category,
            ),
        ).fetchone()
        if row is not None:
            budgets.evaluate_alerts(conn, ctx.user_id)
    if row is None:
        return f"ℹ️ Transaction {tx.transaction_id} is already recorded."
    balance_line = f"Balance: {_k(float(tx.balance))}" if tx.balance is not None else "Balance: not shown in this SMS"
    if tx.type == "credit":
        lines = [f"✅ Money in {_k(float(tx.amount))}", f"From: {esc(tx.counterparty)}", balance_line]
    else:
        verb = {"withdrawal": "Withdrew", "airtime": "Bought airtime for"}.get(tx.type, "Paid")
        lines = [
            f"✅ {verb} {_k(float(tx.amount))}",
            f"To: {esc(tx.counterparty)}",
            f"Category: {esc(tx.category).title()}",
            f"Fee: {_k(float(tx.fee))}",
            balance_line,
        ]
    lines.append(f"Transaction ID: {tx.transaction_id}")
    return "\n".join(lines)


def _balance(ctx: Context) -> str:
    with ctx.db.tx(ctx.user_id) as conn:
        row = queries.latest_balance(conn)
    if not row:
        return "No balance on record yet. Send *upload* to import your M-Pesa SMS history."
    when = clock.now_nairobi(row["occurred_at"]).strftime("%d %b %Y %H:%M")
    return f"💰 Last known M-Pesa balance: *{kes(row['balance'])}* (as of {when})."


def _budgets_status(ctx: Context) -> str:
    with ctx.db.tx(ctx.user_id) as conn:
        rows = budgets.list_with_spend(conn)
    if not rows:
        return "No budgets yet. Example: *budget set food 5000 monthly*."
    lines = ["🎯 *Budgets*"]
    for r in rows:
        lines.append(f"• {esc(r['category'])} ({r['period']}): {kes(r['spent'])} / {kes(r['limit_amount'])} — {r['pct']}%")
    return "\n".join(lines)


def _upload_link(ctx: Context) -> str:
    token = new_token()
    with ctx.db.tx() as conn:
        conn.execute(
            "SELECT issue_link(%s, %s, %s)",
            (str(ctx.user_id), hash_token(token), ctx.settings.limits.link_ttl_seconds),
        )
        audit(conn, "link_issued", ctx.user_id)
    minutes = ctx.settings.limits.link_ttl_seconds // 60
    return (
        f"📤 Open this private link to import your history (valid {minutes} min, single use):\n"
        f"{ctx.settings.public_base_url}/u#t={token}\n\n"
        "Your phone reads the file locally and sends only M-Pesa messages. Never share this link."
    )


def _set_budget(ctx: Context, category: str, amount: str, period: str | None) -> str:
    limit = budgets.parse_amount(amount)
    if limit is None:
        return "That amount isn't valid. Example: *budget set food 5000 monthly*."
    with ctx.db.tx(ctx.user_id) as conn:
        ok, message = budgets.set_budget(conn, ctx.user_id, category, limit, period or "monthly")
    return ("✅ " if ok else "⚠️ ") + message


def _toggle_weekly(ctx: Context, enabled: bool) -> str:
    with ctx.db.tx(ctx.user_id) as conn:
        conn.execute("UPDATE users SET weekly_summary = %s WHERE id = %s", (enabled, str(ctx.user_id)))
    if enabled:
        return "✅ Weekly summary on. You'll get one message on Monday morning. Send *weekly off* to stop."
    return "Weekly summary off."


def _start_delete(ctx: Context) -> str:
    with ctx.db.tx(ctx.user_id) as conn:
        conn.execute(
            "UPDATE users SET pending_action = 'delete', pending_action_expires = now() + interval '5 minutes' "
            "WHERE id = %s",
            (str(ctx.user_id),),
        )
    return (
        "⚠️ This permanently erases your transactions, budgets and account. It cannot be undone.\n"
        "Reply *CONFIRM DELETE* within 5 minutes to proceed."
    )


def _confirm_delete(ctx: Context) -> str:
    with ctx.db.tx(ctx.user_id) as conn:
        row = conn.execute(
            "SELECT pending_action, pending_action_expires > now() AS fresh FROM users WHERE id = %s",
            (str(ctx.user_id),),
        ).fetchone()
        if not row or row["pending_action"] != "delete" or not row["fresh"]:
            return "Nothing to confirm. Send *delete my data* first."
        audit(conn, "user_deleted", ctx.user_id)
        deleted = conn.execute("SELECT delete_current_user() AS ok").fetchone()["ok"]
    return "🗑️ All your data has been erased. Goodbye." if deleted else "Could not delete right now. Try again."


def _llm_allowed(ctx: Context) -> bool:
    if not ctx.settings.groq_api_key or ctx.settings.llm_daily_limit <= 0:
        return False
    with ctx.db.tx(ctx.user_id) as conn:
        row = conn.execute(
            "UPDATE users SET llm_used_on = (now() AT TIME ZONE 'Africa/Nairobi')::date, "
            "llm_used_count = CASE WHEN llm_used_on = (now() AT TIME ZONE 'Africa/Nairobi')::date "
            "THEN llm_used_count + 1 ELSE 1 END "
            "WHERE id = %s AND (llm_used_on IS DISTINCT FROM (now() AT TIME ZONE 'Africa/Nairobi')::date "
            "OR llm_used_count < %s) RETURNING 1",
            (str(ctx.user_id), ctx.settings.llm_daily_limit),
        ).fetchone()
    return row is not None


def _dispatch(ctx: Context, tool: str, text: str, days: int | None = None) -> str | None:
    kind, parsed_days = parse_window(text)
    if days:
        kind, parsed_days = "days", days
    if tool == "summary":
        return _summary(ctx, kind, parsed_days)
    if tool == "categories":
        return _categories(ctx, kind, parsed_days)
    if tool == "top":
        return _top(ctx, kind, parsed_days)
    if tool == "recent":
        return _recent(ctx)
    if tool == "balance":
        return _balance(ctx)
    if tool == "forecast":
        return _forecast(ctx, text)
    if tool == "anomalies":
        return _unusual(ctx)
    if tool == "health":
        return _health(ctx)
    if tool == "runway":
        return _runway(ctx)
    if tool == "recurring":
        return _recurring(ctx)
    if tool == "compare":
        return _compare(ctx)
    if tool == "alerts":
        return _alerts(ctx)
    if tool == "report":
        return _period_report(ctx, "monthly" if "month" in text else "weekly")
    if tool == "budgets":
        return _budgets_status(ctx)
    if tool == "upload":
        return _upload_link(ctx)
    if tool == "help":
        return HELP_TEXT
    return None


_RULES = [
    (re.compile(r"^(help|menu|hi|hello|hey|start|commands|\?)$"), "help"),
    (re.compile(r"^(upload|import|link|add (?:my )?(?:data|sms|history))$"), "upload"),
    (re.compile(r"^(balance|bal|my balance)$"), "balance"),
    (re.compile(r"^(recent|last transactions|latest|transactions|history)$"), "recent"),
    (re.compile(r"^(budgets|my budgets|budget status|budget)$"), "budgets"),
    (re.compile(r"^(forecast|predict|projection|prediction)\b"), "forecast"),
    (re.compile(r"^(unusual|anomalies|anomaly|outliers|unusual spending|unusual payments)$"), "anomalies"),
    (re.compile(r"^(?:(?:my|the|give me|show me|send me) )*(?:last )?(?:weekly|monthly)(?: (?:summary|report|overview|recap))?$"), "report"),
    (re.compile(r"^(health|financial health|health score|money score|my finances|financial score)$"), "health"),
    (re.compile(r"^(runway|cash runway|days left|how long will my money last|days of cover)$"), "runway"),
    (re.compile(r"^(recurring|subscriptions|regular payments|my habits|habits|repeat payments)$"), "recurring"),
    (re.compile(r"^(compare|comparison|compare months?|vs last month)\b"), "compare"),
    (re.compile(r"^(alerts|smart alerts|insights|warnings)$"), "alerts"),
    (re.compile(r"^(top|top payees|merchants|recipients|top merchants|top recipients)\b"), "top"),
    (re.compile(r"^(categories|category|breakdown|spending by category|spend by category)\b"), "categories"),
    (re.compile(r"^(summary|report|spending|today|this week|this month|week|month|last \d{1,3} days?)\b"), "summary"),
]
_BUDGET_SET = re.compile(r"^(?:budget set|set budget|budget)\s+([a-z]+)\s+(\d[\d,]*(?:\.\d+)?)(?:\s+(weekly|monthly))?$")
_BUDGET_REMOVE = re.compile(r"^(?:budget (?:remove|delete)|(?:remove|delete) budget)\s+([a-z]+)$")


def handle_active(ctx: Context, raw_text: str) -> list[str]:
    stripped = raw_text.strip()
    text = _normalize(raw_text)[:300]
    if not text:
        return [HELP_TEXT]
    add_match = _ADD_RE.match(stripped)
    if add_match:
        return [_add_sms(ctx, add_match.group(1).strip())]
    if len(stripped) <= 1000 and _RAW_SMS_RE.match(stripped):
        return [_add_sms(ctx, stripped)]

    if text in ("confirm delete", "confirm"):
        return [_confirm_delete(ctx)]
    if re.fullmatch(r"delete (?:my )?(?:data|account)|erase my data", text):
        return [_start_delete(ctx)]
    if text in ("stop", "unsubscribe"):
        _toggle_weekly(ctx, False)
        return ["You won't get scheduled messages. Replies to your own questions continue; send *delete my data* to erase everything."]
    if text in ("weekly on", "weekly off"):
        return [_toggle_weekly(ctx, text.endswith("on"))]

    match = _BUDGET_SET.match(text)
    if match and match.group(1) not in ("set", "remove", "delete"):
        return [_set_budget(ctx, match.group(1), match.group(2), match.group(3))]
    match = _BUDGET_REMOVE.match(text)
    if match:
        removed = None
        with ctx.db.tx(ctx.user_id) as conn:
            removed = budgets.remove_budget(conn, match.group(1))
        return ["Budget removed." if removed else "No such budget."]

    for pattern, tool in _RULES:
        if pattern.match(text):
            reply = _dispatch(ctx, tool, text)
            if reply:
                return [clip(reply)]

    if _llm_allowed(ctx):
        decision = ctx.route_fn(ctx.settings.groq_api_key, ctx.settings.llm_model, text, ctx.llm_client)
        if decision is not None and decision.tool != "none":
            reply = _dispatch(ctx, decision.tool, text, decision.days)
            if reply:
                return [clip(reply)]
    return ["I didn't catch that. Send *help* to see what I can do."]

