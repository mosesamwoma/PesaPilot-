import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

NAIROBI = ZoneInfo("Africa/Nairobi")

MAX_BODY_CHARS = 1000
MAX_AMOUNT = Decimal("50000000")
EARLIEST_DATE = datetime(2007, 1, 1, tzinfo=timezone.utc)

SPENDING_TYPES = ("debit", "payment", "withdrawal", "transfer", "airtime")
INCOME_TYPES = ("credit",)
TX_TYPES = SPENDING_TYPES + INCOME_TYPES

MERCHANT_CATEGORIES = {
    "food": ["java", "kfc", "naivas", "quickmart", "carrefour", "food", "restaurant", "cafe", "pizza",
             "burger", "chicken", "bakery", "grocery", "groceries", "butchery", "eatery"],
    "transport": ["uber", "bolt", "little", "taxi", "matatu", "bus", "fuel", "petrol", "shell", "total",
                  "kenol", "rubis", "sgr"],
    "utilities": ["kplc", "kenya power", "water", "safaricom", "airtel", "telkom", "internet", "dstv",
                  "gotv", "zuku", "wifi", "wireless", "networks", "airtime", "bundles", "tunukiwa"],
    "banking": ["equity", "kcb", "cooperative", "absa", "ncba", "dtb", "stanbic", "bank", "atm", "loan",
                "fuliza", "mshwari", "m-shwari", "im bank"],
    "shopping": ["jumia", "kilimall", "supermarket", "mall", "shop", "store", "market", "wholesale",
                 "retail", "boutique", "hardware"],
    "health": ["pharmacy", "hospital", "clinic", "chemist", "doctor", "medical", "health"],
    "education": ["school", "university", "college", "fees", "unilink", "smep", "student", "students",
                  "academy", "helb"],
    "entertainment": ["cinema", "netflix", "spotify", "showmax", "game", "bar", "club", "efootball",
                      "playstation", "steam"],
    "savings": ["sacco", "chama", "savings", "investment", "shares", "mmf", "ziidi"],
    "business": ["till", "lipa na mpesa", "paybill", "buy goods", "pochi la biashara", "pochi"],
}
CATEGORIES = tuple(MERCHANT_CATEGORIES) + ("personal", "other")

_SUBSTRING_KEYWORDS = frozenset({
    "java", "kfc", "naivas", "quickmart", "carrefour", "kplc", "safaricom", "airtel", "telkom", "wifi",
    "jumia", "kilimall", "pharmacy", "hospital", "netflix", "spotify", "showmax", "efootball", "sacco",
    "equity", "mshwari", "fuliza", "supermarket", "wholesale", "butchery", "dstv", "gotv", "zuku",
    "playstation",
})

_RECIPIENT_TRIGGERS = [
    r"paid to\s+",
    r"sent to\s+",
    r"pay to\s+",
    r"received\s+Ksh\s?[\d,.]+\s+from\s+",
    r"Give\s+Ksh\s?[\d,.]+\s+cash\s+to\s+",
    r"Withdraw\s+Ksh\s?[\d,.]+\s+from\s+",
    r"\bfrom\s+",
    r"\bto\s+",
    r"\bfor\s+",
]
_NAME_BOUNDARY_RE = re.compile(
    r"([A-Za-z][A-Za-z0-9\s\.\-'\u2019\\&\(\)_]{0,88}?)"
    r"(?=\s+(?:on\b|for\b|New\s+M-?PESA\b)|\s+[\d\*]{3,}|[.,]\s|[.,]$|$)",
    re.IGNORECASE,
)
_AGENT_PREFIX_RE = re.compile(r"^[\d]+\s*-\s*")
_PHONE_RE = re.compile(r"(?<![\d*])((?:\+?254|0)[17]\d{2}(?:\d{6}|\*{3}\d{3}))(?!\d)")
_BODY_DATE_RE = re.compile(
    r"(\d{1,2})/(\d{1,2})/(\d{2,4})\s+at\s+(\d{1,2}):(\d{2})\s*([AP]M)", re.IGNORECASE,
)
_ISO_BODY_DATE_RE = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})\s+at\s+(\d{1,2}):(\d{2})(?::(\d{2}))?", re.IGNORECASE,
)
_ACCOUNT_RE = re.compile(r"for account\s+(.+?)\s+on\s+\d{1,2}/\d{1,2}/\d{2,4}", re.IGNORECASE)
_NON_TRANSACTION_RE = re.compile(
    r"(?:account\s+)?balance was|"
    r"you have cancelled the transaction|"
    r"transaction failed|"
    r"cannot complete|"
    r"do not have enough money|"
    r"do not have sufficient funds|"
    r"insufficient funds|"
    r"request (?:has\s+)?(?:been\s+)?cancelled|"
    r"invalid input|"
    r"unable to process|"
    r"has not joined the service|"
    r"declined reversal|"
    r"wrong pin|"
    r"^\s*failed\b|"
    r"fuliza m-?pesa amount is|"
    r"used to (?:fully|partially) pay your outstanding fuliza|"
    r"cannot receive airtime|"
    r"sim card has been activated",
    re.IGNORECASE | re.MULTILINE,
)
_TX_HEADER_RE = re.compile(r"^\W*(?:(?i:congratulations)\W+)?([A-Z0-9]{10})\s+(?i:confirmed)\b")
_REVERSAL_RE = re.compile(r"reversal of transaction|has been reversed|successfully reversed", re.IGNORECASE)
_JUMBE_RE = re.compile(r"\bJumbeID\b|\bYou sent\s*:", re.IGNORECASE)
_JUMBE_RECIPIENT_RE = re.compile(
    r"(?:Paid to|Sent to|Received from|From)\s*:\s*(.+?)\s*(?:\r?\n|$)", re.IGNORECASE,
)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_MONEY_RE = r"(?:Ksh|KES)\.?\s?(\d[\d,]*(?:\.\d+)?)"


