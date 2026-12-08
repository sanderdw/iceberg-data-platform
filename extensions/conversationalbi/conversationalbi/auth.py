"""Who is calling: Keycloak tokens for the bridge audience, from an agent (bearer) or a browser session.

Agents and scripts send a bearer token issued to `iceberg-<id>-mcp` (or `ext-<id>`). Browsers sign in
through `ext-<id>` with the authorization code flow and PKCE; their tokens stay on the server.
They ask for `offline_access`, like Snowflake OAuth: access tokens stay short, and the refresh token lives as
long as Keycloak's offline session (at most 90 days, 30 days unused) rather than its 30-minute SSO session. The
page refreshes silently until Keycloak refuses, then the person signs in again.
Either way the token is only good for this extension and the Bridge: Polaris refuses it.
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

from .errors import CbiError

AUDIENCE = "iceberg-bridge"
COOKIE = "iceberg_conversationalbi_session"
# Binds a sign-in to the browser that started it, so a callback URL sent to someone else signs nobody in.
LOGIN_COOKIE = "iceberg_conversationalbi_login"
LOGIN_SECONDS = 300
# Set while a silent sign-in (prompt=none) is under way, so a page that comes back without a session shows its
# sign-in button instead of trying again.
SILENT_COOKIE = "iceberg_conversationalbi_silent"
SILENT_SECONDS = 60
# The session cookie lasts as long as Keycloak's offline session can. The session ends sooner when Keycloak refuses
# a refresh, or when the browser did not use it for IDLE_SECONDS (Keycloak's offline idle limit).
SESSION_SECONDS = 90 * 24 * 3600
IDLE_SECONDS = 30 * 24 * 3600
LOG = logging.getLogger(__name__)


@dataclass
class Caller:
    token: str = field(repr=False)
    subject: str
    name: str
    client: str
    expires_at: float

    @property
    def agent(self):
        """Calls through the MCP client come from an AI agent acting for the user."""
        return self.client.endswith("-mcp")


@dataclass
class ExtensionCaller:
    """Another extension's service account, asking for one team and environment (evaluation.py)."""

    token: str = field(repr=False)
    extension: str
    expires_at: float
    team: str = ""
    environment: str = ""
    # The team's scope, shaped like the Bridge's /me, so every check in services.py applies unchanged.
    context: dict | None = field(default=None, repr=False)

    @property
    def subject(self):
        # Results are kept per caller, team and environment.
        return f"extension:{self.extension}:{self.team}:{self.environment}"

    @property
    def name(self):
        return self.extension

    @property
    def client(self):
        return "ext-" + self.extension

    agent = False


@dataclass
class Session:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    access_until: float
    # The browser's last use, in time.monotonic().
    used: float
    # Proves the sign-in to Keycloak at sign-out, so Keycloak ends its session without asking for confirmation.
    id_token: str = field(default="", repr=False)


class TokenVerifier:
    def __init__(self, settings, http=None):
        self.settings = settings
        self.http = http or httpx.AsyncClient(timeout=10, trust_env=False)
        self.keys = None

    async def fetch_keys(self):
        response = await self.http.get(self.settings.internal_issuer + "/protocol/openid-connect/certs")
        response.raise_for_status()
        self.keys = KeySet.import_key_set(response.json())

    async def verify(self, token):
        claims = await self.claims(token)
        if claims["azp"] not in (self.settings.client_id, self.settings.mcp_client_id):
            raise CbiError(401, "This token was not issued to Conversational BI.", "unauthorized")
        name = (claims.get("polaris") or {}).get("principal_name")
        if not isinstance(name, str) or not name.startswith("portal-"):
            raise CbiError(403, "Your account is not linked to a platform user.", "not_linked")
        return Caller(token, claims["sub"], claims.get("preferred_username", ""), claims["azp"], float(claims["exp"]))

    async def verify_extension(self, token):
        """The service account of an extension in BI_AGENT_CALLERS: never a person, never this extension."""
        claims = await self.claims(token)
        client = claims["azp"]
        extension = client.removeprefix("ext-")
        if (not client.startswith("ext-") or extension not in self.settings.agent_callers
                or claims.get("preferred_username") != "service-account-" + client
                or (claims.get("polaris") or {}).get("principal_name")):
            raise CbiError(403, "Only the service account of an extension in BI_AGENT_CALLERS may call this.",
                           "forbidden_caller")
        return ExtensionCaller(token, extension, float(claims["exp"]))

    async def claims(self, token):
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
                sub={"essential": True}, exp={"essential": True}, azp={"essential": True},
            ).validate(claims)
        except Exception as exc:  # noqa: BLE001 - Token and provider errors are never disclosed.
            LOG.info("Token rejected: %s", type(exc).__name__)
            raise CbiError(401, "Sign in again: the token is invalid or expired.", "unauthorized") from None
        return claims


def pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


