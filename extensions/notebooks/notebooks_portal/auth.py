"""Who is calling: Keycloak tokens for the bridge audience, from an agent (bearer) or a browser session.

Agents and scripts send a bearer token issued to `iceberg-notebooks-mcp` (or `ext-notebooks`).
Browsers sign in through `ext-notebooks` with authorization code + PKCE and `offline_access`; their
tokens stay on the server, and a session lasts until Keycloak refuses to refresh it or the browser
leaves it unused for IDLE_SECONDS. Catalog access is minted per marimo session through Bridge v1.1
`user-tokens`, with the credentials of the session's owner (`Credentials`).
"""

import base64
import hashlib
import logging
import secrets
import time
from contextlib import suppress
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
# The session cookie's lifetime: Keycloak's offline sessions for ext-notebooks last at most this long.
SESSION_SECONDS = 90 * 86400
# A browser session nobody used for this long is dropped.
IDLE_SECONDS = 30 * 86400
# A marimo session whose owner's newest bearer token expired longer ago than this, with no browser session, stops.
BEARER_GRACE_SECONDS = 300
LOG = logging.getLogger(__name__)


@dataclass
class Caller:
    token: str = field(repr=False)
    subject: str
    name: str
    client: str
    expires_at: float


@dataclass
class Session:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    access_until: float
    subject: str
    used: float = field(default_factory=time.monotonic)
    # Proves the sign-in to Keycloak at sign-out, so Keycloak ends its session without asking for confirmation.
    id_token: str = field(default="", repr=False)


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

    async def verify(self, token: str) -> Caller:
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
        return Caller(token, claims["sub"], claims.get("preferred_username", ""), claims["azp"], float(claims["exp"]))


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
                "scope": "openid profile offline_access",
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
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (400, 401):
                # Keycloak refused the grant: the session was ended, the user disabled or the code reused.
                raise NotebooksError(401, "Sign-in failed. Try again.", "unauthorized") from exc
            raise NotebooksError(503, "Sign-in is unavailable. Try again shortly.", "unavailable") from exc
        except httpx.HTTPError as exc:
            raise NotebooksError(503, "Sign-in is unavailable. Try again shortly.", "unavailable") from exc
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
        caller = await self.verifier.verify(issued["access_token"])
        self.sessions[session_id] = Session(
            issued["access_token"],
            issued.get("refresh_token", ""),
            time.monotonic() + max(0, caller.expires_at - time.time() - 5),
            caller.subject,
            id_token=issued.get("id_token", ""),
        )
        return session_id, pending["return_to"]

    async def caller(self, session_id: str | None) -> Caller:
        """The browser's caller; counts as use of the session."""
        session = self.sessions.get(session_id or "")
        if not session or session.used <= time.monotonic() - IDLE_SECONDS:
            self.sessions.pop(session_id or "", None)
            raise NotebooksError(401, "Sign in to continue.", "unauthorized")
        session.used = time.monotonic()
        return await self.current(session_id)

    async def current(self, session_id: str) -> Caller:
        """The session's caller, refreshed with Keycloak when due; ends the session when Keycloak refuses."""
        session = self.sessions.get(session_id)
        if not session:
            raise NotebooksError(401, "Sign in to continue.", "unauthorized")
        if session.access_until > time.monotonic() + 30:
            return await self.verifier.verify(session.access_token)
        if not session.refresh_token:
            self.sessions.pop(session_id, None)
            raise NotebooksError(401, "Your sign-in expired. Sign in again.", "unauthorized")
        try:
            issued = await self.token({"grant_type": "refresh_token", "refresh_token": session.refresh_token})
            caller = await self.verifier.verify(issued["access_token"])
        except NotebooksError as exc:
            if exc.status in (401, 403):
                self.sessions.pop(session_id, None)
            raise
        session.access_token = issued["access_token"]
        session.refresh_token = issued.get("refresh_token", session.refresh_token)
        session.id_token = issued.get("id_token", session.id_token)
        session.access_until = time.monotonic() + max(0, caller.expires_at - time.time() - 5)
        return caller

    def live(self, subject: str) -> list[str]:
        """The subject's sessions, most recently used first."""
        found = [(s.used, sid) for sid, s in self.sessions.items() if s.subject == subject]
        return [sid for _, sid in sorted(found, reverse=True)]

    async def sweep(self, owners: set[str]):
        """Drop browser sessions idle for IDLE_SECONDS, and refresh the due ones of marimo session owners, so a
        sign-out, disabled user or removed link in Keycloak ends them within minutes. Other sessions are left alone."""
        now = time.monotonic()
        for sid, session in list(self.sessions.items()):
            if session.used <= now - IDLE_SECONDS:
                self.sessions.pop(sid, None)
            elif session.subject in owners and session.access_until <= now + 90:
                with suppress(NotebooksError):
                    await self.current(sid)

    async def logout(self, session_id: str | None) -> Session | None:
        """End the session and revoke its refresh token at Keycloak, best effort; returns the ended session.

        An offline session otherwise stays listed in Keycloak until it times out.
        """
        session = self.sessions.pop(session_id or "", None)
        if session is None:
            return None
        if session.refresh_token:
            try:
                response = await self.http.post(
                    self.settings.internal_issuer + "/protocol/openid-connect/revoke",
                    data={
                        "token": session.refresh_token,
                        "token_type_hint": "refresh_token",
                        "client_id": self.settings.client_id,
                        "client_secret": self.settings.client_secret,
                    },
                    timeout=5,
                )
                response.raise_for_status()
            except httpx.HTTPError as exc:
                LOG.warning("Could not revoke the refresh token at sign-out: %s", type(exc).__name__)
        return session

    def logout_url(self, id_token: str = "") -> str:
        """Keycloak's end-session address. With the ID token Keycloak signs out at once; without it, it asks first."""
        return (
            self.settings.issuer
            + "/protocol/openid-connect/logout?"
            + urlencode({
                "client_id": self.settings.client_id,
                "post_logout_redirect_uri": self.settings.origin + "/",
                **({"id_token_hint": id_token} if id_token else {}),
            })
        )


class Credentials:
    """Whose token renews a marimo session: the owner's live browser session, else the newest bearer token the
    owner sent to the REST API or MCP. Marimo sessions belong to the owner (Keycloak subject), not to a browser
    session."""

    def __init__(self, login):
        self.login = login
        self.bearers: dict[str, Caller] = {}

    def seen(self, caller: Caller):
        """Remember a bearer caller's token when it outlives the one already kept."""
        kept = self.bearers.get(caller.subject)
        if kept is None or caller.expires_at >= kept.expires_at:
            self.bearers[caller.subject] = caller

    async def caller(self, subject: str) -> Caller:
        """The owner's current caller: a browser session (refreshed as needed), else an unexpired bearer token."""
        for sid in self.login.live(subject):
            try:
                return await self.login.current(sid)
            except NotebooksError as exc:
                if exc.status not in (401, 403):
                    raise
        bearer = self.bearers.get(subject)
        if bearer and bearer.expires_at > time.time() + 5:
            return bearer
        raise NotebooksError(401, "The session's owner is no longer signed in.", "unauthorized")

    def available(self, subject: str) -> bool:
        """Whether the owner still has a browser session, or a bearer token that expired at most a grace ago."""
        bearer = self.bearers.get(subject)
        return bool(self.login.live(subject)) or bool(
            bearer and bearer.expires_at > time.time() - BEARER_GRACE_SECONDS
        )

    def prune(self):
        cutoff = time.time() - BEARER_GRACE_SECONDS
        self.bearers = {s: c for s, c in self.bearers.items() if c.expires_at > cutoff}