@dataclass(frozen=True)
class ParsedTransaction:
    transaction_id: str
    occurred_at: datetime
    type: str
    amount: Decimal
    balance: Decimal | None
    fee: Decimal
    counterparty: str
    counterparty_phone_masked: str | None
    category: str


def sanitize_text(text: str) -> str:
    cleaned = _CONTROL_CHARS_RE.sub(" ", text or "")
    return cleaned.encode("utf-8", "replace").decode("utf-8")


def _decimal(raw: str) -> Decimal | None:
    if len(raw) > 24:
        return None
    try:
        value = Decimal(raw.replace(",", ""))
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    try:
        return value.quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def _extract_amount(body: str) -> Decimal | None:
    matches = list(re.finditer(r"(?<![A-Za-z0-9])" + _MONEY_RE, body, re.IGNORECASE))
    if not matches:
        return None
    first = _decimal(matches[0].group(1))
    if first is None:
        return None
    if first > 0:
        return first
    for m in matches[1:]:
        value = _decimal(m.group(1))
        if value is not None and value > 0:
            return value
    return first


def _extract_fee(body: str) -> Decimal:
    m = re.search(r"transaction\s*(?:cost|fee),?\s*" + _MONEY_RE, body, re.IGNORECASE)
    if not m:
        return Decimal("0.00")
    return _decimal(m.group(1)) or Decimal("0.00")


def _extract_balance(body: str) -> Decimal | None:
    for pattern in (r"balance\s+is\s+" + _MONEY_RE, r"balance[:\s]+" + _MONEY_RE):
        m = re.search(pattern, body, re.IGNORECASE)
        if m:
            value = _decimal(m.group(1))
            if value is not None:
                return value
    return None


def _determine_type(body: str) -> str:
    lower = body.lower()
    if _JUMBE_RE.search(body):
        return "credit" if re.search(r"you received\s*:", lower) else "payment"
    if _REVERSAL_RE.search(body):
        return "credit" if re.search(r"credited to your m-?pesa", lower) else "debit"
    if re.search(r"give\s+ksh\s?[\d,.]+\s*cash\s+to", lower):
        return "credit"
    if re.search(r"withdraw\s+ksh|ksh\s?[\d,.]+\s+withdrawn|withdrew|cash out", lower):
        return "withdrawal"
    if re.search(r"you have received|received ksh|money in", lower) or "is credited to your m-pesa" in lower:
        return "credit"
    if re.search(r"you bought ksh\s?[\d,.]+ of airtime", lower):
        return "airtime"
    if re.search(r"paid to|pay bill|paybill|buy goods|sent to|lipa na mpesa", lower):
        return "payment"
    if re.search(r"airtime|data bundle|bundle", lower):
        return "airtime"
    if re.search(r"transferred|sent ksh|transfer", lower):
        return "transfer"
    return "debit"


def _extract_counterparty(body: str, tx_type: str) -> str:
    lower = body.lower()
    if _REVERSAL_RE.search(body):
        return "M-Pesa Reversal"
    if tx_type == "airtime" and re.search(r"you bought", lower):
        return "Airtime"

    if _JUMBE_RE.search(body):
        jumbe = _JUMBE_RECIPIENT_RE.search(body)
        if jumbe:
            name = re.sub(r"\s+", " ", jumbe.group(1)).strip(" .-")
            if len(name) >= 2 and re.search(r"[A-Za-z]", name):
                return name.title()

    for trigger in _RECIPIENT_TRIGGERS:
        m = re.search(trigger, body, re.IGNORECASE)
        if not m:
            continue
        tail = _AGENT_PREFIX_RE.sub("", body[m.end():])
        name_match = _NAME_BOUNDARY_RE.match(tail)
        if not name_match:
            continue
        name = re.sub(r"\s+", " ", name_match.group(1).replace("\\", "")).strip(" .-")
        if len(name) >= 2 and re.search(r"[A-Za-z]", name):
            if name.lower() == "m-pesa card":
                account = _ACCOUNT_RE.search(body)
                merchant = ""
                if account:
                    merchant = re.sub(r"\s+", " ", re.sub(r"\bg\.co/\S+", "", account.group(1))).strip(" .-")
                if merchant:
                    return merchant.title()
            return name.title()
    return "Unknown"


