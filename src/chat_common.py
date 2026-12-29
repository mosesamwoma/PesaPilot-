import re
from datetime import date
from typing import Dict, Iterable, List, Optional, Tuple

from src.parse_sms import MpesaParser

MIN_QUESTION_LENGTH = 2
MAX_QUESTION_LENGTH = 500
MAX_PERIOD_DAYS = 1000
BUDGET_CATEGORIES = tuple(c for c in MpesaParser.CATEGORIES if c not in ('fuliza', 'refunds'))

_DESTRUCTIVE_SQL_RE = re.compile(
    r'\b(?:drop|truncate|alter|create|grant|revoke)\s+(?:table|database|schema|index|view|function|user|role)\b'
    r'|\bdelete\s+from\b'
    r'|\binsert\s+into\b'
    r'|\bupdate\s+\w+\s+set\b',
    re.IGNORECASE,
)

FORECAST_KEYWORDS = [
    'forecast', 'spending prediction', 'predict my spending', 'spending forecast',
    'projected spending', 'predict spending', 'future spending',
]

BUDGET_KEYWORDS = [
    'budget plan', 'budget', 'how should i budget', 'monthly plan', 'allocate my money', 'allocate income',
]

INVEST_KEYWORDS = [
    'invest', 'investment', 'where to invest', 'grow my money', 'grow savings', 'mmf',
    'money market fund', 'treasury bill', 't-bill', 'put my money',
]

ANOMALY_KEYWORDS = [
    'anomaly', 'anomalies', 'unusual spending', 'unusual transaction', 'weird transaction',
    'strange transaction', 'suspicious transaction', 'flagged transaction', 'odd spending',
    'out of pattern', 'is anything unusual',
]

BUDGET_STATUS_KEYWORDS = [
    'my budgets', 'budget status', 'how are my budgets', 'budget check',
    'check my budget', 'am i over budget', 'am i within budget', 'budget progress',
]

CHART_TRIGGER_WORDS = [
    'bar chart', 'pie chart', 'donut chart', 'doughnut chart', 'line chart', 'area chart',
    'scatter chart', 'scatter plot', 'box plot', 'boxplot', 'boxen plot', 'violin plot',
    'stacked bar', 'stacked chart',
    'pie', 'donut', 'doughnut', 'trend', 'heatmap', 'heat map',
    'histogram', 'distribution', 'variability', 'consistency', 'outlier', 'outliers',
    'violin', 'stacked', 'chart', 'graph', 'plot', 'diagram', 'visualize', 'visualise',
    'over days', 'over time', 'spending over', 'daily trend', 'weekly',
    'top merchants', 'top recipients', 'top spending',
    'what changed', 'spending changed', 'spending change', 'balance over time', 'balance trend', 'day of the month',
    'breakdown of', 'spending by', 'spending per', 'where did i spend', 'where did my money go',
    'how did i spend', 'proportion', 'percentage of my spending', 'compare my spending',
    'show me my spending', 'show my spending', 'transaction costs', 'transaction fees',
    'treemap', 'tree map', 'waffle', 'radar', 'pareto', 'waterfall', 'calendar', 'ecdf', 'kde', 'ridge plot',
    'ridgeline', 'swarm', 'strip plot', 'lollipop', 'hexbin', 'joint plot', 'pair plot', 'correlation',
    'cluster map', 'clustermap', 'moving average', 'rolling average', 'cumulative', 'cash flow', 'cashflow',
    'money in vs', 'income vs', 'overview', 'regression', 'bubble',
]

EXPLICIT_CHART_RE = re.compile(
    r'\b(?:chart|charts|graph|graphs|plot|plots|heat ?map|histogram|treemap|tree map|waffle|visuali[sz]e|'
    r'visuali[sz]ation|diagram|pie|donut|doughnut|violin|ridgeline|ridge plot|swarm|lollipop|pareto|waterfall|'
    r'sparkline|scorecard)\b',
    re.IGNORECASE,
)

HEALTH_KEYWORDS = [
    'financial health', 'health score', 'money score', 'financial fitness', 'how am i doing financially',
    'how healthy are my finances', 'how are my finances', 'money health', 'improve my finances',
    'how can i save', 'save more money', 'savings tips', 'money tips', 'financial score',
]

RECURRING_KEYWORDS = [
    'recurring', 'subscription', 'subscriptions', 'my habits', 'spending habits', 'regular payments',
    'repeat payments', 'habitual',
]

