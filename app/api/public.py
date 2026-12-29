
from __future__ import annotations

import json
import logging
import os
import re
import secrets
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.deps import (
    BodyLimitMiddleware,
    HostGuardMiddleware,
    SecurityHeadersMiddleware,
    audit,
    client_ip,
    require_session,
    too_many,
)
from app.config import database, env_int, public_base_url
from app.ingest import parse_device_batch
from src.crypto import hash_device_code, hash_pin, hash_token, hmac_key, normalize_device_code, verify_pin
from src.security import PIN_RE, SlidingWindowLimiter, pin_problem

logger = logging.getLogger(__name__)

DEVICE_BATCH_MESSAGES = 100
DEVICE_DAILY_MESSAGES = env_int('PP_DEVICE_DAILY_MESSAGES', 20_000, 100, 200_000)
MAX_IMPORT_MESSAGES = env_int('PP_MAX_TRANSACTIONS_PER_USER', 100_000, 1, 1_000_000)
SESSION_TTL = env_int('PP_SESSION_TTL_SECONDS', 7200, 60, 7200)

_TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]{20,200}$')
_device_key_re = re.compile(r'^[A-Za-z0-9_-]{43}$')
_exchange_limiter = SlidingWindowLimiter(12, 60, max_keys=4096)
_pin_limiter = SlidingWindowLimiter(12, 60, max_keys=4096)
_pin_token_limiter = SlidingWindowLimiter(10, 900, max_keys=4096)
_STATIC = Path(__file__).resolve().parent.parent / 'static'
_PIN_FILES = {
    'unlock': ('unlock.html', 'text/html; charset=utf-8'),
    'unlock.js': ('unlock.js', 'text/javascript; charset=utf-8'),
    'unlock.css': ('unlock.css', 'text/css; charset=utf-8'),
}
_device_link_limiter = SlidingWindowLimiter(8, 300, max_keys=4096)
_device_fail_limiter = SlidingWindowLimiter(20, 300, max_keys=4096)
_device_sync_limiter = SlidingWindowLimiter(60, 60, max_keys=4096)
_device_export_limiter = SlidingWindowLimiter(5, 3600, max_keys=4096)


