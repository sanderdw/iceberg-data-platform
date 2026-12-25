"""Standalone user gateway: team catalog, SQL workbench, data shares and MCP server."""

import asyncio
import logging
import os
import re
import secrets
import time
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext, suppress
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, Query, Request
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from server import extensions
from server.mcp_auth import is_mcp_path, mount_mcp
from server.models import (
    ENVIRONMENTS,
    DatabaseRename,
    Environment,
    Name,
    ServiceError,
    ShareInput,
    ShareUpdate,
)
from server.validation import validation_message

from . import workspace as workspace_files
from .directory import UserDirectory, validate_namespace
from .gate import Gate
from .mcp_server import create_mcp
from .preview import run_preview
from .sql.builder import VisualQuery
from .sql.executor import SqlExecutor
from .sql.service import SqlService
from .sql.store import RustFsSavedQueryBackend, SqlStore

PUBLIC = Path(__file__).parent / "public"
# Served from the administration portal's public/ (the design system and the menus are copies of contracts/ there).
SHARED = ("favicon.svg", "docs.js", "design-system.css", "apps-menu.js", "apps-menu.css", "account-menu.js",
          "account-menu.css", "sign-in.css")
CONNECT_SCRIPT = Path(__file__).parent / "client" / "iceberg_connect.py"
COOKIE = "iceberg_user_session"
SWEEP_SECONDS = 30
# Requests that may run beside those of other sessions. Everything else, a new route included, runs alone.
# The team, environment and sign-out routes change only the caller's own session, which its lock guards.
READERS = 16
SHARED_ROUTES = {
    ("GET", "/api/session"), ("DELETE", "/api/session"), ("PATCH", "/api/team"), ("PATCH", "/api/environment"),
    ("GET", "/api/workspace"), ("GET", "/api/team"), ("GET", "/api/contents"), ("GET", "/api/details"),
    ("GET", "/api/share-teams"), ("GET", "/api/received-shares"), ("GET", "/api/shares"),
}
LOG = logging.getLogger(__name__)


class LoginInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=3, max_length=48)
    secret: str = Field(min_length=1, max_length=1024, repr=False)


class TeamInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    team: str = Field(min_length=1, max_length=100)


class EnvironmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    environment: Environment


class DatabaseCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    description: str = Field(default="", max_length=280)


class DatabaseDeleteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_name: str = Field(min_length=1, max_length=48)


class PreviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    database: str = Field(min_length=1, max_length=256)
    namespace: list[str] = Field(default_factory=list, max_length=100)
    table: str = Field(min_length=1, max_length=256)
    snapshot_id: str | None = Field(default=None, pattern=r"^[0-9]{1,19}$")
    limit: int = Field(default=100, ge=1, le=100)


class SqlQueryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sql: str = Field(min_length=1, max_length=200_000)
    mode: Literal["read", "write"] = "read"
    defaultDatabase: str | None = Field(default=None, max_length=256)
    limit: int | None = Field(default=None, ge=1, le=100_000)
    timeout: int | None = Field(default=None, ge=5, le=600)


class SavedQueryCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    builder: VisualQuery | None = None
    name: str = Field(min_length=1, max_length=80)
    sql: str = Field(min_length=1, max_length=200_000)
    description: str = Field(default="", max_length=500)
    defaultDatabase: str | None = Field(default=None, max_length=256)


class SavedQueryUpdateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    builder: VisualQuery | None = None
    name: str | None = Field(default=None, min_length=1, max_length=80)
    sql: str | None = Field(default=None, min_length=1, max_length=200_000)
    description: str | None = Field(default=None, max_length=500)
    defaultDatabase: str | None = Field(default=None, max_length=256)


class SavedQueryDeleteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmName: str = Field(min_length=1, max_length=80)


def same_origin(origin, url):
    return (
        bool(origin)
        and urlsplit(origin).netloc == url.netloc
        and urlsplit(origin).scheme in ("http", "https")
    )


