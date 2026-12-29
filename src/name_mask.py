import re
from typing import Dict, Iterable, Tuple

from src.chat_common import CATEGORY_SYNONYMS
from src.local_qa import _STOP, _VOCAB_SET, BRAND_WORDS
from src.parse_sms import MpesaParser

_PHONE_RE = re.compile(r'(?<!\d)(?:\+?254|0)[17]\d{8}(?!\d)')
_LABEL_RE = re.compile(r'\bpayee[ _-]?(\d{1,4})\b', re.IGNORECASE)
_PLAIN_WORDS = _STOP | _VOCAB_SET | BRAND_WORDS | set(MpesaParser.CATEGORIES) | {
    word for words in CATEGORY_SYNONYMS.values() for phrase in words for word in phrase.split()
} | {'pesa', 'mpesa', 'cleared', 'account', 'limited', 'payment', 'payments', 'financial', 'history', 'recent', 'daily'}
_TRUNCATED = (30, 40, 80)


class NameMask:
    def __init__(self, names: Iterable[str]):
        full, words = set(), set()
        for raw in names:
            name = re.sub(r'\s+', ' ', str(raw or '')).strip()
            if len(name) < 3 or name.lower() == 'unknown' or set(re.findall(r'[a-z]+', name.lower())) <= _PLAIN_WORDS:
                continue
            full.add(name.lower())
            full.update(name[:size].strip().lower() for size in _TRUNCATED if len(name) > size)
            words.update(w for w in re.findall(r'[a-z]{3,}', name.lower()) if w not in _PLAIN_WORDS)
        ordered = sorted(full, key=len, reverse=True) + sorted(words - full, key=len, reverse=True)
        self._pattern = re.compile(
            r'(?<![a-z0-9])(?:' + '|'.join(re.escape(n) for n in ordered) + r')(?![a-z0-9])', re.IGNORECASE,
        ) if ordered else None

    def hide(self, text: str) -> Tuple[str, Dict[int, str]]:
        text = _PHONE_RE.sub('[phone number]', text)
        if self._pattern is None:
            return text, {}
        numbers: Dict[str, int] = {}
        shown: Dict[int, str] = {}

        def swap(match: re.Match) -> str:
            key = match.group(0).lower()
            if key not in numbers:
                numbers[key] = len(numbers) + 1
                shown[numbers[key]] = match.group(0)
            return f'Payee {numbers[key]}'

        return self._pattern.sub(swap, text), shown

    @staticmethod
    def show(text: str, shown: Dict[int, str], sql: bool = False) -> str:
        def swap(match: re.Match) -> str:
            name = shown.get(int(match.group(1)))
            if name is None:
                return match.group(0)
            if not sql:
                return name
            label = match.group(0)
            name = name.replace("'", "''")
            return name.lower() if label.islower() else name.upper() if label.isupper() else name

        return _LABEL_RE.sub(swap, text) if shown else text
