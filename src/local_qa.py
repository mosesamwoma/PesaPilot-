import difflib
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd

from src import fuliza as fuliza_tools, savings as savings_tools
from src.frames import newest_balance
from src.chat_common import CATEGORY_SYNONYMS
from src.nlp_dates import Period, resolve_period, when_phrase
from src.timeutil import now_nairobi, today_nairobi


@dataclass
class QAResult:
    text: str
    intent: str


_VOCAB = [
    'transaction', 'transactions', 'payment', 'payments', 'transfer', 'transfers', 'spending', 'spent', 'expense',
    'expenses', 'received', 'receive', 'income', 'balance', 'biggest', 'largest', 'smallest', 'highest', 'lowest',
    'recent', 'latest', 'average', 'total', 'category', 'categories', 'recipient', 'recipients', 'merchant',
    'merchants', 'yesterday', 'month', 'week', 'today', 'fees', 'charges', 'withdrawal', 'withdrawals', 'airtime',
    'first', 'earliest', 'summary', 'money', 'compare', 'sent', 'paid', 'much', 'many', 'times', 'often', 'most',
    'least', 'last', 'busiest', 'weekday', 'cheapest', 'costly', 'expensive', 'fuliza', 'overdraft', 'reversal',
    'reversals', 'refund', 'refunds', 'airtime',
]
_VOCAB_SET = set(_VOCAB)
_MONTH_FULL = ['january', 'february', 'march', 'april', 'august', 'september', 'october', 'november', 'december']
_MONTH_LEAD = {'in', 'during', 'since', 'until', 'between'}

_NUMBER_WORDS = {
    'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10,
    'twelve': 12, 'fifteen': 15, 'twenty': 20,
}

_STOP = {
    'the', 'and', 'for', 'did', 'does', 'was', 'were', 'what', 'whats', 'how', 'much', 'many', 'with', 'from', 'that',
    'this', 'have', 'has', 'had', 'you', 'your', 'are', 'can', 'tell', 'show', 'give', 'please', 'about', 'when',
    'where', 'which', 'who', 'whom', 'i', 'me', 'my', 'mine', 'to', 'of', 'in', 'on', 'at', 'a', 'an', 'is', 'it',
    'do', 'any', 'all', 'last', 'latest', 'recent', 'first', 'total', 'sum', 'money', 'amount', 'kes', 'ksh',
    'transaction', 'transactions', 'payment', 'payments', 'transfer', 'transfers', 'spending', 'spent', 'spend',
    'paid', 'pay', 'sent', 'send', 'received', 'receive', 'got', 'get', 'income', 'expense', 'expenses', 'top',
    'biggest', 'largest', 'smallest', 'highest', 'lowest', 'average', 'times', 'time', 'often', 'count', 'number',
    'month', 'week', 'today', 'yesterday', 'year', 'day', 'days', 'weeks', 'months', 'ago', 'past', 'ever', 'so',
    'far', 'between', 'during', 'since', 'than', 'compare', 'compared', 'vs', 'versus', 'category', 'categories',
    'recipient', 'recipients', 'merchant', 'merchants', 'person', 'people', 'balance', 'left', 'fee', 'fees',
    'charge', 'charges', 'cost', 'costs', 'list', 'history', 'details', 'detail', 'summary', 'most', 'least',
    'name', 'names', 'there', 'their', 'them', 'then', 'now', 'just', 'also', 'ok', 'okay', 'hey', 'hi', 'hello',
    'make', 'made', 'out', 'into', 'across', 'per', 'each', 'every', 'only', 'again', 'still',
    'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'january', 'february', 'march',
    'april', 'may', 'june', 'july', 'august', 'september', 'october', 'november', 'december', 'jan', 'feb', 'mar',
    'apr', 'jun', 'jul', 'aug', 'sep', 'sept', 'oct', 'nov', 'dec', 'monday', 'tuesday', 'wednesday', 'thursday',
    'friday', 'saturday', 'sunday', 'would', 'could', 'should', 'will', 'shall', 'been', 'being', 'doing',
    'long', 'less', 'more', 'good', 'bad', 'know', 'want', 'wanna', 'need', 'net',
    'check', 'see', 'find', 'wish', 'like', 'lose', 'lost', 'back', 'her', 'him', 'she', 'his', 'returned', 'owe', 'owes', 'given', 'gave',
}

_FILLER = {
    'should', 'would', 'could', 'aim', 'compared', 'compare', 'think', 'advice', 'advise', 'tips', 'tip', 'help', 'improve',
    'reduce', 'cut', 'save', 'saving', 'good', 'bad', 'healthy', 'okay', 'fine', 'normal', 'enough', 'too', 'very', 'really',
    'recommend', 'suggest', 'worried', 'worry', 'afford', 'sustainable', 'realistic', 'typical', 'someone', 'anyone',
    'student', 'students', 'nairobi', 'kenya', 'kenyan', 'person', 'people', 'family', 'budget', 'plan', 'goal', 'goals',
    'about', 'regarding', 'whether', 'if', 'or', 'but', 'because', 'why', 'is', 'am', 'be', 'are', 'my', 'our', 'your',
    'their', 'this', 'that', 'these', 'those', 'with', 'without', 'than', 'then', 'there', 'here', 'what', 'which',
}
_SPEND_WORDS = {
    'spent', 'spend', 'spending', 'paid', 'pay', 'sent', 'send', 'expense', 'expenses', 'expenditure', 'bought', 'buy',
    'outgoing', 'debit', 'debited', 'purchase', 'purchases', 'payments', 'payment', 'withdrew', 'withdrawn',
    'cost', 'costed',
}
_INCOME_WORDS = {
    'received', 'receive', 'receiving', 'got', 'income', 'earned', 'earn', 'incoming', 'credit', 'credited',
    'deposit', 'deposited', 'salary', 'inflow', 'inflows',
}

_GREETING_RE = re.compile(
    r"^(?:hey+|hi+|hello+|hallo|howdy|yo|sup|wass?up|whatsup|jambo|hujambo|habari|mambo|niaje|vipi|sasa|good\s*(?:morning|afternoon|evening|night|day)|"
    r"morning|afternoon|evening|greetings)(?:\s+(?:there|pesapilot-?|bot|boss|friend))?[\s!.,?]*$"
)
_IDENTITY_RE = re.compile(
    r"^(?:who|what)\s*(?:are|r)\s*(?:you|u)\b|^who\s+is\s+this|^introduce\s+yourself|^tell\s+me\s+about\s+yourself|"
    r"^what(?:'s| is)\s+your\s+name|^your\s+name\b|^who\s+made\s+you|^who\s+built\s+you|^are\s+you\s+(?:a\s+)?(?:bot|ai|real|human)"
)
_HOWAREYOU_RE = re.compile(r"^(?:how\s+are\s+(?:you|u)|how\s+do\s+you\s+do|how(?:'s| is)\s+it\s+going|what(?:'s| is)\s+up|whats\s+up|how\s+r\s+u)\b")
_THANKS_RE = re.compile(r"^(?:thanks?|thank\s+you|thx|asante|asante\s+sana|cheers|great|nice|cool|awesome|perfect|ok(?:ay)?\s*thanks?)\b[\s!.]*$")
_BYE_RE = re.compile(r"^(?:bye|goodbye|good\s*bye|see\s+you|later|cya|tutaonana|kwaheri)\b[\s!.]*$")
_ABOUT_RE = re.compile(r"^(?:what\s+can\s+you\s+do|what\s+do\s+you\s+do|how\s+do\s+you\s+work|what\s+are\s+you\s+for|how\s+can\s+you\s+help)\b")

