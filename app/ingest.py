
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, BinaryIO, Dict, List, Optional, Tuple

from lxml import etree

from src.constants import INCOME_TYPES, SPENDING_TYPES
from src.parse_sms import MpesaParser
from src.timeutil import now_nairobi

BATCH_SIZE = 250
MAX_BODY_CHARS = 2000
EARLIEST = datetime(2007, 1, 1)

_TX_ID_RE = re.compile(r'^[A-Z0-9]{10}$')
_CATEGORY_RE = re.compile(r'^[a-z]{3,20}$')
_TYPES = frozenset(SPENDING_TYPES) | frozenset(INCOME_TYPES)


def _mask_phone(raw: Any) -> str | None:
    if raw is None:
        return None
    phone = str(raw).strip()
    if not phone or phone.lower() in ('none', 'nan', 'null'):
        return None
    if '*' in phone or len(phone) < 8:
        return phone[:20]
    return (phone[:4] + '***' + phone[-3:])[:20]


def _iso_timestamp(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _normalize(record: Dict[str, Any]) -> Dict[str, Any] | None:
    tx_id = str(record.get('transaction_id') or '').strip().upper()
    if not _TX_ID_RE.fullmatch(tx_id):
        return None

    try:
        amount = round(float(record.get('amount')), 2)
    except (TypeError, ValueError):
        return None
    if amount <= 0:
        return None

    tx_type = str(record.get('type') or 'debit').strip().lower()
    if tx_type not in _TYPES:
        tx_type = 'debit'

    category = re.sub(r'[^a-z]', '', str(record.get('merchant_category') or 'other').lower())[:20]
    if not _CATEGORY_RE.fullmatch(category):
        category = 'other'

    try:
        fee = max(0.0, round(float(record.get('transaction_cost') or 0), 2))
    except (TypeError, ValueError):
        fee = 0.0

    balance = None
    if record.get('balance') is not None:
        try:
            candidate = round(float(record['balance']), 2)
            if candidate >= 0:
                balance = candidate
        except (TypeError, ValueError):
            pass

    raw_timestamp = record.get('timestamp') or record.get('readable_date')
    if isinstance(raw_timestamp, datetime):
        naive = raw_timestamp.replace(tzinfo=None)
        if naive < EARLIEST or naive > now_nairobi() + timedelta(days=1):
            return None
    timestamp = _iso_timestamp(raw_timestamp)
    if timestamp is None:
        return None

    recipient = str(record.get('recipient') or 'Unknown').strip()[:120] or 'Unknown'
    return {
        'transaction_id': tx_id,
        'occurred_at': timestamp,
        'timestamp': timestamp,
        'type': tx_type,
        'amount': amount,
        'balance': balance,
        'transaction_cost': fee,
        'fee': fee,
        'recipient': recipient,
        'counterparty': recipient,
        'phone': _mask_phone(record.get('phone')),
        'merchant_category': category,
        'category': category,
    }


def parse_web_batch(messages: List[Dict[str, Any]],
                    parser: Optional[MpesaParser] = None) -> Tuple[List[Dict[str, Any]], int]:
    parser = parser or MpesaParser()
    normalized: List[Dict[str, Any]] = []
    rejected = 0
    for item in messages:
        if not isinstance(item, dict):
            rejected += 1
            continue
        body = item.get('b')
        if not isinstance(body, str) or not (10 <= len(body) <= 1000):
            rejected += 1
            continue
        record = parser._parse_sms_text(body)
        if record is None:
            rejected += 1
            continue
        raw_t = item.get('t')
        if isinstance(raw_t, (int, float)) and not isinstance(raw_t, bool) and raw_t > 0:
            record['timestamp'] = parser._parse_timestamp(str(int(raw_t)), '', body)
        result = _normalize(record)
        if result is None:
            rejected += 1
            continue
        normalized.append(result)
    return normalized, rejected


def _is_mpesa_sender(value: Any) -> bool:
    return isinstance(value, str) and re.sub(r'[^A-Z]', '', value.upper()) == 'MPESA'


def parse_device_batch(messages: List[Dict[str, Any]],
                       parser: Optional[MpesaParser] = None) -> Tuple[List[Dict[str, Any]], List[int]]:
    parser = parser or MpesaParser()
    rows: List[Dict[str, Any]] = []
    unreadable: List[int] = []
    for index, item in enumerate(messages):
        if not isinstance(item, dict) or not _is_mpesa_sender(item.get('sender')):
            unreadable.append(index)
            continue
        parsed, rejected = parse_web_batch([{'b': item.get('body'), 't': item.get('received_at_ms')}], parser)
        if rejected or not parsed:
            unreadable.append(index)
            continue
        rows.append(parsed[0])
    return rows, unreadable


def _consume(context, parser: MpesaParser, records: Dict[str, Dict[str, Any]], counters: List[int]) -> None:
    for _, elem in context:
        try:
            if not parser._is_inbound_mpesa(elem):
                continue
            counters[0] += 1
            if len(elem.get('body') or '') > MAX_BODY_CHARS:
                counters[1] += 1
                continue
            normalized = _normalize(parser._parse_sms(elem) or {})
            if normalized is None:
                counters[1] += 1
                continue
            tx_id = normalized['transaction_id']
            previous = records.get(tx_id)
            if previous is not None:
                counters[2] += 1
                if previous.get('balance') is None and normalized.get('balance') is not None:
                    records[tx_id] = normalized
                continue
            records[tx_id] = normalized
        finally:
            elem.clear()
            while elem.getprevious() is not None:
                parent = elem.getparent()
                if parent is None:
                    break
                del parent[0]


BACKUP_APP_ERROR = 'Only the XML backup made by the SMS Backup & Restore app is accepted.'


def _require_backup_format(fileobj: BinaryIO) -> None:
    head = fileobj.read(8192)
    fileobj.seek(0)
    if b'<smses' not in head or b'backup_set=' not in head:
        raise ValueError(BACKUP_APP_ERROR)


def parse_xml_batches(fileobj: BinaryIO, max_transactions: int) -> Tuple[List[List[Dict[str, Any]]], int, int, int]:
    _require_backup_format(fileobj)
    parser = MpesaParser()
    records: Dict[str, Dict[str, Any]] = {}
    counters = [0, 0, 0]
    context = etree.iterparse(
        fileobj,
        events=('end',),
        tag='sms',
        recover=True,
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        huge_tree=False,
    )
    try:
        _consume(context, parser, records, counters)
    except etree.LxmlError as exc:
        raise ValueError('That file is not a valid SMS backup XML.') from exc
    messages_seen, rejected, duplicates = counters
    if messages_seen == 0:
        raise ValueError(BACKUP_APP_ERROR)

    ordered = sorted(records.values(), key=lambda row: (row['timestamp'], row['transaction_id']))
    if len(ordered) > max_transactions:
        raise ValueError(
            f"File contains {len(ordered)} transactions; this account allows {max_transactions}."
        )

    batches = [ordered[i:i + BATCH_SIZE] for i in range(0, len(ordered), BATCH_SIZE)]
    return batches, messages_seen, rejected, duplicates
