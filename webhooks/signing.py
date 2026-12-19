"""The signature a receiver checks. A receiver needs only this file's two ideas: HMAC-SHA256 over "<timestamp>.<body>"."""

import hashlib
import hmac
import time
from typing import Optional


def sign(secret: str, body: bytes, timestamp: int) -> str:
    """The value of the X-Gateway-Signature header: t=<unix seconds>,v1=<hex hmac>."""
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={mac}"


def verify(secret: str, body: bytes, header: str, tolerance_seconds: int = 300, now: Optional[float] = None) -> bool:
    """True when the header matches the body and is not older than the tolerance (this stops a recorded message being replayed later)."""
    try:
        parts = dict(item.split("=", 1) for item in header.split(","))
        timestamp = int(parts["t"])
        given = parts["v1"]
    except (KeyError, ValueError):
        return False
    if abs((now if now is not None else time.time()) - timestamp) > tolerance_seconds:
        return False
    expected = sign(secret, body, timestamp).split("v1=", 1)[1]
    return hmac.compare_digest(expected, given)