_BALANCE_RE = re.compile(r"\bbalance\b|how\s+much\s+(?:money\s+)?(?:do\s+i\s+have|i\s+have|is\s+left|left|remains|remaining|do\s+i\s+still\s+have)|money\s+left|funds\s+left")
_FEES_RE = re.compile(r"\b(?:fees?|charges?|charged|transaction\s+cost|costs?)\b")
_EXPLICIT_FEE_RE = re.compile(
    r"\b(?:fees?|charges?|charged|transaction\s+cost|free|uncharged)\b|"
    r"\bcost\s*nothing\b|\bno\s+(?:fees?|charges?|costs?)\b|\bzero\s+(?:fees?|charges?|costs?)\b|"
    r"\bwithout\s+(?:a\s+|any\s+)?(?:fees?|charges?|costs?)\b|\bnot\s+charged\b"
)
from src.parse_sms import MpesaParser as _P
_NAMED_BRANDS = {'netflix', 'showmax', 'sportpesa', 'betika', 'kplc', 'uber', 'bolt', 'nhif'}
BRAND_WORDS = set(_P._SUBSTRING_KEYWORDS) | _NAMED_BRANDS
_FULIZA_RE = re.compile(r"\bfuliza\b|\boverdraft\b|\boverdrawn\b|\bover\s*draw")
_SAVINGS_RE = re.compile(r"\bm-?shwari\b|\bmshwari\b|\b(?:to|from|into)\s+(?:my\s+)?savings\b|\bsavings\s+account\b")
_SUGGEST_RE = re.compile(
    r"\b(?:suggest|recommend)\b.*\bcategor\w*|\buncategor\w*\s+(?:payments?|transactions?|spending|ones|recipients?|merchants?)\b|\bnot\s+categor\w*|\bunsorted\b|"
    r"\bwhat\s+(?:should|can)\s+i\s+(?:categor\w*|sort|fix)\b|\bhelp\s+me\s+(?:categor\w*|sort)\b"
)
_REFUND_RE = re.compile(r"\b(?:reversals?|reversed|refunds?|refunded)\b")
_LAST_RE = re.compile(r"\b(?:last|latest|recent|recently|newest|previous)\b")
_FIRST_RE = re.compile(r"\b(?:first|earliest|oldest|very\s+first|initial)\b")
_BIGGEST_RE = re.compile(r"\b(?:biggest|largest|highest|greatest|maximum|max|top|priciest|most\s+expensive|costliest)\b")
_SMALLEST_RE = re.compile(r"\b(?:smallest|lowest|least|minimum|min|cheapest|tiniest)\b")
_COUNT_RE = re.compile(r"\bhow\s+many\b|\bnumber\s+of\b|\bcount\b|\bhow\s+(?:often|frequently)\b")
_AVG_RE = re.compile(r"\b(?:average|avg|mean|typical|usually|per\s+day|daily\s+average|a\s+day|per\s+week|a\s+week|weekly\s+average|per\s+month|a\s+month|monthly\s+average)\b")
_TOTAL_RE = re.compile(r"\b(?:total|sum|altogether|overall|in\s+total|how\s+much|how\s+many\s+kes)\b")
_NET_RE = re.compile(r"\b(?:net|net\s+flow|saved|savings?|left\s+over|surplus|deficit)\b")
_COMPARE_RE = re.compile(r"\b(?:compare|compared|comparison|versus|vs|than\s+(?:last|previous)|more\s+than|less\s+than|difference)\b")
_WHO_RE = re.compile(r"\b(?:who|whom|which\s+(?:person|people|recipient|merchant|shop|place|business)|where\s+do\s+i|where\s+did\s+i|recipients?|people|persons?)\b")
_TO_ME_RE = re.compile(r"\b(?:sent|sends?|gave|gives?|paid|pays?|transferred|transfers?|deposited|deposits?)\s+(?:me|us)\b|\bfrom\s+whom\b|\bwho\s+(?:sent|paid|gave)\b")
_BETWEEN_RE = re.compile(r"\b(?:sent|send|paid|pay|gave|given|lent)\b.*\b(?:back|returned)\b|\bbetween\s+me\s+and\b|\bowes?\b")
_DISTINCT_RE = re.compile(r"\b(?:people|persons|recipients|merchants|places|shops|different|unique|distinct)\b")
_CATEGORY_Q_RE = re.compile(r"\bcategor(?:y|ies)\b|\bwhat\s+(?:do|did)\s+i\s+spend\s+(?:the\s+)?most\b|\bon\s+what\b|\bspend\s+(?:the\s+)?most\s+on\b")
_WHEN_RE = re.compile(r"\bwhen\b|\bwhat\s+(?:date|day|time)\b")
_BUSIEST_RE = re.compile(r"\b(?:busiest|which\s+day|what\s+day|day\s+of\s+(?:the\s+)?week|weekday|which\s+weekday)\b")
_HOUR_RE = re.compile(r"\b(?:what\s+time|which\s+hour|time\s+of\s+day|hour)\b")
_LIST_RE = re.compile(r"\b(?:list|show|history|statement|all)\b")
_ALLTIME_RE = re.compile(r"\b(?:ever|all\s+time|all-time|in\s+total|overall|since\s+i\s+started|lifetime|so\s+far|altogether)\b")
_MOST_RE = re.compile(r"\bmost\b|\bhighest\b|\bbiggest\b|\blargest\b|\btop\b")
_UNIT_AHEAD = r"(?!\s*(?:day|days|week|weeks|month|months|year|years)\b)"
_N_RE = re.compile(r"\b(?:last|latest|recent|top|first|biggest|largest|smallest|highest|lowest|previous|past)\s+(\d{1,3})\b" + _UNIT_AHEAD)
_N_WORD_RE = re.compile(r"\b(?:last|latest|recent|top|first|biggest|largest|smallest|highest|lowest|previous|past)\s+(" + '|'.join(_NUMBER_WORDS) + r")\b" + _UNIT_AHEAD)
_N_TRAIL_RE = re.compile(r"\b(\d{1,3})\s+(?:last|latest|recent|biggest|largest|smallest|top)\b")
_AMOUNT_RE = re.compile(r"\b(?:over|above|more\s+than|greater\s+than|at\s+least|exceeding)\s+(?:kes\s*|ksh\s*)?(\d[\d,]*)|\b(?:under|below|less\s+than|at\s+most)\s+(?:kes\s*|ksh\s*)?(\d[\d,]*)")

_FREE_RE = re.compile(
    r"\bfree\b|\b(?:no|zero|without)\s+(?:a\s+|any\s+)?(?:fees?|charges?|costs?)\b|\bcost\s*nothing\b|\bnot\s+charged\b|\buncharged\b"
)
_FLOW_RE = re.compile(
    r"\b(?:came\s+in|went\s+out|in\s+and\s+out|in\s+(?:vs|versus)\s+out|money\s+in|money\s+out|cash\s*flow|net\s+(?:flow|income|position)|"
    r"income\s+(?:vs|versus|and|against)\s+(?:spending|expenses?|expenditure)|(?:paid|spent|sent)\s+(?:vs|versus|and)\s+(?:received|earned|got)|(?:received|earned|got)\s+(?:vs|versus|and)\s+(?:paid|spent|sent)|(?:earn\w*|made)\s+(?:vs|versus|and)\s+spen\w+)\b"
)
_ADVICE_RE = re.compile(
    r"\b(?:should|advice|advise|healthy|unhealthy|too\s+much|enough|worried|worry|improve|reduce|cut\s+down|tips?|why|recommend\w*|"
    r"good\s+or\s+bad|is\s+it\s+ok(?:ay)?|overspend\w*|afford|sustainable|realistic|what\s+if|how\s+can\s+i|how\s+do\s+i|"
    r"should\s+i|am\s+i\s+(?:spending|saving|doing))\b"
)
_FREQUENT_RE = re.compile(r"\b(?:frequent\w*|regular\w*|common\w*|often)\b")
_CONTACTS_RE = re.compile(r"\b(?:contacts?|people|person|persons|who|recipients?|customers?)\b")
_WEEKEND_RE = re.compile(r"\bweekends?\b")
_WEEKDAYS_RE = re.compile(r"\bweekdays\b")
_PERIOD_PHRASE_RE = re.compile(r'\b(?:last|previous|past|this|current)\s+(?:\d+\s+)?(?:day|week|month|year|quarter|fortnight)s?\b|\b(?:last|past)\s+(?:few|couple\s+of)\s+\w+\b')
_DAY_NAMES = {'monday': 0, 'tuesday': 1, 'wednesday': 2, 'thursday': 3, 'friday': 4, 'saturday': 5, 'sunday': 6}

