"""Key helpers shared by the core API and the migration/backfill scripts."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from typing import Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

JID_PREFIX = 'v1:'


def _decode_key(name: str, raw: Optional[str] = None) -> bytes:
    value = (raw if raw is not None else os.getenv(name, '')).strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    try:
        if len(value) == 64 and all(c in '0123456789abcdefABCDEF' for c in value):
            key = bytes.fromhex(value)
        else:
            padded = value + '=' * (-len(value) % 4)
            try:
                key = base64.b64decode(padded, validate=True)
            except Exception:
                key = base64.urlsafe_b64decode(padded)
    except Exception as exc:
        raise RuntimeError(f"{name} must be base64 or hex") from exc
    if len(key) != 32:
        raise RuntimeError(f"{name} must decode to exactly 32 bytes")
    return key


def encryption_key() -> bytes:
    return _decode_key('PP_ENCRYPTION_KEY')


def hmac_key() -> bytes:
    return _decode_key('PP_HMAC_KEY')


def encrypt_jid(jid: str) -> str:
    nonce = os.urandom(12)
    ciphertext = AESGCM(encryption_key()).encrypt(nonce, jid.encode('utf-8'), None)
    return JID_PREFIX + base64.urlsafe_b64encode(nonce + ciphertext).decode('ascii').rstrip('=')


def decrypt_jid(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError('missing wa_jid_enc')
    if not value.startswith(JID_PREFIX):
        # Legacy rows were stored in plaintext.  Tolerate them for reads only;
        # identify_user() rewrites the value on the next contact.
        return value
    raw = base64.urlsafe_b64decode(value[len(JID_PREFIX):] + '=' * (-len(value[len(JID_PREFIX):]) % 4))
    if len(raw) < 29:
        raise ValueError('truncated wa_jid_enc')
    return AESGCM(encryption_key()).decrypt(raw[:12], raw[12:], None).decode('utf-8')


def identity_hash(kind: str, value: str) -> bytes:
    """HMAC of 'pn:<number>' or 'lid:<number>'; never store the raw identifier."""
    if kind not in ('pn', 'lid') or not value:
        raise ValueError('invalid identity')
    return hmac.new(hmac_key(), f'{kind}:{value}'.encode('utf-8'), hashlib.sha256).digest()


def hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode('utf-8')).digest()


def hash_pin(pin: str, salt: Optional[bytes] = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac('sha256', pin.encode('utf-8'), salt, 120_000)
    return 'pbkdf2$' + base64.urlsafe_b64encode(salt + digest).decode('ascii')


def verify_pin(pin: str, stored: Optional[str]) -> bool:
    if not stored or not stored.startswith('pbkdf2$'):
        return False
    try:
        raw = base64.urlsafe_b64decode(stored[len('pbkdf2$'):] + '===')
    except Exception:
        return False
    if len(raw) != 48:
        return False
    candidate = hashlib.pbkdf2_hmac('sha256', pin.encode('utf-8'), raw[:16], 120_000)
    return hmac.compare_digest(candidate, raw[16:])