class BrowserLogin:
    """Authorization code with PKCE; sessions and refresh tokens stay in this process.

    A session has no fixed end: it lasts until Keycloak refuses to refresh it (the offline session ended, the user
    was disabled or signed out of it) or the browser left it unused for IDLE_SECONDS."""

    def __init__(self, settings, verifier, http=None):
        self.settings = settings
        self.verifier = verifier
        self.http = http or httpx.AsyncClient(timeout=15, trust_env=False)
        self.pending = {}
        self.sessions = {}

    @property
    def redirect_uri(self):
        return self.settings.origin + "/auth/callback"

    def start(self, return_to="/", silent=False):
        """The Keycloak URL, and the binding the browser keeps in LOGIN_COOKIE until the callback.

        A silent sign-in asks Keycloak not to show its login page: a person already signed in to Keycloak (in the
        user portal, say) comes straight back signed in, anyone else comes back with an error and no code."""
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v["until"] > now}
        while len(self.pending) >= 500:
            del self.pending[next(iter(self.pending))]
        state, binding, (code_verifier, challenge) = secrets.token_urlsafe(24), secrets.token_urlsafe(32), pkce()
        parsed = urlsplit(return_to)
        if (parsed.scheme or parsed.netloc or not return_to.startswith("/") or return_to.startswith("//")
                or "\\" in return_to):
            return_to = "/"
        self.pending[state] = {"verifier": code_verifier, "until": now + LOGIN_SECONDS, "return_to": return_to,
                               "binding": hashlib.sha256(binding.encode()).hexdigest(), "silent": silent}
        query = urlencode({
            "client_id": self.settings.client_id, "response_type": "code", "redirect_uri": self.redirect_uri,
            "scope": "openid profile offline_access", "state": state, "code_challenge": challenge,
            "code_challenge_method": "S256", **({"prompt": "none"} if silent else {}),
        })
        return self.settings.issuer + "/protocol/openid-connect/auth?" + query, binding

    def abandon(self, state):
        """Keycloak ended this sign-in without a code. A silent one goes back where it started, to the sign-in
        button; for any other the result is None."""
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
                raise CbiError(401, "Sign-in failed. Try again.", "unauthorized") from exc
            raise CbiError(503, "Sign-in is unavailable. Try again shortly.", "unavailable") from exc
        except httpx.HTTPError as exc:
            raise CbiError(503, "Sign-in is unavailable. Try again shortly.", "unavailable") from exc
        return response.json()

    async def finish(self, state, code, binding=""):
        pending = self.pending.pop(state or "", None)
        if not pending or pending["until"] <= time.monotonic() or not code:
            raise CbiError(401, "The sign-in expired. Try again.", "unauthorized")
        # Only the browser that started this sign-in holds its binding.
        if not secrets.compare_digest(pending["binding"], hashlib.sha256((binding or "").encode()).hexdigest()):
            raise CbiError(401, "Start the sign-in again from this browser.", "unauthorized")
        issued = await self.token({"grant_type": "authorization_code", "code": code,
                                   "redirect_uri": self.redirect_uri, "code_verifier": pending["verifier"]})
        caller = await self.verifier.verify(issued["access_token"])
        now = time.monotonic()
        self.prune(now)
        session_id = secrets.token_urlsafe(32)
        self.sessions[session_id] = Session(
            issued["access_token"], issued.get("refresh_token", ""),
            now + max(0, caller.expires_at - time.time() - 5), now, issued.get("id_token", ""),
        )
        return session_id, pending["return_to"]

    def prune(self, now):
        """Sessions the browser left unused for IDLE_SECONDS end, as Keycloak's offline session would."""
        for idle in [k for k, s in self.sessions.items() if s.used <= now - IDLE_SECONDS]:
            del self.sessions[idle]

    async def caller(self, session_id):
        now = time.monotonic()
        self.prune(now)
        session = self.sessions.get(session_id or "")
        if not session:
            raise CbiError(401, "Sign in to continue.", "unauthorized")
        session.used = now
        if session.access_until <= now + 30:
            if not session.refresh_token:
                self.sessions.pop(session_id, None)
                raise CbiError(401, "Your sign-in expired. Sign in again.", "unauthorized")
            try:
                issued = await self.token({"grant_type": "refresh_token", "refresh_token": session.refresh_token})
                caller = await self.verifier.verify(issued["access_token"])
            except CbiError as exc:
                # Only a refusal or an invalid token ends the session; with Keycloak unavailable (503) the next
                # request tries again.
                if exc.status in (401, 403):
                    self.sessions.pop(session_id, None)
                raise
            session.access_token = issued["access_token"]
            session.refresh_token = issued.get("refresh_token", session.refresh_token)
            session.id_token = issued.get("id_token", session.id_token)
            session.access_until = time.monotonic() + max(0, caller.expires_at - time.time() - 5)
            return caller
        return await self.verifier.verify(session.access_token)

    async def logout(self, session_id):
        """Ends the session, and revokes its refresh token so Keycloak's offline session ends too. The revocation
        is best effort: a failure is logged, and the person is signed out here either way."""
        session = self.sessions.pop(session_id or "", None)
        if session and session.refresh_token:
            try:
                response = await self.http.post(
                    self.settings.internal_issuer + "/protocol/openid-connect/revoke",
                    data={"token": session.refresh_token, "token_type_hint": "refresh_token",
                          "client_id": self.settings.client_id, "client_secret": self.settings.client_secret},
                    timeout=5,
                )
                response.raise_for_status()
            except httpx.HTTPError as exc:
                LOG.warning("Could not revoke the refresh token at sign-out: %s", type(exc).__name__)
        return self.settings.issuer + "/protocol/openid-connect/logout?" + urlencode(
            {"client_id": self.settings.client_id, "post_logout_redirect_uri": self.settings.origin + "/",
             **({"id_token_hint": session.id_token} if session and session.id_token else {})})