_CAPABILITIES = (
    'I can answer questions about your own M-Pesa history in plain English. Try:\n'
    '- "my last 5 transactions"\n'
    '- "how much did I spend on food this month"\n'
    '- "biggest payments last week"\n'
    '- "how much did I send to Mary"\n'
    '- "what is my balance"\n'
    '- "top 5 places I spend on"\n'
    '- "compare this month with last month"\n'
    'For pictures, say "pie chart of my spending" or "overview". Send "help" for everything else.'
)


def _fix_typos(text: str) -> str:
    tokens = text.split()
    out = []
    for index, token in enumerate(tokens):
        bare = re.sub(r'[^a-z]', '', token)
        if len(bare) >= 5 and bare not in _VOCAB_SET and bare not in _MONTH_FULL and token.isalpha():
            previous = tokens[index - 1] if index > 0 else ''
            following = tokens[index + 1] if index + 1 < len(tokens) else ''
            month_context = previous in _MONTH_LEAD or re.fullmatch(r'20\d\d', following) is not None
            match = difflib.get_close_matches(bare, _VOCAB + _MONTH_FULL if month_context else _VOCAB, n=1, cutoff=0.82)
            if match:
                out.append(match[0])
                continue
        out.append(token)
    return ' '.join(out)


def _normalize(text: str) -> str:
    q = (text or '')[:500].lower().strip()
    q = q.replace('’', "'").replace('`', "'")
    q = re.sub(r"[^a-z0-9\s'\-/.,]", ' ', q)
    q = re.sub(r'\s+', ' ', q).strip()
    return _fix_typos(q)


def smalltalk_reply(text: str, name_hint: Optional[str] = None) -> Optional[str]:
    q = _normalize(text).strip(' ?!.,')
    if not q:
        return None
    if _IDENTITY_RE.search(q):
        return (
            'I am PesaPilot-, your private M-Pesa money assistant. I read your own transaction history to show where '
            'your money goes, answer questions like "my last 5 payments" or "how much did I spend on food", draw '
            'charts, forecast spending and watch your budgets. Send "help" for the full list.'
        )
    if _ABOUT_RE.search(q):
        return _CAPABILITIES
    if _HOWAREYOU_RE.search(q):
        return 'Doing great and ready to work. Ask me about your money, for example "my last 5 transactions" or "what did I spend this week".'
    if _GREETING_RE.match(q):
        hour = now_nairobi().hour
        if re.search(r'morning|afternoon|evening|night', q):
            salute = 'Good morning' if 'morning' in q else 'Good afternoon' if 'afternoon' in q else 'Good evening' if 'evening' in q else 'Good night'
        else:
            salute = 'Good morning' if hour < 12 else 'Good afternoon' if hour < 17 else 'Good evening'
        return f'{salute}! Ask me anything about your M-Pesa, like "my last 5 transactions", "what did I spend today" or "what is my balance". Send "help" for more.'
    if _THANKS_RE.match(q):
        return 'You are welcome. Ask me anything about your spending whenever you like.'
    if _BYE_RE.match(q):
        return 'See you soon. Your numbers will be here when you are back.'
    return None


def is_smalltalk(text: str) -> bool:
    return smalltalk_reply(text) is not None


def _kes(value: float, decimals: bool = False) -> str:
    return f'KES {value:,.2f}' if decimals else f'KES {value:,.0f}'


def _fmt_when(ts) -> str:
    stamp = pd.Timestamp(ts)
    today = today_nairobi()
    day = stamp.date()
    if day == today:
        label = 'today'
    elif day == today - timedelta(days=1):
        label = 'yesterday'
    else:
        label = stamp.strftime('%a %d %b') + ('' if stamp.year == today.year else f' {stamp.year}')
    return f'{label}, {stamp.strftime("%H:%M")}'


def _extract_count(q: str, default: Optional[int], cap: int = 25) -> Optional[int]:
    for pattern in (_N_RE, _N_TRAIL_RE):
        m = pattern.search(q)
        if m:
            return max(1, min(int(m.group(1)), cap))
    m = _N_WORD_RE.search(q)
    if m:
        return max(1, min(_NUMBER_WORDS[m.group(1)], cap))
    return default


def _strip_count_phrases(q: str) -> str:
    q = _N_RE.sub(' ', q)
    q = _N_WORD_RE.sub(' ', q)
    return _N_TRAIL_RE.sub(' ', q)


def _direction(tokens: Sequence[str], q: str) -> Optional[str]:
    token_set = set(tokens)
    spend = bool(token_set & _SPEND_WORDS)
    income = bool(token_set & _INCOME_WORDS) or 'money in' in q or 'came in' in q
    if 'money out' in q or 'went out' in q:
        spend = True
    if _TO_ME_RE.search(q):
        return 'in'
    if income and not spend:
        return 'in'
    if spend and not income:
        return 'out'
    return None


def _match_category(q: str, frame: pd.DataFrame) -> Optional[str]:
    present = set(frame['merchant_category'].astype(str).str.lower().unique()) if not frame.empty else set()
    best: Optional[Tuple[int, str]] = None
    for category, words in CATEGORY_SYNONYMS.items():
        if category == 'personal':
            continue
        for word in words + [category]:
            if word == 'fees' and 'school' not in q and 'tuition' not in q:
                continue
            if re.search(rf'\b{re.escape(word)}\b', q):
                score = len(word)
                if best is None or score > best[0]:
                    best = (score, category)
    if re.search(r'\bpersonal\b|\bfriends?\b|\bfamily\b|\bpeople\b|\bp2p\b', q) and not re.search(r'\bwho\b|\bhow\s+many\s+(?:different|people)', q):
        best = best or (8, 'personal')
    if best:
        return best[1]
    for category in present:
        if len(category) >= 4 and re.search(rf'\b{re.escape(category)}\b', q):
            return category
    return None


def _match_recipients(q: str, frame: pd.DataFrame, category: Optional[str]) -> Tuple[List[str], str]:
    if frame.empty:
        return [], ''
    words = dict.fromkeys(re.findall(r"[a-z0-9&]+", q))
    tokens = [t for t in words if t not in _STOP and len(t) >= 3 and not t.isdigit()][:12]
    tokens = [t for t in tokens if t not in _FILLER or re.search(rf"\b(?:to|from|at|with|for)\s+(?:the\s+|a\s+)?{re.escape(t)}\b", q)]
    if category:
        cat_words = {w for words in CATEGORY_SYNONYMS.get(category, []) for w in words.split()} | {category}
        tokens = [t for t in tokens if t not in cat_words]
    if not tokens:
        return [], ''
    keys = frame['recipient_key'].dropna().unique().tolist()
    key_tokens = {k: set(k.split()) for k in keys}
    scored: Dict[str, int] = {}
    matched_tokens: List[str] = []
    for token in tokens:
        hits = [k for k, parts in key_tokens.items() if token in parts]
        if not hits and len(token) >= 5:
            vocab = {p for parts in key_tokens.values() for p in parts if len(p) >= 4}
            close = difflib.get_close_matches(token, list(vocab), n=1, cutoff=0.84)
            if close:
                hits = [k for k, parts in key_tokens.items() if close[0] in parts]
        if hits:
            matched_tokens.append(token)
            for k in hits:
                scored[k] = scored.get(k, 0) + 1
    if not scored:
        return [], ''
    if len(tokens) >= 3 and len(matched_tokens) / len(tokens) < 0.67:
        return [], ''
    top = max(scored.values())
    chosen = [k for k, v in scored.items() if v == top]
    return chosen, ' '.join(matched_tokens)


