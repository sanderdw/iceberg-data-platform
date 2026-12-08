"""The Machine Learning gateway: sign-in, REST API and MCP, the chat UI and the report pages.

Browser → gateway (session cookie) → CopilotKit runtime (internal network, holds no credentials)
→ agent listener (run ticket) → the same service methods as the API and MCP.
"""

import asyncio
import json
import logging
import re
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.background import BackgroundTask
from starlette.exceptions import HTTPException

from . import api
from .agent.agui import create_agent, create_agent_app
from .agent.models import resolve_model
from .auth import (
    COOKIE,
    LOGIN_COOKIE,
    LOGIN_SECONDS,
    SESSION_SECONDS,
    SILENT_COOKIE,
    SILENT_SECONDS,
    BrowserLogin,
    TokenVerifier,
)
from .bridge_client import BridgeClient
from .catalog import Catalog
from .config import VERSION, Settings
from .errors import CODES, MlError
from .mcp_server import create_mcp, mount
from .runs import RunManager
from .services import Services
from .store import Store
from .tickets import RunTickets, ThreadOwners

PUBLIC = Path(__file__).parent / "public"
# The agent skill for this extension's MCP tools; `iceberg_connect.py init` copies it to people's computers.
SKILL = Path(__file__).resolve().parent.parent / "skills" / "ml" / "SKILL.md"
LOG = logging.getLogger(__name__)
# CopilotKit Open Generative UI runs inside an isolated <iframe sandbox="allow-scripts" srcdoc> that inherits
# this policy, so inline script/style are allowed for the sandbox while external origins remain blocked.
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; frame-src 'self' blob: data:; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
ASSET = re.compile(r"^[A-Za-z0-9_.-]+\.(js|css|svg|woff2|ttf|png)$")
RUNTIME_ROUTES = re.compile(r"^(info|agent/teacher/(run|connect)|agent/teacher/stop/[A-Za-z0-9_-]{1,128})$")
THREAD = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
MAX_BODY = 2 * 1024 * 1024


def validation_text(errors):
    first = errors[0] if errors else {}
    field = ".".join(str(p) for p in first.get("loc", [])[1:]) or "request"
    return f"Check {field}: {first.get('msg', 'invalid input')}."


