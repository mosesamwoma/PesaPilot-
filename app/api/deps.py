"""Shared authentication, rate limiting and analyzer helpers for the APIs."""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
from typing import Dict, Optional

from fastapi import HTTPException, Request

from app.config import database, env_int
from src.analyzer import MpesaAnalyzer
from src.crypto import hash_token
from src.security import (
    SlidingWindowLimiter,
    extract_token,
    install_log_redaction,
    load_internal_token,
    token_matches,
)

install_log_redaction()
logger = logging.getLogger(__name__)

SESSION_TTL_SECONDS = env_int('PP_SESSION_TTL_SECONDS', 7200, 60, 7200)
_ALLOWED_HOSTS = frozenset(
    host.strip().lower().rstrip('.')
    for host in os.getenv('PP_ALLOWED_HOSTS', '').split(',')
    if host.strip()
)

_request_limiter = SlidingWindowLimiter(env_int('PP_REQUESTS_PER_MIN', 120), 60, max_keys=8192)
_ai_limiter = SlidingWindowLimiter(env_int('PP_AI_PER_MIN', 20), 60, max_keys=4096)
_auth_failures = SlidingWindowLimiter(env_int('PP_AUTH_FAIL_LIMIT', 10), 300, max_keys=4096)
_internal_failures = SlidingWindowLimiter(20, 60, max_keys=4096)

_internal_token: Optional[str] = None


def client_ip(request: Request) -> str:
    return request.client.host if request.client else 'unknown'


def too_many(limiter: SlidingWindowLimiter, key: str) -> HTTPException:
    return HTTPException(
        status_code=429,
        detail='Too many requests',
        headers={'Retry-After': str(limiter.retry_after(key))},
    )


def clip(text: object, limit: int = 3400) -> str:
    """Fit a message into the outbox body column."""
    return str(text or '').strip()[:limit]


def unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail='Unauthorized',
        headers={'WWW-Authenticate': 'Bearer'},
    )


def resolve_session(token: str, role: str = 'pp_api') -> Optional[str]:
    """Resolve a dashboard session token without exposing the token to SQL."""
    row = database(role)._fetch_one(
        'SELECT app.resolve_session(%s::bytea, %s)::text AS user_id',
        (hash_token(token), SESSION_TTL_SECONDS),
        user_id=None,
    )
    return None if row is None else row.get('user_id')


def require_session(request: Request) -> str:
    token = extract_token(request.headers)
    if not token:
        raise unauthorized()
    # Never use the raw token as a dict key; it would sit in process memory.
    bucket = hashlib.sha256(token.encode('utf-8')).hexdigest()[:32]
    if not _request_limiter.hit(bucket):
        raise too_many(_request_limiter, bucket)
    user_id = resolve_session(token)
    if not user_id:
        ip = client_ip(request)
        _auth_failures.hit(ip)
        if _auth_failures.blocked(ip):
            raise too_many(_auth_failures, ip)
        raise unauthorized()
    request.state.user_id = user_id
    return user_id


def limit_ai(user_id: str) -> None:
    key = str(user_id)
    if not _ai_limiter.hit(key):
        raise too_many(_ai_limiter, key)


def _get_internal_token() -> str:
    global _internal_token
    if _internal_token is None:
        _internal_token = load_internal_token()
    return _internal_token


def require_internal(request: Request) -> None:
    supplied = extract_token(request.headers)
    ip = client_ip(request)
    if not token_matches(supplied, _get_internal_token()):
        _internal_failures.hit(ip)
        logger.warning('Rejected internal request from %s', ip)
        if _internal_failures.blocked(ip):
            raise too_many(_internal_failures, ip)
        raise unauthorized()


@functools.lru_cache(maxsize=256)
def analyzer_for(user_id: str, role: str = 'pp_worker') -> MpesaAnalyzer:
    """One analyzer per user, all sharing the process-wide connection pool."""
    db = database(role).for_user(user_id)
    return MpesaAnalyzer(db=db, user_id=user_id)