def _default_window(frame: pd.DataFrame, today: date) -> Period:
    end = today
    if frame is not None and not frame.empty:
        newest = pd.Timestamp(frame['date'].max()).date()
        if newest < today - timedelta(days=29):
            end = newest
    label = 'last 30 days' if end == today else f'last 30 days (to {end.strftime("%d %b %Y")})'
    return Period(end - timedelta(days=29), end, label)


def _net_text(frame: pd.DataFrame, period: Optional[Period], today: date) -> QAResult:
    window = period or Period(today.replace(day=1), today, 'this month')
    base = _apply_period(frame, window)
    label = window.label
    if base.empty and period is None:
        window = _default_window(frame, today)
        base, label = _apply_period(frame, window), window.label
    if base.empty:
        return QAResult(_empty_note(frame, 'transactions', label), 'net')
    income = float(base.loc[base['is_income'], 'amount'].sum())
    spent = float(base.loc[base['is_spend'], 'amount'].sum())
    fees = float(base['transaction_cost'].sum())
    net = income - spent - fees
    sign = 'ahead' if net >= 0 else 'behind'
    fee_part = f' plus {_kes(fees, True)} in fees' if fees else ''
    return QAResult(
        f'For {label} money in was {_kes(income)} and money out was {_kes(spent)}{fee_part}, so you are {_kes(abs(net))} {sign}.',
        'net',
    )


def _fees_text(base: pd.DataFrame, frame: pd.DataFrame, label: str, q: str, n: Optional[int]) -> QAResult:
    spend = base[base['is_spend']]
    if spend.empty:
        return QAResult(_empty_note(frame, 'payments', label), 'fees')
    charged = spend[spend['transaction_cost'] > 0]
    free = spend[spend['transaction_cost'] <= 0]
    total_fees = float(spend['transaction_cost'].sum())
    sent = float(spend['amount'].sum())
    when = when_phrase(label)
    if _FREE_RE.search(q):
        share = len(free) / len(spend) * 100
        head = f'{len(free)} of your {len(spend)} payments {when} were free ({share:.0f}%). {len(charged)} were charged, costing {_kes(total_fees, True)} in all.'
        if _COUNT_RE.search(q) or free.empty:
            return QAResult(head, 'fees')
        picked = free.sort_values('timestamp', ascending=False).head(n or 5)
        return QAResult(head + '\n' + _list_text(picked, f'The latest {len(picked)} free ones:'), 'fees')
    if _BIGGEST_RE.search(q) or re.search(r'\bmost\s+expensive\b', q):
        if charged.empty:
            return QAResult(f'You paid no fees {when}. Everything was free.', 'fees')
        top = charged.sort_values('transaction_cost', ascending=False).head(n or 3)
        lines = [f'Your biggest fees {when}:']
        for i, (_, row) in enumerate(top.iterrows(), start=1):
            lines.append(f'{i}. {_kes(float(row["transaction_cost"]), True)} fee on {_tx_line(row)}')
        return QAResult('\n'.join(lines), 'fees')
    if charged.empty:
        return QAResult(f'You paid no fees {when}: all {len(spend)} payments were free.', 'fees')
    avg = total_fees / len(charged)
    pct = (total_fees / sent * 100) if sent else 0.0
    lines = [
        f'You paid {_kes(total_fees, True)} in M-Pesa fees {when}.',
        f'{len(charged)} of {len(spend)} payments were charged (average fee {_kes(avg, True)}), {len(free)} were free. Fees were {pct:.2f}% of the {_kes(sent)} you sent.',
    ]
    by_type = charged.groupby('type').agg(fees=('transaction_cost', 'sum'), count=('amount', 'size')).sort_values('fees', ascending=False)
    if len(by_type) > 1:
        names = {'payment': 'payments', 'withdrawal': 'withdrawals', 'airtime': 'airtime', 'transfer': 'transfers', 'debit': 'debits'}
        parts = [f'{names.get(str(t), str(t))} {_kes(float(r["fees"]), True)} ({int(r["count"])})' for t, r in by_type.iterrows()]
        lines.append('Where it went: ' + ', '.join(parts) + '.')
    return QAResult('\n'.join(lines), 'fees')


def _apply_period(frame: pd.DataFrame, period: Optional[Period]) -> pd.DataFrame:
    if period is None or frame.empty:
        return frame
    out = frame
    if period.date_from is not None:
        out = out[out['date'] >= pd.Timestamp(period.date_from)]
    if period.date_to is not None:
        out = out[out['date'] <= pd.Timestamp(period.date_to)]
    return out


def _direction_frame(frame: pd.DataFrame, direction: Optional[str], default: Optional[str]) -> Tuple[pd.DataFrame, str]:
    chosen = direction or default
    if chosen == 'out':
        return frame[frame['is_spend']], 'out'
    if chosen == 'in':
        return frame[frame['is_income']], 'in'
    return frame, 'any'


LOOSE_CATEGORIES = ('merchants', 'personal', 'other')


def unsorted_recipients(frame: pd.DataFrame) -> pd.DataFrame:
    loose = frame[frame['is_spend'] & frame['merchant_category'].isin(LOOSE_CATEGORIES)]
    if loose.empty:
        return pd.DataFrame(columns=['recipient_key', 'name', 'total', 'times'])
    grouped = (loose.groupby('recipient_key')
               .agg(name=('recipient', lambda s: s.mode().iloc[0]), total=('amount', 'sum'), times=('amount', 'size'))
               .reset_index().sort_values('total', ascending=False))
    return grouped[~grouped['name'].str.lower().str.contains('unknown|balance check|fuliza|reversal', regex=True)]


def _suggest_categories_text(frame: pd.DataFrame) -> str:
    spend = frame[frame['is_spend']] if not frame.empty else frame
    if spend.empty:
        return 'There is nothing to sort yet.'
    loose = spend[spend['merchant_category'].isin(LOOSE_CATEGORIES)]
    if loose.empty:
        return 'Everything is already sorted into a category. Nice and tidy.'
    grouped = unsorted_recipients(frame)
    total_loose = float(loose['amount'].sum())
    picks = grouped.head(5)
    if picks.empty:
        return 'Everything that is not sorted is too varied to suggest anything.'
    covered = float(picks['total'].sum())
    lines = [f"{_kes(total_loose)} of your spending is not sorted into a real category yet. "
             f"These {len(picks)} cover {_kes(covered)} of it:", '']
    for _, row in picks.iterrows():
        lines.append(f"- {row['name']}: {_kes(float(row['total']))} over {int(row['times'])} payment{'s' if row['times'] != 1 else ''}")
    first = str(picks.iloc[0]['name'])
    lines.append('')
    lines.append(f'Fix one by saying, for example: categorize {first} as food')
    return '\n'.join(lines)


def _tx_line(row: pd.Series) -> str:
    amount = float(row['amount'])
    received = bool(row['is_income'])
    who = str(row['recipient']).strip() or 'Unknown'
    kind = str(row['type'])
    if kind == 'refund':
        head = f'+{_kes(amount, amount % 1 != 0)} refund (reversed payment)'
    elif kind == 'fuliza':
        head = f'{_kes(amount, amount % 1 != 0)} borrowed from Fuliza'
        fee = float(row.get('transaction_cost') or 0)
        if fee:
            head += f' (fee {_kes(fee, True)})'
    elif kind == 'fuliza_repay':
        head = f'-{_kes(amount, amount % 1 != 0)} used to repay Fuliza'
    elif kind == 'savings_out':
        head = f'{_kes(amount, amount % 1 != 0)} moved to M-Shwari savings'
    elif kind == 'savings_in':
        head = f'{_kes(amount, amount % 1 != 0)} moved from M-Shwari savings to M-Pesa'
    elif kind == 'balance':
        head = f'Balance check (fee {_kes(float(row.get("transaction_cost") or 0), True)})'
    elif received:
        head = f'+{_kes(amount, amount % 1 != 0)} from {who}'
    elif str(row['type']) == 'airtime':
        head = f'-{_kes(amount, amount % 1 != 0)} airtime ({who})'
    elif str(row['type']) == 'withdrawal':
        head = f'-{_kes(amount, amount % 1 != 0)} cash withdrawal ({who})'
    else:
        head = f'-{_kes(amount, amount % 1 != 0)} to {who}'
    category = str(row['merchant_category']).strip()
    tail = f' - {category}' if category and category not in ('other', 'personal') else ''
    return f'{head}{tail} · {_fmt_when(row["timestamp"])}'


