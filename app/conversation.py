from __future__ import annotations

import base64
import logging
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

import pandas as pd
from fastapi import HTTPException

from app.api.deps import analyzer_for, audit, clip, limit_ai
from app.config import env_int
from src import assistant, chart_generator, local_qa, planner
from src.category_rules import resolve_category
from src.chart_types import RENDERERS
from src.chat_common import (
    budget_status_text,
    daily_summary_text,
    detect_intent,
    normalize_category,
    parse_category_command,
    parse_set_budget,
    period_headline_text,
    period_summary_text,
    today_headline_text,
)
from src.swahili import to_english, to_swahili
from src.timeutil import last_full_month, today_nairobi

logger = logging.getLogger(__name__)

STATE_TTL = 900
MAX_STATES = 5000
MAX_IMAGE_BYTES = 1_500_000
UNSORTED_HINT_SHARE = 0.5
LLM_DAILY_LIMIT = env_int('PP_LLM_DAILY_LIMIT', 20, 0, 10000)

_heavy = threading.BoundedSemaphore(env_int('PP_HEAVY_CONCURRENCY', 3, 1, 16))
_states: 'OrderedDict[str, ChatState]' = OrderedDict()
_states_lock = threading.Lock()

CORE_CHART_LABELS = {
    'donut': ('Where your money goes', 'donut chart of my spending by category'),
    'bar': ('Top people and places', 'bar chart of my top recipients'),
    'line': ('Spending day by day', 'line chart of my daily spending'),
    'cashflow': ('Money in vs money out', 'money in vs money out by month chart'),
    'balance': ('Your balance over time', 'balance trend chart'),
    'weekday': ('Most expensive weekday', 'weekday spending chart'),
    'fees': ('M-Pesa fees', 'fees chart'),
    'forecast': ('What you will likely spend next', 'forecast chart'),
}
SORT_CHOICES = (
    ('Food', 'food'), ('Transport', 'transport'), ('Shopping', 'shopping'), ('Bills', 'utilities'),
    ('Family and friends', 'personal'), ('Skip', ''),
)


@dataclass
class Out:
    replies: List[str] = field(default_factory=list)
    images: List[Dict[str, str]] = field(default_factory=list)
    clear: bool = False


@dataclass
class ChatState:
    touched: float = 0.0
    question: str = ''
    more: str = ''
    options: List[str] = field(default_factory=list)
    sorting: str = ''
    skipped: Set[str] = field(default_factory=set)


def _state(uid: str) -> ChatState:
    now = time.monotonic()
    with _states_lock:
        state = _states.pop(uid, None)
        if state is None or now - state.touched > STATE_TTL:
            state = ChatState()
        state.touched = now
        _states[uid] = state
        while len(_states) > MAX_STATES:
            _states.popitem(last=False)
        return state


def forget(uid: str) -> None:
    with _states_lock:
        _states.pop(uid, None)


def stop_sorting(uid: str) -> bool:
    state = _state(uid)
    active, state.sorting, state.options = bool(state.sorting), '', []
    return active


def _offer(state: ChatState, options: List[Tuple[str, str]], intro: str = 'Reply with a number:') -> str:
    state.options = [command for _, command in options]
    return '\n'.join([intro] + [f'{index}. {label}' for index, (label, _) in enumerate(options, start=1)])


def _png_image(fig, caption: str) -> Optional[Dict[str, str]]:
    try:
        png = chart_generator.figure_to_png_bytes(fig, dpi=150)
    except Exception as exc:
        logger.warning('Chart rendering failed: %s', type(exc).__name__)
        return None
    if not png or len(png) > MAX_IMAGE_BYTES:
        return None
    return {'png_b64': base64.b64encode(png).decode('ascii'), 'caption': caption[:900]}


def ai_allowance(db, uid: str) -> Optional[str]:
    try:
        limit_ai(uid)
    except HTTPException:
        return 'You are sending questions too quickly. Please wait a minute.'
    if LLM_DAILY_LIMIT > 0 and not db.consume_llm_quota(uid, LLM_DAILY_LIMIT):
        return "You have used today's question allowance. Try again tomorrow."
    return None


