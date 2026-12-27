"""The Notebooks extension's web service: REST API, MCP, browser auth, token renewal and marimo proxy."""

import asyncio
import logging
import re
import secrets
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake

from . import api
from .auth import (
    COOKIE,
    LOGIN_COOKIE,
    LOGIN_SECONDS,
    SESSION_SECONDS,
    SILENT_COOKIE,
    SILENT_SECONDS,
    BrowserLogin,
    Credentials,
    TokenVerifier,
)
from .bridge_client import BridgeClient
from .config import VERSION, Settings
from .errors import CODES, NotebooksError
from .launcher_client import LauncherClient
from .mcp_server import create_mcp, mount
from .notebook_files import NotebookFiles
from .services import Services

PUBLIC = Path(__file__).parent / "public"
# The agent skill for this extension's MCP tools; `iceberg_connect.py init` copies it to people's computers.
SKILL = Path(__file__).resolve().parent.parent / "skills" / "notebooks" / "SKILL.md"
LOG = logging.getLogger(__name__)
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; frame-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
# marimo's pages under /workspaces/ keep their own policy; only the extension's page may frame them.
WORKSPACE_CSP = "frame-ancestors 'self'"
# Characters a proxied path keeps as they are; everything else is percent-encoded.
PATH_SAFE = "/!$&'()*+,;=:@-._~"
# The SHA-256 of every build file in the pinned marimo package, written by scripts.marimo_assets.
MARIMO_ASSETS = Path(__file__).parent / "marimo_assets.txt"


def validation_text(errors):
    first = errors[0] if errors else {}
    field = ".".join(str(p) for p in first.get("loc", [])[1:]) or "request"
    return f"Check {field}: {first.get('msg', 'invalid input')}."


def same_origin(origin: str | None, expected: str) -> bool:
    """Compare a browser Origin with the public origin; a WebSocket URL is ws(s), so it never matches."""
    if not origin:
        return False
    got, want = urlsplit(origin), urlsplit(expected)
    return (got.scheme.lower(), got.netloc.lower()) == (want.scheme.lower(), want.netloc.lower())


def upstream_path(session: str, path: str) -> str:
    """marimo's path for a proxied request, built from the route's decoded path, never the raw request target.

    `@` stays allowed inside the path: marimo serves virtual files under `/@file/`, and the path always
    follows `/workspaces/<id>/`, so it can never become part of the authority.
    """
    segments = path.split("/")
    if (
        "//" in "/" + path
        or "\\" in path
        or "." in segments
        or ".." in segments
        or any(ord(c) < 32 or ord(c) == 127 for c in path)
    ):
        raise NotebooksError(404, "Not found.", "not_found")
    return f"/workspaces/{session}/" + quote(path, safe=PATH_SAFE)


def proxy_headers(headers, workspace) -> dict[str, str]:
    """Strip portal cookies and user tokens before forwarding to marimo; send only the workspace token."""
    excluded = {
        "host",
        "cookie",
        "authorization",
        "origin",
        "connection",
        "content-length",
        "transfer-encoding",
        "upgrade",
        "accept-encoding",
    }
    result = {
        k: v
        for k, v in headers.items()
        if k.lower() not in excluded and not k.lower().startswith(("sec-websocket-", "x-forwarded-"))
    }
    result["authorization"] = f"Bearer {workspace.token}"
    result["origin"] = workspace.upstream
    return result


def read_assets() -> dict[str, str]:
    lines = MARIMO_ASSETS.read_text().splitlines()
    return {name: digest for digest, name in (line.split("  ") for line in lines)}


def is_marimo_asset(expected: str | None, content: bytes, encoding: str) -> bool:
    """Whether a body is, byte for byte, the marimo build file its address names."""
    if expected is None:
        return False
    try:
        plain = httpx.Response(200, headers={"content-encoding": encoding}, content=content).content
    except httpx.DecodingError:
        return False
    return sha256(plain).hexdigest() == expected


