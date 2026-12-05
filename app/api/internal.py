from __future__ import annotations

import base64
import logging
import re
import secrets
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Literal, Optional, Union

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import (
    BodyLimitMiddleware,
    HostGuardMiddleware,
    SecurityHeadersMiddleware,
    analyzer_for,
    audit,
    clip as _clip,
    limit_ai,
    require_internal,
    too_many,
)
from app.config import database, env, env_int, public_base_url
from src import assistant, chart_generator, local_qa
from src.chat_common import (
    budget_status_text,
    daily_summary_text,
    detect_intent,
    help_text,
    parse_set_budget,
    period_summary_text,
)
from src.crypto import (
    encrypt_jid,
    format_device_code,
    generate_device_code,
    hash_device_code,
    hash_pin,
    hash_token,
    identity_hash,
    validate_keys,
    verify_pin,
)
from src.security import SlidingWindowLimiter, sanitize_for_prompt, sanitize_multiline
from src.timeutil import NAIROBI

logger = logging.getLogger(__name__)

DELETE_WINDOW_MINUTES = 15
PENDING_MINUTES = 10
MAX_IMAGE_BYTES = 1_500_000

PIN_RE = re.compile(r'^\d{4,12}$')
CODE_RE = re.compile(r'^[A-Za-z0-9_-]{8,128}$')
MANUAL_RE = re.compile(r'^\s*(\d{4,12})\s*[-\u2013\u2014]\s*([A-Za-z0-9]{10}\b.*)$', re.DOTALL)
PIN_DASH_RE = re.compile(r'^\s*\d{4,12}\s*[-\u2013\u2014]')
RAW_SMS_RE = re.compile(r'^\s*[A-Z0-9]{10}\s+Confirmed\b')
SMS_SPLIT_RE = re.compile(r'(?=(?<![A-Za-z0-9])[A-Z0-9]{10}\s+Confirmed\b)')
MAX_PASTED_SMS = 20
PENDING_SMS_CHARS = 640
TOGGLE_RE = re.compile(r'^(daily|weekly|monthly)\s+(on|off)$')
UNLINK_RE = re.compile(r'^unlink(?:\s+(all|\d{1,2}))?$')
DEVICE_CODE_TTL = 600
WEAK_PINS = frozenset({
    '0000', '1111', '2222', '3333', '4444', '5555', '6666', '7777', '8888', '9999', '1234', '4321',
    '0123', '3210', '1212', '2580', '1122', '12345', '54321', '123456', '654321', '000000', '111111',
    '1234567', '12345678', '123456789', '0000000', '00000000',
})

SIGNUPS_OPEN = env('PP_SIGNUPS_OPEN', 'true').lower() in ('1', 'true', 'yes', 'on')
MAX_USERS = env_int('PP_MAX_USERS', 500, 1, 100_000)
CONSENT_VERSION = env('PP_CONSENT_VERSION', '2026-11-v1')[:60]
SUPPORT_CONTACT = env('PP_SUPPORT_CONTACT', 'the PesaPilot- operator')[:120]
LLM_DAILY_LIMIT = env_int('PP_LLM_DAILY_LIMIT', 20, 0, 10000)
INBOUND_PER_MIN = env_int('PP_INBOUND_PER_MIN', 20, 0, 240)
GLOBAL_PER_MIN = env_int('PP_INBOUND_GLOBAL_PER_MIN', 1200, 0, 100_000)
UPLOAD_TTL = env_int('PP_UPLOAD_LINK_TTL_SECONDS', 900, 60, 3600)
LINK_TTL = env_int('PP_LINK_TTL_SECONDS', 3600, 60, 3600)

_sender_limiter = SlidingWindowLimiter(max(1, INBOUND_PER_MIN), 60, max_keys=16384)
_global_limiter = SlidingWindowLimiter(max(1, GLOBAL_PER_MIN), 60, max_keys=4)
_code_failures = SlidingWindowLimiter(5, 900, max_keys=16384)
_heavy = threading.BoundedSemaphore(env_int('PP_HEAVY_CONCURRENCY', 3, 1, 16))


class Identity(BaseModel):
    kind: Literal['pn', 'lid']
    value: str = Field(min_length=3, max_length=30)