RUNWAY_KEYWORDS = [
    'runway', 'how long will my money last', 'how long will my balance last', 'days left', 'when will i run out',
    'will i run out', 'days of cover', 'how many days can i last',
]

SUMMARY_COMMAND_RE = re.compile(r'\bsummary\b')
BARE_PERIOD_RE = re.compile(
    r'^\s*(?:(?:the\s+)?(?:last|past)\s+)?(?:\d{1,4}\s*-?\s*(?:days?|weeks?|months?)|all[\s-]?time)\s*[?.!]*\s*$'
)
DAILY_COMMAND_RE = re.compile(
    r"^\s*(?:(?:my|the|give me|show me)\s+)*(?:daily|today(?:'s)?)(?:\s+(?:summary|overview|report|spending))?\s*\??\s*$"
)

PERIOD_REPORT_COMMAND_RE = re.compile(
    r"^\s*(?:(?:my|the|give me|show me|send me)\s+)*(?:last\s+)?"
    r"(?P<kind>weekly|monthly)(?:\s+(?:summary|report|overview|recap))\s*\??\s*$"
)


SET_BUDGET_PATTERN = re.compile(
    r'(?:'
    r'(?:set\s+)?budget(?:\s+limit)?\s+(?:for\s+)?(?P<category>[a-zA-Z ]+?)\s+'
    r'(?:to\s+|of\s+|at\s+)?(?:kes\s*)?(?P<amount>\d[\d,]*(?:\.\d+)?)'
    r'|'
    r'set\s+(?P<category2>[a-zA-Z ]+?)\s+budget\s*'
    r'(?:to\s+|of\s+|at\s+)?(?:kes\s*)?(?P<amount2>\d[\d,]*(?:\.\d+)?)'
    r')\s*(?:(?:per|a|an|each|every|/)\s*)?(?P<period>weekly|monthly|week|month)?\b',
    re.IGNORECASE,
)
_HAS_DIGIT = re.compile(r'\d')

CATEGORIZE_RE = re.compile(
    r"^\s*(?:please\s+)?(?:re-?categori[sz]e|categori[sz]e|tag|label|mark)\s+(?P<target>.+?)\s+"
    r"(?:as|to|into|under)\s+(?:the\s+)?(?P<category>[a-z][a-z ]{1,40}?)(?:\s+category)?\s*[.!]?\s*$",
    re.IGNORECASE,
)
UNCATEGORIZE_RE = re.compile(
    r"^\s*(?:un-?categori[sz]e|(?:reset|clear|remove|undo)\s+(?:the\s+)?categor(?:y|ies|ize|ise)(?:\s+(?:for|of))?)\s+"
    r"(?P<target>.+?)\s*[.!]?\s*$",
    re.IGNORECASE,
)
CATEGORY_RULES_RE = re.compile(
    r"^\s*(?:(?:show|list|view)\s+)?(?:my\s+)?categor(?:y|ies)\s+rules?\s*\??\s*$", re.IGNORECASE,
)


def parse_category_command(text: str) -> Optional[Dict[str, str]]:
    raw = (text or '').strip()[:300]
    match = CATEGORIZE_RE.match(raw)
    if match and not raw.lower().startswith(('set budget', 'mark all', 'mark as')):
        return {'action': 'set', 'target': match.group('target').strip(), 'category': match.group('category').strip()}
    match = UNCATEGORIZE_RE.match(raw)
    if match:
        return {'action': 'reset', 'target': match.group('target').strip()}
    if CATEGORY_RULES_RE.match(raw):
        return {'action': 'list'}
    return None