def _list_text(df: pd.DataFrame, heading: str) -> str:
    lines = [heading]
    single = len(df) == 1
    for i, (_, row) in enumerate(df.iterrows(), start=1):
        lines.append(_tx_line(row) if single else f'{i}. {_tx_line(row)}')
    return '\n'.join(lines)


def _period_label(period: Optional[Period], default: str) -> str:
    return period.label if period is not None else default


def _tx(n: int) -> str:
    return '1 transaction' if n == 1 else f'{n} transactions'


def _empty_note(frame: pd.DataFrame, what: str, label: str) -> str:
    if frame.empty:
        return 'I have no transactions for you yet. Connect your phone with the PesaPilot- app: send "link" here and type the code into the app.'
    latest = pd.Timestamp(frame['timestamp'].max())
    return (
        f'I found no {what} for {label}. Your latest transaction is from {_fmt_when(latest)}. '
        'Try "all time" or another period.'
    )


def _group_top(df: pd.DataFrame, column: str, n: int) -> pd.DataFrame:
    grouped = df.groupby(column).agg(total=('amount', 'sum'), count=('amount', 'size')).sort_values('total', ascending=False)
    return grouped.head(n)


def _display_name(df: pd.DataFrame, key: str) -> str:
    names = df.loc[df['recipient_key'] == key, 'recipient']
    return str(names.mode().iloc[0]) if not names.empty else key.title()


def _compare(frame: pd.DataFrame, q: str, direction: Optional[str], today: date, older: bool = False) -> Optional[QAResult]:
    spend_frame, _ = _direction_frame(frame, direction, 'out')
    if 'week' in q:
        cur_start = today - timedelta(days=today.weekday())
        cur_end = today
        cur_label, prev_label = 'this week', 'last week'
        if older:
            cur_start, cur_end = cur_start - timedelta(days=7), cur_start - timedelta(days=1)
            cur_label, prev_label = 'last week', 'the week before'
        prev_start = cur_start - timedelta(days=7)
        prev_end = cur_start - timedelta(days=1)
    else:
        cur_start = today.replace(day=1)
        cur_end = today
        cur_label, prev_label = 'this month', 'last month'
        if older:
            cur_end = cur_start - timedelta(days=1)
            cur_start = cur_end.replace(day=1)
            cur_label, prev_label = 'last month', 'the month before'
        prev_end = cur_start - timedelta(days=1)
        prev_start = prev_end.replace(day=1)
    cur = _apply_period(spend_frame, Period(cur_start, cur_end, cur_label))
    prev = _apply_period(spend_frame, Period(prev_start, prev_end, prev_label))
    a, b = float(cur['amount'].sum()), float(prev['amount'].sum())
    verb = 'received' if direction == 'in' else 'spent'
    lines = [f'You {verb} {_kes(a)} {cur_label} ({_tx(len(cur))}) versus {_kes(b)} {prev_label} ({_tx(len(prev))}).']
    if b > 0:
        change = (a - b) / b * 100
        word = 'more' if change > 0 else 'less'
        lines.append(f'That is {abs(change):.0f}% {word} than {prev_label}.' if a != b else f'That is the same as {prev_label}.')
    if a == 0 and b == 0:
        return QAResult(_empty_note(frame, 'activity', f'{cur_label} or {prev_label}'), 'compare')
    return QAResult('\n'.join(lines), 'compare')


