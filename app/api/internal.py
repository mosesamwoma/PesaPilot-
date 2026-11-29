"""Internal core API used by the WhatsApp bot and by operators."""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Dict, List, Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import (
    BodyLimitMiddleware,
    HostGuardMiddleware,
    SecurityHeadersMiddleware,
    analyzer_for,
    audit,
    client_ip,
    clip as _clip,
    limit_ai,
    require_internal,
    too_many,
)
from app.config import database, env, env_int, public_base_url
from src.chat_common import (
    budget_status_text,
    daily_summary_text,
    help_text,
    parse_set_budget,
    period_summary_text,
)
from src.crypto import encrypt_jid, hash_pin, hash_token, identity_hash, verify_pin
from src.security import SlidingWindowLimiter, sanitize_for_prompt

logger = logging.getLogger(__name__)

MAX_USER_AGE_MINUTES = 15
_PIN_RE = re.compile(r'^\d{4,12}$')
_CODE_RE = re.compile(r'^[A-Za-z0-9_-]{8,128}$')

SIGNUPS_OPEN = env('PP_SIGNUPS_OPEN', 'true').lower() in ('1', 'true', 'yes', 'on')
MAX_USERS = env_int('PP_MAX_USERS', 500, 1, 100_000)
CONSENT_VERSION = env('PP_CONSENT_VERSION', '2026-11-v1')[:60]
SUPPORT_CONTACT = env('PP_SUPPORT_CONTACT', 'the PesaPilot- operator')[:120]
LLM_DAILY_LIMIT = env_int('PP_LLM_DAILY_LIMIT', 20, 1, 1000)
INBOUND_PER_MIN = env_int('PP_INBOUND_PER_MIN', 10, 1, 120)
UPLOAD_TTL = env_int('PP_UPLOAD_LINK_TTL_SECONDS', 900, 60, 3600)
LINK_TTL = env_int('PP_LINK_TTL_SECONDS', 3600, 60, 3600)

_inbound_limiter = SlidingWindowLimiter(INBOUND_PER_MIN, 60, max_keys=8192)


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


@asynccontextmanager
async def lifespan(_app: FastAPI):
    database('pp_worker')
    yield


app = FastAPI(
    title='PesaPilot core API', version='2.0', lifespan=lifespan,
    docs_url=None, redoc_url=None, openapi_url=None,
)
app.add_middleware(BodyLimitMiddleware, default_bytes=256 * 1024, upload_bytes=256 * 1024)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(HostGuardMiddleware)


def _db():
    return database('pp_worker')


def _reply(text: object) -> Dict[str, List[str]]:
    value = _clip(text)
    return {'replies': [value] if value else []}


def _consent_text() -> str:
    return (
        'Welcome to PesaPilot-. I help you understand your M-Pesa spending.\n\n'
        'Your WhatsApp ID and transaction data stay on this server, tied to your account only. '
        f'Questions are sent to an AI provider with your permission. Support: {SUPPORT_CONTACT}.\n\n'
        f'Reply "I AGREE" to consent to version {CONSENT_VERSION}.'
    )


def _welcome_text() -> str:
    return (
        'You are all set. Send "upload" for a private link to import your SMS backup, '
        '"summary" for today, "week" or "month" for a report, "ask ..." for a question, '
        'or "help" for the full list. Sensitive actions need your PIN.'
    )


def _parse_time(value: object) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)


def _gate(db, uid: str, command: str, verified: bool = False) -> List[str]:
    if verified:
        return _run_protected(db, uid, command)
    db.set_pending_command(uid, f'auth:{command}')
    db.clear_pin_verification(uid)
    return ['For your security, send your 4-12 digit PIN.']


def _link(kind: str, token: str) -> str:
    base = public_base_url()
    return f'{base}/u/{token}' if kind == 'upload' else f'{base}/#t={token}'


def _issue_link(db, uid: str, kind: str) -> str:
    token = secrets.token_urlsafe(32)
    db.issue_upload_token(uid, hash_token(token), UPLOAD_TTL if kind == 'upload' else LINK_TTL, kind)
    return _link(kind, token)