CATEGORY_SYNONYMS: Dict[str, List[str]] = {
    'food': ['food', 'groceries', 'grocery', 'eating', 'restaurant', 'eats', 'lunch', 'dinner', 'kibanda', 'mama mboga'],
    'transport': ['transport', 'fare', 'matatu', 'uber', 'bolt', 'taxi', 'fuel', 'petrol', 'boda'],
    'utilities': ['utilities', 'utility', 'kplc', 'electricity', 'power', 'water bill', 'wifi', 'internet', 'airtime', 'data', 'bundles'],
    'banking': ['banking', 'bank charges', 'bank charge', 'withdrawal', 'withdraw', 'deposit', 'transaction charges'],
    'shopping': ['shopping', 'shop', 'clothes', 'clothing', 'retail'],
    'health': ['health', 'medical', 'hospital', 'clinic', 'pharmacy', 'medicine', 'nhif', 'sha'],
    'education': ['education', 'school fees', 'fees', 'tuition', 'school'],
    'entertainment': ['entertainment', 'movies', 'netflix', 'showmax', 'fun', 'leisure', 'games', 'bets', 'bet', 'betting', 'gambling', 'sportpesa', 'betika'],
    'savings': ['savings', 'saving', 'sacco', 'mmf', 'chama'],
    'business': ['business', 'stock', 'supplies', 'wholesale'],
    'grooming': ['grooming', 'salon', 'barber', 'haircut', 'beauty'],
    'housing': ['housing', 'rent', 'landlord'],
    'merchants': ['merchants', 'merchant', 'till', 'tills', 'buy goods', 'lipa na mpesa'],
    'personal': ['personal', 'family', 'friends', 'people', 'send money', 'p2p'],
    'other': ['other', 'miscellaneous', 'misc'],
}

HELP_SECTIONS = """🤖 **PesaPilot- v1.0 beta - Your AI Financial Assistant**

**CHARTS** (describe what you want, in your own words; I pick the best chart if you don't name one):
  • "Pie chart of my spending by category last month"
  • "Treemap / waffle / donut / radar / pareto of my spending"
  • "Line chart of daily spending" · "7-day moving average" · "Cumulative money in vs out"
  • "Money in vs money out by month" · "Where did my income go" (waterfall)
  • "Calendar heatmap of my spending" · "Heatmap by hour and weekday"
  • "Violin / box / strip / swarm / ridge / ECDF / KDE / histogram of my payment sizes"
  • "Scatter / bubble / regression / hexbin / joint / pair plot", "Correlation between categories"
  • "Overview" (one image with six charts) · "Forecast my spending next 14 days"
  • Any period: "last month", "in August", "Q1", "last 90 days", "2025", exact dates, "all time"

**FEES AND FREE TRANSACTIONS**:
  • "How much have I paid in fees?" · "Which transactions were free?" · "What did withdrawals cost me?"
  • "Fees this month" · "Most expensive fee" · "How many free transactions this week?"

**FULIZA AND REVERSALS**:
  • "Did I use Fuliza?" · "How much Fuliza do I owe?" · "What did Fuliza cost me?"
  • "Any reversals?" → payments reversed and credited back (kept out of income and spending)
  • "Which month did I spend the most?" · "Who sends me the most money?" · "Paid vs received"

**FIX A CATEGORY**:
  • "Categorize Adan as food" → every payment to Adan moves to food (charts, budgets and answers all update)
  • "Categorize Mama Mboga as groceries" or invent your own, like "categorize Kamau as church"
  • "Uncategorize Adan" → back to the automatic category · "Category rules" → everything you have fixed

**SMART INSIGHTS**:
  • "Financial health score" → score out of 100 with tips and a scorecard chart
  • "Recurring payments" / "my habits" → subscriptions and daily habits detected from your history
  • "How long will my money last?" → cash runway from your recent spending

**QUESTIONS** (ask naturally):
  • "What did I spend on food?"
  • "Top 5 expenses?"
  • "How much to Safaricom?"

**ADVICE**:
  • "Give me a budget plan" → Personalized KES budget split
  • "What should I invest in?" → Sacco / MMF / T-Bill guidance

**REPORTS**:
  • "Summary" → Last 30 days
  • "Daily summary" / "Today" → Today's overview
  • "Weekly summary" → Last full week (Mon-Sun) vs the week before
  • "Monthly summary" → Last full calendar month vs the month before
  • "90 days" / "All time" → Extended periods
{account}
**FORECASTING**:
  • "Forecast" / "Forecast 7 days" / "Forecast 30 days"
  • Backtested on your own history, with a likely range and honest confidence

**ANOMALY DETECTION**:
  • "Anomalies" / "Unusual spending" → flagged transactions with the reason for each
  • Learns YOUR normal pattern per recipient and category, and spots possible duplicate payments
{anomaly_page}
**BUDGET GOALS**:
  • "Set budget food 5000" → Monthly food budget of KES 5,000
  • "Set budget transport 3000 weekly" → Weekly transport budget
  • "My budgets" / "Budget status" → Current spend vs each limit
{budget_tail}
Just ask naturally! Charts & analysis are smart."""


