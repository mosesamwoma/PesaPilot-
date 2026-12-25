from __future__ import annotations

import csv
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import re

import pandas as pd

from src.parse_sms import MpesaParser

logger = logging.getLogger(__name__)

_FAILED_RE = re.compile(
    r'\bfailed\b|sufficient funds|do not have enough money|cancelled the transaction|wrong pin|'
    r'declined reversal|unable to process|invalid input', re.IGNORECASE,
)
MAX_FILE_BYTES = 80 * 1024 * 1024
MAX_FILES = 200
MAX_FIELD_CHARS = 5000
EXPECTED_COLUMNS = ('code', 'received_at_ms', 'received_at', 'sender', 'body')


@dataclass
class LoadReport:
    folder: str
    files: List[str] = field(default_factory=list)
    messages: int = 0
    transactions: int = 0
    not_transactions: int = 0
    duplicates: int = 0
    wrong_sender: int = 0
    failed: int = 0
    balance_checks: int = 0
    problems: List[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = [f'{self.transactions:,} transactions from {len(self.files)} file(s)']
        if self.duplicates:
            parts.append(f'{self.duplicates:,} repeats ignored')
        if self.balance_checks:
            parts.append(f'{self.balance_checks:,} balance checks used only to keep your balance current')
        if self.not_transactions:
            parts.append(f'{self.not_transactions:,} messages that are not transactions skipped'
                         + (f' ({self.failed:,} failed or cancelled attempts)' if self.failed else ''))
        if self.wrong_sender:
            parts.append(f'{self.wrong_sender:,} messages from other senders ignored')
        return ', '.join(parts)


def _csv_files(folder: Path) -> List[Path]:
    if not folder.is_dir():
        return []
    root = folder.resolve()
    found: List[Path] = []
    for entry in sorted(folder.iterdir()):
        if entry.suffix.lower() != '.csv' or entry.name.startswith('.'):
            continue
        try:
            resolved = entry.resolve()
        except OSError:
            continue
        if root not in resolved.parents or not resolved.is_file():
            continue
        found.append(resolved)
    return found[:MAX_FILES]


def data_signature(folder: str | os.PathLike) -> str:
    parts = []
    for path in _csv_files(Path(folder)):
        try:
            stat = path.stat()
        except OSError:
            continue
        parts.append(f'{path.name}:{stat.st_size}:{int(stat.st_mtime)}')
    return '|'.join(parts)


def _read_rows(path: Path, report: LoadReport) -> List[Dict[str, str]]:
    try:
        size = path.stat().st_size
    except OSError:
        report.problems.append(f'{path.name}: could not be read')
        return []
    if size > MAX_FILE_BYTES:
        report.problems.append(f'{path.name}: larger than {MAX_FILE_BYTES // (1024 * 1024)} MB, skipped')
        return []
    csv.field_size_limit(MAX_FIELD_CHARS * 4)
    rows: List[Dict[str, str]] = []
    try:
        with path.open('r', encoding='utf-8-sig', newline='') as handle:
            reader = csv.DictReader(handle)
            names = [str(n or '').strip().lower() for n in (reader.fieldnames or [])]
            if 'body' not in names:
                report.problems.append(f'{path.name}: no "body" column, so it is not a PesaPilot- export')
                return []
            reader.fieldnames = names
            for row in reader:
                rows.append({k: (v or '') for k, v in row.items() if k})
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        kept = f'only the first {len(rows):,} messages could be read' if rows else 'the file could not be read'
        report.problems.append(f'{path.name}: {kept} ({type(exc).__name__}). Export it again.')
    return rows


def _to_int(value: str) -> Optional[int]:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def load_folder(folder: str | os.PathLike) -> tuple[pd.DataFrame, LoadReport]:
    path = Path(folder)
    report = LoadReport(folder=str(path))
    parser = MpesaParser()
    best: Dict[str, dict] = {}

    for csv_path in _csv_files(path):
        rows = _read_rows(csv_path, report)
        if not rows:
            continue
        report.files.append(csv_path.name)
        for row in rows:
            body = row.get('body', '')[:MAX_FIELD_CHARS]
            if not body.strip():
                continue
            report.messages += 1
            sender = row.get('sender', '').strip()
            if sender and not MpesaParser.is_mpesa_sender(sender):
                report.wrong_sender += 1
                continue
            record = parser.parse_message(body, _to_int(row.get('received_at_ms', '')))
            if record is None:
                report.not_transactions += 1
                if _FAILED_RE.search(body):
                    report.failed += 1
                continue
            tx_id = record['transaction_id']
            known = best.get(tx_id)
            if known is not None:
                report.duplicates += 1
                if known.get('balance') is None and record.get('balance') is not None:
                    best[tx_id] = record
                continue
            best[tx_id] = record

    report.balance_checks = sum(1 for record in best.values() if record.get('type') == 'balance')
    report.transactions = len(best) - report.balance_checks
    if not best:
        return pd.DataFrame(), report
    frame = pd.DataFrame(list(best.values()))
    frame['timestamp'] = pd.to_datetime(frame['timestamp'], format='ISO8601', errors='coerce')
    frame = frame.dropna(subset=['timestamp']).sort_values('timestamp', ascending=False).reset_index(drop=True)
    return frame, report