def create_app(settings=None, *, bridge=None, verifier=None, store=None, runs=None, catalog=None, agent=None,
               runtime=None):
    """The gateway; tests pass fakes for the platform, the launcher, the catalog, the agent and the runtime."""
    settings = settings or Settings.from_env()
    store = store or Store(settings.state_dir / "state.sqlite3")
    bridge = bridge or BridgeClient(settings)
    verifier = verifier or TokenVerifier(settings)
    runs = runs or RunManager(settings, store, bridge)
    catalog = catalog or Catalog(bridge)
    services = Services(settings, store, bridge, runs, catalog)
    login = BrowserLogin(settings, verifier)
    mcp = create_mcp(settings, services, verifier)
    tickets, threads = RunTickets(), ThreadOwners()
    runtime = runtime or httpx.AsyncClient(base_url=settings.runtime_url, timeout=httpx.Timeout(30, read=300),
                                           trust_env=False)
    llm = None if agent else resolve_model(settings)
    agent = agent or create_agent(settings, model=llm.model)
    state = {"bridge": "unknown"}

    async def check_bridge():
        for attempt in range(60):
            try:
                await bridge.discovery(refresh=True)
                state["bridge"] = "connected"
                return
            except MlError as exc:
                state["bridge"] = exc.code
                if exc.code == "incompatible_contract":
                    LOG.error("%s", exc)
                    return
            await asyncio.sleep(min(30, 2 + attempt))

    @asynccontextmanager
    async def lifespan(app):
        if services.runs:
            services.runs.recover()
        task = asyncio.create_task(check_bridge())
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(mcp_running())
            try:
                yield
            finally:
                task.cancel()
                await catalog.close()
                await runtime.aclose()
                if services.runs:
                    await services.runs.close()
                await bridge.close()
                store.close()

    app = FastAPI(title="Machine Learning · Iceberg Data Platform", version=VERSION, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url="/api/v1/openapi.json",
                  description="Profile a table, plan, train and evaluate a model, read its report and write its "
                              "predictions to an Iceberg table, in your teams' databases. Authenticate with a "
                              "Keycloak bearer token for the iceberg-bridge audience (client iceberg-ml-mcp), or sign "
                              "in with the browser. Every operation is also an MCP tool at /mcp.")
    app.state.services, app.state.login, app.state.tickets = services, login, tickets
    app.state.agent_app = create_agent_app(settings, services, login, tickets, agent)
    mcp_running = mount(app, mcp, settings)

    @app.exception_handler(MlError)
    async def ml_error(request, exc):
        return JSONResponse(exc.body(), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"error": validation_text(exc.errors()), "code": "invalid_request"}, status_code=422)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        """An unknown path, a wrong method and anything else the framework refuses, in this API's error shape."""
        text = {404: "Not found.", 405: "This method is not allowed here."}.get(exc.status_code, str(exc.detail))
        return JSONResponse({"error": text, "code": CODES.get(exc.status_code, "internal_error")},
                            status_code=exc.status_code, headers=exc.headers)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        try:
            response = await call_next(request)
        except Exception:
            LOG.exception("Request failed")
            response = JSONResponse({"error": "Something went wrong.", "code": "internal_error"}, status_code=500)
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith(("/api/", "/auth/")):
            response.headers["Cache-Control"] = "no-store"
        return response

    async def caller(request: Request):
        header = request.headers.get("authorization", "")
        if header[:7].lower() == "bearer ":
            return await verifier.verify(header[7:].strip())
        api.require_json_write(request)
        return await login.caller(request.cookies.get(COOKIE))

    app.include_router(api.router(services, caller))

    @app.get("/workspace/SKILL.md", include_in_schema=False)
    async def agent_skill():
        return FileResponse(SKILL, media_type="text/markdown; charset=utf-8")

    @app.get("/api/health", include_in_schema=False)
    def health():
        return {"status": "ok", "bridge": state["bridge"], "llm": llm.status if llm else "ready", "version": VERSION}

    @app.api_route("/api/copilotkit/{path:path}", methods=["GET", "POST"], include_in_schema=False)
    async def copilotkit(path: str, request: Request):
        """The chat UI's only way to the agent: signed-in, per-thread ownership, a fresh run ticket."""
        if not RUNTIME_ROUTES.match(path):
            raise MlError(404, "Not found.", "not_found")
        if request.method == "POST":
            api.require_json_write(request)
        session_id = request.cookies.get(COOKIE)
        person = await login.caller(session_id)
        body = await request.body()
        if len(body) > MAX_BODY:
            raise MlError(413, "The conversation is too long. Clear it and start again.", "too_large")
        thread = path.rsplit("/", 1)[-1] if "/stop/" in path else None
        if path.endswith(("/run", "/connect")):
            try:
                thread = json.loads(body or b"{}").get("threadId")
            except (ValueError, AttributeError):
                thread = None
            if not isinstance(thread, str) or not THREAD.match(thread):
                raise MlError(422, "The request needs a thread id.", "invalid_request")
        if thread and not threads.claim(thread, person.subject):
            raise MlError(403, "This conversation belongs to someone else.", "forbidden")
        upstream = runtime.build_request(
            request.method, "/api/copilotkit/" + path, content=body or None,
            headers={"content-type": request.headers.get("content-type", "application/json"),
                     "accept": request.headers.get("accept", "*/*"),
                     "x-ml-run-ticket": tickets.issue(session_id, person.subject)})
        try:
            response = await runtime.send(upstream, stream=True)
        except httpx.HTTPError:
            raise MlError(503, "The chat runtime is unavailable. Try again shortly.", "runtime_unavailable") from None
        return StreamingResponse(
            response.aiter_raw(), status_code=response.status_code, background=BackgroundTask(response.aclose),
            headers={"content-type": response.headers.get("content-type", "application/json"),
                     "cache-control": "no-cache, no-store", "x-accel-buffering": "no"})

    @app.get("/api/session", include_in_schema=False)
    async def session(request: Request):
        try:
            caller_ = await login.caller(request.cookies.get(COOKIE))
        except MlError:
            return {"authenticated": False, "loginUrl": "/auth/login"}
        return {"authenticated": True, "user": caller_.name}

    def to_keycloak(return_to, silent=False):
        url, binding = login.start(return_to, silent)
        response = RedirectResponse(url, status_code=303)
        # Lax: Keycloak's redirect back is a top-level navigation, so the browser sends it with the callback.
        response.set_cookie(LOGIN_COOKIE, binding, max_age=LOGIN_SECONDS, path="/auth/callback", httponly=True,
                            secure=settings.secure, samesite="lax")
        if silent:
            response.set_cookie(SILENT_COOKIE, "1", max_age=SILENT_SECONDS, httponly=True, secure=settings.secure,
                                samesite="lax")
        return response

    async def try_silently(request):
        """The page opened without a session, and no silent sign-in was just tried: Keycloak may still know the
        person, such as from the user portal's Apps menu, so they need not press Sign in."""
        if SILENT_COOKIE in request.cookies or "signin" in request.query_params:
            return False
        try:
            await login.caller(request.cookies.get(COOKIE))
        except MlError:
            return True
        return False

    @app.get("/auth/login", include_in_schema=False)
    def auth_login(return_to: str = "/"):
        return to_keycloak(return_to)

    @app.get("/auth/callback", include_in_schema=False)
    async def auth_callback(request: Request, state: str = "", code: str = "", error: str = ""):
        if error:
            # No code: a silent sign-in found no Keycloak session (back to the sign-in button), or Keycloak refused.
            response = RedirectResponse(login.abandon(state) or "/?signin=failed", status_code=303)
            response.delete_cookie(LOGIN_COOKIE, path="/auth/callback", httponly=True, secure=settings.secure,
                                   samesite="lax")
            return response
        try:
            session_id, target = await login.finish(state, code, request.cookies.get(LOGIN_COOKIE, ""))
        except MlError:
            response = RedirectResponse("/?signin=failed", status_code=303)
            response.delete_cookie(LOGIN_COOKIE, path="/auth/callback", httponly=True, secure=settings.secure,
                                   samesite="lax")
            return response
        response = RedirectResponse(target, status_code=303)
        response.delete_cookie(LOGIN_COOKIE, path="/auth/callback", httponly=True, secure=settings.secure,
                               samesite="lax")
        response.set_cookie(COOKIE, session_id, max_age=SESSION_SECONDS, httponly=True, secure=settings.secure,
                            samesite="lax")
        return response

    @app.post("/auth/logout", include_in_schema=False)
    async def auth_logout(request: Request):
        api.require_json_write(request)
        target = await login.logout(request.cookies.get(COOKIE))
        response = JSONResponse({"logoutUrl": target})
        response.delete_cookie(COOKIE, httponly=True, secure=settings.secure, samesite="lax")
        return response

    @app.get("/", include_in_schema=False)
    async def index(request: Request):
        if not (PUBLIC / "index.html").is_file():
            return Response("The chat UI is not built. Run `npm run build` in web/, or use the API and MCP server.",
                            media_type="text/plain", status_code=503)
        if await try_silently(request):
            return to_keycloak("/", silent=True)
        return FileResponse(PUBLIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.svg", include_in_schema=False)
    def favicon():
        if not (PUBLIC / "favicon.svg").is_file():
            raise MlError(404, "Not found.", "not_found")
        return FileResponse(PUBLIC / "favicon.svg", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/{folder}/{name}", include_in_schema=False)
    def static(folder: str, name: str):
        target = PUBLIC / folder / name
        if folder not in ("assets", "fonts") or not ASSET.match(name) or not target.is_file():
            raise MlError(404, "Not found.", "not_found")
        return FileResponse(target, headers={"Cache-Control": "public, max-age=31536000, immutable"
                                             if folder == "assets" else "public, max-age=86400"})

    return app