class InboundPayload(BaseModel):
    ids: List[Identity] = Field(min_length=1, max_length=4)
    reply_jid: str = Field(min_length=3, max_length=120)
    message_id: str = Field(min_length=1, max_length=200)
    text: str = Field(max_length=4000)


class ClaimRequest(BaseModel):
    limit: int = Field(20, ge=1, le=100)


class AckRequest(BaseModel):
    delivered: bool


@dataclass
class Out:
    replies: List[str] = field(default_factory=list)
    images: List[Dict[str, str]] = field(default_factory=list)


Reply = Union[List[str], Out]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    validate_keys()
    public_base_url()
    database('pp_worker')
    yield


app = FastAPI(
    title='PesaPilot core API', version='2.1', lifespan=lifespan,
    docs_url=None, redoc_url=None, openapi_url=None,
)
app.add_middleware(BodyLimitMiddleware, default_bytes=256 * 1024, upload_bytes=256 * 1024)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(HostGuardMiddleware)


def _db():
    return database('pp_worker')


def _consent_text() -> str:
    return (
        'Welcome to PesaPilot-. I help you understand your M-Pesa spending.\n\n'
        'Your WhatsApp ID and transaction data stay on this server, tied to your account only. '
        f'Most questions are answered on this server. If the operator has switched on the optional AI service, free-form questions that need it are sent to an AI provider. Support: {SUPPORT_CONTACT}.\n\n'
        f'Reply "I AGREE" to consent to version {CONSENT_VERSION}.'
    )


BACKUP_APP_URL = 'https://play.google.com/store/apps/details?id=com.riteshsahu.SMSBackupRestore'


def _welcome_text() -> str:
    return (
        'You are all set. Next, load your M-Pesa history:\n'
        f'1. Install the SMS Backup & Restore app: {BACKUP_APP_URL}\n'
        '2. In the app, back up your messages to an XML file on your phone.\n'
        '3. Send "upload" here, enter your PIN and open the private one-time link to upload that file.\n'
        'Only the XML made by that app is accepted. You can upload a newer backup any time, for example '
        'once a week: transactions already stored are skipped. For a single new payment, just paste the '
        'M-Pesa message here and unlock with your PIN. A short summary also arrives every night at 10 PM; '
        'send "daily off" to stop it. Send "help" for everything else.'
    )


def _need_upload_text() -> str:
    return (
        'I can answer once your M-Pesa history is loaded.\n'
        f'1. Install the SMS Backup & Restore app: {BACKUP_APP_URL}\n'
        '2. Back up your messages to an XML file.\n'
        '3. Send "upload" here, enter your PIN and use the private one-time link to upload it.\n'
        'If you use the PesaSync app instead, send "link" and type the code it gives you into the app.'
    )


def _import_gate(db, uid: str, row: Dict) -> Optional[Reply]:
    if db.import_in_progress(uid):
        return ['Your upload is still being processed. Give it a minute, then ask again.']
    if db.transaction_count(uid) > 0:
        return None
    return [_need_upload_text()]


def _usage_text() -> str:
    return (
        'To add a transaction, paste the full M-Pesa message here and unlock with your PIN when asked. '
        'To add many at once, upload a newer SMS Backup & Restore file with "upload".'
    )


def _normalize(result: Reply) -> Out:
    return result if isinstance(result, Out) else Out(replies=list(result))


def _link(kind: str, token: str) -> str:
    base = public_base_url()
    return f'{base}/u/{token}' if kind == 'upload' else f'{base}/#t={token}'


def _issue_link(db, uid: str, kind: str) -> List[str]:
    token = secrets.token_hex(32)
    outcome = db.issue_link_token(uid, hash_token(token), UPLOAD_TTL if kind == 'upload' else LINK_TTL, kind)
    if outcome == 'busy':
        return ['An import is already in progress. Wait for it to finish, then check "summary".']
    if outcome != 'ok':
        return ['I could not create a link right now. Please try again.']
    audit(uid, f'link_{kind}', role='pp_worker')
    if kind == 'upload':
        return [f'Private one-time upload link (valid {UPLOAD_TTL // 60} minutes): {_link(kind, token)}']
    return [f'Private dashboard link (valid {LINK_TTL // 60} minutes): {_link(kind, token)}']