def answer(frame: pd.DataFrame, question: str, today: Optional[date] = None) -> Optional[QAResult]:
    today = today or today_nairobi()
    raw = (question or '').strip()
    if not raw:
        return None
    small = smalltalk_reply(raw)
    if small is not None:
        return QAResult(small, 'smalltalk')

    q = _normalize(raw)
    tokens = re.findall(r"[a-z0-9&]+", q)
    if not tokens:
        return None
    q_intent = _PERIOD_PHRASE_RE.sub(' ', q)

    if frame is None or frame.empty:
        looks_data = bool(_VOCAB_SET & set(tokens)) or bool(_BALANCE_RE.search(q))
        if looks_data:
            return QAResult('I have no transactions for you yet. Connect your phone with the PesaPilot- app (send "link" here), then ask again.', 'empty')
        return None

    n = _extract_count(q, None)
    q_nocount = _strip_count_phrases(q)
    period = resolve_period(q_nocount, today)
    all_time = bool(_ALLTIME_RE.search(q)) or (period is not None and period.is_all_time)
    if all_time:
        period = Period(None, None, 'all time')

    direction = _direction(tokens, q)
    category = _match_category(q, frame)
    recipients, recipient_term = _match_recipients(q_nocount, frame, category)
    between = bool(recipients) and bool(_BETWEEN_RE.search(q))
    if between:
        direction = None
    if category and not recipients:
        alt, alt_term = _match_recipients(q_nocount, frame, None)
        if alt and alt_term and set(alt_term.split()) <= BRAND_WORDS and len(alt) <= 8:
            recipients, recipient_term, category = alt, alt_term, None
    if category and not recipients:
        brand = next((t for t in tokens if t in _NAMED_BRANDS and t in CATEGORY_SYNONYMS.get(category, [])), None)
        if brand:
            return QAResult(f'I found no payments to {brand.title()} in your history. '
                            f'Ask "how much did I spend on {category}" for the whole category.', 'not_found')
    amount_match = _AMOUNT_RE.search(q)
    min_amount = max_amount = None
    if amount_match:
        if amount_match.group(1):
            min_amount = float(amount_match.group(1).replace(',', ''))
        elif amount_match.group(2):
            max_amount = float(amount_match.group(2).replace(',', ''))
    unmatched = re.search(r"\b(?:to|from|at|with|on)\s+([a-z][a-z'&]{2,})\b", q_nocount)
    if unmatched and not recipients and not category and (_SPEND_WORDS | _INCOME_WORDS) & set(tokens):
        word = unmatched.group(1)
        if word not in _STOP and resolve_period(word, today) is None and word not in ('me', 'you', 'her', 'him', 'them', 'date', 'weekends', 'weekend', 'weekdays', 'the', 'my', 'this', 'that'):
            return QAResult(f'I could not find anyone matching "{word}" in your history. Check the spelling, or try "top 5 places I spend on".', 'not_found')
    day_filter = next((v for k, v in _DAY_NAMES.items() if re.search(rf'\bon\s+{k}s?\b', q)), None)

    weekend_filter = True if _WEEKEND_RE.search(q) and not re.search(r'\b(?:last|this)\s+weekend\b', q) else (False if _WEEKDAYS_RE.search(q) else None)
    airtime_only = bool(re.search(r'\bairtime\b', q)) and not recipients
    withdraw_only = bool(re.search(r'\bwithdr(?:aw|ew|awn|awals?)\b', q)) and not recipients

    def scoped(base: pd.DataFrame) -> pd.DataFrame:
        out = base
        if category:
            out = out[out['merchant_category'].str.lower() == category]
        if recipients:
            out = out[out['recipient_key'].isin(recipients)]
        if min_amount is not None:
            out = out[out['amount'] > min_amount]
        if max_amount is not None:
            out = out[out['amount'] < max_amount]
        if day_filter is not None:
            out = out[out['dow'] == day_filter]
        if weekend_filter is True:
            out = out[out['dow'] >= 5]
        elif weekend_filter is False:
            out = out[out['dow'] < 5]
        if airtime_only:
            out = out[out['type'] == 'airtime']
        if withdraw_only:
            out = out[out['type'] == 'withdrawal']
        return out

    scope_bits: List[str] = []
    if airtime_only:
        scope_bits.append('on airtime')
    elif withdraw_only:
        scope_bits.append('as withdrawals')
    elif category == 'personal':
        scope_bits.append('on person-to-person sends')
    elif category:
        scope_bits.append(f'on {category}')
    if recipients:
        scope_bits.append(f'matching "{recipient_term}"')
    if day_filter is not None:
        scope_bits.append(f'on {list(_DAY_NAMES)[day_filter].title()}s')
    if weekend_filter is True:
        scope_bits.append('on weekends')
    elif weekend_filter is False:
        scope_bits.append('on weekdays')
    if min_amount is not None:
        scope_bits.append(f'above {_kes(min_amount)}')
    if max_amount is not None:
        scope_bits.append(f'below {_kes(max_amount)}')
    scope = ' '.join(scope_bits)

    wants_last_early = bool(_LAST_RE.search(q_intent))

    if _FULIZA_RE.search(q):
        window = period or Period(None, None, 'all time')
        scoped_frame = _apply_period(frame, window)
        if _COUNT_RE.search(q) and not scoped_frame.empty:
            s = fuliza_tools.summarize(scoped_frame)
            return QAResult(f"You used Fuliza {s['borrows']} time(s) {when_phrase(window.label)}.", 'fuliza')
        return QAResult(fuliza_tools.describe(scoped_frame, window.label, full=frame), 'fuliza')

    if _REFUND_RE.search(q):
        window = period or Period(None, None, 'all time')
        return QAResult(fuliza_tools.describe_refunds(_apply_period(frame, window), window.label), 'refunds')

    if _SAVINGS_RE.search(q):
        window = period or Period(None, None, 'all time')
        return QAResult(savings_tools.describe(_apply_period(frame, window), window.label), 'savings')

    if _SUGGEST_RE.search(q):
        return QAResult(_suggest_categories_text(frame), 'suggest')

    if re.search(r'\b(?:failed|declined|unsuccessful|insufficient|cancelled|canceled)\b', q) and re.search(r'\b(?:transactions?|payments?|attempts?)\b', q):
        failed = getattr(frame, 'attrs', {}).get('failed_attempts')
        if failed is None:
            return QAResult('Failed and cancelled attempts are not saved on the server, so I cannot count them here. '
                            'The PesaPilot- dashboard on your computer counts them from your CSV export.', 'failed')
        return QAResult(f'I found {int(failed):,} failed or cancelled attempts in your messages (wrong PIN, not enough '
                        'money, cancelled prompts and similar). They never moved any money.', 'failed')

    if re.search(r'\b(?:which|what)\s+month\b', q) and (_MOST_RE.search(q) or _SMALLEST_RE.search(q)):
        base, kind = _direction_frame(frame, direction, 'out')
        base = _apply_period(base, period)
        if base.empty:
            return QAResult(_empty_note(frame, 'transactions', _period_label(period, 'that period')), 'months')
        by_month = base.groupby(base['timestamp'].dt.strftime('%B %Y'))['amount'].sum()
        want_low = bool(_SMALLEST_RE.search(q)) and not _MOST_RE.search(q)
        name = by_month.idxmin() if want_low else by_month.idxmax()
        verb = 'received' if kind == 'in' else 'spent'
        word = 'least' if want_low else 'most'
        return QAResult(f'You {verb} the {word} in {name}: {_kes(float(by_month[name]))}.', 'months')

    if _BALANCE_RE.search(q) and not recipients:
        with_balance = frame.dropna(subset=['balance'])
        if with_balance.empty and newest_balance(frame) is None:
            return QAResult('I could not find a balance in your messages yet.', 'balance')
        if (_BIGGEST_RE.search(q) or _SMALLEST_RE.search(q)) and not re.search(r'\bnow\b|\bcurrent', q):
            window = period or Period(None, None, 'all time')
            in_window = _apply_period(with_balance, window)
            if in_window.empty:
                return QAResult(_empty_note(frame, 'balances', window.label), 'balance')
            want_high = bool(_BIGGEST_RE.search(q)) and not _SMALLEST_RE.search(q)
            row = in_window.loc[in_window['balance'].idxmax() if want_high else in_window['balance'].idxmin()]
            word = 'highest' if want_high else 'lowest'
            return QAResult(f'Your {word} M-Pesa balance {when_phrase(window.label)} was {_kes(float(row["balance"]), True)} on {_fmt_when(row["timestamp"])}.', 'balance')
        newest = newest_balance(frame)
        stamp, value = newest if newest else (pd.Timestamp(with_balance.sort_values('timestamp').iloc[-1]['timestamp']),
                                              float(with_balance.sort_values('timestamp').iloc[-1]['balance']))
        return QAResult(f'Your M-Pesa balance is {_kes(value, True)} as of {_fmt_when(stamp)}.', 'balance')

    if _FLOW_RE.search(q) and not recipients and not category:
        return _net_text(frame, period, today)

    older = bool(re.search(r'\blast (?:week|month)\b', q) and re.search(r'\b(?:before|previous)\b', q))
    if _COMPARE_RE.search(q) and ('month' in q or 'week' in q) and (older or not re.search(r'\b(?:before|ago|previous)\b', q)):
        return _compare(frame, q, direction, today, older)

    if _BUSIEST_RE.search(q) and not _LAST_RE.search(q_intent):
        base, kind = _direction_frame(frame, direction, 'out')
        base = scoped(_apply_period(base, period))
        if base.empty:
            return QAResult(_empty_note(frame, 'transactions', _period_label(period, 'that period')), 'weekday')
        by_day = base.groupby('weekday').agg(total=('amount', 'sum'), count=('amount', 'size'))
        top_day = by_day['total'].idxmax()
        busy = by_day['count'].idxmax()
        verb = 'received' if kind == 'in' else 'spent'
        scope_note = '' if period is not None else ' (whole history)'
        return QAResult(
            f'You {verb} the most on {top_day}s ({_kes(by_day.loc[top_day, "total"])} across {int(by_day.loc[top_day, "count"])} transactions){scope_note}. '
            f'Your busiest day by number of transactions is {busy} ({int(by_day.loc[busy, "count"])}).',
            'weekday',
        )

    if _HOUR_RE.search(q) and (_MOST_RE.search(q) or 'usually' in q or 'often' in q):
        base, _ = _direction_frame(frame, direction, 'out')
        base = scoped(_apply_period(base, period))
        if base.empty:
            return QAResult(_empty_note(frame, 'transactions', _period_label(period, 'that period')), 'hour')
        hours = base.groupby('hour').size()
        hour = int(hours.idxmax())
        return QAResult(f'Most of your transactions happen around {hour:02d}:00 to {hour:02d}:59 ({int(hours.max())} of {len(base)}).', 'hour')

    school_fees = category == 'education' and bool(re.search(r'school|tuition', q))
    explicit_fees = bool(_EXPLICIT_FEE_RE.search(q_intent)) or (withdraw_only and bool(re.search(r'\bcost', q_intent)))
    if explicit_fees and not recipients and not wants_last_early and not school_fees:
        window = period or Period(None, None, 'all time')
        base = scoped(_apply_period(frame, window))
        if base.empty:
            return QAResult(_empty_note(frame, 'transactions', window.label), 'fees')
        return _fees_text(base, frame, window.label, q, n)

    wants_first = bool(_FIRST_RE.search(q_intent)) and not _BIGGEST_RE.search(q_intent) and not _SMALLEST_RE.search(q_intent)
    wants_last = bool(_LAST_RE.search(q_intent))
    wants_big = bool(_BIGGEST_RE.search(q_intent)) or bool(re.search(r'\bmost\s+expensive\b', q_intent))
    wants_small = bool(_SMALLEST_RE.search(q_intent)) and not re.search(r'\bleast\s+(?:often|frequently)\b', q_intent)
    ask_places = bool(_WHO_RE.search(q)) or bool(re.search(r'\bplaces?\b|\bshops?\b|\bwhere\b', q)) or (category == 'merchants' and bool(re.search(r'\b(?:top|most|biggest|largest)\b', q)))
    ask_cats = bool(_CATEGORY_Q_RE.search(q))
    most_q = bool(_MOST_RE.search(q)) or bool(re.search(r'\bmost\s+(?:money|often)\b', q))

    default_window = Period(None, None, 'all time') if (most_q or recipients) else _default_window(frame, today)
    default_label = default_window.label

    if ask_cats and (most_q or n or 'categories' in q or 'breakdown' in q):
        base, kind = _direction_frame(frame, direction, 'out')
        base = _apply_period(base, period or default_window)
        label = _period_label(period, default_label)
        if base.empty:
            return QAResult(_empty_note(frame, 'transactions', label), 'categories')
        top = _group_top(base, 'merchant_category', n or 5)
        total = float(base['amount'].sum())
        verb = 'received' if kind == 'in' else 'spent'
        lines = [f'Top categories you {verb} on ({label}):']
        for i, (name, row) in enumerate(top.iterrows(), start=1):
            lines.append(f'{i}. {str(name).title()}: {_kes(row["total"])} ({row["total"] / total * 100:.0f}%, {int(row["count"])} tx)')
        lines.append(f'Total: {_kes(total)}')
        return QAResult('\n'.join(lines), 'categories')

    if _FREQUENT_RE.search(q) and _CONTACTS_RE.search(q) and not recipients:
        base, kind = _direction_frame(frame, direction, None)
        base = scoped(_apply_period(base, period or Period(None, None, 'all time')))
        label = _period_label(period, 'all time')
        if base.empty:
            return QAResult(_empty_note(frame, 'transactions', label), 'contacts')
        grouped = base.groupby('recipient_key').agg(count=('amount', 'size'), out=('amount', lambda c: float(c[base.loc[c.index, 'is_spend']].sum())),
                                                    inn=('amount', lambda c: float(c[base.loc[c.index, 'is_income']].sum())))
        top = grouped.sort_values('count', ascending=False).head(n or 5)
        lines = [f'The people and places you deal with most ({label}):']
        for i, (key, row) in enumerate(top.iterrows(), start=1):
            bits = []
            if row['out']:
                bits.append(f'sent {_kes(row["out"])}')
            if row['inn']:
                bits.append(f'received {_kes(row["inn"])}')
            lines.append(f'{i}. {_display_name(base, key)}: {int(row["count"])} tx, ' + ' and '.join(bits))
        return QAResult('\n'.join(lines), 'contacts')

    if ask_places and not recipients and (most_q or n or direction == 'in' or 'recipients' in q or 'merchants' in q) and not wants_last and not _COUNT_RE.search(q):
        base, kind = _direction_frame(frame, direction, 'out')
        base = scoped(_apply_period(base, period or default_window))
        label = _period_label(period, default_label)
        if base.empty:
            return QAResult(_empty_note(frame, 'transactions', label), 'recipients')
        top = _group_top(base, 'recipient_key', n or 5)
        heading = 'People and places that sent you the most' if kind == 'in' else 'Where your money went most'
        lines = [f'{heading} ({label}):']
        for i, (key, row) in enumerate(top.iterrows(), start=1):
            lines.append(f'{i}. {_display_name(base, key)}: {_kes(row["total"])} ({int(row["count"])} tx)')
        return QAResult('\n'.join(lines), 'recipients')

    if _WHEN_RE.search(q) and (recipients or category) and not _COUNT_RE.search(q):
        base, kind = _direction_frame(frame, direction, None)
        base = scoped(_apply_period(base, period)).sort_values('timestamp')
        if base.empty:
            return QAResult(_empty_note(frame, 'matching transactions', _period_label(period, 'that search')), 'when')
        row = base.iloc[0] if wants_first else base.iloc[-1]
        word = 'first' if wants_first else 'last'
        return QAResult(f'Your {word} matching transaction: {_tx_line(row)}', 'when')

    if _COUNT_RE.search(q) and not wants_last:
        base, kind = _direction_frame(frame, direction, None)
        count_window = period or (Period(None, None, 'all time') if (recipients or withdraw_only or airtime_only or category) else _default_window(frame, today))
        base = scoped(_apply_period(base, count_window))
        label = count_window.label
        if base.empty:
            return QAResult(_empty_note(frame, 'transactions', label), 'count')
        if _DISTINCT_RE.search(q):
            people = base['recipient_key'].nunique()
            word = 'received money from' if kind == 'in' else 'paid or sent money to'
            return QAResult(f'You {word} {people} different {"person or place" if people == 1 else "people and places"} {when_phrase(label)}.', 'count')
        noun = {'out': 'payments', 'in': 'incoming payments', 'any': 'transactions'}[kind]
        extra = f' {scope}' if scope else ''
        money = base[base['is_spend'] | base['is_income']] if kind == 'any' else base
        total = float(money['amount'].sum())
        return QAResult(f'You made {len(base)} {noun}{extra} {when_phrase(label)}, worth {_kes(total)} in total.', 'count')

    amount_list = (min_amount is not None or max_amount is not None) and bool(re.search(r'transactions?|payments?|transfers?', q)) and not _TOTAL_RE.search(q) and not _COUNT_RE.search(q)
    if wants_first or wants_last or wants_big or wants_small or (n and not _TOTAL_RE.search(q)) or amount_list or (
        _LIST_RE.search(q) and ('transaction' in q or 'payment' in q or 'transfer' in q)
    ):
        default_dir = 'out' if (wants_big or wants_small) else None
        base, kind = _direction_frame(frame, direction, default_dir)
        base = scoped(_apply_period(base, period))
        label = _period_label(period, 'your history')
        if base.empty:
            return QAResult(_empty_note(frame, 'matching transactions', label), 'list')
        count = n or (5 if ((_LIST_RE.search(q) or amount_list) and not wants_first) else (3 if (wants_big or wants_small) else 1))
        if wants_first:
            picked = base.sort_values('timestamp', ascending=True).head(count)
            noun = 'transaction' if len(picked) == 1 else f'{len(picked)} transactions'
            return QAResult(_list_text(picked, f'Your first {noun}{(" " + scope) if scope else ""}:'), 'first')
        if wants_big or wants_small:
            picked = base.sort_values('amount', ascending=wants_small and not wants_big).head(count)
            adj = 'smallest' if wants_small and not wants_big else 'biggest'
            what = {'out': 'payments', 'in': 'incoming payments', 'any': 'transactions'}[kind]
            heading = f'Your {adj} {what}{(" " + scope) if scope else ""}'
            if period is not None:
                heading += f' ({period.label})'
            return QAResult(_list_text(picked, heading + ':'), 'ranking')
        picked = base.sort_values('timestamp', ascending=False).head(count)
        what = {'out': 'payment', 'in': 'incoming payment', 'any': 'transaction'}[kind]
        what = what if len(picked) == 1 else what + 's'
        heading = f'Your last {what}{(" " + scope) if scope else ""}:' if len(picked) == 1 else f'Your last {len(picked)} {what}{(" " + scope) if scope else ""}:'
        text = _list_text(picked, heading)
        with_balance = frame.dropna(subset=['balance'])
        if len(picked) == 1 and kind == 'any' and not with_balance.empty and not scope:
            row = picked.iloc[0]
            fee = float(row['transaction_cost'] or 0)
            if fee:
                text += f'\nFee: {_kes(fee, True)}'
            if pd.notna(row['balance']):
                text += f'\nBalance after: {_kes(float(row["balance"]), True)}'
        return QAResult(text, 'last')

    if _AVG_RE.search(q) and not _TOTAL_RE.search(q.replace('how much', '')):
        base, kind = _direction_frame(frame, direction, 'out')
        long_unit = bool(re.search(r'\b(?:per|each|every|a)\s+(?:month|week)\b|\b(?:monthly|weekly)\b', q))
        window = period or (Period(None, None, 'all time') if long_unit else _default_window(frame, today))
        base = scoped(_apply_period(base, window))
        label = window.label
        if base.empty:
            return QAResult(_empty_note(frame, 'transactions', label), 'average')
        days = (
            (window.date_to - window.date_from).days + 1
            if window.date_from and window.date_to
            else max(1, (pd.Timestamp(base['date'].max()) - pd.Timestamp(base['date'].min())).days + 1)
        )
        total = float(base['amount'].sum())
        verb = 'receive' if kind == 'in' else 'spend'
        unit_days, unit = (7, 'week') if re.search(r'\bweek', q) else ((30, 'month') if re.search(r'\bmonth', q) and not re.search(r'\bthis month|last month', q) else (1, 'day'))
        per_unit = total / days * unit_days
        lead = when_phrase(label)
        lead = lead[:1].upper() + lead[1:]
        return QAResult(
            f'{lead} you {verb} on average {_kes(per_unit)} per {unit} and {_kes(total / len(base))} per transaction '
            f'({_tx(len(base))}, {_kes(total)} in total).',
            'average',
        )

    if _NET_RE.search(q) and not recipients and not category:
        return _net_text(frame, period, today)

    if _ADVICE_RE.search(q) and not recipients and not category and period is None and not _TOTAL_RE.search(q):
        return None

    money_words = direction is not None or bool(_TOTAL_RE.search(q)) or bool(_SPEND_WORDS & set(tokens)) or bool(_INCOME_WORDS & set(tokens)) or bool(category) or bool(recipients)
    if money_words:
        default_period = _default_window(frame, today)
        window = period or (Period(None, None, 'all time') if recipients else default_period)
        base, kind = _direction_frame(frame, direction, 'out' if not recipients else None)
        base = scoped(_apply_period(base, window))
        label = window.label
        earlier = ''
        if base.empty and period is None and not window.is_all_time:
            everything = scoped(_direction_frame(frame, direction, 'out' if not recipients else None)[0])
            if not everything.empty:
                base, label, earlier = everything, 'all time', f'Nothing in the {window.label}, so here is all time.'
        if base.empty:
            return QAResult(_empty_note(frame, 'matching transactions', label), 'total')
        total = float(base['amount'].sum())
        sent = float(base.loc[base['is_spend'], 'amount'].sum())
        got = float(base.loc[base['is_income'], 'amount'].sum())
        lines: List[str] = []
        if kind == 'any':
            lines.append(f'For {label}{(" " + scope) if scope else ""}: you sent {_kes(sent)} and received {_kes(got)} across {_tx(len(base))}.')
            if between and sent != got:
                lines.append(f'Overall {"you have sent" if sent > got else "you have received"} {_kes(abs(sent - got))} more.')
        elif kind == 'in':
            lines.append(f'You received {_kes(total)}{(" " + scope) if scope else ""} {when_phrase(label)} ({_tx(len(base))}).')
        else:
            lines.append(f'You spent {_kes(total)}{(" " + scope) if scope else ""} {when_phrase(label)} ({_tx(len(base))}).')
        if len(base) > 1 and kind != 'any':
            lines.append(f'Average {_kes(total / len(base))} per transaction, biggest {_kes(float(base["amount"].max()))}.')
        if not category and not recipients and kind == 'out' and base['merchant_category'].nunique() > 1:
            top = _group_top(base, 'merchant_category', 3)
            parts = [f'{str(name).title()} {_kes(row["total"])}' for name, row in top.iterrows()]
            lines.append('Top categories: ' + ', '.join(parts) + '.')
        if recipients and base['recipient_key'].nunique() > 1:
            lines.append(f'(Combined across {base["recipient_key"].nunique()} recipients matching "{recipient_term}".)')
        last = base.sort_values('timestamp').iloc[-1]
        lines.append(f'Latest: {_tx_line(last)}')
        if earlier:
            lines.insert(0, earlier)
        return QAResult('\n'.join(lines), 'total')

    return None