def _answer_question(db, uid: str, analyzer, question: str) -> Tuple[Out, bool]:
    ai_enabled = bool(analyzer.groq.available)
    intent = detect_intent(question)[0]
    if intent == 'ask':
        frame = analyzer.get_frame()
        local = local_qa.answer(frame, question)
        if local is not None:
            return Out([local.text]), local.intent != 'not_found'
        if not ai_enabled:
            return Out([local_qa.fallback_text(frame)]), False
    if ai_enabled and intent in ('ask', 'budget_plan', 'invest'):
        refused = ai_allowance(db, uid)
        if refused:
            return Out([refused]), False
    if not _heavy.acquire(timeout=25):
        return Out(['I am busy with other requests. Please try again in a minute.']), False
    try:
        reply = assistant.answer(analyzer, question, dark=False, dashboard=False)
        text = clip(reply.text) or 'I could not answer that right now.'
        image = _png_image(reply.fig, text) if reply.fig is not None else None
    except Exception:
        logger.exception('Question handling failed')
        return Out(['Sorry, I could not process that. Please try rephrasing it.']), False
    finally:
        _heavy.release()
    return (Out(images=[image]) if image is not None else Out([text])), reply.error is None


def _loose_share(frame: pd.DataFrame) -> float:
    spend = frame[frame['is_spend']]
    total = float(spend['amount'].sum())
    return float(spend.loc[spend['merchant_category'].isin(local_qa.LOOSE_CATEGORIES), 'amount'].sum()) / total if total else 0.0


def _period_report(analyzer, state: ChatState, kind: str, full: bool) -> str:
    report = analyzer.get_period_report(kind)
    long_text = period_summary_text(report, kind)
    if full:
        return long_text
    text = period_headline_text(report, kind)
    if not int((report.get('current') or {}).get('total_transactions') or 0):
        newest = analyzer.get_frame()['timestamp'].max()
        return f'{text} Your latest transaction is from {newest:%d %b %Y}. If that looks old, open the PesaPilot- app so it can catch up.'
    state.more = long_text
    when = f'in {last_full_month()[0]:%B %Y}' if kind == 'monthly' else 'last week'
    options = [
        ('By category', f'donut chart of my spending by category {when}'),
        ('Top people and places', f'top 5 places I spend on {when}'),
        ('Compare months', 'money in vs money out by month chart') if kind == 'monthly'
        else ('Compare weeks', 'compare last week with the week before'),
    ]
    text += '\n\n' + _offer(state, options, 'Reply *more* for details, or a number:')
    if _loose_share(analyzer.get_frame()) > UNSORTED_HINT_SHARE:
        text += '\n\nMuch of your spending has no clear category yet. Reply *sort* to fix that.'
    return text


def _today(analyzer, state: ChatState, business: bool, full: bool) -> str:
    summary = analyzer.db.get_today_summary()
    if full:
        return daily_summary_text(summary)
    text = today_headline_text(summary)
    if int((summary or {}).get('total_transactions') or 0):
        state.more = daily_summary_text(summary)
        text += '\nReply *more* for details.'
    if business:
        today = today_nairobi()
        text = planner.sales_line(analyzer.get_frame(), planner.Period(today, today, 'today')) + '\n' + text
    return text


def _anomalies_text(analyzer) -> str:
    result = analyzer.get_smart_anomalies(days=90, force_refresh=False)
    flagged = result.get('anomalies') or []
    if not flagged:
        return 'Nothing unusual in the last 90 days.' if 'baselines' in result and result['baselines'] else str(result.get('insight') or '')
    count = len(flagged)
    lines = [f'{count} unusual payment{"" if count == 1 else "s"} in the last 90 days' + (', the biggest surprises first:' if count > 1 else ':')]
    for item in flagged[:5]:
        when = pd.to_datetime(item.get('timestamp'), errors='coerce')
        day = '' if pd.isna(when) else f'{when:%d %b %H:%M}: '
        lines.append(f"- {day}{(item.get('reasons') or ['Unusual for you'])[0]}")
    return '\n'.join(lines)


