import calendar
import re
from datetime import date, timedelta
from typing import Dict, List, Optional

import pandas as pd

from src.frames import DAY_ORDER, newest_balance
from src.insights import detect_recurring, runway
from src.nlp_dates import MONTH_NUMBERS, Period, resolve_period
from src.timeutil import today_nairobi

BILL_WINDOW_DAYS = 7
REMINDER_DAYS = 2
STALE_DAYS = 2
_NUMBER = r'(?:kes|ksh|sh|kshs)?\.?\s*(\d[\d,]*(?:\.\d+)?)\s*(k|m)?\b'
_AFFORD_RE = re.compile(r'\b(?:can|could|may|should)\s+i\s+(?:still\s+)?(?:afford|spend|use|buy|pay|send|withdraw)\b|\bafford\b')
_AMOUNT_RE = re.compile(_NUMBER)
_GOAL_SET_RE = re.compile(r'^(?:i\s+want\s+to\s+|help\s+me\s+(?:to\s+)?|goal\s*:?\s*)?save\s+(?:up\s+)?' + _NUMBER + r'\s+(?:by|before|until|in|within)\s+(.+)$')
_GOAL_SHOW_RE = re.compile(r'^(?:(?:my|show|check)\s+)*(?:savings?\s+)?goals?(?:\s+progress)?$|^how\s+is\s+my\s+(?:savings?\s+)?goal(?:\s+doing)?$')
_GOAL_STOP_RE = re.compile(r'^(?:(?:delete|remove|cancel|stop|clear)\s+(?:my\s+)?(?:savings?\s+)?goal|goal\s+off)$')
_IN_SPAN_RE = re.compile(r'^(\d{1,3})\s*(day|week|month|year)s?$')
_BY_MONTH_RE = re.compile(r'^(?:the\s+end\s+of\s+|end\s+of\s+)?(?:(\d{1,2})(?:st|nd|rd|th)?\s+)?([a-z]+)(?:\s+(\d{1,2})(?:st|nd|rd|th)?)?(?:,?\s+(20\d{2}))?$')
_BUSINESS_RE = re.compile(r'\bsales\b|\bbest\s+customers?\b|\btop\s+customers?\b|\bslow(?:est)?\s+days?\b|^(?:my\s+)?business$')


def kes(value: float) -> str:
    return f'KES {float(value):,.0f}'


def _amount(match: re.Match) -> float:
    return float(match.group(1).replace(',', '')) * {'k': 1_000, 'm': 1_000_000}.get(match.group(2) or '', 1)


def _clean(text: str) -> str:
    return re.sub(r'\s+', ' ', (text or '').lower()).strip(' ?!.')


def _data_end(frame: pd.DataFrame) -> date:
    return pd.Timestamp(frame['date'].max()).date()


def is_afford_question(text: str) -> bool:
    return bool(_AFFORD_RE.search(_clean(text)))


def upcoming_bills(frame: pd.DataFrame, today: date, days: int) -> List[Dict]:
    end = today + timedelta(days=days)
    bills = []
    for item in detect_recurring(frame, today):
        due = date.fromisoformat(item['next_expected'])
        if item['kind'] == 'subscription' and today <= due <= end:
            bills.append(dict(item, due=due))
    return sorted(bills, key=lambda item: item['due'])