def help_text(dashboard: bool = False) -> str:
    if dashboard:
        return HELP_SECTIONS.format(
            account="",
            anomaly_page="  • Also browsable on the Anomalies page in the sidebar\n",
            budget_tail="  • Manage budgets anytime on the Budgets page in the sidebar\n",
        )
    return HELP_SECTIONS.format(
        account=(
            "\n**YOUR PHONE AND ACCOUNT**:\n"
            "  • The PesaPilot- app sends new M-Pesa messages by itself, nothing to paste or upload\n"
            "  • \"Dashboard\" → private account link to paste into the PesaPilot- app\n"
            "  • \"Daily on/off\" (every evening) · \"Weekly on/off\" · \"Monthly on/off\" → automatic summaries\n"
            "  • \"Link\" → code to connect the PesaPilot- app · \"Devices\" → linked phones · \"Unlink\" → remove a phone\n"
            "  • \"Pin\" → how to change your PIN · \"Delete\" → erase your account and data\n"
            "  • \"Clear\" → delete my recent replies and lock this chat\n"
            "  • \"Private on/off\" → hide amounts in automatic messages · \"Reminders on/off\" · \"Voice on/off\" → voice notes\n"
            "\n**PLANNING**:\n"
            "  • \"Can I spend 2000 today?\" → checks your balance and regular payments\n"
            "  • \"Save 10000 by June\" · \"Goal\" · \"Goal off\" → savings goal\n"
            "  • \"Cash food\" → say what your last withdrawal was for · \"Sort\" → fix your categories one by one\n"
            "  • \"Sales today\" · \"Best customers\" · \"Business on\" → for shops and tills\n"
        ),
        anomaly_page="",
        budget_tail="  • I'll proactively ping you here if you get close to or go over\n",
    )


SHORT_HELP = """**PesaPilot-** answers questions about your M-Pesa. Ask in English or Swahili:

- "How much did I spend this week?" / "Nimetumia pesa ngapi wiki hii?"
- "Can I spend 2000 today?"
- "How much have I sent Kelvin?"
- *month*, *week* or *today* for a summary
- *charts* to pick a picture
- *sort* to fix your categories
- "Save 10000 by June" to set a goal
- *clear* to delete my replies and lock this chat

Send *all* for every command."""


def _short_change(current: float, previous: float, previous_name: str) -> str:
    if previous <= 0:
        return ''
    pct = (current - previous) / previous * 100
    if abs(pct) < 0.5:
        return f', about the same as {previous_name}'
    return f', {abs(pct):.0f}% {"more" if pct > 0 else "less"} than {previous_name}'


def _share_words(share: float) -> str:
    for floor, words in ((0.95, 'Almost all of it'), (0.66, 'Over two thirds'), (0.5, 'Over half'), (0.333, 'Over a third'), (0.25, 'Over a quarter')):
        if share >= floor:
            return words
    return ''


def period_headline_text(report: Dict, kind: str) -> str:
    current = (report or {}).get('current') or {}
    previous = (report or {}).get('previous') or {}
    label = _report_label(current, kind)
    monthly = kind == 'monthly'
    when = f"in {label.split(' ')[0]}" if monthly and label else 'last week'
    if not current or current.get('total_transactions', 0) == 0:
        return f'No transactions were recorded {when}.'
    earlier = _report_label(previous, kind)
    previous_name = (earlier.split(' ')[0] if earlier else 'the month before') if monthly else 'the week before'
    spent = float(current.get('total_spent') or 0)
    received = float(current.get('total_received') or 0)
    fees = float(current.get('total_fees') or 0)
    lines = [f"You spent KES {spent:,.0f} {when}{_short_change(spent, float(previous.get('total_spent') or 0), previous_name)}."]
    biggest = current.get('biggest_expense')
    if biggest and spent > 0:
        words = _share_words(float(biggest['amount']) / spent)
        lines[0] += (f" {words} was one payment to {biggest['recipient']}." if words
                     else f" The biggest was KES {float(biggest['amount']):,.0f} to {biggest['recipient']}.")
    net = received - spent - fees
    lines.append(f"KES {received:,.0f} came in, so you {'kept' if net >= 0 else 'spent'} KES {abs(net):,.0f}{'' if net >= 0 else ' more than you received'}"
                 + (f" (fees KES {fees:,.0f})." if fees >= 1 else '.'))
    categories = current.get('categories') or []
    if categories and spent > 0:
        top = categories[0]
        lines.append(f"Most went to {str(top['category']).title()} ({float(top['total_amount']) / spent * 100:.0f}%).")
    if current.get('closing_balance') is not None:
        lines.append(f"You ended with KES {float(current['closing_balance']):,.0f}.")
    over = [line for line in _period_budget_lines(report.get('budgets') or [], categories) if not line.startswith('🟢')]
    return '\n'.join(lines + over[:2])


