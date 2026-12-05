
from __future__ import annotations

import hashlib
import html
import io
import json
import logging
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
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
from app.ingest import parse_device_batch, parse_web_batch, parse_xml_batches
from src.crypto import hash_device_code, hash_token, normalize_device_code
from src.security import SlidingWindowLimiter

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
WEB_DIST = ROOT / 'web_dist'
if not (WEB_DIST / 'index.html').is_file() and (ROOT / 'web' / 'dist').is_dir():
    WEB_DIST = ROOT / 'web' / 'dist'
MAX_BATCH_MESSAGES = 500
DEVICE_BATCH_MESSAGES = 100
DEVICE_DAILY_MESSAGES = env_int('PP_DEVICE_DAILY_MESSAGES', 20_000, 100, 200_000)
MAX_BATCH_BYTES = 200_000
MAX_IMPORT_MESSAGES = env_int('PP_MAX_TRANSACTIONS_PER_USER', 100_000, 1, 1_000_000)
MAX_UPLOAD_BYTES = env_int('PP_UPLOAD_MAX_BYTES', 25 * 1024 * 1024, 1024, 100 * 1024 * 1024)
SESSION_TTL = env_int('PP_SESSION_TTL_SECONDS', 7200, 60, 7200)
LINK_TTL = env_int('PP_LINK_TTL_SECONDS', 3600, 60, 3600)

_TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]{20,200}$')
_device_key_re = re.compile(r'^[A-Za-z0-9_-]{43}$')
_exchange_limiter = SlidingWindowLimiter(12, 60, max_keys=4096)
_device_link_limiter = SlidingWindowLimiter(8, 300, max_keys=4096)
_device_fail_limiter = SlidingWindowLimiter(20, 300, max_keys=4096)
_device_sync_limiter = SlidingWindowLimiter(60, 60, max_keys=4096)
_upload_limiter = SlidingWindowLimiter(6, 300, max_keys=4096)


class ExchangeRequest(BaseModel):
    token: str = Field(min_length=20, max_length=200)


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


class BatchRequest(BaseModel):
    seq: int = Field(ge=0, le=10_000)
    messages: List[Dict[str, Any]] = Field(max_length=MAX_BATCH_MESSAGES)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    public_base_url()
    database('pp_api')
    yield


app = FastAPI(
    title='PesaPilot public API', version='2.0', lifespan=lifespan,
    docs_url=None, redoc_url=None, openapi_url=None,
)
app.add_middleware(BodyLimitMiddleware, default_bytes=1_048_576, upload_bytes=MAX_UPLOAD_BYTES + 64 * 1024)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(HostGuardMiddleware)
if (WEB_DIST / 'static').is_dir():
    app.mount('/static', StaticFiles(directory=WEB_DIST / 'static'), name='static')


def _db(uid: str | None = None):
    base = database('pp_api')
    return base.for_user(uid) if uid else base


def _import_status(uid: str, import_id: str) -> Dict[str, Any]:
    row = _db(uid)._fetch_one(
        'SELECT id::text AS import_id, status, batches_received, batches_done, '
        'messages_received, inserted, duplicates, rejected, error '
        'FROM imports WHERE id = %s::uuid AND user_id = %s::uuid',
        (import_id, uid),
        user_id=uid,
    )
    if row is None:
        raise HTTPException(status_code=404, detail='Import not found')
    return row


def _owned_import(uid: str, import_id: str) -> Dict[str, Any]:
    if not re.fullmatch(r'[0-9a-fA-F-]{36}', import_id or ''):
        raise HTTPException(status_code=404, detail='Import not found')
    return _import_status(uid, import_id)


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="robots" content="noindex,nofollow">'
        '<link rel="stylesheet" href="/static/app.css">'
        f'<title>{html.escape(title)}</title></head><body><main>{body}</main></body></html>',
        status_code=status,
        headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'},
    )


def _error(message: str, code: str, status: int = 400) -> HTMLResponse:
    return _page(code, f'<h1>{html.escape(code)}</h1><p>{html.escape(message)}</p>', status)


@app.get('/')
def dashboard_shell() -> Response:
    index = WEB_DIST / 'index.html'
    if index.is_file():
        return FileResponse(index, media_type='text/html')
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<title>PesaPilot-</title></head><body><main>'
        '<h1>PesaPilot-</h1><p>Dashboard assets are not installed.</p>'
        '</main></body></html>'
    )