def create_app(
    directory=None,
    *,
    oidc=None,
    session_cookie=COOKIE,
    sql_service=None,
    sql_executor=None,
):
    directory = directory or UserDirectory(os.environ)
    if sql_service is None:
        cache_mb = max(16, int(float(os.environ.get("SQL_RESULT_CACHE_MB") or 128)))
        sql_store = SqlStore(RustFsSavedQueryBackend(directory.metadata.storage), cache_bytes=cache_mb * 1024 * 1024)
        sql_exec = sql_executor or SqlExecutor(os.environ)
        sql_service = SqlService(directory, sql_store, sql_exec, os.environ)
    sessions, attempts = {}, {}
    gate = Gate(READERS)
    # Previews and governed queries share these slots; MCP calls wait up to USER_QUERY_WAIT_SECONDS for one.
    previews = asyncio.Semaphore(max(1, int(os.environ.get("USER_QUERY_SLOTS") or 2)))
    query_wait = max(0.0, float(os.environ.get("USER_QUERY_WAIT_SECONDS") or 15))
    # Keycloak sign-in marks cookies Secure when USER_ORIGIN is https; the password test mode never is.
    secure = oidc.secure if oidc else False

    def session_for(cookies):
        session = sessions.get(cookies.get(session_cookie))
        if not session or session.expires <= time.monotonic():
            raise ServiceError(401, "Sign in to open your workspace.")
        return session

    def held(cookies):
        """One request at a time per session, so a team switch or sign-out never lands inside another request."""
        session = sessions.get(cookies.get(session_cookie))
        return session.lock if session else nullcontext()

    async def renew_session(session):
        if not oidc or not session.oidc_session:
            return
        grant = session.oidc_session
        try:
            await oidc.renew(grant)
            if grant.claims.get("polaris", {}).get("principal_name") != session.user_id:
                raise ServiceError(401, "Your account link changed. Sign in again.")
        except ServiceError as exc:
            if exc.status == 401:
                sessions.pop(session.id, None)
            raise
        session.token = grant.access_token
        session.token_until = grant.access_until

    def leave_lost_team(session, teams):
        if session.team not in {t["id"] for t in teams}:
            session.team = teams[0]["id"]

    def workspace_state(session):
        profile = directory.profile(session)
        leave_lost_team(session, profile["teams"])
        team_databases = [d for d in profile["databases"] if d["team"] == session.team]
        team_databases += profile.get("sharedDatabases", [])
        available = [d for d in team_databases if d["environment"] == session.environment]
        return {
            **profile,
            "databases": available,
            "deletingDatabases": [
                d for d in profile["deletingDatabases"]
                if d["team"] == session.team and d["environment"] == session.environment
            ],
            "activeTeam": session.team,
            "activeRole": next(t["role"] for t in profile["teams"] if t["id"] == session.team),
            "activeEnvironment": session.environment,
            "environments": list(ENVIRONMENTS),
            "catalogUri": directory.metadata.public_url + "/api/catalog",
            "extensions": extensions.public(os.environ),
            "sqlLimits": sql_service.limits(),
        }

    async def check_session(id, session):
        """What `workspace_state` checks of the user, without reading the databases and shares it lists.

        It does not wait for the session's own requests: a hanging one must not put off revoking other sessions.
        """
        if sessions.get(id) is not session:  # Signed out or replaced since the pass began.
            return
        team = session.team
        try:
            if session.expires <= time.monotonic():
                raise ServiceError(401, "Session expired.")
            _, _, teams = await run_in_threadpool(directory.membership, session)
            # A request in progress keeps its team, and so does a switch made during the read. Each request
            # checks its team itself, and the next pass looks again.
            if session.team == team and not session.lock.locked():
                leave_lost_team(session, teams)
        except ServiceError as exc:
            if exc.status < 500:
                LOG.info("Closing user session after authorization check: %s", exc.status)
                sessions.pop(id, None)
        except Exception:  # One malformed record must not skip every later session.
            LOG.exception("Authorization check failed unexpectedly")

    async def sweep_once():
        started = time.monotonic()
        async with gate.shared():
            try:
                # Expiry is a real revocation in Polaris, not a hidden row.
                await run_in_threadpool(directory.metadata.expire_shares)
            except ServiceError as exc:
                LOG.error("Data share expiry failed; retrying on next sweep: %s", exc.status)
            now = time.monotonic()
            for key, (_, until) in list(attempts.items()):
                if until < now:
                    attempts.pop(key, None)
            pending = list(sessions.items())
        while pending:
            async with gate.shared():
                while pending:
                    await check_session(*pending.pop(0))
                    # Reads run beside the pass. The gate is fair: leaving it lets every waiting change go before
                    # the next session. A late pass stays instead, so that steady traffic can't put off a revocation.
                    if time.monotonic() - started < SWEEP_SECONDS:
                        break

    async def sweep():
        while True:
            await asyncio.sleep(SWEEP_SECONDS)
            try:
                await sweep_once()
            except Exception:  # Expiry enforcement must outlive any one failed pass.
                LOG.exception("Session sweep failed; retrying on next sweep")

    mcp_running = None

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as stack:
            if mcp_running:
                # A sub-application's lifespan never runs; the MCP transport is started here.
                await stack.enter_async_context(mcp_running())
            task = asyncio.create_task(sweep())
            try:
                yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                await sql_service.executor.close()
                directory.close()

    app = FastAPI(
        title="Iceberg User Workspace", version="1.0.2", docs_url=None, redoc_url=None, lifespan=lifespan,
        description=(
            "Sign in to the user portal first, then open /docs to call these APIs with your session. "
            "Your team roles and selected team/environment apply to every operation. "
            "Writes require X-Portal-Request: 1 and Content-Type: application/json. "
            "Try it out supplies these headers automatically."
        ),
    )

    app.state.sweep_once = sweep_once

    def user_openapi():
        if app.openapi_schema is None:
            schema = get_openapi(title=app.title, version=app.version,
                                 description=app.description, routes=app.routes)
            schema.setdefault("components", {}).setdefault("securitySchemes", {})["UserSession"] = {
                "type": "apiKey", "in": "cookie", "name": session_cookie,
                "description": "Sign in through the user portal. The browser sends the session cookie automatically.",
            }
            for path, operations in schema["paths"].items():
                for method, operation in operations.items():
                    if path not in ("/api/session", "/api/health"):
                        operation["security"] = [{"UserSession": []}]
                    if method not in ("get", "head"):
                        operation.setdefault("parameters", []).append({
                            "name": "X-Portal-Request", "in": "header", "required": True,
                            "schema": {"type": "string", "enum": ["1"], "default": "1"},
                        })
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = user_openapi

    @app.get("/docs", include_in_schema=False, response_class=HTMLResponse)
    def api_docs():
        return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Iceberg User Workspace · API</title><link rel="icon" href="/favicon.svg">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css">