def today_headline_text(summary: Dict) -> str:
    if not summary or summary.get('total_transactions', 0) == 0:
        return daily_summary_text(summary)
    spent, received = float(summary.get('total_spent') or 0), float(summary.get('total_received') or 0)
    fees, count = float(summary.get('total_transaction_cost') or 0), int(summary.get('debit_count') or 0)
    lines = [f"You spent KES {spent:,.0f} today over {count} payment{'' if count == 1 else 's'}." if count else 'You spent nothing today.']
    if received:
        lines.append(f'KES {received:,.0f} came in.')
    if fees >= 1:
        lines.append(f'Fees: KES {fees:,.0f}.')
    lines.append(f"Balance: KES {float(summary.get('balance') or 0):,.0f}.")
    return '\n'.join(lines)


def is_valid_question_length(question: str) -> bool:
    return MIN_QUESTION_LENGTH <= len(question or '') <= MAX_QUESTION_LENGTH


def is_safe_question(question: str) -> bool:
    return not _DESTRUCTIVE_SQL_RE.search(question or '')


def clean_response(text: str) -> str:
    jargon = ['postgresql', 'postgres', 'schema', 'database', 'query', 'sql', 'rpc']
    for word in jargon:
        text = re.sub(rf'\b{re.escape(word)}\b', '', text or '', flags=re.IGNORECASE)
    return re.sub(r' +', ' ', text).strip()


def keyword_pattern(word: str) -> re.Pattern:
    if ' ' in word:
        return re.compile(re.escape(word), re.IGNORECASE)
    return re.compile(rf'\b{re.escape(word)}\b', re.IGNORECASE)


def matches_any_keyword(text: str, keywords) -> bool:
    return any(keyword_pattern(k).search(text) for k in keywords)


def is_set_budget_command(question_lower: str) -> bool:
    return (
        question_lower.startswith('set budget')
        or question_lower.startswith('budget limit')
        or (question_lower.startswith('set ') and 'budget' in question_lower
            and bool(_HAS_DIGIT.search(question_lower)))
    )


def normalize_category(text: str, custom: Iterable[str] = ()) -> Optional[str]:
    cleaned = re.sub(r'\s+', ' ', (text or '').strip().lower())
    if not cleaned:
        return None
    if cleaned in MpesaParser.CATEGORIES:
        return cleaned
    joined = cleaned.replace(' ', '')
    if joined in set(custom):
        return joined
    for category, words in CATEGORY_SYNONYMS.items():
        if cleaned in words:
            return category
    for category, words in CATEGORY_SYNONYMS.items():
        if any(re.search(rf'\b{re.escape(w)}\b', cleaned) for w in words):
            return category
    return None


def parse_set_budget(question: str, custom: Iterable[str] = ()) -> Tuple[Optional[Dict], Optional[str]]:
    match = SET_BUDGET_PATTERN.search(question)
    if not match:
        return None, 'Couldn\'t read that. Try: "set budget food 5000" or "set budget transport 3000 weekly"'
    raw_category = (match.group('category') or match.group('category2') or '').strip()
    custom = tuple(custom)
    category = normalize_category(raw_category, custom)
    if category is None:
        names = ', '.join(dict.fromkeys(BUDGET_CATEGORIES + custom))
        return None, (f'I don\'t know the category "{raw_category}". Pick one of: {names}. '
                      f'To make your own, move someone into it first, like "categorize Kamau as church".')
    amount = float((match.group('amount') or match.group('amount2')).replace(',', ''))
    if amount <= 0:
        return None, 'The budget limit must be greater than 0.'
    period = 'weekly' if (match.group('period') or '').lower().startswith('week') else 'monthly'
    return {'category': category, 'amount': amount, 'period': period}, None