def afford_text(frame: pd.DataFrame, question: str, today: Optional[date] = None) -> str:
    today = today or today_nairobi()
    match = _AMOUNT_RE.search(_clean(question))
    if not match:
        return 'Tell me the amount too, for example: can I spend 2000 today?'
    amount = _amount(match)
    if amount <= 0:
        return 'Tell me an amount above zero, for example: can I spend 2000 today?'
    newest = newest_balance(frame)
    if newest is None:
        return 'I do not know your balance yet, so I cannot tell.'
    stamp, balance = newest
    bills = upcoming_bills(frame, today, BILL_WINDOW_DAYS)
    due = sum(item['median_amount'] for item in bills)
    daily = float(runway(frame, min(today, _data_end(frame)))['avg_daily_spend'] or 0)
    left = balance - amount
    spare = left - due
    lines = []
    if left < 0:
        lines.append(f'No. Your balance is {kes(balance)}, so you are {kes(-left)} short.')
    elif bills and spare < 0:
        lines.append(f'Better not. It would leave {kes(left)}, and you have about {kes(due)} of regular payments coming up.')
    elif daily > 0 and spare / daily < 3:
        lines.append(f'You can, but it is tight. You would have {kes(spare)} to spare, about {max(spare / daily, 0):.0f} days of your usual spending.')
    elif daily > 0:
        lines.append(f'Yes. You would have {kes(spare)} to spare, about {spare / daily:.0f} days of your usual spending.')
    else:
        lines.append(f'Yes. You would have {kes(spare)} left.')
    for item in bills[:3]:
        lines.append(f"Coming up: {item['recipient']}, about {kes(item['median_amount'])} around {item['due']:%d %b}.")
    if daily > 0:
        lines.append(f'You usually spend about {kes(daily)} a day.')
    if (today - stamp.date()).days >= STALE_DAYS:
        lines.append(f'This uses your balance from {stamp:%d %b}. Open the PesaPilot- app so I can use the latest one.')
    return '\n'.join(lines)


def reminders_due(frame: pd.DataFrame, today: Optional[date] = None) -> List[Dict]:
    today = today or today_nairobi()
    if frame is None or frame.empty or (today - _data_end(frame)).days > STALE_DAYS:
        return []
    return upcoming_bills(frame, today, REMINDER_DAYS)


def reminder_text(frame: pd.DataFrame, bill: Dict, today: Optional[date] = None) -> str:
    today = today or today_nairobi()
    away = (bill['due'] - today).days
    when = 'today' if away <= 0 else 'tomorrow' if away == 1 else f'around {bill["due"]:%A}'
    text = f"Reminder: {bill['recipient']} is usually about {kes(bill['median_amount'])} and is likely due {when}."
    newest = newest_balance(frame)
    if newest:
        gap = bill['median_amount'] - newest[1]
        text += f' Your balance is {kes(newest[1])}'
        text += f', so you are about {kes(gap)} short.' if gap > 0 else ', so you are covered.'
    return text + '\nSend "reminders off" to stop these.'


def _due_date(text: str, today: date) -> Optional[date]:
    span = _IN_SPAN_RE.match(text)
    if span:
        return today + timedelta(days=int(span.group(1)) * {'day': 1, 'week': 7, 'month': 30, 'year': 365}[span.group(2)])
    if text in ('end of year', 'the end of the year', 'end of the year', 'year end'):
        return date(today.year, 12, 31)
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    match = _BY_MONTH_RE.match(text)
    month = MONTH_NUMBERS.get(match.group(2)) if match else None
    if not month:
        return None
    day = int(match.group(1) or match.group(3) or 0)
    year = int(match.group(4) or today.year)
    for candidate in ((year,) if match.group(4) else (year, year + 1)):
        last = calendar.monthrange(candidate, month)[1]
        if day > last:
            return None
        due = date(candidate, month, day or last)
        if due > today:
            return due
    return None


def parse_goal(text: str, today: Optional[date] = None) -> Optional[Dict]:
    today = today or today_nairobi()
    q = _clean(text)
    if _GOAL_STOP_RE.match(q):
        return {'action': 'stop'}
    if _GOAL_SHOW_RE.match(q):
        return {'action': 'show'}
    match = _GOAL_SET_RE.match(q)
    if not match:
        return None
    due = _due_date(match.group(3).strip(), today)
    amount = _amount(match)
    if due is None or due <= today or (due - today).days > 3660 or not 0 < amount <= 1_000_000_000:
        return {'action': 'invalid'}
    return {'action': 'set', 'amount': amount, 'due': due}


def saved_since(frame: pd.DataFrame, start: date) -> float:
    if frame is None or frame.empty:
        return 0.0
    since = frame[frame['date'] >= pd.Timestamp(start)]
    paid = since.loc[since['is_spend'] & (since['merchant_category'] == 'savings'), 'amount'].sum()
    moved_in = since.loc[since['type'] == 'savings_out', 'amount'].sum()
    moved_out = since.loc[since['type'] == 'savings_in', 'amount'].sum()
    return float(paid + moved_in - moved_out)