def _gate(db, uid: str, row: Dict, command: str) -> Reply:
    if row.get('pin_locked'):
        return ['Too many wrong PIN attempts. Try again later.']
    if row.get('pin_verified'):
        return _run_protected(db, uid, command)
    db.set_pending_command(uid, f'auth:{command}', PENDING_MINUTES)
    return ['For your security, send your 4-12 digit PIN, or "cancel".']


def _png_image(fig, caption: str) -> Optional[Dict[str, str]]:
    if fig is None:
        return None
    try:
        png = chart_generator.figure_to_png_bytes(fig)
    except Exception as exc:
        logger.warning('Chart rendering failed: %s', exc)
        return None
    if not png or len(png) > MAX_IMAGE_BYTES:
        return None
    return {'png_b64': base64.b64encode(png).decode('ascii'), 'caption': caption[:900]}


def _answer_question(uid: str, question: str) -> Reply:
    if len(question) < 2:
        return ['Please include a question, for example: how much did I spend on food?']
    analyzer = analyzer_for(uid, 'pp_worker')
    ai_enabled = bool(analyzer.groq.available)
    intent = detect_intent(question)[0]
    if intent == 'ask':
        frame = analyzer.get_frame()
        local = local_qa.answer(frame, question)
        if local is not None:
            return [_clip(local.text)]
        if not ai_enabled:
            return [_clip(local_qa.fallback_text(frame))]
    if ai_enabled and intent in ('ask', 'budget_plan', 'invest'):
        try:
            limit_ai(uid)
        except HTTPException:
            return ['You are sending questions too quickly. Please wait a minute.']
        db = _db()
        if LLM_DAILY_LIMIT > 0 and not db.consume_llm_quota(uid, LLM_DAILY_LIMIT):
            return ["You have used today's question allowance. Try again tomorrow."]
    if not _heavy.acquire(timeout=25):
        return ['I am busy with other requests. Please try again in a minute.']
    try:
        reply = assistant.answer(analyzer, question, dark=False, dashboard=False)
        text = _clip(reply.text) or 'I could not answer that right now.'
        image = _png_image(reply.fig, text) if reply.fig is not None else None
    except Exception:
        logger.exception('Question handling failed')
        return ['Sorry, I could not process that. Please try rephrasing it.']
    finally:
        _heavy.release()
    if image is not None:
        return Out(replies=[], images=[image])
    return [text]


def _format_stamp(value) -> str:
    if not value:
        return 'never'
    try:
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(NAIROBI).strftime('%d %b, %H:%M')
    except (TypeError, ValueError):
        return 'unknown'


def _devices_text(db, uid: str) -> Reply:
    devices = db.list_devices(uid)
    if not devices:
        return ['No phone is linked yet. Send "link" to connect the PesaSync app.']
    lines = ['Linked phones:']
    for index, device in enumerate(devices, start=1):
        lines.append(
            f'{index}. {sanitize_for_prompt(device["label"], 60)}: last sync {_format_stamp(device["last_sync_at"])}, '
            f'{int(device["saved_total"] or 0):,} new transactions received'
        )
    lines.append('Send "unlink 1" to remove one, or "unlink all".')
    return ['\n'.join(lines)]


def _issue_device_code(db, uid: str) -> Reply:
    code = generate_device_code()
    outcome = db.issue_device_code(uid, hash_device_code(code), DEVICE_CODE_TTL)
    if outcome == 'limit':
        return ['You already have the maximum of 5 linked phones. Send "unlink" to remove one first.']
    if outcome != 'ok':
        return ['I could not create a code right now. Try again in a minute.']
    audit(uid, 'device_code_issued', role='pp_worker')
    return [
        f'Your PesaSync code: {format_device_code(code)}\n'
        f'Open the PesaSync app and type it in. It works once and expires in {DEVICE_CODE_TTL // 60} minutes.'
    ]


def _unlink(db, uid: str, argument: str) -> Reply:
    devices = db.list_devices(uid)
    if not devices:
        return ['No phone is linked.']
    if argument == 'all':
        chosen = devices
    elif argument.isdigit():
        position = int(argument)
        if not 1 <= position <= len(devices):
            return [f'Choose a number between 1 and {len(devices)}. Send "devices" to see them.']
        chosen = [devices[position - 1]]
    elif len(devices) == 1:
        chosen = devices
    else:
        return _devices_text(db, uid)
    removed = 0
    for device in chosen:
        if db.revoke_device(uid, device['id']):
            removed += 1
            audit(uid, 'device_unlinked', {'device': device['id'], 'by': 'whatsapp'}, role='pp_worker')
    if removed == 0:
        return ['Nothing was unlinked.']
    return [f'Unlinked {removed} phone' + ('' if removed == 1 else 's') + '. It can no longer send transactions.']


