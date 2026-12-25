import asyncio
import hmac
import logging
import os
import secrets
import time
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, FastAPI, Query, Request
from fastapi import Path as PathParam
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse, JSONResponse

from scripts.setup import PLATFORM_ADMIN_ROLE

from . import extensions
from .mcp_admin import create_admin_mcp
from .mcp_auth import is_mcp_path, mount_mcp
from .models import (
    DatabaseInput,
    DatabaseMove,
    DatabaseRename,
    Login,
    Memberships,
    ServiceError,
    TeamInput,
    TeamUpdate,
    UserInput,
)
from .polaris import PolarisProvider
from .static_files import cache_control, page_response, static_response
from .storage import RustFSStorage
from .validation import validation_message

PUBLIC = Path(__file__).resolve().parent.parent / "public"
FILES = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css", "/favicon.svg": "favicon.svg",
         "/infrastructure.js": "infrastructure.js", "/identity.js": "identity.js", "/guide.js": "guide.js",
         "/docs.js": "docs.js", "/design-system.css": "design-system.css",
         "/apps-menu.js": "apps-menu.js", "/apps-menu.css": "apps-menu.css",
         "/account-menu.js": "account-menu.js", "/account-menu.css": "account-menu.css", "/sign-in.css": "sign-in.css"}
FILES.update({f"/fonts/{name}.ttf": f"fonts/{name}.ttf" for name in ("doto", "space-grotesk", "space-mono")})