def _run_protected(db, uid: str, command: str) -> List[str]:
    analyzer = analyzer_for(uid, 'pp_worker')
    lowered = command.strip()
    if lowered.startswith('ask:'):
        question = sanitize_for_prompt(lowered[4:], 500)
        if len(question) < 3:
            return ['Please include a question, for example: ask how much I spent on food.']
        limit_ai(uid)
        if not db.consume_llm_quota(uid, LLM_DAILY_LIMIT):
            return ['You have used today\'s question allowance. Try again tomorrow.']
        result = analyzer.ask_question(question)
        return [_clip(result.get('analysis') or result.get('insight') or 'I could not answer that right now.')]
    if lowered == 'upload':
        return [f'Private upload link (valid 15 minutes): {_issue_link(db, uid, "upload")}']
    if lowered == 'dashboard':
        return [f'Private dashboard link (valid 1 hour): {_issue_link(db, uid, "dashboard")}']
    if lowered.startswith('sms:'):
        result = analyzer.parse_and_insert_sms(lowered[4:].strip())
        return [_clip(result.get('summary') or result.get('error') or 'Could not save that SMS.')]
    if lowered == 'pinchange':
        db.set_pending_command(uid, 'newpin')
        return ['Send the new 4-12 digit PIN.']
    return ['Unknown command. Send "help" for the list.']


def _handle_active(db, uid: str, row: Dict, text: str) -> List[str]:
    stripped = text.strip()
    lowered = stripped.lower()
    pending = str(row.get('pending_command') or '')
    verified_until = _parse_time(row.get('pin_verified_until'))
    verified = bool(verified_until and verified_until > datetime.now(verified_until.tzinfo))

    if row.get('pending_action') == 'delete':
        expires = _parse_time(row.get('pending_action_expires'))
        expired = bool(expires and expires <= datetime.now(expires.tzinfo))
        if expired:
            db.clear_pending(uid)
        elif stripped.upper() != 'DELETE':
            return ['Type DELETE to permanently erase your account and data, or anything else to cancel.']
        else:
            ok = db.delete_user(uid)
            audit(uid, 'account_deleted', role='pp_worker')
            return [_clip('Your data has been deleted.' if ok else 'Could not delete the account.')]

    if pending.startswith('auth:'):
        if not _PIN_RE.fullmatch(stripped):
            return ['Send your 4-12 digit PIN.']
        ok = bool(row.get('pin_hash')) and verify_pin(stripped, row['pin_hash'])
        if not db.record_pin_attempt(uid, ok):
            return ['Incorrect PIN. Try again later.']
        db.set_pending_command(uid, None)
        return _run_protected(db, uid, pending[5:])

    if pending == 'newpin':
        if not _PIN_RE.fullmatch(stripped):
            return ['PIN must be 4 to 12 digits.']
        db.set_pin(uid, hash_pin(stripped))
        return ['Your PIN has been changed.']

    if _PIN_RE.fullmatch(stripped):
        return ['Send a command first, then your PIN when asked.']
    if lowered in ('help', '/help', '?'):
        return [_clip(help_text(dashboard=False))]
    if lowered in ('upload', '/upload', 'link'):
        return _gate(db, uid, 'upload', verified)
    if lowered in ('dashboard', '/dashboard'):
        return _gate(db, uid, 'dashboard', verified)
    if lowered in ('pin', 'changepin', 'change pin'):
        return _gate(db, uid, 'pinchange', verified)
    if lowered in ('delete', 'delete account', '/delete'):
        if db.set_delete_pending(uid, MAX_USER_AGE_MINUTES):
            return ['Type DELETE within 15 minutes to erase your account permanently.']
        return ['Could not start deletion.']
    if lowered.startswith('sms ') or lowered.startswith('/sms '):
        return _gate(db, uid, 'sms:' + stripped.split(None, 1)[1], verified)
    if lowered.startswith('ask ') or lowered.startswith('/ask '):
        return _gate(db, uid, 'ask:' + stripped.split(None, 1)[1], verified)
    if lowered.startswith('set budget'):
        parsed, error = parse_set_budget(stripped)
        if error or not parsed:
            return [_clip(error or 'Could not read that budget.')]
        result = analyzer_for(uid, 'pp_worker').set_budget(
            parsed['category'], parsed['amount'], parsed['period'],
        )
        return [_clip(result.get('message') or result.get('error') or 'Budget saved.')]
    if lowered in ('budget', 'budgets', 'my budgets'):
        return [_clip(budget_status_text(analyzer_for(uid, 'pp_worker').get_budgets_overview()))]
    if lowered in ('alerts', 'budget-check', 'budget check'):
        alerts = analyzer_for(uid, 'pp_worker').get_pending_budget_alerts()
        if not alerts:
            return ['No new budget alerts.']
        return [_clip('\n\n'.join(str(a.get('message') or 'Budget alert') for a in alerts))]
    if lowered in ('anomalies', 'unusual', 'unusual spending'):
        result = analyzer_for(uid, 'pp_worker').get_smart_anomalies(days=90, force_refresh=False)
        flagged = result.get('anomalies') or []
        if not flagged:
            return [_clip(f"No unusual transactions found. {result.get('insight', '')}")]
        lines = [f"**{len(flagged)} unusual transaction(s) in the last 90 days:**"]
        for item in flagged[:5]:
            reason = (item.get('reasons') or ['flagged'])[0]
            lines.append(
                f"KES {float(item.get('amount') or 0):,.0f} to "
                f"{item.get('recipient') or 'unknown'} — {reason}"
            )
        return [_clip('\n'.join(lines))]
    if lowered in ('summary', 'today', '/summary'):
        return [_clip(daily_summary_text(analyzer_for(uid, 'pp_worker').db.get_today_summary()))]
    if lowered in ('week', 'weekly'):
        report = analyzer_for(uid, 'pp_worker').get_period_report('week')
        return [_clip(period_summary_text(report, 'week'))]
    if lowered in ('month', 'monthly'):
        report = analyzer_for(uid, 'pp_worker').get_period_report('month')
        return [_clip(period_summary_text(report, 'month'))]

    return _gate(db, uid, 'ask:' + stripped, verified)