def _run_protected(db, uid: str, command: str) -> Reply:
    stripped = command.strip()
    if stripped.startswith('ask:'):
        return _answer_question(uid, sanitize_for_prompt(stripped[4:], 500))
    if stripped.startswith('save:'):
        return _save_pasted(uid, stripped[5:])
    if stripped == 'upload':
        return _issue_link(db, uid, 'upload')
    if stripped == 'link':
        return _issue_device_code(db, uid)
    if stripped.startswith('unlink:'):
        return _unlink(db, uid, stripped[7:])
    if stripped == 'dashboard':
        return _issue_link(db, uid, 'dashboard')
    if stripped == 'pinchange':
        db.set_pending_command(uid, 'newpin', PENDING_MINUTES)
        return ['Send the new 4-12 digit PIN.']
    if stripped == 'delete':
        if db.set_delete_pending(uid, DELETE_WINDOW_MINUTES):
            return [f'Type DELETE within {DELETE_WINDOW_MINUTES} minutes to erase your account and data permanently. '
                    'Anything else cancels.']
        return ['Could not start deletion.']
    return ['Unknown command. Send "help" for the list.']


def _split_sms(text: str) -> List[str]:
    return [part.strip() for part in SMS_SPLIT_RE.split(text) if part.strip()][:MAX_PASTED_SMS]


def _save_pasted(uid: str, text: str) -> List[str]:
    messages = _split_sms(text)
    if not messages:
        return ['I could not find an M-Pesa message in that text.']
    analyzer = analyzer_for(uid, 'pp_worker')
    if len(messages) == 1:
        outcome = analyzer.parse_and_insert_sms(messages[0])
        audit(uid, 'sms_paste', {'count': 1, 'saved': bool(outcome.get('success'))}, role='pp_worker')
        return [_clip(outcome.get('summary') or outcome.get('error') or 'Could not save that message.')]
    saved = duplicate = failed = 0
    for message in messages:
        outcome = analyzer.parse_and_insert_sms(message)
        if outcome.get('success'):
            saved += 1
        elif outcome.get('error') == 'duplicate':
            duplicate += 1
        else:
            failed += 1
    audit(uid, 'sms_paste', {'count': len(messages), 'saved': saved}, role='pp_worker')
    parts = [f'Saved {saved} new transaction' + ('' if saved == 1 else 's') + '.']
    if duplicate:
        parts.append(f'{duplicate} already recorded.')
    if failed:
        parts.append(f'{failed} could not be read.')
    return [' '.join(parts)]


def _paste_entry(db, uid: str, row: Dict, text: str) -> Reply:
    blocked = _import_gate(db, uid, row)
    if blocked is not None:
        return blocked
    if row.get('pin_locked'):
        return ['Too many wrong PIN attempts. Try again later.']
    messages = _split_sms(text)
    if not messages:
        return ['I could not find an M-Pesa message in that text.']
    if row.get('pin_verified'):
        return _save_pasted(uid, text)
    kept: List[str] = []
    size = 0
    for message in messages:
        if size + len(message) + 1 > PENDING_SMS_CHARS:
            break
        kept.append(message)
        size += len(message) + 1
    if not kept:
        return ['That message is too long. Paste one M-Pesa message at a time.']
    db.set_pending_command(uid, 'auth:save:' + '\n'.join(kept), PENDING_MINUTES)
    note = '' if len(kept) == len(messages) else f' Only the first {len(kept)} will be saved; paste the rest afterwards.'
    return [f'To save {"this message" if len(kept) == 1 else f"these {len(kept)} messages"}, send your 4-12 digit PIN, or "cancel".{note}']


