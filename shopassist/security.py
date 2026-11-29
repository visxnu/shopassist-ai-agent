"""Authentication tokens and rate limiting (standard library only).

Tokens: a signed, expiring "customer id" (like a minimal JWT).
    token = base64(payload) + "." + base64(HMAC-SHA256(secret, payload))
The server can verify a token without a database lookup, and nobody can
change the customer id inside it without knowing the secret key.

Rate limiting: a sliding window per key (e.g. per customer). Protects the
LLM budget and blocks scripted abuse. In-memory; use Redis when running
more than one server process.
"""
import base64
import hashlib
import hmac
import json
import threading
import time
from collections import defaultdict, deque


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue_token(customer_id: int, secret: str, ttl_s: int = 3600, now: float | None = None) -> str:
    payload = json.dumps({"sub": customer_id, "exp": int((now or time.time()) + ttl_s)}, separators=(",", ":"))
    body = _b64(payload.encode())
    sig = _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_token(token: str, secret: str, now: float | None = None) -> int | None:
    """Return the customer id, or None if the token is malformed, tampered with or expired."""
    try:
        body, sig = token.split(".")
        expected = _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):          # constant-time: no timing attacks
            return None
        payload = json.loads(_unb64(body))
        if payload["exp"] < (now or time.time()):
            return None
        return int(payload["sub"])
    except (ValueError, KeyError, TypeError):
        return None


class RateLimiter:
    def __init__(self, limit: int, window_s: float, clock=time.monotonic):
        self.limit, self.window, self.clock = limit, window_s, clock
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> tuple[bool, float]:
        """(allowed, seconds_until_next_allowed)."""
        now = self.clock()
        with self._lock:
            hits = self._hits[key]
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return False, round(hits[0] + self.window - now, 1)
            hits.append(now)
            return True, 0.0