def _mask_phone(body: str) -> str | None:
    m = _PHONE_RE.search(body)
    if not m:
        return None
    phone = m.group(1)
    if "*" in phone:
        return phone
    return phone[:4] + "***" + phone[-3:]


def _keyword_matches(text: str, keyword: str) -> bool:
    if keyword in _SUBSTRING_KEYWORDS:
        return keyword in text
    return re.search(rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])", text) is not None


def _categorize(body: str, counterparty: str, tx_type: str, has_phone: bool) -> str:
    body_lower = body.lower()
    if tx_type == "withdrawal" or re.search(r"give\s+ksh\s?[\d,.]+\s*cash\s+to", body_lower):
        return "banking"
    if _REVERSAL_RE.search(body):
        return "other"

    account_match = _ACCOUNT_RE.search(body)
    account = account_match.group(1) if account_match else ""
    text = f"{counterparty or ''} {account}".lower()

    if tx_type == "credit":
        if "airtel money" in text or has_phone:
            return "personal"
        for category in ("banking", "savings", "education"):
            if any(_keyword_matches(text, k) for k in MERCHANT_CATEGORIES[category]):
                return category
        return "other"

    for category, keywords in MERCHANT_CATEGORIES.items():
        if any(_keyword_matches(text, k) for k in keywords):
            return category
    if tx_type == "airtime":
        return "utilities"
    if has_phone and not account_match and tx_type in ("payment", "transfer"):
        return "personal"
    if tx_type == "payment" and not account_match:
        if re.search(r"\bpaid to\b", body_lower):
            return "business"
        if re.search(r"\bsent to\b", body_lower):
            return "personal"
    return "other"


def _body_datetime(body: str) -> datetime | None:
    m = _BODY_DATE_RE.search(body)
    if m:
        day, month, year, hour, minute, meridiem = m.groups()
        year_i = int(year)
        if year_i < 100:
            year_i += 2000
        hour_i = int(hour) % 12 + (12 if meridiem.upper() == "PM" else 0)
        try:
            return datetime(year_i, int(month), int(day), hour_i, int(minute), tzinfo=NAIROBI)
        except ValueError:
            return None
    m = _ISO_BODY_DATE_RE.search(body)
    if not m:
        return None
    year, month, day, hour, minute, second = m.groups()
    try:
        return datetime(int(year), int(month), int(day), int(hour), int(minute), int(second or 0), tzinfo=NAIROBI)
    except ValueError:
        return None


def _resolve_time(sent_at_ms: int | None, body: str, now: datetime) -> datetime | None:
    received = None
    if isinstance(sent_at_ms, int) and not isinstance(sent_at_ms, bool) and sent_at_ms > 0:
        try:
            received = datetime.fromtimestamp(sent_at_ms / 1000, timezone.utc)
        except (OverflowError, OSError, ValueError):
            received = None
    in_body = _body_datetime(body)

    chosen = received
    if received is not None and in_body is not None and abs(received - in_body) > timedelta(minutes=10):
        chosen = in_body
    elif received is None:
        chosen = in_body
    if chosen is None:
        return None
    chosen = chosen.astimezone(timezone.utc)
    if chosen > now + timedelta(days=1):
        chosen = now
    if chosen < EARLIEST_DATE:
        return None
    return chosen


def parse_message(body: str, sent_at_ms: int | None, now: datetime | None = None) -> ParsedTransaction | None:
    if not isinstance(body, str):
        return None
    body = sanitize_text(body).strip()
    if not body or len(body) > MAX_BODY_CHARS:
        return None
    if not re.search(r"M-PESA|MPESA|Ksh|KSh", body, re.IGNORECASE):
        return None
    if _NON_TRANSACTION_RE.search(body):
        return None

    header = _TX_HEADER_RE.match(body)
    if not header:
        return None
    amount = _extract_amount(body)
    if amount is None or amount <= 0 or amount > MAX_AMOUNT:
        return None

    now = now or datetime.now(timezone.utc)
    occurred_at = _resolve_time(sent_at_ms, body, now)
    if occurred_at is None:
        return None

    tx_type = _determine_type(body)
    counterparty = _extract_counterparty(body, tx_type)[:120]
    phone = _mask_phone(body)
    balance = _extract_balance(body)
    if balance is not None and (balance < 0 or balance > MAX_AMOUNT):
        balance = None

    return ParsedTransaction(
        transaction_id=header.group(1),
        occurred_at=occurred_at,
        type=tx_type,
        amount=amount,
        balance=balance,
        fee=min(_extract_fee(body), MAX_AMOUNT),
        counterparty=counterparty,
        counterparty_phone_masked=phone,
        category=_categorize(body, counterparty, tx_type, phone is not None),
    )