def _manual_entry(db, uid: str, row: Dict, pin: str, sms: str) -> List[str]:
    if row.get('pin_locked'):
        return ['Too many wrong PIN attempts. Try again later.']
    ok = verify_pin(pin, row.get('pin_hash'))
    result = db.record_pin_attempt(uid, ok, extend=False)
    if result == 'locked':
        return ['Too many wrong PIN attempts. Try again later.']
    if result != 'ok':
        return ['Incorrect PIN. Nothing was saved.']
    outcome = analyzer_for(uid, 'pp_worker').parse_and_insert_sms(sms)
    audit(uid, 'manual_entry', {'saved': bool(outcome.get('success'))}, role='pp_worker')
    text = outcome.get('summary') or outcome.get('error') or 'Could not save that SMS.'
    if outcome.get('success'):
        text += '\n\nFor safety, delete your message from this chat: it contains your PIN.'
    return [_clip(text)]


def _handle_active(db, uid: str, row: Dict, raw_text: str) -> Reply:
    text = sanitize_for_prompt(raw_text, 2000)
    stripped = text.strip()
    lowered = stripped.lower()
    pending = str(row.get('pending_command') or '')

    manual = MANUAL_RE.match(sanitize_multiline(raw_text, 2000))
    if manual:
        blocked = _import_gate(db, uid, row)
        if blocked is not None:
            return blocked
        return _manual_entry(db, uid, row, manual.group(1), manual.group(2))
    if PIN_DASH_RE.match(stripped):
        return [_usage_text()]
    if RAW_SMS_RE.match(sanitize_multiline(raw_text, 2000)):
        return _paste_entry(db, uid, row, sanitize_multiline(raw_text, 2000))

    if row.get('delete_pending'):
        if stripped.upper() == 'DELETE':
            ok = db.delete_user(uid)
            audit(uid, 'account_deleted', role='pp_worker')
            return ['Your account and data have been deleted.' if ok else 'Could not delete the account.']
        db.clear_pending(uid)
        pending = ''
        if lowered in ('cancel', 'no', 'stop'):
            return ['Deletion cancelled.']

    if pending.startswith('auth:'):
        if lowered in ('cancel', 'stop', 'no'):
            db.set_pending_command(uid, None)
            return ['Cancelled.']
        if not PIN_RE.fullmatch(stripped):
            db.set_pending_command(uid, None)
            return _handle_active(db, uid, dict(row, pending_command=None, delete_pending=False), raw_text)
        if row.get('pin_locked'):
            db.set_pending_command(uid, None)
            return ['Too many wrong PIN attempts. Try again later.']
        result = db.record_pin_attempt(uid, verify_pin(stripped, row.get('pin_hash')), extend=True)
        if result == 'locked':
            db.set_pending_command(uid, None)
            return ['Too many wrong PIN attempts. Try again later.']
        if result != 'ok':
            return ['Incorrect PIN. Try again, or send "cancel".']
        db.set_pending_command(uid, None)
        return _run_protected(db, uid, pending[5:])

    if pending == 'resetpin':
        if not PIN_RE.fullmatch(stripped):
            return ['Your PIN was reset. Send a new 4-12 digit PIN to continue.']
        if stripped in WEAK_PINS:
            return ['That PIN is too easy to guess. Choose another one.']
        db.set_pin(uid, hash_pin(stripped))
        db.set_pending_command(uid, None)
        audit(uid, 'pin_reset_completed', role='pp_worker')
        return ['Your new PIN is saved. You can use everything again.']

    if pending == 'newpin':
        if lowered in ('cancel', 'stop'):
            db.set_pending_command(uid, None)
            return ['Cancelled.']
        if not PIN_RE.fullmatch(stripped):
            db.set_pending_command(uid, None)
            return _handle_active(db, uid, dict(row, pending_command=None, delete_pending=False), raw_text)
        if stripped in WEAK_PINS:
            return ['That PIN is too easy to guess. Choose another one.']
        db.set_pin(uid, hash_pin(stripped))
        audit(uid, 'pin_changed', role='pp_worker')
        return ['Your PIN has been changed.']

    if PIN_RE.fullmatch(stripped):
        return ['Send a command first, then your PIN when asked.']
    if lowered in ('cancel', 'stop'):
        return ['Nothing to cancel.']
    if lowered in ('help', '/help', '?'):
        return [_clip(help_text(dashboard=False))]
    if lowered in ('upload', '/upload'):
        return _gate(db, uid, row, 'upload')
    if lowered in ('link', '/link', 'pair'):
        return _gate(db, uid, row, 'link')
    if lowered in ('devices', 'phones', 'sync', '/devices'):
        return _devices_text(db, uid)
    unlink = UNLINK_RE.match(lowered)
    if unlink:
        return _gate(db, uid, row, 'unlink:' + (unlink.group(1) or ''))
    if lowered in ('dashboard', '/dashboard'):
        return _gate(db, uid, row, 'dashboard')
    if lowered in ('pin', 'changepin', 'change pin'):
        return _gate(db, uid, row, 'pinchange')
    if lowered in ('delete', 'delete account', '/delete'):
        return _gate(db, uid, row, 'delete')
    toggle = TOGGLE_RE.match(lowered)
    if toggle:
        enabled = toggle.group(2) == 'on'
        db.set_summary_flag(uid, toggle.group(1), enabled)
        note = ' You will get it every night at 10 PM.' if toggle.group(1) == 'daily' and enabled else ''
        return [f'{toggle.group(1).title()} summaries are now {"on" if enabled else "off"}.{note}']
    if lowered.startswith('ask ') or lowered.startswith('/ask '):
        return _gate(db, uid, row, 'ask:' + stripped.split(None, 1)[1])
    intent, arg = detect_intent(lowered)
    if intent == 'smalltalk':
        return [local_qa.smalltalk_reply(lowered) or 'Hello! Send "help" to see what I can do.']
    blocked = _import_gate(db, uid, row)
    if blocked is not None:
        return blocked
    analyzer = analyzer_for(uid, 'pp_worker')
    if lowered.startswith('set budget'):
        parsed, error = parse_set_budget(stripped)
        if error or not parsed:
            return [_clip(error or 'Could not read that budget.')]
        result = analyzer.set_budget(parsed['category'], parsed['amount'], parsed['period'])
        if result.get('success'):
            unit = 'week' if parsed['period'] == 'weekly' else 'month'
            return [f"Budget set: {parsed['category'].title()} - KES {parsed['amount']:,.0f} per {unit}."]
        return [_clip(result.get('error') or 'Could not save that budget.')]
    if lowered in ('budget', 'budgets', 'my budgets'):
        return [_clip(budget_status_text(analyzer.get_budgets_overview()))]
    if lowered in ('alerts', 'budget-check', 'budget check'):
        alerts = analyzer.get_pending_budget_alerts()
        if not alerts:
            return ['No new budget alerts.']
        return [_clip('\n\n'.join(str(a.get('message') or 'Budget alert') for a in alerts))]
    if lowered in ('anomalies', 'unusual', 'unusual spending'):
        result = analyzer.get_smart_anomalies(days=90, force_refresh=False)
        flagged = result.get('anomalies') or []
        if not flagged:
            return [_clip(f"No unusual transactions found. {result.get('insight', '')}")]
        lines = [f'{len(flagged)} unusual transaction(s) in the last 90 days:']
        for item in flagged[:5]:
            reason = (item.get('reasons') or ['flagged'])[0]
            lines.append(f"KES {float(item.get('amount') or 0):,.0f} to {item.get('recipient') or 'unknown'} - {reason}")
        return [_clip('\n'.join(lines))]
    if lowered in ('today', 'daily summary', 'daily', '/today'):
        return [_clip(daily_summary_text(analyzer.db.get_today_summary()))]
    if lowered in ('week', 'weekly', 'weekly summary'):
        return [_clip(period_summary_text(analyzer.get_period_report('weekly'), 'weekly'))]
    if lowered in ('month', 'monthly', 'monthly summary'):
        return [_clip(period_summary_text(analyzer.get_period_report('monthly'), 'monthly'))]

    if intent == 'ask':
        frame = analyzer.get_frame()
        local = local_qa.answer(frame, stripped)
        if local is not None:
            return [_clip(local.text)]
        if not analyzer.groq.available:
            return [_clip(local_qa.fallback_text(frame))]
    return _gate(db, uid, row, 'ask:' + stripped)