def fallback_text(frame: Optional[pd.DataFrame]) -> str:
    examples = ['"my last 5 transactions"', '"how much did I spend this week"', '"what is my balance"']
    if frame is not None and not frame.empty:
        spend = frame[frame['is_spend']]
        if not spend.empty:
            by_cat = spend[~spend['merchant_category'].isin(['other', 'personal'])].groupby('merchant_category')['amount'].sum()
            if not by_cat.empty:
                examples.append(f'"how much did I spend on {by_cat.idxmax()}"')
            key = spend.groupby('recipient_key')['amount'].sum().idxmax()
            first = str(key).split()[0]
            if first and first != 'unknown':
                examples.append(f'"how much did I send to {first}"')
        examples.append('"biggest payments last month"')
    return (
        'I did not quite catch that, but I can answer a lot about your M-Pesa. Try one of these:\n'
        + '\n'.join(f'- {e}' for e in examples[:6])
        + '\nOr ask for a chart, like "pie chart of my spending". Send "help" for the full list.'
    )


def budget_plan_fallback(frame: Optional[pd.DataFrame]) -> str:
    if frame is None or frame.empty:
        return 'I need some transaction history first. Connect your phone with the PesaPilot- app (send "link" here), then ask again.'
    end = pd.Timestamp(frame['timestamp'].max()).normalize()
    window = frame[frame['date'] >= end - pd.Timedelta(days=29)]
    spend = window[window['is_spend']]
    income = float(window.loc[window['is_income'], 'amount'].sum())
    spent = float(spend['amount'].sum())
    if spend.empty:
        return 'I found no spending in your latest 30 days, so there is nothing to plan around yet.'
    by_cat = spend.groupby('merchant_category')['amount'].sum().sort_values(ascending=False)
    base = income if income > 0 else spent
    lines = [f'Budget plan from your latest 30 days (to {end.strftime("%d %b")}):', f'Income {_kes(income)}, spending {_kes(spent)}.']
    lines.append(f'Save first: set aside about {_kes(base * 0.2)} (20% of {"income" if income > 0 else "spending"}) the day money arrives.')
    lines.append('Suggested monthly caps, about 10% under what you spent:')
    for name, value in by_cat.head(4).items():
        cap = round(float(value) * 0.9 / 10) * 10
        lines.append(f'- {str(name).title()}: {_kes(cap)} (was {_kes(float(value))})')
    top = str(by_cat.index[0])
    lines.append(f'Set one with: "set budget {top} {round(float(by_cat.iloc[0]) * 0.9 / 10) * 10:.0f} monthly".')
    return '\n'.join(lines)


