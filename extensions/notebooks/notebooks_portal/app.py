"""The Notebooks extension's web service: REST API, MCP, browser auth, token renewal and marimo proxy."""

import asyncio
import logging
import re
import secrets
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake

from . import api
from .auth import COOKIE, LOGIN_COOKIE, LOGIN_SECONDS, SILENT_COOKIE, SILENT_SECONDS, BrowserLogin, TokenVerifier
from .bridge_client import BridgeClient
from .config import VERSION, Settings
from .errors import CODES, NotebooksError
from .launcher_client import LauncherClient
from .mcp_server import create_mcp, mount
from .notebook_files import NotebookFiles
from .services import Services

PUBLIC = Path(__file__).parent / "public"
LOG = logging.getLogger(__name__)
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; frame-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def validation_text(errors):
    first = errors[0] if errors else {}
    field = ".".join(str(p) for p in first.get("loc", [])[1:]) or "request"
    return f"Check {field}: {first.get('msg', 'invalid input')}."


def same_origin(origin: str | None, url) -> bool:
    if not origin:
        return False
    parsed = urlsplit(origin)
    return (parsed.scheme, parsed.netloc) == (url.scheme, url.netloc)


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


def create_app(settings=None, *, bridge=None, verifier=None, launcher=None, files=None, login=None):
    settings = settings or Settings.from_env()
    bridge = bridge or BridgeClient(settings)
    verifier = verifier or TokenVerifier(settings)
    launcher = launcher or LauncherClient(settings)
    files = files or NotebookFiles(settings.examples_enabled)
    services = Services(settings, bridge, launcher, files)
    login = login or BrowserLogin(settings, verifier)
    mcp = create_mcp(settings, services, verifier)
    state = {"bridge": "unknown"}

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

    async def sweep_sessions():
        while True:
            await asyncio.sleep(60)
            for sid in login.expired_sessions():
                await launcher.stop_session(sid)

    @asynccontextmanager
    async def lifespan(app):
        await launcher.recover()
        app.state.proxy_client = httpx.AsyncClient(timeout=120, trust_env=False, follow_redirects=False)
        tasks = [asyncio.create_task(check_bridge()), asyncio.create_task(sweep_sessions())]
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
            "Isolated per-user marimo notebooks for PyIceberg, DuckDB, Polars, Iceberg v3 and dlt. "
            "Every notebook runs with a short-lived scoped personal Polaris token minted via Bridge v1.1 "
            "`user-tokens`. Authenticate with a Keycloak bearer token (client iceberg-notebooks-mcp) or "
            "sign in with the browser. Every operation is also an MCP tool at /mcp."
        ),
    )
    app.state.services = services
    app.state.launcher = launcher
    app.state.login = login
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
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Cache-Control"] = "no-store"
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
            return await verifier.verify(header[7:].strip())
        api.require_json_write(request)
        return await login.caller(request.cookies.get(COOKIE))

    app.include_router(api.router(services, caller))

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
        response.set_cookie(COOKIE, session_id, max_age=28800, httponly=True, secure=settings.secure, samesite="lax")
        return response

    @app.post("/auth/logout", include_in_schema=False)
    async def auth_logout(request: Request):
        api.require_json_write(request)
        sid = request.cookies.get(COOKIE)
        if sid:
            await launcher.stop_session(sid)
        target = login.logout(sid)
        response = JSONResponse({"logoutUrl": target})
        response.delete_cookie(COOKIE, httponly=True, secure=settings.secure, samesite="lax")
        return response

    @app.get("/internal/notebooks/{id}/token", include_in_schema=False)
    async def notebook_token(id: str, request: Request):
        """Renew the notebook's scoped personal catalog token, only from that container's direct IP."""
        workspace = launcher.workspaces.get(id)
        supplied = request.headers.get("authorization", "")
        forwarded = "x-forwarded-for" in request.headers or "forwarded" in request.headers
        if (
            forwarded
            or not workspace
            or not secrets.compare_digest(supplied, f"Bearer {workspace.token}")
            or not request.client
            or request.client.host != urlsplit(workspace.upstream).hostname
        ):
            raise NotebooksError(401, "Notebook authorization required.", "unauthorized")
        if workspace.session_id:
            owner_caller = await login.caller(workspace.session_id)
        elif workspace.bearer_token:
            owner_caller = await verifier.verify(workspace.bearer_token)
        else:
            raise NotebooksError(401, "Notebook session expired.", "unauthorized")
        return await services.renew_token(workspace, owner_caller)

    @app.api_route(
        "/workspaces/{id}/{path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"],
        include_in_schema=False,
    )
    async def notebook_proxy(id: str, path: str, request: Request):
        owner = await login.caller(request.cookies.get(COOKIE))
        workspace = await services.authorize_workspace(owner, id)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 32 * 1024 * 1024:
                raise NotebooksError(413, "File is too large (maximum 32 MB).", "too_large")
        url = workspace.upstream + request.scope["raw_path"].decode("ascii")
        if request.url.query:
            url += "?" + request.url.query
        try:
            result = await app.state.proxy_client.request(
                request.method, url, content=bytes(body), headers=proxy_headers(request.headers, workspace)
            )
        except httpx.HTTPError as exc:
            raise NotebooksError(
                503, "This notebook has stopped or is unavailable. Open it again.", "unavailable"
            ) from exc
        out_headers = {
            k: v
            for k, v in result.headers.items()
            if k.lower()
            not in {
                "set-cookie",
                "content-length",
                "content-encoding",
                "transfer-encoding",
                "connection",
                "x-frame-options",
            }
        }
        return Response(result.content, status_code=result.status_code, headers=out_headers)

    @app.websocket("/workspaces/{id}/{path:path}")
    async def notebook_socket(websocket: WebSocket, id: str, path: str):
        try:
            if not same_origin(websocket.headers.get("origin"), websocket.url):
                raise NotebooksError(403, "Invalid request origin.", "forbidden")
            owner = await login.caller(websocket.cookies.get(COOKIE))
            workspace = await services.authorize_workspace(owner, id)
            url = workspace.upstream.replace("http://", "ws://", 1) + websocket.scope["raw_path"].decode("ascii")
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

                async def to_notebook():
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

                tasks = [asyncio.create_task(to_notebook()), asyncio.create_task(to_browser())]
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