def _handle_pending(db, uid: str, row: Dict, text: str) -> List[str]:
    command = str(row.get('pending_command') or 'join')
    stripped = text.strip()
    if command == 'join':
        if not _CODE_RE.fullmatch(stripped):
            return ['That invite code does not look right. Please send the code you were given.']
        if not db.consume_join_code(stripped):
            return ['That invite code is not valid or has already been used.']
        db.set_pending_command(uid, 'consent')
        return [_consent_text()]
    if command == 'consent':
        if stripped.upper() not in ('I AGREE', 'AGREE'):
            return [_consent_text()]
        db.set_pending_command(uid, 'pin')
        return ['Thank you. Choose a 4-12 digit PIN for your account.']
    if command == 'pin':
        if not _PIN_RE.fullmatch(stripped):
            return ['PIN must be 4 to 12 digits.']
        db.activate_user(uid, hash_pin(stripped), CONSENT_VERSION)
        audit(uid, 'account_activated', role='pp_worker')
        return [_welcome_text()]
    return ['Please start again with "start".']


@app.get('/healthz')
def healthz() -> Dict[str, str]:
    return {'status': 'ok'}


@app.post('/internal/inbound')
def inbound(payload: InboundPayload, request: Request, _=Depends(require_internal)) -> Dict[str, List[str]]:
    ip = client_ip(request)
    if not _inbound_limiter.hit(ip):
        raise too_many(_inbound_limiter, ip)

    db = _db()
    dedupe = db._execute(
        'INSERT INTO inbound_dedupe (message_id) VALUES (%s) ON CONFLICT DO NOTHING',
        (payload.message_id,),
        user_id=None,
    )
    if dedupe == 0:
        return {'replies': []}

    hashes: List[bytes] = []
    for ident in payload.ids:
        value = re.sub(r'[^0-9]', '', ident.value)
        if not value:
            continue
        hashes.append(identity_hash(ident.kind, value))
    if not hashes:
        return _reply('I could not recognise that WhatsApp account.')

    jid_enc = encrypt_jid(payload.reply_jid)
    identified = db.identify(hashes, jid_enc, SIGNUPS_OPEN, MAX_USERS)
    if identified is None:
        return _reply('Could not look up your account. Please try again.')
    if identified.get('closed'):
        return _reply('Registration is closed right now. Please try again later.')
    uid = identified.get('user_id')
    if not uid:
        return _reply('Registration is closed right now. Please try again later.')

    row = db.get_user_row(uid)
    if row is None:
        return _reply('Your account is no longer available.')
    text = sanitize_for_prompt(payload.text, 2000)
    audit(uid, 'inbound', {'message_id': payload.message_id[:60]}, role='pp_worker')
    if row.get('status') == 'active':
        replies = _handle_active(db, uid, row, text)
    else:
        replies = _handle_pending(db, uid, row, text)
    return {'replies': [_clip(r) for r in replies if _clip(r)][:5]}


@app.post('/internal/outbox/claim')
def claim_outbox(payload: ClaimRequest, _=Depends(require_internal)) -> Dict[str, List[Dict]]:
    items = _db().claim_outbox(payload.limit)
    return {'items': items}


@app.post('/internal/outbox/{outbox_id}/ack')
def ack_outbox(outbox_id: int, payload: AckRequest, _=Depends(require_internal)) -> Dict[str, bool]:
    if outbox_id < 1 or outbox_id > 2**63 - 1:
        raise HTTPException(status_code=400, detail='Invalid id')
    return {'ok': _db().ack_outbox(outbox_id, payload.delivered)}


def app_factory() -> FastAPI:
    """Uvicorn factory entry point used by docker compose."""
    return app