def invest_fallback(frame: Optional[pd.DataFrame]) -> str:
    lines = ['Here is a sensible order for growing your money. This is general guidance, not financial advice.']
    if frame is not None and not frame.empty:
        end = pd.Timestamp(frame['timestamp'].max()).normalize()
        window = frame[frame['date'] >= end - pd.Timedelta(days=89)]
        spent = float(window.loc[window['is_spend'], 'amount'].sum()) / 3
        income = float(window.loc[window['is_income'], 'amount'].sum()) / 3
        if spent > 0:
            lines.append(f'You spend about {_kes(spent)} a month, so a 3-month emergency fund is roughly {_kes(spent * 3)}.')
        if income > spent:
            lines.append(f'You have been receiving about {_kes(income - spent)} a month more than you spend, which is what you can invest.')
        elif income > 0:
            lines.append('Your spending is close to or above what you receive, so build the emergency fund before investing.')
    lines.extend([
        '1. Emergency fund first, kept in a money market fund so it earns while staying reachable.',
        '2. Then regular small deposits into a SACCO or money market fund.',
        '3. For 1 year or more, consider Treasury bills or bonds through the CBK DhowCSD platform.',
        '4. Only buy shares or unit trusts with money you will not need for 3 years or more.',
        'Check that any fund or SACCO is licensed by the CMA, SASRA or IRA before you send money.',
    ])
    return '\n'.join(lines)