def _handle_pending(db, uid: str, row: Dict, raw_text: str) -> List[str]:
    stripped = sanitize_for_prompt(raw_text, 200).strip()
    command = str(row.get('pending_command') or 'consent')
    if command == 'consent':
        if stripped.upper() not in ('I AGREE', 'AGREE'):
            return [_consent_text()]
        db.set_pending_command(uid, 'pin', 7 * 24 * 60)
        return ['Thank you. Choose a 4-12 digit PIN. You will use it to unlock sensitive actions and to add transactions.']
    if command == 'pin':
        if not PIN_RE.fullmatch(stripped):
            return ['PIN must be 4 to 12 digits.']
        if stripped in WEAK_PINS:
            return ['That PIN is too easy to guess. Choose another one.']
        db.activate_user(uid, hash_pin(stripped), CONSENT_VERSION)
        audit(uid, 'account_activated', role='pp_worker')
        return [_welcome_text()]
    db.set_pending_command(uid, 'consent', 7 * 24 * 60)
    return [_consent_text()]


@app.get('/healthz')
def healthz() -> Dict[str, str]:
    return {'status': 'ok'}


def _hashes(payload: InboundPayload) -> List[bytes]:
    hashes: List[bytes] = []
    for ident in payload.ids:
        value = re.sub(r'[^0-9]', '', ident.value)
        if value:
            digest = identity_hash(ident.kind, value)
            if digest not in hashes:
                hashes.append(digest)
    return hashes


