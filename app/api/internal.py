from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import re
import secrets
from contextlib import asynccontextmanager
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
    require_internal,
    too_many,
)
from app.config import database, env, env_int, public_base_url
from app import conversation
from app.conversation import Out
from src import local_qa
from src.chat_common import SHORT_HELP, detect_intent, help_text
from src.crypto import (
    encrypt_jid,
    format_device_code,
    generate_device_code,
    hash_device_code,
    hash_token,
    identity_hash,
    validate_keys,
)
from src.security import PIN_RE, SlidingWindowLimiter, load_internal_token, sanitize_for_prompt, sanitize_multiline
from src.swahili import to_english
from src.timeutil import NAIROBI

logger = logging.getLogger(__name__)

DELETE_WINDOW_MINUTES = 15
PENDING_MINUTES = 10
MAX_AUDIO_BYTES = 1_000_000

CODE_RE = re.compile(r'^[A-Za-z0-9_-]{8,128}$')
PIN_DASH_RE = re.compile(r'^\s*\d{4,12}\s*[-\u2013\u2014]')
RAW_SMS_RE = re.compile(r'^\W*(?:Congratulations\W+)?[A-Z0-9]{10}\s+Confirmed\b', re.IGNORECASE)
TOGGLE_RE = re.compile(r'^(daily|weekly|monthly|private|reminders|business|voice)\s+(on|off)$')
UNLINK_RE = re.compile(r'^unlink(?:\s+(all|\d{1,2}))?$')
DEVICE_CODE_TTL = 600
SIGNUP_CODE_TTL = 1800
INVITE_RE = re.compile(r'^invite(?:\s+(.*?))??(?:\s+x(\d{1,3}))?(?:\s+(\d{1,2})d)?$', re.IGNORECASE)
USERS_RE = re.compile(r'^users(?:\s+(.+))?$', re.IGNORECASE)
NOTE_RE = re.compile(r'^note\s+([0-9a-f]{6,8})(?:\s+(.+))?$', re.IGNORECASE)
REVOKE_RE = re.compile(r'^revoke\s+(all|[0-9a-f]{6})$', re.IGNORECASE)
RESET_PIN_RE = re.compile(r'^reset\s+pin\s+([0-9a-f]{6,8})$', re.IGNORECASE)

SIGNUPS_OPEN = env('PP_SIGNUPS_OPEN', 'true').lower() in ('1', 'true', 'yes', 'on')
MAX_USERS = env_int('PP_MAX_USERS', 500, 1, 100_000)
CONSENT_VERSION = env('PP_CONSENT_VERSION', '2026-12-v2')[:60]
SUPPORT_CONTACT = env('PP_SUPPORT_CONTACT', 'the PesaPilot- operator')[:120]
INBOUND_PER_MIN = env_int('PP_INBOUND_PER_MIN', 20, 0, 240)
GLOBAL_PER_MIN = env_int('PP_INBOUND_GLOBAL_PER_MIN', 1200, 0, 100_000)
APP_DOWNLOAD_URL = env('PP_APP_DOWNLOAD_URL', '')[:300]
LINK_TTL = env_int('PP_LINK_TTL_SECONDS', 3600, 60, 3600)

_sender_limiter = SlidingWindowLimiter(max(1, INBOUND_PER_MIN), 60, max_keys=16384)
_global_limiter = SlidingWindowLimiter(max(1, GLOBAL_PER_MIN), 60, max_keys=4)
_code_failures = SlidingWindowLimiter(5, 900, max_keys=16384)


class Identity(BaseModel):
    kind: Literal['pn', 'lid']
    value: str = Field(min_length=3, max_length=30)


class InboundPayload(BaseModel):
    ids: List[Identity] = Field(min_length=1, max_length=4)
    reply_jid: str = Field(min_length=3, max_length=120)
    message_id: str = Field(min_length=1, max_length=200)
    text: str = Field(default='', max_length=4000)
    audio_b64: str = Field(default='', max_length=1_400_000)


