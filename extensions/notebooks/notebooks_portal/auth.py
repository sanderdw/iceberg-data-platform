"""Who is calling: Keycloak tokens for the bridge audience, from an agent (bearer) or a browser session.

Agents and scripts send a bearer token issued to `iceberg-notebooks-mcp` (or `ext-notebooks`).
Browsers sign in through `ext-notebooks` with authorization code + PKCE; their tokens stay on the
server. Catalog access is minted per notebook through Bridge v1.1 `user-tokens`.
"""

import base64
import hashlib
import logging
import secrets
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlsplit

import httpx
from joserfc import jwt
from joserfc.errors import InvalidKeyIdError
from joserfc.jwk import KeySet
from joserfc.jws import JWSRegistry

from .errors import NotebooksError

AUDIENCE = "iceberg-bridge"
COOKIE = "iceberg_notebooks_session"
LOGIN_COOKIE = "iceberg_notebooks_login"
LOGIN_SECONDS = 300
SILENT_COOKIE = "iceberg_notebooks_silent"
SILENT_SECONDS = 60
LOG = logging.getLogger(__name__)


@dataclass
class Caller:
    token: str = field(repr=False)
    subject: str
    name: str
    client: str
    expires_at: float
    session_id: str | None = None

    @property
    def agent(self) -> bool:
        return self.client.endswith("-mcp")


@dataclass
class Session:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    access_until: float
    expires: float


class TokenVerifier:
    def __init__(self, settings, http=None):
        self.settings = settings
        self.http = http or httpx.AsyncClient(timeout=10, trust_env=False)
        self.keys = None

    async def close(self):
        await self.http.aclose()

    async def fetch_keys(self):
        response = await self.http.get(self.settings.internal_issuer + "/protocol/openid-connect/certs")
        response.raise_for_status()
        self.keys = KeySet.import_key_set(response.json())

    async def verify(self, token: str, session_id: str | None = None) -> Caller:
        try:
            if self.keys is None:
                await self.fetch_keys()
            registry = JWSRegistry(algorithms=["RS256"])
            try:
                decoded = jwt.decode(token, self.keys, registry=registry)
            except InvalidKeyIdError:
                await self.fetch_keys()
                decoded = jwt.decode(token, self.keys, registry=registry)
            claims = decoded.claims
            jwt.JWTClaimsRegistry(
                iss={"essential": True, "value": self.settings.issuer},
                aud={"essential": True, "value": AUDIENCE},
                sub={"essential": True},
                exp={"essential": True},
                azp={"essential": True},
            ).validate(claims)
        except Exception as exc:  # noqa: BLE001 - Token and provider errors are never disclosed.
            LOG.info("Token rejected: %s", type(exc).__name__)
            raise NotebooksError(401, "Sign in again: the token is invalid or expired.", "unauthorized") from None
        if claims["azp"] not in (self.settings.client_id, self.settings.mcp_client_id):
            raise NotebooksError(401, "This token was not issued to the Notebooks extension.", "unauthorized")
        name = (claims.get("polaris") or {}).get("principal_name")
        if not isinstance(name, str) or not name.startswith("portal-"):
            raise NotebooksError(403, "Your account is not linked to a platform user.", "not_linked")
        return Caller(
            token,
            claims["sub"],
            claims.get("preferred_username", ""),
            claims["azp"],
            float(claims["exp"]),
            session_id=session_id,
        )


def pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


