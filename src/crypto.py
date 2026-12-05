from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
from typing import Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

JID_PREFIX = 'v2:'
JID_AAD = b'pesapilot-wa-jid-v2'
PIN_PREFIX = 'pbkdf2$'
PIN_ITERATIONS = 600_000
PIN_MIN_ITERATIONS = 100_000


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


def validate_keys() -> None:
    keys = [_decode_key(name) for name in ('PP_CONTEXT_KEY', 'PP_ENCRYPTION_KEY', 'PP_HMAC_KEY')]
    if len(set(keys)) != len(keys):
        raise RuntimeError('PP_CONTEXT_KEY, PP_ENCRYPTION_KEY and PP_HMAC_KEY must all be different')


def encrypt_jid(jid: str) -> str:
    nonce = os.urandom(12)
    ciphertext = AESGCM(encryption_key()).encrypt(nonce, jid.encode('utf-8'), JID_AAD)
    return JID_PREFIX + base64.urlsafe_b64encode(nonce + ciphertext).decode('ascii').rstrip('=')


def decrypt_jid(value: str) -> str:
    if not isinstance(value, str) or not value.startswith(JID_PREFIX):
        raise ValueError('unsupported wa_jid_enc')
    body = value[len(JID_PREFIX):]
    raw = base64.urlsafe_b64decode(body + '=' * (-len(body) % 4))
    if len(raw) < 29:
        raise ValueError('truncated wa_jid_enc')
    return AESGCM(encryption_key()).decrypt(raw[:12], raw[12:], JID_AAD).decode('utf-8')


def identity_hash(kind: str, value: str) -> bytes:
    if kind not in ('pn', 'lid') or not value:
        raise ValueError('invalid identity')
    return hmac.new(hmac_key(), f'{kind}:{value}'.encode('utf-8'), hashlib.sha256).digest()


def hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode('utf-8')).digest()


DEVICE_CODE_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'
DEVICE_CODE_LENGTH = 10
_DEVICE_CODE_RE = re.compile(r'^[A-HJ-KM-NP-Z2-9]{10}$')


def generate_device_code() -> str:
    return ''.join(secrets.choice(DEVICE_CODE_ALPHABET) for _ in range(DEVICE_CODE_LENGTH))


def format_device_code(code: str) -> str:
    return f'{code[:4]}-{code[4:8]}-{code[8:]}'


def normalize_device_code(text: object) -> Optional[str]:
    cleaned = re.sub(r'[^A-Za-z0-9]', '', str(text or '')).upper()
    return cleaned if _DEVICE_CODE_RE.fullmatch(cleaned) else None


def hash_device_code(code: str) -> bytes:
    return hmac.new(hmac_key(), b'pesapilot-device-code-v1:' + code.encode('utf-8'), hashlib.sha256).digest()


def _pin_material(pin: str) -> bytes:
    pepper = hmac.new(hmac_key(), b'pesapilot-pin-pepper-v1', hashlib.sha256).digest()
    return hmac.new(pepper, pin.encode('utf-8'), hashlib.sha256).digest()


def hash_pin(pin: str, salt: Optional[bytes] = None, iterations: int = PIN_ITERATIONS) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac('sha256', _pin_material(pin), salt, iterations)
    return f'{PIN_PREFIX}{iterations}${base64.urlsafe_b64encode(salt + digest).decode("ascii")}'


def verify_pin(pin: str, stored: Optional[str]) -> bool:
    if not stored or not stored.startswith(PIN_PREFIX):
        return False
    try:
        iterations_text, encoded = stored[len(PIN_PREFIX):].split('$', 1)
        iterations = int(iterations_text)
        raw = base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4))
    except Exception:
        return False
    if len(raw) != 48 or not PIN_MIN_ITERATIONS <= iterations <= 5_000_000:
        return False
    candidate = hashlib.pbkdf2_hmac('sha256', _pin_material(pin), raw[:16], iterations)
    return hmac.compare_digest(candidate, raw[16:])