def audit(user_id: Optional[str], event: str, meta: Optional[Dict] = None,
          role: str = 'pp_api') -> None:
    try:
        database(role)._execute(
            'INSERT INTO audit_log (user_id, event, meta) VALUES (%s::uuid, %s, %s::jsonb)',
            (user_id, event[:60], json.dumps(meta or {})),
            user_id=None,
        )
    except Exception as exc:
        logger.warning('Could not write audit event %s: %s', event, exc)


class HostGuardMiddleware:
    """Reject unexpected Host headers when PP_ALLOWED_HOSTS is configured."""

    def __init__(self, asgi_app):
        self.asgi_app = asgi_app
        self.allowed = _ALLOWED_HOSTS

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or not self.allowed:
            await self.asgi_app(scope, receive, send)
            return
        host = ''
        for name, value in scope.get('headers', []):
            if name == b'host':
                host = value.decode('latin-1', 'replace').strip().lower().rstrip('.')
                break
        if host.split(':', 1)[0] not in self.allowed and host not in self.allowed:
            body = b'{"detail":"Invalid host"}'
            await send({
                'type': 'http.response.start', 'status': 400,
                'headers': [
                    (b'content-type', b'application/json'),
                    (b'content-length', str(len(body)).encode('ascii')),
                ],
            })
            await send({'type': 'http.response.body', 'body': body})
            return
        await self.asgi_app(scope, receive, send)


class BodyLimitMiddleware:
    """Reject oversized bodies before they reach the application."""

    def __init__(self, asgi_app, default_bytes: int, upload_bytes: int):
        self.asgi_app = asgi_app
        self.default_bytes = int(default_bytes)
        self.upload_bytes = int(upload_bytes)

    @staticmethod
    async def _reject(send, status: int, message: str) -> None:
        body = json.dumps({'detail': message}).encode('utf-8')
        await send({
            'type': 'http.response.start',
            'status': status,
            'headers': [
                (b'content-type', b'application/json'),
                (b'content-length', str(len(body)).encode('ascii')),
            ],
        })
        await send({'type': 'http.response.body', 'body': body})

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            await self.asgi_app(scope, receive, send)
            return

        path = scope.get('path', '')
        limit = self.upload_bytes if path.startswith('/u/') else self.default_bytes
        declared = None
        for name, value in scope.get('headers', []):
            if name == b'content-length':
                try:
                    declared = int(value)
                except ValueError:
                    declared = None
                break
        if declared is not None and declared > limit:
            await self._reject(send, 413, 'Request body too large')
            return

        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message['type'] == 'http.request':
                received += len(message.get('body', b''))
                if received > limit:
                    raise ValueError('body too large')
            return message

        try:
            await self.asgi_app(scope, limited_receive, send)
        except ValueError as exc:
            if str(exc) != 'body too large':
                raise
            # The response may already have started; there is nothing safe to do then.
            if not scope.get('_pp_response_started'):
                await self._reject(send, 413, 'Request body too large')


class SecurityHeadersMiddleware:
    """ASGI middleware adding hardening headers to every HTTP response."""

    def __init__(self, asgi_app):
        self.asgi_app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            await self.asgi_app(scope, receive, send)
            return

        async def wrapped_send(message):
            if message['type'] == 'http.response.start':
                scope['_pp_response_started'] = True
                headers = list(message.get('headers', []))
                extra = {
                    b'x-content-type-options': b'nosniff',
                    b'cache-control': b'no-store',
                    b'referrer-policy': b'no-referrer',
                    b'content-security-policy': (
                        b"default-src 'none'; script-src 'self'; style-src 'self'; "
                        b"img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
                        b"frame-ancestors 'none'; form-action 'self'"
                    ),
                }
                present = {k.lower() for k, _ in headers}
                for key, value in extra.items():
                    if key not in present:
                        headers.append((key, value))
                message = dict(message, headers=headers)
            await send(message)

        await self.asgi_app(scope, receive, wrapped_send)
