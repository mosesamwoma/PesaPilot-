
from __future__ import annotations

import os
import re
import threading
from typing import Dict
from urllib.parse import urlparse

from dotenv import load_dotenv

load_dotenv()

_DB_CACHE: Dict[str, object] = {}
_DB_LOCK = threading.Lock()


def env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def env_int(name: str, default: int, minimum: int = 1, maximum: int = 100_000) -> int:
    try:
        value = int(env(name, str(default)))
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def _is_private_host(host: str) -> bool:
    if host in ('localhost', '127.0.0.1', '[::1]', '::1'):
        return True
    return re.match(r'^(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)', host) is not None


def public_base_url() -> str:
    value = env('PP_PUBLIC_BASE_URL')
    if not value:
        raise RuntimeError('PP_PUBLIC_BASE_URL is required')
    parsed = urlparse(value)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
        raise RuntimeError('PP_PUBLIC_BASE_URL must look like https://your.domain')
    if parsed.scheme == 'http' and not _is_private_host(parsed.hostname):
        raise RuntimeError('PP_PUBLIC_BASE_URL must use https unless it points at localhost or a private address')
    if parsed.path not in ('', '/') or parsed.query or parsed.fragment:
        raise RuntimeError('PP_PUBLIC_BASE_URL must not contain a path, query or fragment')
    return value.rstrip('/')


def database(role: str | None = None):
    from src.database import PostgresDB

    resolved = role or env('PP_DB_ROLE', 'pp_worker')
    if resolved not in ('pp_api', 'pp_worker'):
        raise RuntimeError(f'Unsupported PP_DB_ROLE: {resolved}')
    cached = _DB_CACHE.get(resolved)
    if cached is not None:
        return cached
    with _DB_LOCK:
        cached = _DB_CACHE.get(resolved)
        if cached is None:
            previous = os.environ.get('PP_DB_ROLE')
            os.environ['PP_DB_ROLE'] = resolved
            try:
                cached = PostgresDB()
            finally:
                if previous is None:
                    os.environ.pop('PP_DB_ROLE', None)
                else:
                    os.environ['PP_DB_ROLE'] = previous
            _DB_CACHE[resolved] = cached
    return cached
