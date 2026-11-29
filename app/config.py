"""Shared runtime configuration for the API and worker processes."""

from __future__ import annotations

import os
import threading
from typing import Dict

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


def public_base_url() -> str:
    value = env('PP_PUBLIC_BASE_URL')
    if not value:
        raise RuntimeError('PP_PUBLIC_BASE_URL is required')
    return value.rstrip('/')


def database(role: str | None = None):
    """Return a shared PostgresDB pool for the requested runtime role."""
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