class ExchangeRequest(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class PinRequest(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    pin: str = Field(default='', max_length=12)


class ConfirmDelete(BaseModel):
    confirm: str = Field(max_length=10)


class DeviceLinkRequest(BaseModel):
    code: str = Field(min_length=6, max_length=40)
    device_name: str = Field(default='Phone', max_length=80)


class DeviceMessage(BaseModel):
    sender: str = Field(max_length=32)
    body: str = Field(min_length=10, max_length=1000)
    received_at_ms: int = Field(ge=0, le=4_102_444_800_000)


class DeviceBatchRequest(BaseModel):
    messages: List[DeviceMessage] = Field(min_length=1, max_length=DEVICE_BATCH_MESSAGES)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if not any(host.strip() for host in os.getenv('PP_ALLOWED_HOSTS', '').split(',')):
        raise RuntimeError('PP_ALLOWED_HOSTS is required for the public API')
    public_base_url()
    hmac_key()
    database('pp_api')
    yield


app = FastAPI(
    title='PesaPilot public API', version='2.0', lifespan=lifespan,
    docs_url=None, redoc_url=None, openapi_url=None,
)
app.add_middleware(BodyLimitMiddleware, default_bytes=1_048_576)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(HostGuardMiddleware)


def _db(uid: str | None = None):
    base = database('pp_api')
    return base.for_user(uid) if uid else base


@app.get('/')
def app_only() -> None:
    raise HTTPException(
        status_code=410,
        detail='Account links are managed in the PesaPilot Android app. Copy the private link into the app.',
    )


@app.get('/healthz')
def healthz() -> Dict[str, str]:
    return {'status': 'ok'}


def _pin_file(name: str) -> Response:
    filename, media_type = _PIN_FILES[name]
    return Response(content=(_STATIC / filename).read_bytes(), media_type=media_type)


@app.get('/unlock')
def unlock_page() -> Response:
    return _pin_file('unlock')


@app.get('/unlock.js')
def unlock_script() -> Response:
    return _pin_file('unlock.js')


@app.get('/unlock.css')
def unlock_style() -> Response:
    return _pin_file('unlock.css')


def _pin_token(payload: PinRequest, request: Request) -> tuple[bytes, Dict[str, Any]]:
    ip = client_ip(request)
    if not _pin_limiter.hit(ip):
        raise too_many(_pin_limiter, ip)
    token_hash = hash_token(payload.token)
    page = _db().pin_page(token_hash) if _TOKEN_RE.fullmatch(payload.token) else None
    if not page:
        raise HTTPException(status_code=401, detail='This link has expired or was already used. Ask PesaPilot- again on WhatsApp for a new one.')
    return token_hash, page


@app.post('/v1/pin/check')
def pin_check(payload: PinRequest, request: Request) -> Dict[str, str]:
    _, page = _pin_token(payload, request)
    return {'purpose': page['purpose']}


@app.post('/v1/pin')
def pin_submit(payload: PinRequest, request: Request) -> Dict[str, str]:
    token_hash, page = _pin_token(payload, request)
    key = token_hash.hex()
    if not _pin_token_limiter.hit(key):
        raise too_many(_pin_token_limiter, key)
    if page['purpose'] == 'setpin':
        problem = pin_problem(payload.pin)
        if problem:
            raise HTTPException(status_code=400, detail=problem)
        result = _db().pin_page_set(token_hash, hash_pin(payload.pin))
    else:
        if not PIN_RE.fullmatch(payload.pin):
            raise HTTPException(status_code=400, detail='A PIN is 4 to 12 digits.')
        result = _db().pin_page_unlock(token_hash, verify_pin(payload.pin, page['pin_hash']))
    if result == 'ok':
        return {'result': 'ok', 'purpose': page['purpose']}
    if result == 'wrong':
        raise HTTPException(status_code=403, detail='Wrong PIN. Try again.')
    if result == 'locked':
        raise HTTPException(status_code=423, detail='Too many wrong attempts. Wait at least 15 minutes, then ask again on WhatsApp.')
    raise HTTPException(status_code=401, detail='This link has expired or was already used. Ask PesaPilot- again on WhatsApp for a new one.')


def _device_key_hash(request: Request) -> bytes:
    ip = client_ip(request)
    header = request.headers.get('authorization') or ''
    scheme, _, token = header.partition(' ')
    token = token.strip()
    if scheme.lower() != 'bearer' or not _device_key_re.fullmatch(token):
        if not _device_fail_limiter.hit(ip):
            raise too_many(_device_fail_limiter, ip)
        raise HTTPException(status_code=401, detail='Invalid device key')
    return hash_token(token)


@app.post('/v1/device/link')
def device_link(payload: DeviceLinkRequest, request: Request) -> Dict[str, str]:
    ip = client_ip(request)
    if not _device_link_limiter.hit(ip):
        raise too_many(_device_link_limiter, ip)
    code = normalize_device_code(payload.code)
    if code is None:
        raise HTTPException(status_code=401, detail='Invalid or expired code')
    name = re.sub(r'[\x00-\x1f\x7f]+', ' ', payload.device_name).strip()[:60] or 'Phone'
    device_key = secrets.token_urlsafe(32)
    result = _db().redeem_device_code(hash_device_code(code), hash_token(device_key), name)
    outcome = result.get('outcome')
    if outcome == 'limit':
        raise HTTPException(status_code=409, detail='This account already has the maximum number of phones. Send "unlink" on WhatsApp first.')
    if outcome != 'ok' or not result.get('device_id'):
        raise HTTPException(status_code=401, detail='Invalid or expired code')
    audit(result.get('user_id'), 'device_linked', {'device': result['device_id']}, role='pp_api')
    return {'device_key': device_key, 'device_id': str(result['device_id'])}


@app.post('/v1/device/messages')
def device_messages(payload: DeviceBatchRequest, request: Request) -> Dict[str, Any]:
    key_hash = _device_key_hash(request)
    limiter_key = key_hash.hex()
    if not _device_sync_limiter.hit(limiter_key):
        raise too_many(_device_sync_limiter, limiter_key)
    db = _db()
    info = db.device_info(key_hash, True)
    if not info:
        ip = client_ip(request)
        if not _device_fail_limiter.hit(ip):
            raise too_many(_device_fail_limiter, ip)
        raise HTTPException(status_code=401, detail='Device is not linked')
    items = [{'sender': m.sender, 'body': m.body, 'received_at_ms': m.received_at_ms} for m in payload.messages]
    rows, unreadable = parse_device_batch(items)
    if rows:
        outcome = db.queue_device_batch(key_hash, rows, DEVICE_DAILY_MESSAGES, MAX_IMPORT_MESSAGES)
        if outcome == 'unauthorized':
            raise HTTPException(status_code=401, detail='Device is not linked')
        if outcome == 'limit':
            raise HTTPException(status_code=429, detail='Daily limit reached', headers={'Retry-After': '3600'})
        if outcome == 'busy':
            raise HTTPException(status_code=429, detail='Server is catching up', headers={'Retry-After': '30'})
        if outcome == 'full':
            raise HTTPException(status_code=409, detail='storage_full')
        if outcome != 'ok':
            raise HTTPException(status_code=503, detail='Could not queue messages')
    return {'accepted': len(rows), 'unreadable': unreadable}


@app.get('/v1/device/status')
def device_status(request: Request) -> Dict[str, Any]:
    key_hash = _device_key_hash(request)
    info = _db().device_info(key_hash, True)
    if not info:
        raise HTTPException(status_code=401, detail='Device is not linked')
    last_sync = info.get('last_sync_at')
    return {
        'linked': True,
        'device_name': info.get('label'),
        'last_sync_at': str(last_sync) if last_sync else None,
        'saved_total': int(info.get('saved_total') or 0),
        'queued_total': int(info.get('queued_total') or 0),
    }


@app.delete('/v1/device')
def device_unlink(request: Request) -> Dict[str, bool]:
    key_hash = _device_key_hash(request)
    db = _db()
    info = db.device_info(key_hash, False)
    if not info:
        raise HTTPException(status_code=401, detail='Device is not linked')
    revoked = db.revoke_device_key(key_hash)
    if revoked:
        audit(info.get('user_id'), 'device_unlinked', {'device': info.get('device_id'), 'by': 'phone'}, role='pp_api')
    return {'unlinked': bool(revoked)}


@app.post('/v1/session/exchange')
def exchange(payload: ExchangeRequest, request: Request) -> Dict[str, str]:
    ip = client_ip(request)
    if not _exchange_limiter.hit(ip):
        raise too_many(_exchange_limiter, ip)
    token = payload.token
    if not _TOKEN_RE.fullmatch(token):
        raise HTTPException(status_code=401, detail='Invalid link')
    session_token = secrets.token_hex(32)
    row = _db()._fetch_one(
        'SELECT app.exchange_link(%s::bytea, %s::bytea, %s)::text AS user_id',
        (hash_token(token), hash_token(session_token), SESSION_TTL),
        user_id=None,
    )
    if not row or not row.get('user_id'):
        if _exchange_limiter.blocked(ip):
            raise too_many(_exchange_limiter, ip)
        raise HTTPException(status_code=401, detail='Invalid or expired link')
    audit(row['user_id'], 'session_exchange', role='pp_api')
    return {'session_token': session_token}


@app.get('/v1/me')
def me(uid: str = Depends(require_session)) -> Dict[str, Any]:
    db = _db(uid)
    user = db._fetch_one(
        'SELECT status, daily_summary, weekly_summary, monthly_summary FROM users WHERE id = %s::uuid',
        (uid,), user_id=uid,
    )
    totals = db._fetch_one(
        'SELECT count(*)::bigint AS transactions, '
        'min(occurred_at) AS first_transaction, max(occurred_at) AS last_transaction '
        'FROM transactions WHERE user_id = %s::uuid',
        (uid,), user_id=uid,
    ) or {}
    if user is None:
        raise HTTPException(status_code=401, detail='Account unavailable')
    return {
        'status': user.get('status'),
        'daily_summary': bool(user.get('daily_summary')),
        'weekly_summary': bool(user.get('weekly_summary')),
        'monthly_summary': bool(user.get('monthly_summary')),
        'transactions': int(totals.get('transactions') or 0),
        'first_transaction': totals.get('first_transaction'),
        'last_transaction': totals.get('last_transaction'),
    }


def _export_json(uid: str, indent: Optional[int]) -> bytes:
    db = _db(uid)
    payload = {
        'profile': db._fetch_one(
            'SELECT id::text, status, consent_version, consent_at, daily_summary, weekly_summary, monthly_summary, '
            'private_summaries, reminders, business_mode, voice_notes, created_at '
            'FROM users WHERE id = %s::uuid', (uid,), user_id=uid,
        ),
        'transactions': db._fetch_all(
            'SELECT transaction_id, occurred_at, type, amount, balance, fee, counterparty, '
            'counterparty_phone_masked, category, created_at FROM transactions '
            'WHERE user_id = %s::uuid ORDER BY occurred_at', (uid,), user_id=uid,
        ),
        'budgets': db._fetch_all(
            'SELECT category, period, limit_amount, alert_pct, created_at FROM budgets '
            'WHERE user_id = %s::uuid', (uid,), user_id=uid,
        ),
        'savings_goal': db._fetch_one(
            'SELECT amount, due_on, started_on FROM savings_goals WHERE user_id = %s::uuid', (uid,), user_id=uid,
        ),
        'budget_alerts': db._fetch_all(
            'SELECT b.category, b.period, a.period_start, a.level, a.created_at '
            'FROM budget_alerts a JOIN budgets b ON b.id = a.budget_id '
            'WHERE a.user_id = %s::uuid', (uid,), user_id=uid,
        ),
    }
    return json.dumps(payload, default=str, indent=indent).encode('utf-8')


@app.get('/v1/me/export')
def export_data(uid: str = Depends(require_session)) -> Response:
    body = _export_json(uid, 2)
    audit(uid, 'data_export', role='pp_api')
    return Response(
        content=body, media_type='application/json',
        headers={'Content-Disposition': 'attachment; filename="pesapilot-export.json"'},
    )


@app.get('/v1/device/export')
def device_export(request: Request) -> Response:
    key_hash = _device_key_hash(request)
    limiter_key = key_hash.hex()
    if not _device_export_limiter.hit(limiter_key):
        raise too_many(_device_export_limiter, limiter_key)
    info = _db().device_info(key_hash, False)
    if not info:
        ip = client_ip(request)
        if not _device_fail_limiter.hit(ip):
            raise too_many(_device_fail_limiter, ip)
        raise HTTPException(status_code=401, detail='Device is not linked')
    uid = str(info.get('user_id'))
    body = _export_json(uid, None)
    audit(uid, 'data_export', {'by': 'phone', 'device': str(info.get('device_id'))}, role='pp_api')
    return Response(
        content=body, media_type='application/json',
        headers={'Content-Disposition': 'attachment; filename="pesapilot-export.json"'},
    )


@app.delete('/v1/me')
def delete_account(payload: ConfirmDelete, uid: str = Depends(require_session)) -> Dict[str, bool]:
    if payload.confirm != 'DELETE':
        raise HTTPException(status_code=400, detail='Confirmation required')
    audit(uid, 'delete_requested', role='pp_api')
    row = _db(uid)._fetch_one('SELECT app.delete_current_user() AS deleted', (), user_id=uid)
    return {'deleted': bool(row and row.get('deleted'))}


def app_factory() -> FastAPI:
    return app