class BrowserLogin:
    """Authorization code with PKCE; sessions and refresh tokens stay in this process."""

    def __init__(self, settings, verifier, http=None):
        self.settings = settings
        self.verifier = verifier
        self.http = http or httpx.AsyncClient(timeout=15, trust_env=False)
        self.pending: dict[str, dict] = {}
        self.sessions: dict[str, Session] = {}

    async def close(self):
        await self.http.aclose()

    @property
    def redirect_uri(self) -> str:
        return self.settings.origin + "/auth/callback"

    def start(self, return_to="/", silent=False):
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v["until"] > now}
        while len(self.pending) >= 500:
            del self.pending[next(iter(self.pending))]
        state, binding, (code_verifier, challenge) = secrets.token_urlsafe(24), secrets.token_urlsafe(32), pkce()
        parsed = urlsplit(return_to)
        if (
            parsed.scheme
            or parsed.netloc
            or not return_to.startswith("/")
            or return_to.startswith("//")
            or "\\" in return_to
        ):
            return_to = "/"
        self.pending[state] = {
            "verifier": code_verifier,
            "until": now + LOGIN_SECONDS,
            "return_to": return_to,
            "binding": hashlib.sha256(binding.encode()).hexdigest(),
            "silent": silent,
        }
        query = urlencode(
            {
                "client_id": self.settings.client_id,
                "response_type": "code",
                "redirect_uri": self.redirect_uri,
                "scope": "openid profile",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                **({"prompt": "none"} if silent else {}),
            }
        )
        return self.settings.issuer + "/protocol/openid-connect/auth?" + query, binding

    def abandon(self, state):
        pending = self.pending.pop(state or "", None)
        return pending["return_to"] if pending and pending["silent"] else None

    async def token(self, data):
        try:
            response = await self.http.post(
                self.settings.internal_issuer + "/protocol/openid-connect/token",
                data={**data, "client_id": self.settings.client_id, "client_secret": self.settings.client_secret},
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise NotebooksError(401, "Sign-in failed. Try again.", "unauthorized") from exc
        return response.json()

    async def finish(self, state, code, binding=""):
        pending = self.pending.pop(state or "", None)
        if not pending or pending["until"] <= time.monotonic() or not code:
            raise NotebooksError(401, "The sign-in expired. Try again.", "unauthorized")
        if not secrets.compare_digest(pending["binding"], hashlib.sha256((binding or "").encode()).hexdigest()):
            raise NotebooksError(401, "Start the sign-in again from this browser.", "unauthorized")
        issued = await self.token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
                "code_verifier": pending["verifier"],
            }
        )
        session_id = secrets.token_urlsafe(32)
        caller = await self.verifier.verify(issued["access_token"], session_id=session_id)
        now = time.monotonic()
        self.sessions[session_id] = Session(
            issued["access_token"],
            issued.get("refresh_token", ""),
            now + max(0, caller.expires_at - time.time() - 5),
            now + 28800,
        )
        return session_id, pending["return_to"]

    async def caller(self, session_id: str | None) -> Caller:
        session = self.sessions.get(session_id or "")
        now = time.monotonic()
        if not session or session.expires <= now:
            self.sessions.pop(session_id or "", None)
            raise NotebooksError(401, "Sign in to continue.", "unauthorized")
        if session.access_until <= now + 30:
            if not session.refresh_token:
                raise NotebooksError(401, "Your sign-in expired. Sign in again.", "unauthorized")
            try:
                issued = await self.token({"grant_type": "refresh_token", "refresh_token": session.refresh_token})
            except NotebooksError:
                self.sessions.pop(session_id or "", None)
                raise
            caller = await self.verifier.verify(issued["access_token"], session_id=session_id)
            session.access_token = issued["access_token"]
            session.refresh_token = issued.get("refresh_token", session.refresh_token)
            session.access_until = time.monotonic() + max(0, caller.expires_at - time.time() - 5)
            return caller
        return await self.verifier.verify(session.access_token, session_id=session_id)

    def expired_sessions(self) -> list[str]:
        now = time.monotonic()
        expired = [sid for sid, sess in self.sessions.items() if sess.expires <= now]
        for sid in expired:
            self.sessions.pop(sid, None)
        return expired

    def logout(self, session_id: str | None) -> str:
        self.sessions.pop(session_id or "", None)
        return (
            self.settings.issuer
            + "/protocol/openid-connect/logout?"
            + urlencode({"client_id": self.settings.client_id, "post_logout_redirect_uri": self.settings.origin + "/"})
        )
