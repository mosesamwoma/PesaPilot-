from __future__ import annotations

import difflib
import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import pandas as pd

from src.frames import recipient_key
from src.parse_sms import MpesaParser

CUSTOM_CATEGORY_RE = re.compile(r'^[a-z]{3,20}$')
MAX_RULES = 5000

_SYNONYMS = {
    'food': ['groceries', 'grocery', 'eating', 'restaurant', 'lunch', 'dinner', 'meals', 'eats'],
    'transport': ['fare', 'fares', 'travel', 'matatu', 'fuel', 'boda', 'commute'],
    'utilities': ['utility', 'bills', 'bill', 'electricity', 'wifi', 'internet', 'airtime', 'data'],
    'banking': ['bank', 'loans', 'loan'],
    'shopping': ['shop', 'clothes', 'clothing', 'retail'],
    'health': ['medical', 'hospital', 'clinic', 'pharmacy', 'medicine'],
    'education': ['school', 'fees', 'tuition', 'study'],
    'entertainment': ['fun', 'leisure', 'games', 'betting', 'movies'],
    'savings': ['saving', 'sacco', 'chama', 'investment', 'invest'],
    'business': ['work', 'stock', 'supplies'],
    'grooming': ['salon', 'barber', 'beauty', 'haircut'],
    'housing': ['rent', 'landlord'],
    'merchants': ['merchant', 'till', 'tills'],
    'personal': ['family', 'friends', 'friend', 'people', 'gifts', 'gift'],
    'other': ['misc', 'miscellaneous', 'others'],
}


def resolve_category(text: str) -> Tuple[Optional[str], bool, Optional[str]]:
    cleaned = re.sub(r'\s+', ' ', re.sub(r'[^a-z ]', ' ', (text or '').lower())).strip()
    cleaned = re.sub(r'\bcategory\b', '', cleaned).strip()
    if not cleaned:
        return None, False, 'Tell me the category, for example: categorize Adan as food.'
    known = list(MpesaParser.CATEGORIES)
    if cleaned in known:
        return cleaned, False, None
    for category, words in _SYNONYMS.items():
        if cleaned in words:
            return category, False, None
    close = difflib.get_close_matches(cleaned, known + [w for ws in _SYNONYMS.values() for w in ws], n=1, cutoff=0.8)
    if close:
        word = close[0]
        if word in known:
            return word, False, None
        for category, words in _SYNONYMS.items():
            if word in words:
                return category, False, None
    single = cleaned.replace(' ', '')
    if ' ' in cleaned and len(cleaned.split()) > 2:
        return None, False, 'Use a short category name of one or two words, like food or side hustle.'
    if CUSTOM_CATEGORY_RE.fullmatch(single):
        return single, True, None
    return None, False, 'A category name must be 3 to 20 letters.'


def clean_rules(raw: object) -> Dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, str] = {}
    for key, value in raw.items():
        k = recipient_key(key)
        v = str(value or '').strip().lower()
        if k and k != 'unknown' and CUSTOM_CATEGORY_RE.fullmatch(v):
            out[k] = v
        if len(out) >= MAX_RULES:
            break
    return out


def apply_rules(frame: pd.DataFrame, rules: Dict[str, str]) -> pd.DataFrame:
    if frame is None or frame.empty or not rules:
        return frame
    if 'recipient_key' in frame.columns:
        keys = frame['recipient_key']
    else:
        keys = frame['recipient'].map(recipient_key)
    override = keys.map(rules)
    out = frame.copy()
    out['merchant_category'] = override.where(override.notna(), out['merchant_category'])
    return out


def match_recipients(frame: pd.DataFrame, target: str) -> List[str]:
    if frame is None or frame.empty:
        return []
    words = [w for w in re.findall(r'[a-z0-9&]+', (target or '').lower()) if len(w) >= 2]
    if not words:
        return []
    keys = frame['recipient_key'].dropna().unique().tolist()
    exact = recipient_key(target)
    if exact in keys:
        return [exact]
    hits = [k for k in keys if all(w in k.split() or (len(w) >= 4 and w in k) for w in words)]
    if hits:
        return hits[:200]
    vocab = {p for k in keys for p in k.split() if len(p) >= 4}
    fixed = []
    for w in words:
        if w in vocab or len(w) < 5:
            fixed.append(w)
            continue
        close = difflib.get_close_matches(w, list(vocab), n=1, cutoff=0.84)
        fixed.append(close[0] if close else w)
    return [k for k in keys if all(w in k.split() for w in fixed)][:200]


class RuleStore:

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self._lock = threading.Lock()

    def load(self) -> Dict[str, str]:
        try:
            raw = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        return clean_rules(raw.get('rules') if isinstance(raw, dict) else None)

    def save(self, rules: Dict[str, str]) -> None:
        cleaned = clean_rules(rules)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix='.rules-', suffix='.tmp')
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                    json.dump({'version': 1, 'rules': cleaned}, handle, indent=2, sort_keys=True)
                os.chmod(tmp, 0o600)
                os.replace(tmp, self.path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)

    def set_many(self, keys: Iterable[str], category: str) -> Dict[str, str]:
        rules = self.load()
        for key in keys:
            rules[recipient_key(key)] = category
        self.save(rules)
        return rules

    def remove_many(self, keys: Iterable[str]) -> Dict[str, str]:
        rules = self.load()
        for key in keys:
            rules.pop(recipient_key(key), None)
        self.save(rules)
        return rules