def parse_days_from_question(question_lower: str, default: Optional[int] = 30) -> Optional[int]:
    q = question_lower or ''
    if re.search(r'all[\s-]?time|\bever\b|full history|since the beginning|overall', q):
        return None
    m = re.search(r'(\d{1,4})\s*-?\s*days?\b', q)
    if m:
        return max(1, min(int(m.group(1)), MAX_PERIOD_DAYS))
    m = re.search(r'(\d{1,3})\s*-?\s*weeks?\b', q)
    if m:
        return max(1, min(int(m.group(1)) * 7, MAX_PERIOD_DAYS))
    m = re.search(r'(\d{1,2})\s*-?\s*months?\b', q)
    if m:
        return max(1, min(int(m.group(1)) * 30, MAX_PERIOD_DAYS))
    m = re.search(r'(?:last|past)\s+(\d{1,4})\b', q)
    if m:
        return max(1, min(int(m.group(1)), MAX_PERIOD_DAYS))
    if re.search(r'two weeks|fortnight', q):
        return 14
    if 'year' in q:
        return 365
    if 'quarter' in q:
        return 90
    if 'month' in q:
        return 30
    if re.search(r'\bweek\b', q):
        return 7
    return default


def parse_forecast_horizon(question_lower: str, default: int = 7) -> int:
    match = re.search(r'\b(\d{1,2})\s*-?\s*days?\b', question_lower)
    if match:
        return max(1, min(60, int(match.group(1))))
    if 'month' in question_lower or re.search(r'\b30\b', question_lower):
        return 30
    if 'fortnight' in question_lower or 'two weeks' in question_lower:
        return 14
    if 'week' in question_lower or re.search(r'\b7\b', question_lower):
        return 7
    return default


def period_label(days: Optional[int]) -> str:
    return 'All-Time' if days is None else f'{days}-Day'


def daily_summary_text(summary: Dict, manual_sms_hint: bool = True) -> str:
    if not summary or summary.get('total_transactions', 0) == 0:
        hint = (
            "If you expected some, open the PesaPilot- app so it can catch up."
            if manual_sms_hint else "Export a fresh CSV from the PesaPilot- app and copy it into data/raw."
        )
        return f"No transactions recorded today.\n\n{hint}"

    spent = summary.get('total_spent', 0)
    received = summary.get('total_received', 0)
    balance = summary.get('balance', 0)
    transactions = summary.get('total_transactions', 0)
    debit_count = summary.get('debit_count', 0)
    fees = summary.get('total_transaction_cost', 0)

    return f"""**Today's Financial Summary**

Total Transactions: {transactions}
Total Spent: KES {spent:,.0f}
Total Received: KES {received:,.0f}
Net Flow: KES {received - spent:,.0f}
M-Pesa Fees: KES {fees:,.0f}
Current Balance: KES {balance:,.0f}

**Insights:**
- Average per payment: KES {spent / max(debit_count, 1):,.0f}
- Spending velocity: {'High' if spent > 5000 else 'Moderate' if spent > 1000 else 'Low'}
"""


def range_summary_text(summary: Dict, days: Optional[int]) -> str:
    if not summary or summary.get('total_transactions', 0) == 0:
        return "No transactions in this period. Start tracking now!"

    spent = summary.get('total_spent', 0)
    received = summary.get('total_received', 0)
    balance = summary.get('balance', 0)
    transactions = summary.get('total_transactions', 0)
    debit_count = summary.get('debit_count', 0)
    fees = summary.get('total_transaction_cost', 0)
    span = days if days is not None else max(int(summary.get('span_days') or 1), 1)
    position = (
        'Deficit (spent more than received)' if spent > received
        else 'Surplus (received more than spent)'
    )

    return f"""**{period_label(days)} Financial Summary**

Transactions: {transactions}
Total Spent: KES {spent:,.0f}
Total Received: KES {received:,.0f}
Net: KES {received - spent:,.0f}
M-Pesa Fees: KES {fees:,.0f}
Balance: KES {balance:,.0f}

**Analytics:**
- Daily Average: KES {spent / span:,.0f}
- Per Payment: KES {spent / max(debit_count, 1):,.0f}
- Net Position: {position}"""


def budget_status_text(rows: List[Dict], dashboard: bool = False) -> str:
    if not rows:
        tail = ' to create one, or use the Budgets page.' if dashboard else ' to create one.'
        return f'No budgets set yet. Try: "set budget food 5000"{tail}'
    lines = ["**Your Budgets**\n"]
    for row in rows:
        limit = float(row.get('limit_amount') or 0)
        spent = float(row.get('spent_this_period') or 0)
        pct = (spent / limit * 100) if limit else 0
        threshold = float(row.get('alert_threshold_pct') or 80)
        icon = "🔴" if pct >= 100 else "🟡" if pct >= threshold else "🟢"
        lines.append(
            f"{icon} {str(row.get('category', '')).title()} ({row.get('period', 'monthly')}): "
            f"KES {spent:,.0f} / {limit:,.0f} ({pct:.0f}%)"
        )
    return "\n".join(lines)