class ClaimRequest(BaseModel):
    limit: int = Field(20, ge=1, le=100)


class AckRequest(BaseModel):
    delivered: bool


Reply = Union[List[str], Out]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    validate_keys()
    load_internal_token()
    public_base_url()
    database('pp_worker')
    yield


app = FastAPI(
    title='PesaPilot core API', version='2.1', lifespan=lifespan,
    docs_url=None, redoc_url=None, openapi_url=None,
)
app.add_middleware(BodyLimitMiddleware, default_bytes=1_500_000)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(HostGuardMiddleware)


def _db():
    return database('pp_worker')


def _consent_text() -> str:
    return (
        'Welcome to PesaPilot-. I help you understand your M-Pesa spending.\n\n'
        'Your WhatsApp ID and transaction data stay on this server, tied to your account only. '
        f'Most questions are answered on this server. If the operator has switched on the optional AI service, free-form questions that need it are sent to an AI provider, with the names from your messages replaced by labels like "Payee 1". Voice notes are only used if you turn them on. Support: {SUPPORT_CONTACT}.\n\n'
        f'Reply "I AGREE" to consent to version {CONSENT_VERSION}.'
    )


def _app_line() -> str:
    if APP_DOWNLOAD_URL:
        return f'Get the PesaPilot- app: {APP_DOWNLOAD_URL}'
    return 'Ask the administrator for the PesaPilot- app.'


def _welcome_text() -> str:
    return (
        'You are all set. Your phone is linked and I am reading your M-Pesa messages now, which can take a few minutes.\n'
        'To see anything about your money, ask here, then enter your PIN in the PesaPilot- app when I ask for it. '
        'New M-Pesa messages arrive on their own, and a short summary comes every day. Send "private on" to keep amounts out of it, or "daily off" to stop it. Send "help" for everything else.'
    )


def _need_data_text() -> str:
    return (
        'I can answer once your phone is connected.\n'
        f'1. {_app_line()}\n'
        '2. Open the app and allow SMS access.\n'
        '3. Send "link" here and type the code into the app.'
    )


def _retired_upload_text() -> str:
    return (
        'Uploading a backup file is not needed. The PesaPilot- app sends your M-Pesa messages by itself: '
        f'{_app_line()} Then send "link" here to connect it.'
    )


def _no_paste_text() -> str:
    return (
        'I do not take pasted M-Pesa messages. The PesaPilot- app on your phone sends every new message by itself, '
        'so there is nothing to type. If you included your PIN in that message, please delete it from this chat. '
        'To connect the app, send "link".'
    )


def _data_gate(db, uid: str, row: Dict) -> Optional[Reply]:
    if db.device_work_pending(uid):
        return ['Your phone is still sending your messages. Give it a minute, then ask again.']
    if db.transaction_count(uid) > 0:
        return None
    return [_need_data_text()]


def _normalize(result: Reply) -> Out:
    return result if isinstance(result, Out) else Out(replies=list(result))


def _issue_dashboard_link(db, uid: str) -> List[str]:
    token = secrets.token_hex(32)
    outcome = db.issue_link_token(uid, hash_token(token), LINK_TTL, 'dashboard')
    if outcome != 'ok':
        return ['I could not create a link right now. Please try again.']
    audit(uid, 'link_dashboard', role='pp_worker')
    return [
        f'Private account link (valid {LINK_TTL // 60} minutes). Copy it into PesaPilot- on Android: '
        f'{public_base_url()}/#t={token}'
    ]