@app.get('/healthz')
def healthz() -> Dict[str, str]:
    return {'status': 'ok'}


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
        'SELECT status, weekly_summary, monthly_summary, import_sealed_at IS NOT NULL AS import_sealed '
        'FROM users WHERE id = %s::uuid',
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
        'weekly_summary': bool(user.get('weekly_summary')),
        'monthly_summary': bool(user.get('monthly_summary')),
        'import_sealed': bool(user.get('import_sealed')),
        'transactions': int(totals.get('transactions') or 0),
        'first_transaction': totals.get('first_transaction'),
        'last_transaction': totals.get('last_transaction'),
    }


@app.post('/v1/imports')
def create_import(uid: str = Depends(require_session)) -> Dict[str, Any]:
    result = _db(uid).begin_import(uid, 'browser', None, 'browser-import', 0, MAX_IMPORT_MESSAGES)
    outcome = result.get('outcome')
    if outcome == 'busy':
        raise HTTPException(status_code=409, detail='An import is already in progress')
    if outcome == 'limit':
        raise HTTPException(status_code=413, detail='Import exceeds the transaction limit')
    if outcome != 'ok' or not result.get('import_id'):
        raise HTTPException(status_code=503, detail='Could not start import')
    audit(uid, 'browser_import_started', role='pp_api')
    return {
        'import_id': result['import_id'],
        'max_batch_messages': MAX_BATCH_MESSAGES,
        'max_batch_bytes': MAX_BATCH_BYTES,
        'max_import_messages': MAX_IMPORT_MESSAGES,
    }


@app.post('/v1/imports/{import_id}/batches')
def upload_batch(import_id: str, payload: BatchRequest,
                 uid: str = Depends(require_session)) -> Dict[str, str]:
    row = _owned_import(uid, import_id)
    if row.get('status') != 'open':
        raise HTTPException(status_code=409, detail='Import is no longer accepting batches')
    if len(payload.messages) > MAX_BATCH_MESSAGES:
        raise HTTPException(status_code=413, detail='Batch too large')
    if sum(len(str(m.get('b') or '')) for m in payload.messages) > MAX_BATCH_BYTES:
        raise HTTPException(status_code=413, detail='Batch too large')
    normalized, rejected = parse_web_batch(payload.messages)
    if not normalized:
        raise HTTPException(status_code=422, detail='No M-Pesa messages found in this batch')
    if int(row.get('messages_received') or 0) + len(normalized) > MAX_IMPORT_MESSAGES:
        raise HTTPException(status_code=413, detail='Import exceeds the transaction limit')
    try:
        _db(uid).append_import_batch(import_id, uid, payload.seq, len(normalized), normalized, rejected)
    except Exception as exc:
        logger.warning('Batch rejected: %s', exc)
        raise HTTPException(status_code=409, detail='Import is no longer accepting batches') from exc
    return {'status': 'ok'}


@app.post('/v1/imports/{import_id}/complete')
def complete_import(import_id: str, uid: str = Depends(require_session)) -> Dict[str, Any]:
    row = _owned_import(uid, import_id)
    if row.get('status') == 'open':
        _db(uid).start_import(import_id, uid, 0, 0, 0)
        audit(uid, 'browser_import_completed', role='pp_api')
    return _import_status(uid, import_id)


@app.get('/v1/imports/{import_id}')
def import_status(import_id: str, uid: str = Depends(require_session)) -> Dict[str, Any]:
    return _import_status(uid, import_id)


