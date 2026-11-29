"""Public-facing API: dashboard sessions, browser imports and the upload form."""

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
from app.config import database, env_int
from app.ingest import parse_web_batch, parse_xml_batches
from src.crypto import hash_token
from src.security import SlidingWindowLimiter

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
WEB_DIST = ROOT / 'web_dist'
if not (WEB_DIST / 'index.html').is_file() and (ROOT / 'web' / 'dist').is_dir():
    WEB_DIST = ROOT / 'web' / 'dist'
MAX_BATCH_MESSAGES = 500
MAX_BATCH_BYTES = 200_000
MAX_IMPORT_MESSAGES = env_int('PP_MAX_TRANSACTIONS_PER_USER', 100_000, 1, 1_000_000)
MAX_UPLOAD_BYTES = env_int('PP_UPLOAD_MAX_BYTES', 25 * 1024 * 1024, 1024, 100 * 1024 * 1024)
SESSION_TTL = env_int('PP_SESSION_TTL_SECONDS', 7200, 60, 7200)
LINK_TTL = env_int('PP_LINK_TTL_SECONDS', 3600, 60, 3600)

_TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]{20,200}$')
_exchange_limiter = SlidingWindowLimiter(12, 60, max_keys=4096)
_upload_limiter = SlidingWindowLimiter(6, 300, max_keys=4096)


class ExchangeRequest(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class ConfirmDelete(BaseModel):
    confirm: str = Field(max_length=10)


class BatchRequest(BaseModel):
    seq: int = Field(ge=0, le=10_000)
    messages: List[Dict[str, Any]] = Field(max_length=MAX_BATCH_MESSAGES)


@asynccontextmanager
async def lifespan(_app: FastAPI):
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
        'messages_received, inserted, updated, duplicates, rejected, error '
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


def _error(message: str, code: str) -> HTMLResponse:
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{html.escape(code)}</title></head><body><main>'
        f'<h1>{html.escape(code)}</h1><p>{html.escape(message)}</p>'
        '</main></body></html>',
        status_code=400,
    )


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


@app.post('/v1/session/exchange')
def exchange(payload: ExchangeRequest, request: Request) -> Dict[str, str]:
    ip = client_ip(request)
    if not _exchange_limiter.hit(ip):
        raise too_many(_exchange_limiter, ip)
    token = payload.token
    if not _TOKEN_RE.fullmatch(token):
        raise HTTPException(status_code=401, detail='Invalid link')
    session_token = secrets.token_urlsafe(32)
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
        'SELECT status, weekly_summary FROM users WHERE id = %s::uuid',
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
        'transactions': int(totals.get('transactions') or 0),
        'first_transaction': totals.get('first_transaction'),
        'last_transaction': totals.get('last_transaction'),
    }


@app.post('/v1/imports')
def create_import(uid: str = Depends(require_session)) -> Dict[str, Any]:
    db = _db(uid)
    if db.transaction_count(uid) >= MAX_IMPORT_MESSAGES:
        raise HTTPException(status_code=413, detail='Import exceeds the transaction limit')
    import_id = db.create_import(uid, None, '', 0)
    if not import_id:
        raise HTTPException(status_code=503, detail='Could not start import')
    return {
        'import_id': import_id,
        'max_batch_messages': MAX_BATCH_MESSAGES,
        'max_batch_bytes': MAX_BATCH_BYTES,
        'max_import_messages': MAX_IMPORT_MESSAGES,
    }


@app.post('/v1/imports/{import_id}/batches')
def upload_batch(import_id: str, payload: BatchRequest,
                 uid: str = Depends(require_session)) -> Dict[str, str]:
    row = _owned_import(uid, import_id)
    if row.get('status') not in ('open', 'queued'):
        raise HTTPException(status_code=409, detail='Import is no longer accepting batches')
    if len(payload.messages) > MAX_BATCH_MESSAGES:
        raise HTTPException(status_code=413, detail='Batch too large')
    if sum(len(str(m.get('b') or '')) for m in payload.messages) > MAX_BATCH_BYTES:
        raise HTTPException(status_code=413, detail='Batch too large')
    normalized, rejected = parse_web_batch(payload.messages)
    if not normalized:
        raise HTTPException(status_code=422, detail='No M-Pesa messages found in this batch')
    db = _db(uid)
    if int(row.get('messages_received') or 0) + len(normalized) > MAX_IMPORT_MESSAGES:
        raise HTTPException(status_code=413, detail='Import exceeds the transaction limit')
    if db.transaction_count(uid) + len(normalized) > MAX_IMPORT_MESSAGES:
        raise HTTPException(status_code=413, detail='Import exceeds the transaction limit')
    db.append_import_batch(import_id, uid, payload.seq, len(payload.messages), normalized, 0,
                           rejected=rejected)
    return {'status': 'ok'}