<script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js" defer></script>
<script src="/docs.js" defer></script></head>
<body><div id="swagger-ui"></div></body></html>"""

    if oidc:
        async def accept_oidc(request, claims, token, lifetime, grant):
            async with held(request.cookies), gate.shared():
                session = await run_in_threadpool(
                    directory.login_oidc, claims, token, lifetime, secrets.token_urlsafe(32)
                )
                session.oidc_session = grant
                session.expires = grant.expires
                sessions.pop(request.cookies.get(session_cookie), None)
                sessions[session.id] = session
                response = oidc.redirect(request.state.oidc_return_to)
                response.set_cookie(session_cookie, session.id, max_age=int(grant.expires - time.monotonic()), httponly=True,
                                    secure=secure, samesite="strict")
                return response

        oidc.install(app, accept_oidc, "Workspaces")

    @app.exception_handler(ServiceError)
    async def service_error(request, exc):
        return JSONResponse({"error": str(exc)}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse({"error": validation_message(exc.errors(), request.url.path)}, status_code=422)

    @app.middleware("http")
    async def security(request, call_next):
        path = request.url.path
        try:
            if is_mcp_path(path):
                # Bearer-token API for MCP clients: no cookies, CSRF checks or session lock. The
                # endpoint enforces its own body cap.
                response = await call_next(request)
            else:
                response = await guarded(request, call_next, path)
        except ServiceError as exc:
            response = JSONResponse({"error": str(exc)}, status_code=exc.status)
        except Exception as exc:
            LOG.error("User gateway request failed: %s", type(exc).__name__)
            response = JSONResponse({"error": "The action failed. Please try again."}, status_code=502)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            }
        )
        if path == "/docs":
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net; "
                "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data:; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            )
        else:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            )
        return response

    async def guarded(request, call_next, path):
        protected = (
            path.startswith("/api/") and path not in ("/api/session", "/api/health")
        ) or path in ("/docs", "/openapi.json")
        if protected:
            request.state.session = session_for(request.cookies)
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if path.startswith("/api/"):
                if (
                    request.headers.get("x-portal-request") != "1"
                    or request.headers.get("content-type", "").split(";")[0] != "application/json"
                    or (origin and not same_origin(origin, request.url))
                ):
                    raise ServiceError(403, "Invalid request origin.")
                max_body = 262_144 if path.startswith("/api/sql/") else 8192
                body = bytearray()
                async for chunk in request.stream():
                    body.extend(chunk)
                    if len(body) > max_body:
                        raise ServiceError(413, "Request is too large.")
                request._body = bytes(body)
        if path.startswith("/api/") and path not in ("/api/health", "/api/preview") and not path.startswith("/api/sql/"):
            async with held(request.cookies):
                if protected:
                    await renew_session(session_for(request.cookies))
                async with gate.shared() if (request.method, path) in SHARED_ROUTES else gate.exclusive():
                    if protected:
                        # The session, or the token just renewed, may have ended while this request waited.
                        await renew_session(session_for(request.cookies))
                    response = await call_next(request)
        else:
            if protected:
                async with held(request.cookies):
                    await renew_session(session_for(request.cookies))
            response = await call_next(request)
        return response

    if oidc:
        mcp = create_mcp(
            directory, oidc, gate=gate, previews=previews, query_wait=query_wait, sql_service=sql_service
        )
        mcp_running = mount_mcp(app, mcp, oidc, "Iceberg Workspaces")

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/session")
    async def session(request: Request):
        try:
            await renew_session(session_for(request.cookies))
        except ServiceError as exc:
            if exc.status != 401:
                raise
            return {"authenticated": False, **({"loginUrl": "/auth/login"} if oidc else {})}
        return {"authenticated": True, **({"loginUrl": "/auth/login"} if oidc else {})}

    @app.post("/api/session")
    def login(data: LoginInput, request: Request):
        if oidc:
            raise ServiceError(403, "Use Keycloak to sign in.")
        key = request.client.host if request.client else "local"
        now = time.monotonic()
        count, until = attempts.get(key, (0, now + 60))
        if until <= now:
            count, until = 0, now + 60
        if count >= 10:
            raise ServiceError(429, "Too many attempts. Try again in one minute.")
        attempts[key] = (count + 1, until)
        session = directory.login(data.username, data.secret, secrets.token_urlsafe(32))
        sessions.pop(request.cookies.get(session_cookie), None)
        sessions[session.id] = session
        attempts.pop(key, None)
        response = JSONResponse({"authenticated": True})
        response.set_cookie(
            session_cookie, session.id, httponly=True, secure=secure, samesite="strict", max_age=28800
        )
        return response

    @app.delete("/api/session")
    def logout(request: Request):
        session = sessions.pop(request.cookies.get(session_cookie), None)
        grant = getattr(session, "oidc_session", None)
        logout_url = oidc.logout_url(getattr(grant, "id_token", "")) if oidc else None
        response = JSONResponse({"authenticated": False, **({"logoutUrl": logout_url} if oidc else {})})
        response.delete_cookie(session_cookie, httponly=True, secure=secure, samesite="strict")
        return response

    @app.get("/api/workspace")
    def workspace(request: Request):
        return workspace_state(request.state.session)

    @app.patch("/api/team")
    def switch_team(data: TeamInput, request: Request):
        session = request.state.session
        profile = directory.profile(session)
        if data.team not in {t["id"] for t in profile["teams"]}:
            raise ServiceError(403, "You are not a member of this team.")
        session.team = data.team
        return workspace_state(session)

    @app.get("/api/team")
    def team_overview(request: Request):
        return directory.team_members(request.state.session)

    @app.post("/api/databases", status_code=201)
    def create_database(data: DatabaseCreateInput, request: Request):
        return directory.create_database(request.state.session, data.name, data.description)

    database_id = Annotated[str, PathParam(pattern=r"^db-[a-f0-9]{32}$")]

    @app.patch("/api/databases/{id}")
    def rename_database(id: database_id, data: DatabaseRename, request: Request):
        return directory.rename_database(request.state.session, id, data.name)

    @app.delete("/api/databases/{id}")
    def delete_database(id: database_id, data: DatabaseDeleteInput, request: Request):
        return directory.delete_database(request.state.session, id, data.confirm_name)

    @app.patch("/api/environment")
    def switch_environment(data: EnvironmentInput, request: Request):
        session = request.state.session
        session.environment = data.environment
        return workspace_state(session)

    @app.get("/api/contents")
    def contents(
        request: Request,
        database: Annotated[str, Query(min_length=1, max_length=256)],
        namespace: Annotated[list[str] | None, Query()] = None,
    ):
        validate_namespace(namespace or [])
        return directory.contents(request.state.session, database, namespace or [])

    @app.get("/api/details")
    def details(
        request: Request,
        database: Annotated[str, Query(min_length=1, max_length=256)],
        kind: Literal["database", "namespace", "table", "view", "semantic-model"],
        namespace: Annotated[list[str] | None, Query()] = None,
        name: Annotated[str | None, Query(min_length=1, max_length=256)] = None,
    ):
        parts = namespace or []
        validate_namespace(parts)
        if kind != "database" and not parts:
            raise ServiceError(422, "Select a namespace.")
        if kind in ("table", "view", "semantic-model"):
            validate_namespace([name or ""])
        return directory.details(request.state.session, database, parts, kind, name)

    @app.post("/api/preview")
    async def preview(data: PreviewInput, request: Request):
        validate_namespace(data.namespace)
        validate_namespace([data.table])
        if not data.namespace:
            raise ServiceError(422, "Select a namespace.")
        if previews.locked():
            raise ServiceError(429, "Preview slots are busy. Try again shortly.")
        async with previews:
            async with held(request.cookies), gate.shared():
                session = session_for(request.cookies)
                context = (session.team, session.environment)
                prepared = await run_in_threadpool(
                    directory.preview_request,
                    session,
                    data.database,
                    data.namespace,
                    data.table,
                    data.snapshot_id,
                    data.limit,
                )
            result = await run_in_threadpool(run_preview, prepared)
            async with held(request.cookies), gate.shared():
                # Sign-out, context switches and revocation while reading discard the result.
                session = session_for(request.cookies)
                if context != (session.team, session.environment):
                    raise ServiceError(403, "Your workspace context changed. Preview again.")
                await run_in_threadpool(
                    directory.details, session, data.database, data.namespace, "table", data.table
                )
            return result

    share_id = Annotated[str, PathParam(pattern=r"^share-[a-f0-9]{32}$")]

    @app.get("/api/share-teams")
    def share_teams(request: Request):
        return directory.share_teams(request.state.session)

    @app.get("/api/received-shares")
    def received_shares(request: Request):
        return directory.received_shares(request.state.session)

    @app.get("/api/shares")
    def shares(request: Request, database: Annotated[str, Query(pattern=r"^db-[a-f0-9]{32}$")]):
        return directory.outgoing_shares(request.state.session, database)

    # A semantic model needs the tables it reads. The response warns about missing ones;
    # `includeModelTables` adds them instead, as selecting a model does in the portal.
    ModelTables = Annotated[bool, Query(alias="includeModelTables")]

    @app.post("/api/shares", status_code=201)
    def create_share(data: ShareInput, request: Request, include_model_tables: ModelTables = False):
        return directory.create_share(request.state.session, data, include_model_tables=include_model_tables)

    @app.patch("/api/shares/{id}")
    def update_share(id: share_id, data: ShareUpdate, request: Request, include_model_tables: ModelTables = False):
        return directory.update_share(request.state.session, id, data, include_model_tables=include_model_tables)

    @app.post("/api/shares/{id}/rotate")
    def rotate_share(id: share_id, request: Request):
        return directory.rotate_share(request.state.session, id)

    @app.delete("/api/shares/{id}")
    def delete_share(id: share_id, request: Request):
        directory.delete_share(request.state.session, id)
        return {"deleted": True}

    # --- Core SQL Workbench API ---

    query_id_param = Annotated[str, PathParam(pattern=r"^q-[a-f0-9]{32}$")]
    saved_query_id_param = Annotated[str, PathParam(pattern=r"^sq-[a-f0-9]{32}$")]

    @app.get("/api/sql/catalog/tree")
    async def sql_catalog_tree(request: Request, refresh: bool = False):
        return await sql_service.catalog_tree(request.state.session, refresh=refresh)

    @app.get("/api/sql/catalog/objects")
    async def sql_describe_object(
        request: Request,
        database: Annotated[str, Query(min_length=1, max_length=256)],
        namespace: Annotated[list[str], Query()],
        name: Annotated[str, Query(min_length=1, max_length=256)],
        kind: Literal["table", "view"] = "table",
    ):
        validate_namespace(namespace)
        return await sql_service.describe_object(
            request.state.session, database=database, namespace=namespace, name=name, kind=kind
        )

    @app.post("/api/sql/queries")
    async def sql_run_query(data: SqlQueryInput, request: Request):
        return await sql_service.run_query(
            request.state.session,
            sql=data.sql,
            mode=data.mode,
            default_database=data.defaultDatabase,
            limit=data.limit,
            timeout=data.timeout,
        )

    @app.get("/api/sql/queries")
    async def sql_list_history(request: Request, limit: Annotated[int, Query(ge=1, le=200)] = 50):
        return await sql_service.list_history(request.state.session, limit=limit)

    @app.get("/api/sql/queries/{id}")
    async def sql_get_query(id: query_id_param, request: Request):
        return await sql_service.get_query(request.state.session, id)

    @app.get("/api/sql/queries/{id}/rows")
    async def sql_get_query_rows(
        id: query_id_param,
        request: Request,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=2000)] = 200,
    ):
        return await sql_service.get_query_rows(request.state.session, id, offset=offset, limit=limit)

    @app.get("/api/sql/queries/{id}/storage")
    async def sql_query_storage(
        id: query_id_param,
        request: Request,
        sortColumn: Annotated[int | None, Query(ge=0)] = None,
    ):
        return await sql_service.query_storage(request.state.session, id, sort_column=sortColumn)

    @app.get("/api/sql/queries/{id}/export")
    async def sql_export_query(
        id: query_id_param,
        request: Request,
        format: Literal["csv", "parquet"] = "csv",
    ):
        data, media_type, filename = await sql_service.export_query(request.state.session, id, fmt=format)
        return Response(
            content=data,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/api/sql/queries/{id}/cancel")
    async def sql_cancel_query(id: query_id_param, request: Request):
        return await sql_service.cancel_query(request.state.session, id)

    @app.get("/api/sql/saved-queries")
    async def sql_list_saved_queries(request: Request, search: str = ""):
        return await sql_service.list_saved_queries(request.state.session, search=search)

    @app.get("/api/sql/saved-queries/{id}")
    async def sql_get_saved_query(id: saved_query_id_param, request: Request):
        return await sql_service.get_saved_query(request.state.session, id)

    @app.post("/api/sql/saved-queries", status_code=201)
    async def sql_create_saved_query(data: SavedQueryCreateInput, request: Request):
        return await sql_service.create_saved_query(
            request.state.session,
            builder=data.builder.model_dump(exclude_none=True) if data.builder else None,
            name=data.name,
            sql=data.sql,
            description=data.description,
            default_database=data.defaultDatabase,
        )

    @app.patch("/api/sql/saved-queries/{id}")
    async def sql_update_saved_query(id: saved_query_id_param, data: SavedQueryUpdateInput, request: Request):
        fields = data.model_fields_set
        return await sql_service.update_saved_query(
            request.state.session,
            id,
            builder=data.builder.model_dump(exclude_none=True) if data.builder else None,
            name=data.name if "name" in fields else None,
            sql=data.sql if "sql" in fields else None,
            description=data.description if "description" in fields else None,
            default_database=data.defaultDatabase if "defaultDatabase" in fields else ...,
        )

    @app.delete("/api/sql/saved-queries/{id}")
    async def sql_delete_saved_query(
        id: saved_query_id_param, data: SavedQueryDeleteInput, request: Request
    ):
        return await sql_service.delete_saved_query(
            request.state.session, id, confirm_name=data.confirmName
        )

    @app.get("/iceberg_connect.py", include_in_schema=False)
    def connect_script():
        # Tools on the user's computer sign in with Keycloak's device login. The
        # script holds no secret, only where to sign in and which catalog to use.
        if not oidc:
            raise ServiceError(404, "Not found.")
        values = {"ISSUER": oidc.issuer, "CATALOG_URI": directory.metadata.public_url + "/api/catalog",
                  "PORTAL": oidc.origin}
        source = re.sub(r"^(ISSUER|CATALOG_URI|PORTAL) = .*$", lambda m: f"{m[1]} = {values[m[1]]!r}",
                        CONNECT_SCRIPT.read_text(), flags=re.MULTILINE)
        return Response(source, media_type="text/x-python", headers={
            "Content-Disposition": 'attachment; filename="iceberg_connect.py"'})

    # The workspace that `iceberg_connect.py init` sets up on a person's computer. Public, like the helper:
    # addresses and skills only, so it works before anyone signs in.
    @app.get("/workspace.json", include_in_schema=False)
    def workspace_manifest():
        if not oidc:
            raise ServiceError(404, "Not found.")
        return workspace_files.manifest(oidc.origin, extensions.extensions(os.environ))

    @app.get("/workspace/AGENTS.md", include_in_schema=False)
    def workspace_agents():
        if not oidc:
            raise ServiceError(404, "Not found.")
        return Response(workspace_files.agents_md(oidc.origin, extensions.extensions(os.environ)),
                        media_type="text/markdown; charset=utf-8")

    @app.get("/workspace/skills/{name}/{path:path}", include_in_schema=False)
    def workspace_skill_file(name: str, path: str):
        # Only the files user_skills lists, so no path reaches outside a skill meant for users.
        if not oidc or path not in workspace_files.user_skills().get(name, ()):
            raise ServiceError(404, "Not found.")
        media = "text/markdown; charset=utf-8" if path.endswith(".md") else "text/plain; charset=utf-8"
        return FileResponse(workspace_files.SKILLS / name / path, media_type=media)

    files = {
        "": "index.html",
        "app.js": "app.js",
        "docs.js": "docs.js",
        "catalog.js": "catalog.js",
        "semantic.js": "semantic.js",
        "shares.js": "shares.js",
        "guide.js": "guide.js",
        "style.css": "style.css",
        "favicon.svg": "favicon.svg",
        "design-system.css": "design-system.css",
        "apps-menu.js": "apps-menu.js",
        "apps-menu.css": "apps-menu.css",
        "account-menu.js": "account-menu.js",
        "account-menu.css": "account-menu.css",
        "sign-in.css": "sign-in.css",
    }
    files.update(
        {f"fonts/{font}.ttf": f"fonts/{font}.ttf" for font in ("doto", "space-grotesk", "space-mono")}
    )

    @app.get("/{path:path}", include_in_schema=False)
    def static(path: str):
        if path.startswith("sql/"):
            rel = path[len("sql/"):]
            sql_root = (PUBLIC / "sql").resolve()
            candidate = (sql_root / rel).resolve()
            if rel and candidate.is_relative_to(sql_root) and candidate.is_file():
                return FileResponse(candidate)
            raise ServiceError(404, "Not found.")
        if path not in files:
            raise ServiceError(404, "Not found.")
        asset = PUBLIC / files[path]
        # Fonts, the icon, the API docs script, the design system and the header's menus are the administration
        # portal's; the image copies them in.
        if path.startswith("fonts/") or path in SHARED:
            shared = Path(__file__).parent.parent / "public" / files[path]
            if shared.is_file():
                asset = shared
        return FileResponse(asset)

    return app