def _next_unsorted(analyzer, state: ChatState, lead: str = '') -> str:
    rules = analyzer.db.get_category_rules()
    people = local_qa.unsorted_recipients(analyzer.get_frame())
    people = people[~people['recipient_key'].isin(set(rules) | state.skipped | {'unknown'})]
    lead = f'{lead}\n\n' if lead else ''
    if people.empty:
        state.sorting = ''
        return f'{lead}Everything is sorted. Your charts and budgets already use it.'
    row = people.iloc[0]
    state.sorting = str(row['recipient_key'])
    times = int(row['times'])
    ask = _offer(
        state, [(label, f'sort:{category}') for label, category in SORT_CHOICES],
        f"What is *{row['name']}*? You paid them {planner.kes(row['total'])} in {times} payment{'' if times == 1 else 's'}.",
    )
    return f'{lead}{ask}\nReply with a number, or type another category like *rent*. Send *stop* to finish.'


def _sort_answer(uid: str, analyzer, state: ChatState, category: str) -> str:
    key, state.sorting = state.sorting, ''
    if not key:
        return _next_unsorted(analyzer, state)
    if not category:
        state.skipped.add(key)
        return _next_unsorted(analyzer, state)
    analyzer.db.set_category_rules([key], category)
    analyzer.invalidate_caches()
    audit(uid, 'category_rule', {'action': 'set'}, role='pp_worker')
    label = 'Family and friends' if category == 'personal' else category.title()
    return _next_unsorted(analyzer, state, f'Saved: {key.title()} is {label}.')


def _cash(db, uid: str, analyzer, text: str) -> str:
    wanted = text[4:].strip()
    rows = planner.latest_withdrawals(analyzer.get_frame())
    if rows.empty:
        return 'You have no cash withdrawals waiting for a category.'
    row = rows.iloc[0]
    what = f"{planner.kes(row['amount'])} you withdrew on {pd.Timestamp(row['timestamp']):%d %b}"
    if not wanted:
        return f'What was the {what} for? Reply like *cash food* or *cash rent*.'
    category, _, problem = resolve_category(wanted)
    if category is None:
        return problem or 'I could not understand that category.'
    if not db.set_transaction_category(uid, str(row['transaction_id']), category):
        return 'I could not save that. Please try again.'
    analyzer.invalidate_caches()
    return f'Saved. The {what} now counts as {category.title()}.'


def _goal(db, uid: str, analyzer, goal: Dict) -> str:
    if goal['action'] == 'invalid':
        return 'I need an amount and a future date, for example: save 10000 by June.'
    if goal['action'] == 'stop':
        return 'Your savings goal is removed.' if db.delete_goal(uid) else 'You have no savings goal.'
    if goal['action'] == 'set':
        db.set_goal(uid, goal['amount'], goal['due'], today_nairobi())
    saved = db.get_goal(uid)
    if not saved:
        return 'You have no savings goal yet. Set one like this: save 10000 by June.'
    text = planner.goal_text(analyzer.get_frame(), saved)
    return f'{text}\n{planner.GOAL_NOTE}' if goal['action'] == 'set' else text


def _set_budget(analyzer, text: str) -> str:
    parsed, error = parse_set_budget(text, analyzer.custom_categories())
    if error or not parsed:
        return error or 'Could not read that budget.'
    result = analyzer.set_budget(parsed['category'], parsed['amount'], parsed['period'])
    if not result.get('success'):
        return result.get('error') or 'Could not save that budget.'
    unit = 'week' if parsed['period'] == 'weekly' else 'month'
    return f"Budget set: {parsed['category'].title()}, KES {parsed['amount']:,.0f} per {unit}. I will warn you when you get close."