def create_app(
    settings=None, *, bridge=None, verifier=None, launcher=None, files=None, login=None, proxy_transport=None
):
    settings = settings or Settings.from_env()
    bridge = bridge or BridgeClient(settings)
    verifier = verifier or TokenVerifier(settings)
    launcher = launcher or LauncherClient(settings)
    files = files or NotebookFiles(settings.examples_enabled)
    services = Services(settings, bridge, launcher, files)
    login = login or BrowserLogin(settings, verifier)
    credentials = Credentials(login)
    mcp = create_mcp(settings, services, verifier, credentials)
    state = {"bridge": "unknown"}
    assets = read_assets()

    async def check_bridge():
        for attempt in range(60):
            try:
                await bridge.discovery(refresh=True)
                state["bridge"] = "connected"
                return
            except NotebooksError as exc:
                state["bridge"] = exc.code
                if exc.code == "incompatible_contract":
                    LOG.error("%s", exc)
                    return
            await asyncio.sleep(min(30, 2 + attempt))

    async def reap():
        """Stop the sessions of owners with no credential left, then reconcile with the launcher."""
        owners = {w.owner_subject for w in launcher.workspaces.values()}
        await login.sweep(owners)
        credentials.prune()
        for subject in owners:
            if not credentials.available(subject):
                LOG.info("Stopping the sessions of an owner who is no longer signed in")
                await launcher.stop_owner(subject)
        await launcher.reconcile()

    async def sweep():
        while True:
            await asyncio.sleep(60)
            try:
                await reap()
            except Exception:  # One failed sweep must not end the loop.
                LOG.exception("Session sweep failed")

    @asynccontextmanager
    async def lifespan(app):
        await launcher.recover()
        app.state.proxy_client = httpx.AsyncClient(
            timeout=120, trust_env=False, follow_redirects=False, transport=proxy_transport
        )
        tasks = [asyncio.create_task(check_bridge()), asyncio.create_task(sweep())]
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(mcp_running())
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                await app.state.proxy_client.aclose()
                await launcher.close()
                await bridge.close()
                await verifier.close()
                await login.close()

    app = FastAPI(
        title="Notebooks (marimo) · Iceberg Data Platform",
        version=VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/v1/openapi.json",
        description=(
            "Marimo notebooks for PyIceberg, DuckDB, Polars, Iceberg v3 and dlt, opened in isolated per-user "
            "sessions. Every session runs with a short-lived scoped personal Polaris token minted via Bridge v1.1 "
            "`user-tokens`. Authenticate with a Keycloak bearer token (client iceberg-notebooks-mcp) or "
            "sign in with the browser. Every operation is also an MCP tool at /mcp."
        ),
    )
    app.state.services = services
    app.state.launcher = launcher
    app.state.login = login
    app.state.credentials = credentials
    app.state.reap = reap
    mcp_running = mount(app, mcp, settings)

    @app.exception_handler(NotebooksError)
    async def notebooks_error(request, exc):
        return JSONResponse(exc.body(), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"error": validation_text(exc.errors()), "code": "invalid_request"}, status_code=422)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        text = {404: "Not found.", 405: "This method is not allowed here."}.get(exc.status_code, str(exc.detail))
        return JSONResponse(
            {"error": text, "code": CODES.get(exc.status_code, "internal_error")},
            status_code=exc.status_code,
            headers=exc.headers,
        )

    @app.middleware("http")
    async def headers(request: Request, call_next):
        try:
            response = await call_next(request)
        except Exception:
            LOG.exception("Request failed")
            response = JSONResponse({"error": "Something went wrong.", "code": "internal_error"}, status_code=500)
        # Marimo's own pages under /workspaces/ need their own inline scripts/styles; frame-ancestors stays 'self'.
        if request.url.path.startswith("/workspaces/"):
            response.headers.append("Content-Security-Policy", WORKSPACE_CSP)
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers.setdefault("Cache-Control", "no-store")  # The proxy sets its own.
            return response
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith(("/api/", "/auth/", "/internal/")):
            response.headers["Cache-Control"] = "no-store"
        else:
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    async def caller(request: Request):
        header = request.headers.get("authorization", "")
        if header[:7].lower() == "bearer ":
            found = await verifier.verify(header[7:].strip())
            credentials.seen(found)
            return found
        api.require_json_write(request)
        return await login.caller(request.cookies.get(COOKIE))

    app.include_router(api.router(services, caller))

    @app.get("/workspace/SKILL.md", include_in_schema=False)
    async def agent_skill():
        return FileResponse(SKILL, media_type="text/markdown; charset=utf-8")

    @app.get("/api/health", include_in_schema=False)
    def health():
        return {"status": "ok", "bridge": state["bridge"], "version": VERSION}

    @app.get("/api/session", include_in_schema=False)
    async def session(request: Request):
        try:
            caller_ = await login.caller(request.cookies.get(COOKIE))
        except NotebooksError:
            return {"authenticated": False, "loginUrl": "/auth/login"}
        return {"authenticated": True, "user": caller_.name}

    def to_keycloak(return_to, silent=False):
        url, binding = login.start(return_to, silent)
        response = RedirectResponse(url, status_code=303)
        response.set_cookie(
            LOGIN_COOKIE,
            binding,
            max_age=LOGIN_SECONDS,
            path="/auth/callback",
            httponly=True,
            secure=settings.secure,
            samesite="lax",
        )
        if silent:
            response.set_cookie(
                SILENT_COOKIE,
                "1",
                max_age=SILENT_SECONDS,
                httponly=True,
                secure=settings.secure,
                samesite="lax",
            )
        return response

    async def try_silently(request):
        if SILENT_COOKIE in request.cookies or "signin" in request.query_params:
            return False
        try:
            await login.caller(request.cookies.get(COOKIE))
        except NotebooksError:
            return True
        return False

    @app.get("/auth/login", include_in_schema=False)
    def auth_login(return_to: str = "/"):
        return to_keycloak(return_to)

    @app.get("/auth/callback", include_in_schema=False)
    async def auth_callback(request: Request, state: str = "", code: str = "", error: str = ""):
        if error:
            response = RedirectResponse(login.abandon(state) or "/?signin=failed", status_code=303)
            response.delete_cookie(
                LOGIN_COOKIE, path="/auth/callback", httponly=True, secure=settings.secure, samesite="lax"
            )
            return response
        try:
            session_id, target = await login.finish(state, code, request.cookies.get(LOGIN_COOKIE, ""))
        except NotebooksError:
            response = RedirectResponse("/?signin=failed", status_code=303)
            response.delete_cookie(
                LOGIN_COOKIE, path="/auth/callback", httponly=True, secure=settings.secure, samesite="lax"
            )
            return response
        response = RedirectResponse(target, status_code=303)
        response.delete_cookie(
            LOGIN_COOKIE, path="/auth/callback", httponly=True, secure=settings.secure, samesite="lax"
        )
        response.set_cookie(
            COOKIE, session_id, max_age=SESSION_SECONDS, httponly=True, secure=settings.secure, samesite="lax"
        )
        return response

    @app.post("/auth/logout", include_in_schema=False)
    async def auth_logout(request: Request):
        api.require_json_write(request)
        session = await login.logout(request.cookies.get(COOKIE))
        if session and not credentials.available(session.subject):
            await launcher.stop_owner(session.subject)
        response = JSONResponse({"logoutUrl": login.logout_url(session.id_token if session else "")})
        response.delete_cookie(COOKIE, httponly=True, secure=settings.secure, samesite="lax")
        return response

    @app.get("/internal/sessions/{session}/token", include_in_schema=False)
    async def session_token(session: str, request: Request):
        """Renew the session's scoped personal catalog token, only from that container's direct IP, with the
        credentials of its owner: a browser sign-in, else the newest bearer token they used here."""
        workspace = launcher.workspaces.get(session)
        supplied = request.headers.get("authorization", "")
        forwarded = "x-forwarded-for" in request.headers or "forwarded" in request.headers
        if (
            forwarded
            or not workspace
            or not secrets.compare_digest(supplied, f"Bearer {workspace.token}")
            or not request.client
            or request.client.host != urlsplit(workspace.upstream).hostname
        ):
            raise NotebooksError(401, "Session authorization required.", "unauthorized")
        return await services.renew_token(workspace, await credentials.caller(workspace.owner_subject))

    @app.api_route(
        "/workspaces/{session}/{path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"],
        include_in_schema=False,
    )
    async def session_proxy(session: str, path: str, request: Request):
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if origin is not None and not same_origin(origin, settings.origin):
                raise NotebooksError(403, "Invalid request origin.", "forbidden")
        target = upstream_path(session, path)
        owner = await login.caller(request.cookies.get(COOKIE))
        workspace = await services.authorize_workspace(owner, session)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 32 * 1024 * 1024:
                raise NotebooksError(413, "File is too large (maximum 32 MB).", "too_large")
        url = workspace.upstream + target
        if request.url.query:
            url += "?" + request.url.query
        sent = proxy_headers(request.headers, workspace)
        # The body goes back as marimo encoded it, so ask only for what this browser can decode.
        sent["accept-encoding"] = request.headers.get("accept-encoding", "identity")
        try:
            # Read it whole before answering: a response cut off halfway must become a 503, not a cached file.
            async with app.state.proxy_client.stream(
                request.method, url, content=bytes(body), headers=sent
            ) as result:
                content = b"".join([chunk async for chunk in result.aiter_raw()])
        except httpx.HTTPError as exc:
            raise NotebooksError(
                503, "This session has stopped or is unavailable. Start it again.", "unavailable"
            ) from exc
        out_headers = {
            k: v
            for k, v in result.headers.items()
            if k.lower()
            not in {
                "set-cookie",
                "content-length",
                "transfer-encoding",
                "connection",
                "x-frame-options",
            }
        }
        # A browser may keep marimo's own public build files; anything else can hold a person's data. A 304 has no
        # body: it confirms a file the browser was allowed to keep before.
        keep = request.method == "GET" and (
            (result.status_code == 304 and path in assets)
            or (
                result.status_code == 200
                and is_marimo_asset(assets.get(path), content, result.headers.get("content-encoding", ""))
            )
        )
        out_headers["cache-control"] = "private, max-age=31536000, immutable" if keep else "no-store"
        return Response(content, status_code=result.status_code, headers=out_headers)

    @app.websocket("/workspaces/{session}/{path:path}")
    async def session_socket(websocket: WebSocket, session: str, path: str):
        try:
            if not same_origin(websocket.headers.get("origin"), settings.origin):
                raise NotebooksError(403, "Invalid request origin.", "forbidden")
            target = upstream_path(session, path)
            owner = await login.caller(websocket.cookies.get(COOKIE))
            workspace = await services.authorize_workspace(owner, session)
            url = workspace.upstream.replace("http://", "ws://", 1) + target
            if websocket.url.query:
                url += "?" + websocket.url.query
            protocols = websocket.scope.get("subprotocols") or None
            async with connect(
                url,
                additional_headers=proxy_headers(websocket.headers, workspace),
                subprotocols=protocols,
                max_size=32 * 1024 * 1024,
                proxy=None,
            ) as upstream:
                await websocket.accept(subprotocol=upstream.subprotocol)

                async def to_session():
                    while True:
                        message = await websocket.receive()
                        if message["type"] == "websocket.disconnect":
                            return
                        await upstream.send(
                            message.get("text") if message.get("text") is not None else message["bytes"]
                        )

                async def to_browser():
                    async for message in upstream:
                        if isinstance(message, bytes):
                            await websocket.send_bytes(message)
                        else:
                            await websocket.send_text(message)

                tasks = [asyncio.create_task(to_session()), asyncio.create_task(to_browser())]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        except NotebooksError, ConnectionClosed, InvalidHandshake, WebSocketDisconnect, OSError:
            pass
        finally:
            with suppress(RuntimeError, WebSocketDisconnect):
                await websocket.close(code=1008)

    @app.get("/", include_in_schema=False)
    async def index(request: Request):
        if await try_silently(request):
            return to_keycloak("/", silent=True)
        return FileResponse(PUBLIC / "index.html")

    @app.get("/fonts/{name}", include_in_schema=False)
    def fonts(name: str):
        if not re.match(r"^[a-z0-9-]+\.ttf$", name) or not (PUBLIC / "fonts" / name).is_file():
            raise NotebooksError(404, "Not found.", "not_found")
        return FileResponse(PUBLIC / "fonts" / name, headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/{name}", include_in_schema=False)
    def static(name: str):
        if not re.match(r"^[a-z0-9-]+\.(js|css|svg)$", name) or not (PUBLIC / name).is_file():
            raise NotebooksError(404, "Not found.", "not_found")
        return FileResponse(PUBLIC / name)

    return app