def create_app(provider=None, password=None, secure_cookie=None, *, oidc=None,
               session_cookie="portal_session", user_management=None):
    password = password if password is not None else os.environ.get("PORTAL_PASSWORD", "")
    if oidc is None and len(password) < 16:
        raise RuntimeError(
            "Set PORTAL_PASSWORD (at least 16 characters). Run uv run python -m scripts.setup."
        )
    secure_cookie = bool(secure_cookie)
    owned = provider is None
    if provider is None:
        if os.environ.get("PROVIDER", "polaris") != "polaris":
            raise RuntimeError("Unknown PROVIDER.")
        provider = PolarisProvider(os.environ, RustFSStorage(os.environ))

    mcp_running = None

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as stack:
            if mcp_running:
                # A sub-application's lifespan never runs; the MCP transport is started here.
                await stack.enter_async_context(mcp_running())
            if owned:
                try:
                    if updated := await asyncio.to_thread(provider.sync_storage_endpoints):
                        logging.getLogger(__name__).info("S3 endpoint updated for %d databases", len(updated))
                except Exception as exc:
                    logging.getLogger(__name__).warning("Could not update the databases' S3 endpoint: %s", exc)
            try:
                yield
            finally:
                if user_management:
                    user_management.close()
                if owned:
                    provider.close()

    app = FastAPI(
        title="Iceberg Workspace API", version="1.0.2", lifespan=lifespan, docs_url=None, redoc_url=None,
        description=(
            "Sign in to the administration portal first, then open /docs to call these APIs with your session. "
            "Writes require X-Portal-Request: 1 and Content-Type: application/json. "
            "Try it out supplies these headers automatically."
        ),
    )

    def admin_openapi():
        if app.openapi_schema is None:
            schema = get_openapi(title=app.title, version=app.version,
                                 description=app.description, routes=app.routes)
            schema.setdefault("components", {}).setdefault("securitySchemes", {})["AdminSession"] = {
                "type": "apiKey", "in": "cookie", "name": session_cookie,
                "description": "Sign in through the administration portal. The browser sends the session cookie automatically.",
            }
            for path, operations in schema["paths"].items():
                for method, operation in operations.items():
                    if path not in ("/api/session", "/api/health"):
                        operation["security"] = [{"AdminSession": []}]
                    if method not in ("get", "head"):
                        operation.setdefault("parameters", []).append({
                            "name": "X-Portal-Request", "in": "header", "required": True,
                            "schema": {"type": "string", "enum": ["1"], "default": "1"},
                        })
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = admin_openapi
    # A malformed extension registry stops the portal here rather than failing each overview.
    extensions.public(os.environ)
    sessions, attempts = {}, {}
    # This local control plane intentionally runs one worker. Serializing reads and
    # mutations also prevents orphan memberships during concurrent team deletion.
    mutation_lock = asyncio.Lock()

    def list_users():
        return user_management.users(provider) if user_management else provider.list_users()

    def require_editable_user(id):
        if user_management:
            principal = user_management.principal(provider, id)
            if principal["properties"].get("portal.identity-status") in ("pending", "revoking"):
                raise ServiceError(409, "Finish setup or revocation before editing this user.")
            return principal

    # Keycloak sessions: platform administrators get full access ("admin"), team administrators read-only
    # access ("viewer"). The level is checked again on requests, at most a minute old.
    access = {}
    ACCESS_TTL = 60

    def drop(session_id):
        """End a session: its grant and its checked access level go together."""
        access.pop(session_id, None)
        return sessions.pop(session_id, None)

    def access_level(claims):
        roles = claims.get("resource_access", {}).get(oidc.client_id, {}).get("roles", [])
        if PLATFORM_ADMIN_ROLE in roles:
            return "admin"
        # The account link the Bridge uses as well: a linked portal user, whose team roles decide.
        try:
            user = provider.user(provider.linked_user(claims))
        except ServiceError as exc:
            if exc.status == 403:
                return None
            raise
        return "viewer" if any(m["role"] in ("admin", "bucket-admin") for m in user["memberships"]) else None

    async def session_access(session_id, grant):
        level, checked = access.get(session_id, (None, 0))
        roles = grant.claims.get("resource_access", {}).get(oidc.client_id, {}).get("roles", [])
        if PLATFORM_ADMIN_ROLE in roles:
            level, checked = "admin", time.monotonic()
        elif level != "viewer" or time.monotonic() - checked > ACCESS_TTL:
            level, checked = await run_in_threadpool(access_level, grant.claims), time.monotonic()
        access[session_id] = (level, checked)
        return level

    if oidc:
        async def accept_oidc(request, claims, token, lifetime, grant):
            level = await run_in_threadpool(access_level, claims)
            if level is None:
                raise ServiceError(403, "Administration is for platform administrators and team administrators.")
            drop(request.cookies.get(session_cookie))
            session_id = secrets.token_urlsafe(32)
            sessions[session_id] = grant
            access[session_id] = (level, time.monotonic())
            response = oidc.redirect(request.state.oidc_return_to)
            response.set_cookie(session_cookie, session_id, max_age=int(grant.expires - time.monotonic()), httponly=True,
                                samesite="strict", secure=secure_cookie)
            return response

        oidc.install(app, accept_oidc, "Administration")

    @app.exception_handler(ServiceError)
    async def service_error(request, exc):
        return JSONResponse({"error": str(exc)}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse({"error": validation_message(exc.errors(), request.url.path)}, status_code=422)

    @app.middleware("http")
    async def security(request: Request, call_next):
        path, now = request.url.path, time.monotonic()
        for key, expiry in list(sessions.items()):
            if (expiry.expires if oidc else expiry) <= now:
                drop(key)
        for key, (_, expiry) in list(attempts.items()):
            if expiry <= now:
                attempts.pop(key, None)
        session_id = request.cookies.get(session_cookie)
        current = sessions.get(session_id)
        request.state.authenticated = bool(current) if oidc else (current or 0) > now
        # The password sign-in (without Keycloak) is the platform administrator's.
        request.state.access = "admin" if request.state.authenticated and not oidc else None
        try:
            if is_mcp_path(path):
                # Bearer-token API for MCP clients: no cookies, CSRF checks or session lock. The
                # endpoint enforces its own body cap.
                response = await call_next(request)
            else:
                response = await guarded(request, call_next, path, session_id, current)
        except ServiceError as exc:
            response = JSONResponse({"error": str(exc)}, status_code=exc.status)
        except Exception as exc:
            logging.getLogger(__name__).error("Request failed: %s", type(exc).__name__)
            response = JSONResponse({"error": "Something went wrong. Please try again."}, status_code=500)
        response.headers.update(
            {
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Cache-Control": cache_control(request, response),
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            }
        )
        if path.startswith("/docs"):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net; "
                "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data:; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            )
        return response

    async def guarded(request, call_next, path, session_id, current):
        if path.startswith("/api/") and request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if (
                request.headers.get("x-portal-request") != "1"
                or request.headers.get("content-type", "").split(";")[0] != "application/json"
                or (origin and urlsplit(origin).netloc != request.headers.get("host"))
            ):
                raise ServiceError(403, "Invalid request origin.")
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > 8192:
                    raise ServiceError(413, "Request is too large.")
            request._body = bytes(body)
        protected = (
            path.startswith("/api/") and path not in ("/api/session", "/api/health")
        ) or path in ("/docs", "/openapi.json")
        if oidc and current and (protected or (path == "/api/session" and request.method == "GET")):
            try:
                await oidc.renew(current)
                request.state.access = await session_access(session_id, current)
                if request.state.access is None:
                    raise ServiceError(401, "Administrator access ended. Sign in again.")
                if sessions.get(session_id) is not current:
                    raise ServiceError(401, "Sign in to continue.")
            except ServiceError as exc:
                if exc.status == 401:
                    drop(session_id)
                    request.state.authenticated = False
                if exc.status != 401 or protected:
                    raise
        if protected and not request.state.authenticated:
            raise ServiceError(401, "Sign in to continue.")
        # Team administrators see everything and change nothing; signing out stays possible.
        if (path.startswith("/api/") and request.method not in ("GET", "HEAD") and path != "/api/session"
                and request.state.access == "viewer"):
            raise ServiceError(403, "You have read-only access. Only platform administrators can change the platform.")
        if protected and path != "/api/infrastructure":
            async with mutation_lock:
                return await call_next(request)
        return await call_next(request)

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/session")
    async def session(request: Request):
        identity = {}
        if oidc and request.state.authenticated:
            current = sessions.get(request.cookies.get(session_cookie))
            identity = {"user": current.claims.get("preferred_username") or current.claims.get("name", "")}
        if request.state.authenticated:
            # Where the user portal is: the Apps menu and the read-only bar link to it.
            user_origin = os.environ.get("USER_ORIGIN", "http://localhost:3002")
            identity |= {"access": request.state.access, "userPortalUrl": user_origin.rstrip("/"),
                         "userPortalPages": extensions.portal_pages(user_origin)}
        return {"authenticated": request.state.authenticated,
                **identity, **({"loginUrl": "/auth/login"} if oidc else {}),
                **({"userManagement": "keycloak"} if user_management else {})}

    @app.post("/api/session")
    async def login(data: Login, request: Request):
        if oidc:
            raise ServiceError(403, "Use Keycloak to sign in.")
        key = request.client.host if request.client else "local"
        count, until = attempts.get(key, (0, time.monotonic() + 60))
        if count >= 10:
            raise ServiceError(429, "Too many attempts. Try again in one minute.")
        attempts[key] = (count + 1, until)
        if not hmac.compare_digest(data.password.encode(), password.encode()):
            raise ServiceError(401, "Incorrect password.")
        attempts.pop(key, None)
        drop(request.cookies.get(session_cookie))
        id = secrets.token_urlsafe(32)
        sessions[id] = time.monotonic() + 28800
        response = JSONResponse({"authenticated": True})
        response.set_cookie(
            session_cookie, id, max_age=28800, httponly=True, samesite="strict", secure=secure_cookie
        )
        return response

    @app.delete("/api/session")
    async def logout(request: Request):
        grant = drop(request.cookies.get(session_cookie))
        logout_url = oidc.logout_url(getattr(grant, "id_token", "")) if oidc else None
        response = JSONResponse({"authenticated": False, **({"logoutUrl": logout_url} if oidc else {})})
        response.delete_cookie(session_cookie, httponly=True, samesite="strict", secure=secure_cookie)
        return response

    @app.get("/api/overview")
    def overview():
        health = provider.health()
        if health["status"] != "online":
            return {"health": health, "teams": [], "databases": [], "users": [], "shares": [],
                    "automationPrincipals": [], "extensions": extensions.public(os.environ)}
        return {
            "health": health,
            "teams": provider.list_teams(),
            "databases": provider.list_databases(),
            "users": list_users(),
            "shares": provider.list_shares(),
            "automationPrincipals": provider.list_automation(),
            "extensions": extensions.public(os.environ),
        }

    @app.get("/api/infrastructure")
    async def infrastructure():
        endpoint = os.environ.get("MONITOR_URL", "")
        if not endpoint:
            raise ServiceError(503, "Monitoring is not configured. Start the monitoring service and set MONITOR_URL.")
        try:
            async with httpx.AsyncClient(timeout=4, trust_env=False) as client:
                response = await client.get(endpoint.rstrip("/") + "/snapshot",
                                            headers={"X-Monitor-Token": password})
                response.raise_for_status()
                return response.json()
        except (httpx.HTTPError, ValueError):
            raise ServiceError(503, "The monitoring service is unavailable. Retrying automatically.") from None

    async def require_portal_admin(request: Request):
        # A validated portal session is the only admin identity. Never accept a
        # Polaris bearer token, database role, request header or browser flag.
        if not request.state.authenticated:
            raise ServiceError(401, "Sign in as a portal administrator to browse the catalog.")

    @app.get("/api/admin/explorer/databases", dependencies=[Depends(require_portal_admin)])
    def explorer_databases():
        return {"databases": provider.explorer_databases()}

    @app.get("/api/admin/explorer/contents", dependencies=[Depends(require_portal_admin)])
    def explorer_contents(
        database: Annotated[str, Query(min_length=1, max_length=256)],
        namespace: Annotated[list[str] | None, Query()] = None,
    ):
        parts = namespace or []
        if (
            database in (".", "..")
            or any(c in database for c in "\x00\x1f")
            or len(parts) > 100
            or any(
                not part or len(part) > 256 or part in (".", "..") or any(c in part for c in "\x00\x1f")
                for part in parts
            )
        ):
            raise ServiceError(422, "Invalid database or namespace.")
        return provider.explorer_contents(database, parts)

    @app.get("/api/teams")
    def teams():
        return provider.list_teams()

    @app.post("/api/teams", status_code=201)
    def create_team(data: TeamInput):
        return provider.save_team(data)

    @app.patch("/api/teams/{id}")
    def update_team(id: str, data: TeamUpdate):
        return provider.save_team(data, id)

    @app.delete("/api/teams/{id}")
    def delete_team(id: str):
        provider.delete_team(id)
        return {"deleted": True}

    @app.get("/api/databases")
    def databases():
        return provider.list_databases()

    @app.post("/api/databases", status_code=201)
    def create_database(data: DatabaseInput):
        return provider.create_database(data)

    @app.patch("/api/databases/{id}")
    def move_database(id: str, data: DatabaseMove):
        return provider.move_database(id, data.team)

    @app.patch("/api/databases/{id}/name")
    def rename_database(id: str, data: DatabaseRename):
        return provider.rename_database(id, data.name)

    @app.delete("/api/databases/{id}")
    def delete_database(id: str):
        provider.delete_database(id)
        return {"deleted": True}

    @app.get("/api/databases/{id}/connection")
    def connection(id: str):
        return provider.connection(id)

    @app.get("/api/users")
    def users():
        return list_users()

    @app.post("/api/users", status_code=201)
    def create_user(data: UserInput):
        if user_management:
            raise ServiceError(409, "Use Create Keycloak account or Link existing account.")
        return provider.create_user(data)

    @app.patch("/api/users/{id}")
    def update_user(id: str, data: Memberships):
        # The MCP update_user_access tool calls this function directly; keep its signature.
        require_editable_user(id)
        if user_management and any(m.role == "bucket-admin" for m in data.memberships):
            raise ServiceError(422, "Keycloak users access storage through Polaris; direct S3 accounts are not supported.")
        return provider.update_memberships(id, data.roles)

    @app.delete("/api/users/{id}")
    def delete_user(id: str):
        if user_management:
            user_management.revoke(provider, id)
        else:
            provider.delete_user(id)
        return {"deleted": True}

    # Team administrators create and edit shares in the user portal. Here they can only be revoked.
    @app.delete("/api/shares/{id}")
    def delete_share(id: Annotated[str, PathParam(pattern=r"^share-[a-f0-9]{32}$")]):
        provider.delete_share(id)
        return {"deleted": True}

    # Team administrators enable extensions through the extension itself (the bridge).
    # Here platform administrators can see and revoke their automation principals.
    @app.get("/api/automation-principals")
    def automation_principals():
        return provider.list_automation()

    @app.delete("/api/automation-principals/{id}")
    def delete_automation(id: Annotated[str, PathParam(pattern=r"^svc-[a-f0-9]{32}$")]):
        provider.require_automation(id)
        provider.delete_automation(id)
        return {"deleted": True}

    if user_management:
        user_management.install(app, provider)

    if oidc:
        mcp = create_admin_mcp(provider, oidc, lock=mutation_lock, user_management=user_management,
                               overview=overview, users=list_users, update_user=update_user)
        mcp_running = mount_mcp(app, mcp, oidc, "Iceberg Workspace Administration")

    @app.get("/docs", include_in_schema=False, response_class=HTMLResponse)
    def api_docs():
        return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Iceberg Workspace API</title><link rel="icon" href="/favicon.svg">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css">
<script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js" defer></script>
<script src="/docs.js" defer></script></head>
<body><div id="swagger-ui"></div></body></html>"""

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def static(path: str, request: Request):
        file = FILES.get("/" + path)
        if not file:
            raise ServiceError(404, "Not found.")
        if not path:
            return page_response(request, PUBLIC / file, lambda name: PUBLIC / FILES["/" + name])
        return static_response(request, PUBLIC / file)

    return app
