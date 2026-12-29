import hmac
import logging
import os
import re
import threading
import time
from collections import deque
from typing import Deque, Dict, Optional

_PLACEHOLDER_RE = re.compile(
    r'^(?:'
    r'change[-_ ]?me.*'
    r'|.*your[-_ ]?(?:groq[-_ ]?)?(?:api[-_ ]?)?(?:key|token|password|secret)[-_ ]?here.*'
    r'|x{3,}'
    r'|<.*>'
    r'|todo|example|password|secret|test-key|pesapilot'
    r')$',
    re.IGNORECASE,
)


def is_placeholder(value: Optional[str]) -> bool:
    cleaned = (value or '').strip()
    return not cleaned or bool(_PLACEHOLDER_RE.match(cleaned))


def load_internal_token() -> str:
    token = os.getenv('PP_INTERNAL_TOKEN', '').strip()
    if is_placeholder(token) or len(token) < 32 or len(set(token)) < 12:
        raise RuntimeError(
            "PP_INTERNAL_TOKEN must be a random secret of at least 32 characters. "
            "Run scripts/gen-secrets.sh to create one."
        )
    return token


def token_matches(supplied: Optional[str], expected: str) -> bool:
    if not supplied or not expected:
        return False
    return hmac.compare_digest(supplied.encode('utf-8'), expected.encode('utf-8'))


def extract_token(headers) -> Optional[str]:
    supplied = headers.get('x-api-key')
    if supplied:
        return supplied.strip()
    scheme, _, credential = (headers.get('authorization') or '').partition(' ')
    if scheme.lower() == 'bearer' and credential.strip():
        return credential.strip()
    return None


PIN_RE = re.compile(r'^[0-9]{4,12}$')
WEAK_PINS = frozenset({
    '0000', '1111', '2222', '3333', '4444', '5555', '6666', '7777', '8888', '9999', '1234', '4321',
    '0123', '3210', '1212', '2580', '1122', '12345', '54321', '123456', '654321', '000000', '111111',
    '1234567', '12345678', '123456789', '0000000', '00000000',
})


def pin_problem(pin: str) -> Optional[str]:
    if not PIN_RE.fullmatch(pin):
        return 'A PIN is 4 to 12 digits.'
    if pin in WEAK_PINS:
        return 'That PIN is too easy to guess. Choose another one.'
    return None


_CONTROL_CHARS_RE = re.compile(r'[\x00-\x1f\x7f-\x9f\u2028\u2029\u200b-\u200f\u202a-\u202e\u2066-\u2069]+')


_NEWLINE_SAFE_CONTROL_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\u200b-\u200f\u202a-\u202e\u2066-\u2069]+')


def sanitize_for_prompt(value, limit: int = 80) -> str:
    cleaned = _CONTROL_CHARS_RE.sub(' ', str(value if value is not None else ''))
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned[:limit]


def sanitize_multiline(value, limit: int = 2000) -> str:
    cleaned = _NEWLINE_SAFE_CONTROL_RE.sub(' ', str(value if value is not None else ''))
    cleaned = cleaned.replace('\r\n', '\n').replace('\r', '\n')
    cleaned = re.sub(r'[ \t]+', ' ', cleaned)
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned).strip()
    return cleaned[:limit]


class SlidingWindowLimiter:

    def __init__(self, max_events: int, window_seconds: float, max_keys: int = 4096):
        self.max_events = max(1, int(max_events))
        self.window = float(window_seconds)
        self.max_keys = max_keys
        self._events: Dict[str, Deque[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> Deque[float]:
        events = self._events.setdefault(key, deque())
        cutoff = now - self.window
        while events and events[0] <= cutoff:
            events.popleft()
        return events

    def _evict_if_full(self, now: float) -> None:
        if len(self._events) < self.max_keys:
            return
        for stale in [k for k, e in self._events.items() if not e or e[-1] <= now - self.window]:
            del self._events[stale]
        while len(self._events) >= self.max_keys:
            del self._events[next(iter(self._events))]

    def hit(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            self._evict_if_full(now)
            events = self._prune(key, now)
            if len(events) >= self.max_events:
                return False
            events.append(now)
            return True

    def blocked(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            events = self._events.get(key)
            if events is None:
                return False
            return len(self._prune(key, now)) >= self.max_events

    def retry_after(self, key: str) -> int:
        now = time.monotonic()
        with self._lock:
            events = self._events.get(key)
            if not events:
                return 1
            return max(1, int(self.window - (now - events[0])) + 1)


_SECRET_PATTERNS = [
    re.compile(r'gsk_[A-Za-z0-9]{8,}'),
    re.compile(r'(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}'),
    re.compile(r'(?i)(password|passwd|pwd|api[_-]?key|token|secret)(["\']?\s*[:=]\s*["\']?)[^\s"\',;&]{4,}'),
    re.compile(r'(?i)(postgres(?:ql)?://[^:/\s]+:)[^@\s]+(@)'),
    re.compile(r'(?<!\d)\d{4,12}\s*[-–—]\s*(?=[A-Z0-9]{10}\b)'),
]


def redact_secrets(text: str) -> str:
    out = str(text)
    out = _SECRET_PATTERNS[0].sub('gsk_***', out)
    out = _SECRET_PATTERNS[1].sub(r'\1***', out)
    out = _SECRET_PATTERNS[2].sub(r'\1\2***', out)
    out = _SECRET_PATTERNS[3].sub(r'\1***\2', out)
    out = _SECRET_PATTERNS[4].sub('[REDACTED]-', out)
    return out


_factory_installed = False


def install_log_redaction() -> None:
    global _factory_installed
    if _factory_installed:
        return
    previous = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        try:
            message = record.getMessage()
        except Exception:
            return record
        cleaned = redact_secrets(message)
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        if record.exc_info and record.exc_info[1] is not None:
            record.exc_text = redact_secrets(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        return record

    logging.setLogRecordFactory(factory)
    _factory_installed = True