def _empty(*replies: str) -> Dict[str, object]:
    return {'replies': list(replies), 'images': []}


@app.post('/internal/inbound')
def inbound(payload: InboundPayload, request: Request, _=Depends(require_internal)) -> Dict[str, object]:
    if GLOBAL_PER_MIN > 0 and not _global_limiter.hit('all'):
        raise too_many(_global_limiter, 'all')
    hashes = _hashes(payload)
    if not hashes:
        return _empty('I could not recognise that WhatsApp account.')
    sender = hashes[0].hex()
    if INBOUND_PER_MIN > 0 and not _sender_limiter.hit(sender):
        raise too_many(_sender_limiter, sender)

    db = _db()
    if db._execute(
        'INSERT INTO inbound_dedupe (message_id) VALUES (%s) ON CONFLICT DO NOTHING',
        (payload.message_id,), user_id=None,
    ) == 0:
        return _empty()

    jid_enc = encrypt_jid(payload.reply_jid)
    identified = db.identify(hashes, jid_enc)
    if identified is None or not identified.get('user_id'):
        candidate = sanitize_for_prompt(payload.text, 200).strip()
        if not CODE_RE.fullmatch(candidate):
            return _empty('Welcome to PesaPilot-. Send your invite code to get started.')
        if _code_failures.blocked(sender):
            return _empty('Too many attempts. Please try again later.')
        registered = db.register(hashes, jid_enc, candidate, SIGNUPS_OPEN, MAX_USERS)
        outcome = (registered or {}).get('outcome')
        if outcome in ('closed', 'full'):
            return _empty('Registration is closed right now. Please try again later.')
        if not registered or not registered.get('user_id'):
            _code_failures.hit(sender)
            return _empty('That invite code is not valid or has already been used.')
        uid = registered['user_id']
        if outcome == 'created':
            audit(uid, 'registered', role='pp_worker')
            return _empty(_consent_text())
    else:
        uid = identified['user_id']

    try:
        row = db.get_user_row(uid)
        if row is None:
            return _empty('Your account is no longer available.')
        audit(uid, 'inbound', {'message_id': payload.message_id[:60]}, role='pp_worker')
        if row.get('status') == 'active':
            out = _normalize(_handle_active(db, uid, row, payload.text))
        else:
            out = Out(replies=_handle_pending(db, uid, row, payload.text))
    except Exception:
        db._execute('DELETE FROM inbound_dedupe WHERE message_id = %s', (payload.message_id,), user_id=None)
        raise
    return {
        'replies': [_clip(r) for r in out.replies if _clip(r)][:5],
        'images': out.images[:1],
    }


@app.post('/internal/outbox/claim')
def claim_outbox(payload: ClaimRequest, _=Depends(require_internal)) -> Dict[str, List[Dict]]:
    return {'items': _db().claim_outbox(payload.limit)}


@app.post('/internal/outbox/{outbox_id}/ack')
def ack_outbox(outbox_id: int, payload: AckRequest, _=Depends(require_internal)) -> Dict[str, bool]:
    if outbox_id < 1 or outbox_id > 2**63 - 1:
        raise HTTPException(status_code=400, detail='Invalid id')
    return {'ok': _db().ack_outbox(outbox_id, payload.delivered)}


def app_factory() -> FastAPI:
    return app