@app.get('/v1/me/export')
def export_data(uid: str = Depends(require_session)) -> Response:
    db = _db(uid)
    payload = {
        'profile': db._fetch_one(
            'SELECT id::text, status, consent_version, consent_at, weekly_summary, monthly_summary, created_at '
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
        'budget_alerts': db._fetch_all(
            'SELECT b.category, b.period, a.period_start, a.level, a.created_at '
            'FROM budget_alerts a JOIN budgets b ON b.id = a.budget_id '
            'WHERE a.user_id = %s::uuid', (uid,), user_id=uid,
        ),
        'imports': db._fetch_all(
            'SELECT status, file_name, batches_received, messages_received, inserted, '
            'duplicates, rejected, created_at, completed_at FROM imports '
            'WHERE user_id = %s::uuid', (uid,), user_id=uid,
        ),
    }
    body = json.dumps(payload, default=str, indent=2).encode('utf-8')
    audit(uid, 'data_export', role='pp_api')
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


@app.get('/u/{token}', response_class=HTMLResponse)
def upload_form(token: str, request: Request) -> HTMLResponse:
    ip = client_ip(request)
    if not _TOKEN_RE.fullmatch(token):
        return _error('This link is not valid.', 'Invalid link')
    if not _upload_limiter.hit(ip):
        raise too_many(_upload_limiter, ip)
    uid = _db().peek_link_token(hash_token(token), 'upload')
    if not uid:
        return _error('This link has expired or was already used.', 'Link unavailable')
    safe = html.escape(token)
    return _page(
        'PesaPilot- upload',
        '<h1>Upload your SMS backup</h1>'
        '<p>Choose the XML backup made by the SMS Backup &amp; Restore app. You can come back with a newer '
        'backup at any time: transactions that are already stored are skipped and only new ones are added.</p>'
        f'<form method="post" action="/u/{safe}" enctype="multipart/form-data">'
        '<label for="file">SMS XML file</label> '
        '<input id="file" type="file" name="file" accept=".xml,text/xml,application/xml" required> '
        '<button type="submit">Upload</button></form>'
        f'<p>Maximum size: {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.</p>',
    )


@app.post('/u/{token}', response_class=HTMLResponse)
async def upload_file(token: str, request: Request, file: UploadFile = File(...)) -> HTMLResponse:
    ip = client_ip(request)
    if not _TOKEN_RE.fullmatch(token):
        return _error('This link is not valid.', 'Invalid link')
    if not _upload_limiter.hit(ip):
        raise too_many(_upload_limiter, ip)
    db = _db()
    uid = await run_in_threadpool(db.peek_link_token, hash_token(token), 'upload')
    if not uid:
        return _error('This link has expired or was already used.', 'Link unavailable')

    digest = hashlib.sha256()
    buffer = io.BytesIO()
    total = 0
    while True:
        chunk = await file.read(64 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_UPLOAD_BYTES:
            return _error('The file is too large.', 'File too large', 413)
        digest.update(chunk)
        buffer.write(chunk)
    buffer.seek(0)
    file_hash = digest.digest()

    try:
        batches, seen, rejected, duplicates = await run_in_threadpool(
            parse_xml_batches, buffer, MAX_IMPORT_MESSAGES,
        )
    except ValueError as exc:
        return _error(str(exc), 'File rejected')
    if not batches:
        return _error('No M-Pesa transactions were found in this file. Check that it is the SMS Backup & Restore XML '
                      'that includes your M-Pesa messages, then try again with this same link.',
                      'Nothing to import')

    claimed = await run_in_threadpool(db.consume_link_token, hash_token(token), 'upload')
    if not claimed or str(claimed) != str(uid):
        return _error('This link has expired or was already used.', 'Link unavailable')

    user_db = _db(uid)
    try:
        started = await run_in_threadpool(
            user_db.begin_import, uid, 'xml', file_hash, (file.filename or 'sms.xml')[:200],
            total, MAX_IMPORT_MESSAGES,
        )
    except Exception as exc:
        logger.warning('begin_import failed: %s', exc)
        return _error('The import could not be started. Request a new link and try again.', 'Server error', 500)
    outcome = started.get('outcome')
    import_id = started.get('import_id')
    if outcome == 'same_file':
        return _error('This exact file was already imported. Make a fresh backup in SMS Backup & Restore and upload that.',
                      'Already imported', 409)
    if outcome == 'busy':
        return _error('Another import is already running for your account.', 'Import in progress', 409)
    if outcome == 'limit':
        return _error('Your account has reached the transaction limit.', 'Limit reached', 413)
    if outcome != 'ok' or not import_id:
        return _error('The import could not be started.', 'Server error', 500)

    def _store() -> None:
        for seq, batch in enumerate(batches):
            user_db.append_import_batch(import_id, uid, seq, len(batch), batch)
        user_db.start_import(import_id, uid, seen, rejected, duplicates)

    try:
        await run_in_threadpool(_store)
    except Exception as exc:
        logger.exception('Storing import batches failed: %s', exc)
        return _error('The import could not be stored. Request a new link and try again.', 'Server error', 500)
    audit(uid, 'xml_upload', {'bytes': total, 'messages': seen}, role='pp_api')

    dashboard_token = secrets.token_hex(32)
    link_state = await run_in_threadpool(
        user_db.issue_link_token, uid, hash_token(dashboard_token), LINK_TTL, 'dashboard',
    )
    stored = sum(len(b) for b in batches)
    body = (
        f'<h1>Upload received</h1>'
        f'<p>Found {stored} M-Pesa transactions in this file. Ones you already had are skipped and only new ones '
        f'are added; {rejected} other messages were ignored. '
        'Processing finishes in the background and this link is now used up. '
        'Next time, send "upload" on WhatsApp for a new link, or paste new M-Pesa messages in the chat.</p>'
    )
    if link_state == 'ok':
        body += f'<p><a href="/#t={html.escape(dashboard_token)}">Open your private dashboard</a></p>'
    return _page('Upload complete', body)


def app_factory() -> FastAPI:
    return app