def goal_text(frame: pd.DataFrame, goal: Dict, today: Optional[date] = None) -> str:
    today = today or today_nairobi()
    amount, due = float(goal['amount']), date.fromisoformat(str(goal['due_on']))
    started = date.fromisoformat(str(goal['started_on']))
    saved = max(saved_since(frame, started), 0.0)
    head = f'Goal: {kes(amount)} by {due:%d %b %Y}. Saved so far: {kes(saved)} ({saved / amount * 100:.0f}%).'
    if saved >= amount:
        return head + '\nYou made it. Well done!'
    if today > due:
        return head + f'\nThe date has passed with {kes(amount - saved)} to go. Set a new one, like "save 10000 by June".'
    weeks = max((due - today).days / 7, 1)
    lines = [head, f'Put aside about {kes((amount - saved) / weeks)} a week to get there.']
    expected = amount * (today - started).days / max((due - started).days, 1)
    if (today - started).days >= 7:
        lines.append('You are on track.' if saved >= expected else f'You are {kes(expected - saved)} behind the plan.')
    return '\n'.join(lines)


GOAL_NOTE = ('I count money you move to M-Shwari and payments in your savings category. If you save somewhere else, '
             'tell me with: categorize <name> as savings')


def latest_withdrawals(frame: pd.DataFrame, since: Optional[date] = None) -> pd.DataFrame:
    rows = frame[(frame['type'] == 'withdrawal') & (frame['merchant_category'] == 'banking')]
    if since is not None:
        rows = rows[rows['date'] >= pd.Timestamp(since)]
    return rows.sort_values('timestamp', ascending=False)


def first_fact_text(frame: pd.DataFrame) -> str:
    spend = frame[frame['is_spend']]
    first = pd.Timestamp(frame['timestamp'].min())
    head = f'Your phone is connected. I found {len(frame):,} transactions going back to {first:%B %Y}.'
    if spend.empty:
        return head + '\nAsk me anything, like "what is my balance".'
    fees = float(spend['transaction_cost'].sum())
    small = spend[spend['amount'] < 100]
    by_name = spend.groupby('recipient_key').agg(total=('amount', 'sum'), times=('amount', 'size'), name=('recipient', 'last'))
    named = by_name[by_name.index != 'unknown'].sort_values('times', ascending=False)
    total = float(spend['amount'].sum())
    if len(small) >= 50 and len(small) / len(spend) >= 0.4:
        fact = (f'{len(small) / len(spend) * 100:.0f}% of your payments are under KES 100. They look small, '
                f'but together they come to {kes(small["amount"].sum())}.')
    elif not named.empty and named.iloc[0]['times'] >= 20:
        top = named.iloc[0]
        fact = f"You have paid {top['name']} {int(top['times'])} times, {kes(top['total'])} in all."
    elif fees >= 100:
        fact = f'You have paid {kes(fees)} in M-Pesa fees.'
    else:
        fact = f'You have spent {kes(total)} in that time.'
    return f'{head}\nDid you know? {fact}\nAsk me "where does my money go" or send "charts".'


def is_business_question(text: str) -> bool:
    q = _clean(text)
    return bool(_BUSINESS_RE.search(q)) and not re.search(r'\b(?:spen[dt]|paid|pay|sent|send)\b', q)


def sales_line(frame: pd.DataFrame, period: Period) -> str:
    sales = _sales(frame, period)
    label = period.label if period.label.startswith(('in ', 'today', 'yesterday', 'this ', 'last week')) else f'in {period.label}'
    if sales.empty:
        return f'Sales {label}: none.'
    return f'Sales {label}: {kes(sales["amount"].sum())} from {len(sales)} payment{"" if len(sales) == 1 else "s"}.'


def _sales(frame: pd.DataFrame, period: Period) -> pd.DataFrame:
    rows = frame[frame['is_income']]
    if period.date_from:
        rows = rows[rows['date'] >= pd.Timestamp(period.date_from)]
    if period.date_to:
        rows = rows[rows['date'] <= pd.Timestamp(period.date_to)]
    return rows


def _average_by_weekday(sales: pd.DataFrame, start: date, end: date) -> pd.Series:
    days = pd.date_range(start, end, freq='D')
    daily = sales.groupby('date')['amount'].sum().reindex(days, fill_value=0.0)
    return daily.groupby(daily.index.dayofweek).mean()


