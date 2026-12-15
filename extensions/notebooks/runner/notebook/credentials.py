"""The session owner's catalog token, from the gateway, without ever holding an OIDC refresh token.

The gateway mints each token through the Bridge, so this process keeps one until shortly before it
expires instead of asking for a new one on every catalog request.
"""

import base64
import json
import os
import threading
import time
from pathlib import Path

import httpx

# A token is replaced this long before it expires; one without a stated or readable expiry is kept this long.
RENEW_BEFORE_SECONDS = 60
UNKNOWN_EXPIRY_SECONDS = 60
MIN_CACHE_SECONDS = 5
_clock = time.time
_lock = threading.Lock()
_cached = {"token": None, "renew_at": 0.0}


def token_expiry(token):
    """The `exp` claim of a JWT, in epoch seconds, read without verifying it; None for any other token."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        exp = claims["exp"]
        return float(exp) if isinstance(exp, int | float) and not isinstance(exp, bool) else None
    except (IndexError, KeyError, TypeError, ValueError):
        return None


def _fetch():
    """A new token and when it expires, from the gateway's renewal endpoint for this session."""
    try:
        # start.py moves this credential into marimo's private password file before exec.
        token_file = Path("/tmp/marimo-token")
        secret = token_file.read_text() if token_file.exists() else os.environ["MARIMO_GATEWAY_TOKEN"]
        response = httpx.get(
            os.environ["ICEBERG_SESSION_TOKEN_URL"],
            headers={"Authorization": f"Bearer {secret}"},
            timeout=20, trust_env=False,
        )
        response.raise_for_status()
        body = response.json()
        token, expires_in = body["access_token"], body.get("expires_in")
    except (httpx.HTTPError, KeyError, ValueError, OSError):
        raise RuntimeError("Could not renew this session's catalog access. Check that you are still signed in and try again.") from None
    now = _clock()
    if isinstance(expires_in, int) and expires_in > 0:
        return token, now + expires_in
    return token, token_expiry(token) or now + RENEW_BEFORE_SECONDS + UNKNOWN_EXPIRY_SECONDS


def access_token(*, fresh=False):
    """The owner's current catalog token, fetched again shortly before it expires, or now when `fresh`."""
    with _lock:
        if fresh or _cached["token"] is None or _clock() >= _cached["renew_at"]:
            _cached["token"] = None  # A failed renewal never leaves an expired token in use.
            token, expires_at = _fetch()
            renew_at = max(expires_at - RENEW_BEFORE_SECONDS, _clock() + MIN_CACHE_SECONDS)
            _cached["token"], _cached["renew_at"] = token, renew_at
        return _cached["token"]