@app.post('/v1/imports/{import_id}/complete')
def complete_import(import_id: str, uid: str = Depends(require_session)) -> Dict[str, Any]:
    row = _owned_import(uid, import_id)
    if row.get('status') in ('done', 'failed'):
        return row
    db = _db(uid)
    db._execute(
        "UPDATE imports SET status = 'running', updated_at = now() "
        "WHERE id = %s::uuid AND user_id = %s::uuid AND status IN ('open', 'queued')",
        (import_id, uid), user_id=uid,
    )
    return _import_status(uid, import_id)


@app.get('/v1/imports/{import_id}')
def import_status(import_id: str, uid: str = Depends(require_session)) -> Dict[str, Any]:
    return _import_status(uid, import_id)


@app.get('/v1/me/export')
def export_data(uid: str = Depends(require_session)) -> Response:
    db = _db(uid)
    payload = {
        'profile': db._fetch_one(
            'SELECT id::text, status, consent_version, consent_at, weekly_summary, created_at '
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
    uid = _db().resolve_upload_token(hash_token(token), 'upload')
    if not uid:
        return _error('This link has expired or was already used.', 'Link unavailable')
    safe = html.escape(token)
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>PesaPilot- upload</title></head><body><main>'
        '<h1>Upload your SMS backup</h1>'
        '<p>Choose an XML export from SMS Backup &amp; Restore. Your file is processed on this server '
        'and never shared with other users.</p>'
        f'<form method="post" action="/u/{safe}" enctype="multipart/form-data">'
        '<label for="file">SMS XML file</label> '
        '<input id="file" type="file" name="file" accept=".xml,text/xml,application/xml" required> '
        '<button type="submit">Upload</button></form>'
        f'<p>Maximum size: {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.</p>'
        '</main></body></html>'
    )


@app.post('/u/{token}', response_class=HTMLResponse)
async def upload_file(token: str, request: Request, file: UploadFile = File(...)) -> HTMLResponse:
    ip = client_ip(request)
    if not _TOKEN_RE.fullmatch(token):
        return _error('This link is not valid.', 'Invalid link')
    if not _upload_limiter.hit(ip):
        raise too_many(_upload_limiter, ip)
    db = _db()
    uid = db.resolve_upload_token(hash_token(token), 'upload')
    if not uid or not db.consume_upload_token(hash_token(token), 'upload'):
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
            return _error('The file is too large.', 'File too large')
        digest.update(chunk)
        buffer.write(chunk)
    buffer.seek(0)

    user_db = _db(uid)
    file_hash = digest.digest()
    existing = user_db.find_import_by_hash(uid, file_hash)
    if existing and existing.get('status') == 'done':
        return HTMLResponse(
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<title>Already uploaded</title></head><body><main>'
            '<h1>Already uploaded</h1><p>This file was imported before; nothing new was added.</p>'
            '</main></body></html>'
        )

    try:
        batches, seen, rejected, duplicates = parse_xml_batches(buffer, MAX_IMPORT_MESSAGES)
    except ValueError as exc:
        return _error(str(exc), 'File rejected')

    import_id = user_db.create_import(
        uid, file_hash, (file.filename or 'sms.xml')[:200], total,
    )
    if not import_id:
        return _error('The import could not be started.', 'Server error')
    for seq, batch in enumerate(batches):
        user_db.append_import_batch(import_id, uid, seq, len(batch), batch, total)
    user_db._execute(
        "UPDATE imports SET status = 'running', messages_received = messages_received + %s, "
        "rejected = rejected + %s, duplicates = duplicates + %s, updated_at = now() "
        "WHERE id = %s::uuid AND user_id = %s::uuid",
        (seen, rejected, duplicates, import_id, uid), user_id=uid,
    )
    audit(uid, 'xml_upload', {'bytes': total, 'messages': seen}, role='pp_api')

    dashboard_token = secrets.token_urlsafe(32)
    user_db.issue_upload_token(uid, hash_token(dashboard_token), LINK_TTL, 'dashboard')
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>Upload complete</title></head><body><main>'
        f'<h1>Queued {sum(len(b) for b in batches)} transactions</h1>'
        f'<p>{rejected} messages were skipped and {duplicates} duplicates were merged. '
        'Processing continues in the background.</p>'
        f'<p><a href="/#t={html.escape(dashboard_token)}">Open your private dashboard</a></p>'
        '</main></body></html>'
    )


def app_factory() -> FastAPI:
    """Uvicorn factory entry point used by docker compose."""
    return app