def _command(db, uid: str, row: Dict, analyzer, state: ChatState, text: str) -> Optional[str]:
    lowered = re.sub(r'\s+', ' ', text.lower()).strip(' ?!.')
    if lowered == 'charts':
        return _offer(state, list(CORE_CHART_LABELS.values()), 'Pick a chart. Reply with a number:') + \
            '\n\nOr describe your own, like "pie chart of food last month". Send *charts all* for every type.'
    if lowered in ('charts all', 'all charts'):
        return 'Every chart I can draw:\n' + ', '.join(renderer.label for renderer in RENDERERS.values()) + \
            '\n\nAsk like this: "treemap of my spending last month".'
    if lowered == 'sort':
        return _next_unsorted(analyzer, state)
    if lowered.startswith('sort:'):
        return _sort_answer(uid, analyzer, state, lowered[5:] if lowered[5:] in {c for _, c in SORT_CHOICES} else '')
    if state.sorting and len(lowered.split()) <= 2:
        category = normalize_category(lowered, analyzer.custom_categories())
        if category:
            return _sort_answer(uid, analyzer, state, category)
    state.sorting = ''
    if planner.is_afford_question(text):
        return planner.afford_text(analyzer.get_frame(), text)
    goal = planner.parse_goal(text)
    if goal:
        return _goal(db, uid, analyzer, goal)
    if lowered == 'cash' or lowered.startswith('cash ') and len(lowered.split()) <= 3 and 'flow' not in lowered:
        return _cash(db, uid, analyzer, lowered)
    intent, kind = detect_intent(lowered)
    if intent == 'categorize':
        reply = analyzer.apply_category_command(text)
        audit(uid, 'category_rule', {'action': (parse_category_command(text) or {}).get('action')}, role='pp_worker')
        return reply
    if intent == 'set_budget':
        return _set_budget(analyzer, text)
    if intent == 'budget_status' or lowered in ('budget', 'budgets'):
        return budget_status_text(analyzer.get_budgets_overview())
    if lowered in ('alerts', 'budget-check'):
        alerts = analyzer.get_pending_budget_alerts()
        return '\n\n'.join(str(a.get('message') or 'Budget alert') for a in alerts) or 'No new budget alerts.'
    if lowered in ('anomalies', 'unusual', 'unusual spending'):
        return _anomalies_text(analyzer)
    full = lowered.endswith(' full')
    name = lowered[:-5] if full else lowered
    if intent == 'daily' or name in ('today', 'daily', '/today'):
        return _today(analyzer, state, bool(row.get('business_mode')), full)
    if name in ('week', 'weekly') or kind == 'weekly':
        return _period_report(analyzer, state, 'weekly', full)
    if name in ('month', 'monthly') or kind == 'monthly':
        return _period_report(analyzer, state, 'monthly', full)
    if intent in ('ask', 'summary') and planner.is_business_question(text):
        return planner.business_text(analyzer.get_frame(), text)
    return None


def _follow_options(state: ChatState, question: str, text: str) -> str:
    if not re.match(r'You spent KES [\d,.]+ (?!on |matching )', text):
        return ''
    period = planner.period_words(question)
    options = [
        ('By category', f'donut chart of my spending by category {period}'.strip()),
        ('Top people and places', f'top 5 places I spend on {period}'.strip()),
    ]
    offer_compare = 'compar' not in question.lower()
    if offer_compare and 'week' in period:
        options.append(('Compare with last week', 'compare this week with last week'))
    elif offer_compare and 'month' in period:
        options.append(('Compare with last month', 'compare this month with last month'))
    return '\n\n' + _offer(state, options)


def run(db, uid: str, row: Dict, text: str) -> Out:
    analyzer = analyzer_for(uid, 'pp_worker')
    state = _state(uid)
    text = text.strip()
    lowered = text.lower().strip(' ?!.')
    kept: List[str] = []
    if re.fullmatch(r'\d', lowered):
        if not 1 <= int(lowered) <= len(state.options):
            return Out(['I am not waiting for a number. Send *help* to see what you can ask.'])
        text = state.options[int(lowered) - 1]
        if not text.startswith('sort:'):
            kept = list(state.options)
    elif lowered in ('more', 'zaidi'):
        return Out([state.more or 'There is nothing more to show. Try *month* or *week* first.'])

    english = to_english(text)
    question = english or text
    if question.lower().strip(' ?!.') == 'yesterday':
        question = 'how much did I spend yesterday'
    question = planner.follow_up(state.question, question) or question
    state.more, state.options = '', []
    if len(question) < 2:
        return Out(['Please include a question, for example: how much did I spend on food?'])

    reply = _command(db, uid, row, analyzer, state, question)
    if reply is not None:
        out, answered = Out([reply]), True
    else:
        out, answered = _answer_question(db, uid, analyzer, question)
        state.question = question
        if out.replies and answered:
            options = _follow_options(state, question, out.replies[0])
            if english:
                out.replies[0] = to_swahili(out.replies[0])
            out.replies[0] += options
    if reply is not None and english:
        out.replies[0] = to_swahili(reply)
    if kept and not state.options:
        state.options = kept
    db.count_question(uid, answered)
    return out