def forecast_header(forecast_data: Dict, horizon: int) -> str:
    trend = forecast_data.get('trend', 'Stable')
    risk = forecast_data.get('risk_level', 'Low')
    confidence = forecast_data.get('confidence')
    trend_icon = {'Increasing': '📈', 'Decreasing': '📉', 'Stable': '➡️'}.get(trend, '')
    risk_icon = {'Low': '🟢', 'Moderate': '🟡', 'High': '🔴'}.get(risk, '')
    lines = [
        f"**{horizon}-Day Spending Forecast**",
        "",
        f"Predicted Spend: KES {forecast_data.get('total_predicted', 0):,.0f}",
    ]
    low, high = forecast_data.get('total_lower'), forecast_data.get('total_upper')
    if low is not None and high is not None:
        lines.append(f"Likely Range: KES {low:,.0f} to {high:,.0f}")
    lines += [
        f"Avg per Day: KES {forecast_data.get('avg_predicted_daily', 0):,.0f} "
        f"(recent pace KES {forecast_data.get('recent_avg_daily', 0):,.0f})",
        f"{trend_icon} Trend: {trend} vs your recent pace",
        f"{risk_icon} Risk Level: {risk}",
    ]
    if confidence:
        backtest = (forecast_data.get('backtest') or {}).get('error_pct_7d')
        note = f" (tested on your past weeks, 7-day forecasts were off by {backtest:.0f}% on average)" if backtest is not None else ''
        lines.append(f"Confidence: {confidence}{note}")
    return "\n".join(lines) + "\n"


def period_report_kind(question_lower: str) -> Optional[str]:
    match = PERIOD_REPORT_COMMAND_RE.match(question_lower or '')
    return match.group('kind') if match else None


def detect_intent(question: str) -> Tuple[str, Optional[str]]:
    q = (question or '').lower().strip()
    if is_set_budget_command(q):
        return 'set_budget', None
    if parse_category_command(q):
        return 'categorize', None
    if matches_any_keyword(q, BUDGET_STATUS_KEYWORDS):
        return 'budget_status', None
    if matches_any_keyword(q, ANOMALY_KEYWORDS):
        return 'anomalies', None
    if q.strip('?!. ') in ('help', 'commands', 'menu') or 'what can you do' in q:
        return 'help', None
    from src import local_qa
    if local_qa.is_smalltalk(q):
        return 'smalltalk', None
    if DAILY_COMMAND_RE.match(q):
        return 'daily', None
    kind = period_report_kind(q)
    if kind:
        return 'period', kind
    if EXPLICIT_CHART_RE.search(q):
        return 'chart', None
    if matches_any_keyword(q, HEALTH_KEYWORDS):
        return 'health', None
    if matches_any_keyword(q, RECURRING_KEYWORDS):
        return 'recurring', None
    if matches_any_keyword(q, RUNWAY_KEYWORDS):
        return 'runway', None
    if matches_any_keyword(q, BUDGET_KEYWORDS):
        return 'budget_plan', None
    if matches_any_keyword(q, INVEST_KEYWORDS):
        return 'invest', None
    if matches_any_keyword(q, FORECAST_KEYWORDS):
        return 'forecast', None
    if matches_any_keyword(q, CHART_TRIGGER_WORDS):
        return 'chart', None
    if SUMMARY_COMMAND_RE.search(q) and len(q.split()) <= 6:
        return 'summary', None
    if BARE_PERIOD_RE.match(q):
        return 'summary', None
    return 'ask', None


def _report_label(report: Dict, kind: str) -> str:
    try:
        start = date.fromisoformat(report['start'])
        end = date.fromisoformat(report['end'])
    except (KeyError, TypeError, ValueError):
        return ''
    if kind == 'weekly':
        return f"{start.strftime('%a %d %b')} - {end.strftime('%a %d %b')}"
    return start.strftime('%B %Y')


def _change_line(label: str, current: float, previous: float, previous_name: str) -> str:
    if current <= 0 and previous <= 0:
        return f"{label}: none in either period"
    if previous <= 0:
        return f"{label}: KES {current:,.0f} (nothing recorded {previous_name})"
    diff = current - previous
    pct = diff / previous * 100
    if abs(pct) < 0.5:
        return f"{label}: about the same as {previous_name} (KES {current:,.0f})"
    direction = 'up' if diff > 0 else 'down'
    amount = 'more' if diff > 0 else 'less'
    return f"{label}: {direction} {abs(pct):.0f}% (KES {abs(diff):,.0f} {amount} than {previous_name})"