def business_text(frame: pd.DataFrame, question: str, today: Optional[date] = None) -> str:
    today = today or today_nairobi()
    end = min(today, _data_end(frame))
    period = resolve_period(_clean(question), today)
    if period is None:
        period = Period(end - timedelta(days=29), end, 'in the last 30 days' if end == today else f'in the 30 days to {end:%d %b}')
    sales = _sales(frame, period)
    if sales.empty:
        return f'No money came in for {period.label}. I count money received on M-Pesa as sales.'
    start = period.date_from or pd.Timestamp(sales['date'].min()).date()
    stop = min(period.date_to or end, end)
    days = max((stop - start).days + 1, 1)
    lines = [sales_line(frame, period), f'That is about {kes(sales["amount"].sum() / days)} a day.']
    if period.date_from:
        shift = timedelta(days=max(days, 7) if period.label == 'this week' else days)
        before = Period(start - shift, stop - shift, 'before')
        previous = float(_sales(frame, before)['amount'].sum())
        if previous > 0:
            change = (float(sales['amount'].sum()) - previous) / previous * 100
            lines.append(f'{abs(change):.0f}% {"more" if change >= 0 else "less"} than {"the same days last week" if period.label == "this week" else f"the {days} days before" if days > 1 else "the day before"}.')
    people = sales.groupby('recipient_key').agg(total=('amount', 'sum'), times=('amount', 'size'), name=('recipient', 'last'))
    best = people.sort_values('total', ascending=False).head(3)
    lines.append('Best customers: ' + ', '.join(f"{row['name']} {kes(row['total'])} ({int(row['times'])}x)" for _, row in best.iterrows()) + '.')
    if days >= 21:
        average = _average_by_weekday(sales, start, stop)
        slow, busy = int(average.idxmin()), int(average.idxmax())
        lines.append(f'Slowest day: {DAY_ORDER[slow]} (about {kes(average[slow])}). Busiest: {DAY_ORDER[busy]} (about {kes(average[busy])}).')
    return '\n'.join(lines)


_PERIOD_WORDS_RE = re.compile(
    r'\b(?:in|on|for|during|over)?\s*(?:the\s+)?(?:'
    r'(?:last|past|previous|this|current)\s+(?:\d{1,4}\s+)?(?:days?|weeks?|months?|years?|quarter|weekend|fortnight|monday|tuesday|wednesday|thursday|friday|saturday|sunday)'
    r'|today|yesterday|all[\s-]?time|q[1-4](?:\s+20\d{2})?'
    r'|(?:' + '|'.join(sorted(MONTH_NUMBERS, key=len, reverse=True)) + r')(?:\s+20\d{2})?|20\d{2}|\d{1,4}\s+(?:days?|weeks?|months?))\b'
)
_FOLLOW_RE = re.compile(r'^(?:and|what about|how about|and what about|and how about)\s+(?:for\s+|in\s+|on\s+|to\s+)?(.+)$')
_OBJECT_RE = re.compile(r'\b(on|to|from)\s+(?!me\b)[a-z][a-z&\' ]*')


def period_words(question: str) -> str:
    match = _PERIOD_WORDS_RE.search(_clean(question))
    return match.group(0).strip() if match else ''


def follow_up(previous: str, text: str, today: Optional[date] = None) -> Optional[str]:
    q = _clean(text)
    match = _FOLLOW_RE.match(q)
    if not match or not previous:
        return None
    rest = match.group(1).strip()
    base = _clean(previous)
    if resolve_period(rest, today or today_nairobi()) is not None:
        return re.sub(r'\s+', ' ', _PERIOD_WORDS_RE.sub(' ', base)).strip() + ' ' + rest
    if len(rest.split()) > 3:
        return None
    period = _PERIOD_WORDS_RE.search(base)
    bare = re.sub(r'\s+', ' ', _PERIOD_WORDS_RE.sub(' ', base)).strip()
    linked = _OBJECT_RE.search(bare)
    if linked:
        bare = bare[:linked.start()] + f'{linked.group(1)} {rest}'
    elif re.search(r'\b(?:spend|spent|sent|send|paid|pay)\b', bare):
        bare = f'{bare} on {rest}'
    else:
        return None
    return f'{bare} {period.group(0).strip()}' if period else bare
