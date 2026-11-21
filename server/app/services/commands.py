import re
from dataclasses import dataclass
from collections.abc import Callable
from uuid import UUID

import httpx

from app.config import InternalSettings
from app.db import Database, audit
from app.security import hash_token, new_token
from app.services import budgets, clock, llm, queries
from app.services.formatting import clip, esc, kes

HELP_TEXT = (
    "*PesaPilot-* commands\n"
    "• *upload* — get a private link to import your M-Pesa SMS history\n"
    "• *summary* — also: summary today / week / month / 30 days\n"
    "• *categories* — spending by category\n"
    "• *top* — who you pay most\n"
    "• *recent* — latest transactions\n"
    "• *balance* — your last known M-Pesa balance\n"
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
    (re.compile(r"^(top|top payees|merchants|recipients|top merchants|top recipients)\b"), "top"),
    (re.compile(r"^(categories|category|breakdown|spending by category|spend by category)\b"), "categories"),
    (re.compile(r"^(summary|report|spending|today|this week|this month|week|month|last \d{1,3} days?)\b"), "summary"),
]
_BUDGET_SET = re.compile(r"^(?:budget set|set budget|budget)\s+([a-z]+)\s+(\d[\d,]*(?:\.\d+)?)(?:\s+(weekly|monthly))?$")
_BUDGET_REMOVE = re.compile(r"^budget (?:remove|delete)\s+([a-z]+)$")


def handle_active(ctx: Context, raw_text: str) -> list[str]:
    text = _normalize(raw_text)[:300]
    if not text:
        return [HELP_TEXT]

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