def period_summary_text(report: Dict, kind: str) -> str:
    title = 'Weekly' if kind == 'weekly' else 'Monthly'
    previous_name = 'the week before' if kind == 'weekly' else 'the month before'
    unit = 'week' if kind == 'weekly' else 'month'

    current = (report or {}).get('current') or {}
    previous = (report or {}).get('previous') or {}
    label = _report_label(current, kind)
    heading = f"**{title} Summary**" + (f" ({label})" if label else "")

    if not current or current.get('total_transactions', 0) == 0:
        return f"{heading}\n\nNo transactions were recorded for this {unit}."

    spent = float(current.get('total_spent') or 0)
    received = float(current.get('total_received') or 0)
    fees = float(current.get('total_fees') or 0)
    debit_count = int(current.get('debit_count') or 0)
    days = max(int(current.get('days') or 1), 1)
    net = received - spent

    lines = [
        heading,
        "",
        f"Transactions: {int(current.get('total_transactions') or 0)}",
        f"Total Spent: KES {spent:,.0f}",
        f"Total Received: KES {received:,.0f}",
        f"Net Flow: KES {net:,.0f}",
        f"M-Pesa Fees: KES {fees:,.0f}",
    ]
    if current.get('closing_balance') is not None:
        lines.append(f"Closing Balance: KES {float(current['closing_balance']):,.0f}")

    lines += [
        "",
        f"**Compared with {previous_name}:**",
        f"- {_change_line('Spending', spent, float(previous.get('total_spent') or 0), previous_name)}",
        f"- {_change_line('Income', received, float(previous.get('total_received') or 0), previous_name)}",
        "",
        "**Highlights:**",
        f"- Per day: KES {spent / days:,.0f}",
        f"- Per payment: KES {spent / max(debit_count, 1):,.0f}",
    ]

    busiest = current.get('busiest_day')
    if busiest:
        try:
            busiest_label = date.fromisoformat(busiest['date']).strftime('%a %d %b')
        except (KeyError, TypeError, ValueError):
            busiest_label = ''
        if busiest_label:
            lines.append(f"- Busiest day: {busiest_label} (KES {float(busiest['total_spent']):,.0f})")

    biggest = current.get('biggest_expense')
    if biggest:
        lines.append(f"- Biggest expense: KES {float(biggest['amount']):,.0f} to {biggest['recipient']}")

    categories = current.get('categories') or []
    if categories and spent > 0:
        lines += ["", "**Top categories:**"]
        for index, row in enumerate(categories[:5], start=1):
            share = float(row['total_amount']) / spent * 100
            lines.append(
                f"{index}. {str(row['category']).title()} - KES {float(row['total_amount']):,.0f} ({share:.0f}%)"
            )

    merchants = current.get('merchants') or []
    if merchants:
        lines += ["", "**Top recipients:**"]
        for index, row in enumerate(merchants[:5], start=1):
            lines.append(
                f"{index}. {row['recipient']} - KES {float(row['total_amount']):,.0f} "
                f"({int(row['transactions'])}x)"
            )

    budget_lines = _period_budget_lines(report.get('budgets') or [], categories)
    if budget_lines:
        lines += ["", f"**Budgets ({unit}ly):**"]
        lines += budget_lines

    return "\n".join(lines)


def _period_budget_lines(budgets: List[Dict], categories: List[Dict]) -> List[str]:
    spent_by_category = {str(row['category']).lower(): float(row['total_amount']) for row in categories}
    rows = []
    for budget in budgets:
        try:
            limit = float(budget.get('limit_amount') or 0)
        except (TypeError, ValueError):
            continue
        if limit <= 0:
            continue
        category = str(budget.get('category') or '').lower()
        spent = spent_by_category.get(category, 0.0)
        threshold = float(budget.get('alert_threshold_pct') or 80)
        pct = spent / limit * 100
        icon = "🔴" if pct >= 100 else "🟡" if pct >= threshold else "🟢"
        rows.append((pct, f"{icon} {category.title()}: KES {spent:,.0f} / {limit:,.0f} ({pct:.0f}%)"))
    rows.sort(key=lambda item: item[0], reverse=True)
    return [line for _, line in rows[:8]]
