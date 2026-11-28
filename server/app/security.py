import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import OrderedDict, deque

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")


def new_token() -> str:
    return secrets.token_urlsafe(32)


def valid_token_shape(token: object) -> bool:
    return isinstance(token, str) and TOKEN_RE.fullmatch(token) is not None


def hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode("ascii")).digest()


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


class Crypto:
    def __init__(self, encryption_key: bytes, hmac_key: bytes):
        if len(encryption_key) != 32 or len(hmac_key) != 32:
            raise ValueError("keys must be 32 bytes")
        if encryption_key == hmac_key:
            raise ValueError("encryption and hmac keys must differ")
        self._aes = AESGCM(encryption_key)
        self._hmac_key = hmac_key

    def encrypt(self, plaintext: str, context: bytes = b"wa_jid") -> str:
        nonce = secrets.token_bytes(12)
        blob = nonce + self._aes.encrypt(nonce, plaintext.encode("utf-8"), context)
        return "v1." + base64.urlsafe_b64encode(blob).decode("ascii")

    def decrypt(self, token: str, context: bytes = b"wa_jid") -> str:
        if not token.startswith("v1."):
            raise ValueError("unknown ciphertext version")
        blob = base64.urlsafe_b64decode(token[3:].encode("ascii"))
        nonce, ciphertext = blob[:12], blob[12:]
        try:
            return self._aes.decrypt(nonce, ciphertext, context).decode("utf-8")
        except InvalidTag as exc:
            raise ValueError("ciphertext failed authentication") from exc

    def identity_hash(self, kind: str, value: str) -> bytes:
        return hmac.new(self._hmac_key, f"{kind}:{value}".encode(), hashlib.sha256).digest()


class SlidingWindowLimiter:
    def __init__(self, max_events: int, window_seconds: int, max_keys: int = 20_000):
        self.max_events = max_events
        self.window = window_seconds
        self.max_keys = max_keys
        self._events: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def hit(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            events = self._events.get(key)
            if events is None:
                if len(self._events) >= self.max_keys:
                    self._evict(now)
                events = deque()
                self._events[key] = events
            else:
                self._events.move_to_end(key)
            while events and now - events[0] > self.window:
                events.popleft()
            if len(events) >= self.max_events:
                return False
            events.append(now)
            return True

    def _evict(self, now: float) -> None:
        for key in [k for k, v in self._events.items() if not v or now - v[-1] > self.window]:
            del self._events[key]
        while len(self._events) >= self.max_keys:
            self._events.popitem(last=False)
