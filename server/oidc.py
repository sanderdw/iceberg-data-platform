"""Keycloak OIDC: authorization code + PKCE, server-side one-use state.

Tokens never enter browser storage.
Refresh tokens remain server-side and renew access without interrupting the browser.
"""

import asyncio
import html
import logging
import os
import secrets
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlsplit

import httpx2
from authlib.integrations.starlette_client import OAuth
from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from joserfc import jwt
from joserfc.errors import InvalidKeyIdError
from joserfc.jwk import KeySet
from joserfc.jws import JWSRegistry

from .models import ServiceError

# Sign-ins awaiting their callback; every entry expires after five minutes.
PENDING_PER_CLIENT = 20
PENDING_TOTAL = 1000
SESSION_MAX_AGE = 28800


@dataclass
class OIDCSession:
    claims: dict = field(repr=False)
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    access_until: float
    refresh_until: float
    expires: float
    # Proves the sign-in to Keycloak at sign-out, so Keycloak ends its session without asking for confirmation.
    id_token: str = field(default="", repr=False)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)



class OIDC:
    def __init__(self, env=None):
        env = os.environ if env is None else env
        self.issuer = env["OIDC_ISSUER"].rstrip("/")
        internal = env.get("OIDC_INTERNAL_ISSUER", self.issuer).rstrip("/")
        self.origin = env["OIDC_ORIGIN"].rstrip("/")
        self.client_id = env["OIDC_CLIENT_ID"]
        self.secure = self.origin.startswith("https://")
        for url in (self.issuer, internal, self.origin):
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.query or parsed.fragment:
                raise RuntimeError("Invalid OIDC URL configuration")
        if not self.secure and urlsplit(self.origin).hostname != "localhost":
            raise RuntimeError("HTTP OIDC is restricted to localhost")
        self.cookie = "iceberg_oidc_transaction_" + self.client_id
        self.switch_cookie = "iceberg_oidc_switch_" + self.client_id
        self.pending = {}
        # Refused sign-ins, so "Sign in with another account" can end that Keycloak session; five minutes each.
        self.refused = {}
        protocol = "/protocol/openid-connect"
        self.end_session = self.issuer + protocol + "/logout"
        # Browser and container addresses differ, but issuer validation is exact.
        self.client = OAuth().register(
            "keycloak", client_id=self.client_id, client_secret=env["OIDC_CLIENT_SECRET"],
            authorize_url=self.issuer + protocol + "/auth",
            access_token_url=internal + protocol + "/token",
            jwks_uri=internal + protocol + "/certs", issuer=self.issuer,
            id_token_signing_alg_values_supported=["RS256"],
            client_kwargs={"scope": "openid profile", "code_challenge_method": "S256",
                           "timeout": 15, "trust_env": False},
        )

    async def access_claims(self, token):
        keys = KeySet.import_key_set(await self.client.fetch_jwk_set())
        try:
            decoded = jwt.decode(token, keys, registry=JWSRegistry(algorithms=["RS256"]))
        except InvalidKeyIdError:
            # One refresh also handles signing-key rotation; verification stays enabled.
            keys = KeySet.import_key_set(await self.client.fetch_jwk_set(force=True))
            decoded = jwt.decode(token, keys, registry=JWSRegistry(algorithms=["RS256"]))
        jwt.JWTClaimsRegistry(
            iss={"essential": True, "value": self.issuer},
            aud={"essential": True, "value": "polaris"},
            sub={"essential": True}, exp={"essential": True},
        ).validate(decoded.claims)
        return decoded.claims

    def session(self, token, claims, lifetime):
        now = time.monotonic()
        refresh = token.get("refresh_token", "")
        return OIDCSession(
            claims, token["access_token"], refresh, now + lifetime,
            now + max(0, token.get("refresh_expires_in", SESSION_MAX_AGE) - 5),
            now + (SESSION_MAX_AGE if refresh else lifetime), token.get("id_token", ""),
        )

    def logout_url(self, id_token=""):
        """Keycloak's end-session address. With the ID token Keycloak signs out at once; without it, it asks first."""
        return self.end_session + "?" + urlencode({
            "client_id": self.client_id, "post_logout_redirect_uri": self.origin + "/",
            **({"id_token_hint": id_token} if id_token else {}),
        })

    async def renew(self, session):
        async with session.lock:
            now = time.monotonic()
            if session.expires <= now:
                raise ServiceError(401, "Your sign-in expired. Sign in again.")
            if session.access_until > now + 60:
                return
            if not session.refresh_token or session.refresh_until <= now:
                if session.access_until > now:
                    return
                session.expires = 0
                raise ServiceError(401, "Your sign-in expired. Sign in again.")
            try:
                token = await self.client.fetch_access_token(
                    grant_type="refresh_token", refresh_token=session.refresh_token,
                )
                claims = await self.access_claims(token["access_token"])
                if claims["sub"] != session.claims["sub"]:
                    raise ValueError("Mismatched subject")
                lifetime = claims["exp"] - time.time() - 5
                if lifetime <= 0:
                    raise ValueError("Expired token")
            except (httpx2.TransportError, httpx2.HTTPStatusError):
                if session.access_until > time.monotonic():
                    return  # The current token is still valid; retry renewal on the next request.
                raise ServiceError(503, "Sign-in service is temporarily unavailable. Please retry.") from None
            except Exception as exc:  # noqa: BLE001 - Never expose token responses or provider errors.
                session.expires = 0
                session.refresh_token = ""
                logging.getLogger(__name__).warning("OIDC renewal failed: %s", type(exc).__name__)
                raise ServiceError(401, "Your sign-in expired. Sign in again.") from None
            session.claims = claims
            session.access_token = token["access_token"]
            session.access_until = time.monotonic() + lifetime
            session.refresh_token = token.get("refresh_token", session.refresh_token)
            session.id_token = token.get("id_token", session.id_token)
            session.refresh_until = time.monotonic() + max(0, token.get("refresh_expires_in", SESSION_MAX_AGE) - 5)

    def page(self, product, status, title, text, actions, note=""):
        """The sign-in result, in the portal's design system. Every text is escaped by the caller or here."""
        buttons = "".join(
            f'<a class="button{" primary" if i == 0 else ""}" href="{html.escape(href)}">{html.escape(label)}</a>'
            for i, (label, href) in enumerate(actions)
        )
        return HTMLResponse(
            '<!doctype html><html lang="en" data-theme="dark"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="theme-color" content="#000000">'
            f"<title>Iceberg · {html.escape(title)}</title>"
            '<link rel="icon" href="/favicon.svg"><link rel="stylesheet" href="/design-system.css">'
            '<link rel="stylesheet" href="/sign-in.css"><script src="/account-menu.js"></script></head>'
            '<body><main class="sign-in-status"><section class="card" aria-labelledby="sign-in-title">'
            f'<span class="eyebrow">Iceberg · {html.escape(product)}</span>'
            f'<h1 class="page-title" id="sign-in-title">{html.escape(title)}</h1><p class="lead">{text}</p>'
            f'<div class="sign-in-actions">{buttons}</div>'
            + (f'<p class="sign-in-note">{html.escape(note)}</p>' if note else "")
            + "</section></main></body></html>",
            status_code=status,
        )

    def install(self, app, accept, product="Portal"):
        @app.get("/auth/login", include_in_schema=False)
        async def login(request: Request):
            now = time.monotonic()
            target = request.query_params.get("return_to", "/")
            parsed = urlsplit(target)
            if parsed.scheme or parsed.netloc or parsed.path != "/" or not target.startswith("/"):
                target = "/"
            # Behind a reverse proxy this is the visitor only if FORWARDED_ALLOW_IPS names the proxy.
            host = request.client.host if request.client else "local"
            self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
            # This route is unauthenticated, so a full table evicts instead of refusing: a
            # flooding client replaces its own oldest sign-ins and cannot deny others a login.
            mine = [k for k, v in self.pending.items() if v[2] == host]
            if len(mine) >= PENDING_PER_CLIENT:
                del self.pending[mine[0]]
            while len(self.pending) >= PENDING_TOTAL:
                del self.pending[next(iter(self.pending))]
            transaction = secrets.token_urlsafe(32)
            request.scope["session"] = {}
            # "Try again" after a refused sign-in must not silently reuse the same Keycloak account.
            extra = {"prompt": "login"} if request.query_params.get("prompt") == "login" else {}
            response = await self.client.authorize_redirect(request, self.origin + "/auth/callback", **extra)
            self.pending[transaction] = (now + 300, request.session, host, target)
            response.set_cookie(self.cookie, transaction, max_age=300, httponly=True,
                                secure=self.secure, samesite="lax", path="/auth")
            return response

        @app.get("/auth/callback", include_in_schema=False)
        async def callback(request: Request):
            transaction = self.pending.pop(request.cookies.get(self.cookie), None)
            identity, token = {}, {}
            try:
                if not transaction or transaction[0] <= time.monotonic():
                    raise TimeoutError("Expired transaction")
                request.scope["session"] = transaction[1]
                request.state.oidc_return_to = transaction[3]
                token = await self.client.authorize_access_token(request, leeway=0)
                identity = token["userinfo"]  # Authlib validates signature, issuer, audience and nonce.
                claims = await self.access_claims(token["access_token"])
                if claims["sub"] != identity["sub"]:
                    raise ValueError("Mismatched subject")
                lifetime = min(identity["exp"], claims["exp"]) - time.time() - 5
                if lifetime <= 0:
                    raise ValueError("Expired token")
                response = await accept(request, claims, token["access_token"], lifetime, self.session(token, claims, lifetime))
            except ServiceError as exc:
                # Keycloak signed someone in whom this portal refuses: say who and why, and offer another account.
                logging.getLogger(__name__).warning("OIDC portal authorization: %s", str(exc))
                response = self.refuse(product, identity, token, str(exc))
            except Exception as exc:  # noqa: BLE001 - Provider failures must never disclose tokens.
                logging.getLogger(__name__).warning("OIDC sign-in failed: %s", type(exc).__name__)
                # Never echo provider exceptions: they can contain tokens or user details.
                if isinstance(exc, TimeoutError):
                    response = self.page(
                        product, 403, "The sign-in expired",
                        "It took longer than five minutes, or the sign-in was opened twice. Start it again.",
                        [("Sign in again", "/auth/login?prompt=login"), ("Back", "/")],
                    )
                else:
                    response = self.page(
                        product, 403, "Sign-in didn't complete",
                        "Keycloak's answer could not be accepted. Try again; if it keeps failing, ask your "
                        "platform administrator.",
                        [("Try again", "/auth/login?prompt=login"), ("Back", "/")],
                    )
            response.delete_cookie(self.cookie, path="/auth", httponly=True,
                                   secure=self.secure, samesite="lax")
            return response

        @app.get("/auth/switch", include_in_schema=False)
        async def switch(request: Request):
            """Sign out of Keycloak after a refused sign-in, so the next sign-in asks for an account again."""
            entry = self.refused.pop(request.cookies.get(self.switch_cookie, ""), None)
            id_token = entry[1] if entry and entry[0] > time.monotonic() else ""
            response = RedirectResponse(self.logout_url(id_token), status_code=303)
            response.delete_cookie(self.switch_cookie, path="/auth", httponly=True, secure=self.secure, samesite="lax")
            return response

    def refuse(self, product, identity, token, reason):
        now = time.monotonic()
        self.refused = {k: v for k, v in self.refused.items() if v[0] > now}
        while len(self.refused) >= PENDING_TOTAL:
            del self.refused[next(iter(self.refused))]
        key = secrets.token_urlsafe(32)
        self.refused[key] = (now + 300, token.get("id_token", ""))
        name = identity.get("preferred_username") or identity.get("email") or "an account"
        response = self.page(
            product, 403, "This account has no access",
            f"Keycloak signed you in as <strong>{html.escape(name)}</strong>. {html.escape(reason)}",
            [("Sign in with another account", "/auth/switch")],
            "This signs you out of Keycloak in this browser, so other Iceberg apps ask for your sign-in again too.",
        )
        response.set_cookie(self.switch_cookie, key, max_age=300, httponly=True, secure=self.secure,
                            samesite="lax", path="/auth")
        return response

    @staticmethod
    def redirect(target="/"):
        return RedirectResponse(target, status_code=303)