def _gate(db, uid: str, row: Dict, command: str) -> Reply:
    if row.get('pin_locked'):
        return ['Too many wrong PIN attempts. Try again later.']
    if row.get('pin_verified'):
        return _run_protected(db, uid, row, command)
    db.set_pending_command(uid, f'auth:{command}', PENDING_MINUTES)
    if not db.list_devices(uid):
        return ['You enter your PIN in the PesaPilot- app, and no phone is linked to your account yet. Send *link* to connect it.']
    return [f'Open the PesaPilot- app and tap *Unlock WhatsApp chat*. Enter your PIN there within {PENDING_MINUTES} minutes and I will answer here.']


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
        return ['No phone is linked yet. Send "link" to connect the PesaPilot- app.']
    lines = ['Linked phones:']
    for index, device in enumerate(devices, start=1):
        lines.append(
            f'{index}. {sanitize_for_prompt(device["label"], 60)}: last sync {_format_stamp(device["last_sync_at"])}, '
            f'{int(device["saved_total"] or 0):,} new transactions received'
        )
    lines.append('Send "unlink 1" to remove one, or "unlink all".')
    return ['\n'.join(lines)]


def _issue_device_code(db, uid: str, ttl: int = DEVICE_CODE_TTL) -> List[str]:
    code = generate_device_code()
    outcome = db.issue_device_code(uid, hash_device_code(code), ttl)
    if outcome == 'limit':
        return ['You already have the maximum of 5 linked phones. Send "unlink" to remove one first.']
    if outcome != 'ok':
        return ['I could not create a code right now. Try again in a minute.']
    audit(uid, 'device_code_issued', role='pp_worker')
    return [
        'The next message is your code. Copy it, open the Sync tab in the PesaPilot- app and paste it there. '
        f'The app then asks for your PIN. The code works once and expires in {ttl // 60} minutes.',
        format_device_code(code),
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


def _run_protected(db, uid: str, row: Dict, command: str) -> Reply:
    stripped = command.strip()
    if stripped.startswith('run:'):
        return conversation.run(db, uid, row, stripped[4:])
    if stripped.startswith('admin:'):
        return _admin(db, uid, row, stripped[6:])
    if stripped == 'devices':
        return _devices_text(db, uid)
    if stripped.startswith('unlink:'):
        return _unlink(db, uid, stripped[7:])
    if stripped == 'dashboard':
        return _issue_dashboard_link(db, uid)
    if stripped == 'settings':
        return [_settings_text(row)]
    toggle = TOGGLE_RE.match(stripped)
    if toggle:
        return [_toggle(db, uid, toggle.group(1), toggle.group(2) == 'on')]
    if stripped == 'voice':
        return ['Unlocked. Please send your voice note again.']
    if stripped == 'unlocked':
        return ['Unlocked for 15 minutes. What would you like to know?']
    if stripped == 'delete':
        if db.set_delete_pending(uid, DELETE_WINDOW_MINUTES):
            return [f'Type DELETE within {DELETE_WINDOW_MINUTES} minutes to erase your account and data permanently. '
                    'Anything else cancels.']
        return ['Could not start deletion.']
    return ['Unknown command. Send "help" for the list.']


ADMIN_HELP = '''*Admin*
- *invite Kelvin*: a code for one person, valid 7 days. The name is a note only admins see
- *invite Church group x10 30d*: a code for 10 people, valid 30 days
- *invites*: codes that still work
- *revoke a1b2c3* or *revoke all*: cancel codes
- *users* or *users Kelvin*: who has joined
- *note a1b2c3 Kelvin, shop owner*: change the note on a user
- *reset pin a1b2c3*: let a user choose a new PIN
- *usage*: active users and questions
The 6 characters are the ID shown in each list.'''


def _admin_command(text: str) -> bool:
    return text.lower() in ('admin', 'invites', 'usage') or any(
        pattern.match(text) for pattern in (INVITE_RE, USERS_RE, NOTE_RE, REVOKE_RE, RESET_PIN_RE))


def _admin(db, uid: str, row: Dict, text: str) -> Reply:
    if not row.get('is_admin'):
        return ['Unknown command. Send "help" for the list.']
    lowered = text.lower()
    if lowered == 'usage':
        usage = db.admin_usage(uid)
        questions, missed = int(usage['questions']), int(usage['unanswered'])
        return [f'*Usage*\nRegistered users: {usage["users"]:,}\n'
                f'Active: {usage["today"]:,} today, {usage["week"]:,} in 7 days, {usage["month"]:,} in 30 days\n'
                f'Questions in 30 days: {questions:,}, not answered: {missed:,} ({missed / questions * 100 if questions else 0:.0f}%)']
    if lowered == 'invites':
        invites = db.admin_invites(uid)
        if not invites:
            return ['No invite codes are open. Send *invite Name* to create one.']
        return [_clip('\n'.join(['*Open invites*', *(
            f'- {i["id"]}: {i["note"] or "no note"}, {i["uses"]}/{i["max_uses"]} used, expires {_format_stamp(i["expires_at"])}'
            for i in invites), 'Codes are stored scrambled, so I cannot show them again. Send *revoke ID* to cancel one.']))]
    match = INVITE_RE.match(text)
    if match:
        note = (match.group(1) or '').strip()[:60]
        uses, days = int(match.group(2) or 1), int(match.group(3) or 7)
        if not 1 <= uses <= 100 or not 1 <= days <= 90:
            return ['An invite can be for 1 to 100 people and last 1 to 90 days.']
        code = secrets.token_hex(8).upper()
        db.admin_invite(uid, hashlib.sha256(code.encode()).digest(), note, uses, days)
        audit(uid, 'admin_invite', {'uses': uses, 'days': days}, role='pp_worker')
        return [f'Invite{" for " + note if note else ""}: {uses} {"person" if uses == 1 else "people"}, valid {days} day{"" if days == 1 else "s"}. '
                'Send them the code below and this WhatsApp number. I cannot show the code again.', code]
    match = REVOKE_RE.match(text)
    if match:
        count = db.admin_revoke_invites(uid, match.group(1).lower())
        audit(uid, 'admin_revoke', {'count': count}, role='pp_worker')
        return [f'Cancelled {count} invite code{"" if count == 1 else "s"}. People who already joined are not affected.' if count
                else 'No invite has that ID. Send *invites* to see them.']
    match = USERS_RE.match(text)
    if match:
        users = db.admin_users(uid, (match.group(1) or '').strip())
        if not users:
            return ['No user matches that.']
        lines = [f'*Users* ({users[0]["total"]})']
        for user in users:
            state = 'admin' if user['is_admin'] else 'active' if user['status'] == 'active' else 'not finished signing up'
            lines.append(f'- {user["id"][:6]}: {user["note"] or "no note"}, {state}, {user["phones"]} phone{"" if user["phones"] == 1 else "s"}, '
                         f'{user["transactions"]:,} transactions, last seen {_format_stamp(user["last_seen_at"])}')
        if users[0]['total'] > len(users):
            lines.append(f'Showing the {len(users)} most recent. Send *users Name* to search.')
        return [_clip('\n'.join(lines))]
    note, reset = NOTE_RE.match(text), RESET_PIN_RE.match(text)
    if note or reset:
        prefix = (note or reset).group(1).lower()
        found = [user for user in db.admin_users(uid, prefix) if user['id'].startswith(prefix)]
        if len(found) != 1:
            return ['No user has that ID. Send *users* to see them.' if not found
                    else 'Two users share that ID. Use these instead: ' + ', '.join(user['id'][:8] for user in found)]
        target = found[0]
        name = target['note'] or prefix
        if note:
            value = (note.group(2) or '').strip()[:60]
            db.admin_note(uid, target['id'], value)
            audit(uid, 'admin_note', {'user': target['id']}, role='pp_worker')
            return [f'Note for {prefix} is now: {value}' if value else f'Note for {prefix} removed.']
        if target['id'] == uid:
            return ['Change your own PIN in the PesaPilot- app: Account, then Change PIN.']
        if not db.admin_reset_pin(uid, target['id']):
            return [f'{name} has not finished signing up, so there is no PIN to reset.']
        audit(uid, 'admin_reset_pin', {'user': target['id']}, role='pp_worker')
        return [f'PIN reset for {name}. I have told them how to choose a new one in the app.']
    return [ADMIN_HELP]


SETTINGS = (
    ('daily', 'daily_summary', 'Daily summary every evening'),
    ('weekly', 'weekly_summary', 'Weekly summary'),
    ('monthly', 'monthly_summary', 'Monthly summary'),
    ('private', 'private_summaries', 'Hide amounts in messages I send on my own'),
    ('reminders', 'reminders', 'Reminders before regular payments, and cash questions'),
    ('business', 'business_mode', 'Business mode, sales first'),
    ('voice', 'voice_notes', 'Voice notes'),
)


def _settings_text(row: Dict) -> str:
    lines = ['*Your settings*']
    lines += [f'- {label}: {"on" if row.get(column) else "off"} (*{name} {"off" if row.get(column) else "on"}*)'
              for name, column, label in SETTINGS]
    return '\n'.join(lines + ['Send the words in bold to change one.'])


def _toggle(db, uid: str, name: str, enabled: bool) -> str:
    db.set_summary_flag(uid, name, enabled)
    if name == 'private':
        return ('Done. Messages I send on my own will not show names or amounts. You unlock them with your PIN.' if enabled
                else 'Done. Messages I send on my own will show amounts again.')
    if name == 'voice':
        return ('Voice notes are on. Each recording goes to Groq, an AI company, to be turned into text. I do not keep it.'
                if enabled else 'Voice notes are off.')
    if name == 'business':
        return ('Business mode is on. I count money received as sales. Try *sales today* or *best customers*.' if enabled
                else 'Business mode is off.')
    if name == 'reminders':
        return f'Reminders are now {"on" if enabled else "off"}.'
    note = ' You will get it every day.' if name == 'daily' and enabled else ''
    return f'{name.title()} summaries are now {"on" if enabled else "off"}.{note}'


def _clear(db, uid: str) -> Out:
    db.lock_user(uid)
    conversation.forget(uid)
    audit(uid, 'chat_cleared', role='pp_worker')
    return Out(replies=[
        'Cleared. I deleted my replies from the last 2 days and locked this chat. Your transactions, budgets and phone are untouched.\n'
        'To remove your own messages too, open the chat menu, then More > Clear chat.'
    ], clear=True)


def _voice(db, uid: str, row: Dict, audio_b64: str) -> Reply:
    analyzer = analyzer_for(uid, 'pp_worker')
    if not analyzer.groq.available:
        return ['I cannot listen to voice notes yet. Please type your question.']
    if not row.get('voice_notes'):
        return ['Voice notes are off. To understand one, I send the recording to Groq, an AI company, which turns it into text. '
                'Reply *voice on* if you agree, then send it again.']
    blocked = _data_gate(db, uid, row)
    if blocked is not None:
        return blocked
    if not row.get('pin_verified'):
        return _gate(db, uid, row, 'voice')
    try:
        audio = base64.b64decode(audio_b64, validate=True)
    except (binascii.Error, ValueError):
        audio = b''
    if not audio.startswith(b'OggS') or len(audio) > MAX_AUDIO_BYTES:
        return ['I could not read that voice note. Keep it under a minute, or type your question.']
    refused = conversation.ai_allowance(db, uid)
    if refused:
        return [refused]
    heard = sanitize_for_prompt(analyzer.groq.transcribe(audio), 400).strip()
    if not heard:
        return ['I could not hear that clearly. Please try again or type your question.']
    out = conversation.run(db, uid, row, heard)
    return Out(replies=[f'I heard: "{heard}"', *out.replies], images=out.images)


def _handle_active(db, uid: str, row: Dict, raw_text: str, audio_b64: str = '') -> Reply:
    text = sanitize_for_prompt(raw_text, 2000)
    stripped = text.strip()
    lowered = stripped.lower()
    pending = str(row.get('pending_command') or '')

    if pending == 'resetpin':
        if lowered in ('link', '/link', 'pair'):
            return _issue_device_code(db, uid)
        return ['Your PIN was reset. Open the PesaPilot- app, go to Account and tap *Change PIN* to choose a new one. '
                'If the app is not linked, send *link* first.']
    if lowered in ('clear', 'clear chat', '/clear', 'lock', 'futa'):
        return _clear(db, uid)

    if row.get('delete_pending'):
        if stripped.upper() == 'DELETE':
            ok = db.delete_user(uid)
            conversation.forget(uid)
            audit(uid, 'account_deleted', role='pp_worker')
            return ['Your account and data have been deleted.' if ok else 'Could not delete the account.']
        db.clear_pending(uid)
        if lowered in ('cancel', 'no', 'stop'):
            return ['Deletion cancelled.']

    if audio_b64:
        return _voice(db, uid, row, audio_b64)
    if PIN_DASH_RE.match(stripped) or RAW_SMS_RE.match(sanitize_multiline(raw_text, 2000)):
        return [_no_paste_text()]
    if PIN_RE.fullmatch(stripped):
        reply = ['Please do not type your PIN here. If that was your PIN, delete the message now.']
        if pending.startswith('auth:'):
            reply += _gate(db, uid, dict(row, pin_verified=False), pending[5:])
        return reply
    if lowered in ('cancel', 'stop'):
        if conversation.stop_sorting(uid):
            return ['Okay, stopped. Send *sort* any time to continue.']
        db.set_pending_command(uid, None)
        return ['Cancelled.' if pending else 'Nothing to cancel.']

    if row.get('is_admin') and _admin_command(stripped):
        return _gate(db, uid, row, 'admin:' + stripped[:200])
    if lowered in ('help', '/help', '?', 'menu', 'commands') or to_english(lowered) == 'help' or detect_intent(lowered)[0] == 'help':
        return [SHORT_HELP + ('\n\nSend *admin* for invites and users.' if row.get('is_admin') else '')]
    if lowered in ('all', 'help all', 'help full', '/help all'):
        first, heading, rest = help_text(dashboard=False).partition('**QUESTIONS**')
        return [first.strip(), heading + rest]
    if lowered in ('upload', '/upload'):
        return [_retired_upload_text()]
    if lowered in ('link', '/link', 'pair'):
        return _issue_device_code(db, uid)
    if lowered in ('devices', 'phones', 'sync', '/devices'):
        return _gate(db, uid, row, 'devices')
    unlink = UNLINK_RE.match(lowered)
    if unlink:
        return _gate(db, uid, row, 'unlink:' + (unlink.group(1) or ''))
    if lowered in ('dashboard', '/dashboard'):
        return _gate(db, uid, row, 'dashboard')
    if lowered in ('settings', '/settings'):
        return _gate(db, uid, row, 'settings')
    if lowered in ('pin', 'changepin', 'change pin'):
        return ['Change your PIN in the PesaPilot- app: open Account and tap *Change PIN*. If you forgot it, ask the administrator to reset it.']
    if lowered in ('delete', 'delete account', '/delete'):
        return _gate(db, uid, row, 'delete')
    if TOGGLE_RE.match(lowered):
        return _gate(db, uid, row, lowered)
    if lowered.startswith(('ask ', '/ask ')):
        stripped = stripped.split(None, 1)[1]
        lowered = stripped.lower()
    if detect_intent(lowered)[0] == 'smalltalk':
        return [local_qa.smalltalk_reply(lowered) or 'Hello! Send "help" to see what I can do.']
    blocked = _data_gate(db, uid, row)
    if blocked is not None:
        return blocked
    return _gate(db, uid, row, 'run:' + stripped[:500])


def _connect_app(db, uid: str) -> List[str]:
    return [
        'Next, connect the PesaPilot- app and choose your PIN there. The PIN keeps your answers private.\n'
        f'1. {_app_line()}\n'
        '2. Open the app and allow SMS access.\n'
        '3. Open the Sync tab, enter the code below and choose a PIN.\n'
        'If the code expires, send me any message for a new one.',
        *_issue_device_code(db, uid, SIGNUP_CODE_TTL)[-1:],
    ]


def _handle_pending(db, uid: str, row: Dict, raw_text: str) -> List[str]:
    stripped = sanitize_for_prompt(raw_text, 200).strip()
    command = str(row.get('pending_command') or 'consent')
    if command == 'consent':
        if stripped.upper() not in ('I AGREE', 'AGREE'):
            return [_consent_text()]
        db.record_consent(uid, CONSENT_VERSION)
        db.set_pending_command(uid, 'pin', 7 * 24 * 60)
        return _connect_app(db, uid)
    if command == 'pin':
        warning = ['Please do not type your PIN here. If that was your PIN, delete the message and choose a different one.'] if PIN_RE.fullmatch(stripped) else []
        return warning + _connect_app(db, uid)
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
    return {'replies': list(replies), 'images': [], 'clear': False}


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
            out = _normalize(_handle_active(db, uid, row, payload.text, payload.audio_b64))
        else:
            out = Out(replies=_handle_pending(db, uid, row, payload.text))
    except Exception:
        db._execute('DELETE FROM inbound_dedupe WHERE message_id = %s', (payload.message_id,), user_id=None)
        raise
    return _response(out)


def _response(out: Out) -> Dict[str, object]:
    return {
        'replies': [_clip(r) for r in out.replies if _clip(r)][:5],
        'images': out.images[:1],
        'clear': out.clear,
    }


def _after_unlock(db, uid: str, command: str) -> Out:
    if command == 'welcome':
        audit(uid, 'account_activated', role='pp_worker')
        return Out(replies=[_welcome_text()])
    if command == 'pin_saved':
        audit(uid, 'pin_changed', role='pp_worker')
        return Out(replies=['Your new PIN is saved. If you did not change it, tell the administrator now.'])
    if command == 'linked':
        return Out(replies=['A phone was just linked to your account. If it was not yours, send *unlink* to remove it.'])
    row = db.get_user_row(uid)
    if row is None or row.get('status') != 'active' or not row.get('pin_verified'):
        return Out(replies=[] if command == 'unlocked' else ['This chat is locked again. Please ask once more.'])
    return _normalize(_run_protected(db, uid, row, command))


@app.post('/internal/outbox/claim')
def claim_outbox(payload: ClaimRequest, _=Depends(require_internal)) -> Dict[str, List[Dict]]:
    db = _db()
    items = []
    for item in db.claim_outbox(payload.limit):
        out = Out(replies=[item['body']])
        if item['kind'] == 'unlocked':
            try:
                out = _after_unlock(db, item['user_id'], item['body'])
            except Exception:
                logger.exception('Could not answer after unlock')
                out = Out(replies=['You are unlocked, but I could not finish that. Please ask again.'])
        items.append({'id': item['id'], 'jid': item['jid'], **_response(out)})
    return {'items': items}


@app.post('/internal/outbox/{outbox_id}/ack')
def ack_outbox(outbox_id: int, payload: AckRequest, _=Depends(require_internal)) -> Dict[str, bool]:
    if outbox_id < 1 or outbox_id > 2**63 - 1:
        raise HTTPException(status_code=400, detail='Invalid id')
    return {'ok': _db().ack_outbox(outbox_id, payload.delivered)}


def app_factory() -> FastAPI:
    return app
