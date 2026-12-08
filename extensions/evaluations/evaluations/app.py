"""The Evaluations extension's web service: REST API and MCP first, plus a page for people."""

import asyncio
import logging
import re
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException

from . import api
from .agent_client import AgentClient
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
from .config import VERSION, Settings
from .errors import CODES, EvalError
from .lakehouse import Lakehouse
from .live import LiveEvaluator
from .mcp_server import create_mcp, mount
from .runner import Runner
from .scheduler import Scheduler
from .services import Services
from .store import Store

PUBLIC = Path(__file__).parent / "public"
# The agent skill for this extension's MCP tools; `iceberg_connect.py init` copies it to people's computers.
SKILL = Path(__file__).resolve().parent.parent / "skills" / "agent-evaluations" / "SKILL.md"
LOG = logging.getLogger(__name__)
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def validation_text(errors):
    first = errors[0] if errors else {}
    field = ".".join(str(p) for p in first.get("loc", [])[1:]) or "request"
    return f"Check {field}: {first.get('msg', 'invalid input')}."


def create_app(settings=None, *, bridge=None, verifier=None, agent=None, store=None, lakehouse=None):
    settings = settings or Settings.from_env()
    store = store or Store(settings.state_dir / "state.sqlite3")
    bridge = bridge or BridgeClient(settings)
    verifier = verifier or TokenVerifier(settings)
    agent = agent or AgentClient(settings, bridge)
    lakehouse = lakehouse or Lakehouse(settings, bridge)
    runner = Runner(settings, store, agent, lakehouse.publish)
    services = Services(settings, store, bridge, agent, runner)
    login = BrowserLogin(settings, verifier)
    live = LiveEvaluator(settings, store, agent, lakehouse)
    scheduler = Scheduler(services, live=live)
    mcp = create_mcp(settings, services, verifier)
    state = {"bridge": "unknown"}

    async def check_bridge():
        for attempt in range(60):
            try:
                await bridge.discovery(refresh=True)
                state["bridge"] = "connected"
                return
            except EvalError as exc:
                state["bridge"] = exc.code
                if exc.code == "incompatible_contract":
                    LOG.error("%s", exc)
                    return
            await asyncio.sleep(min(30, 2 + attempt))

    @asynccontextmanager
    async def lifespan(app):
        runner.recover()
        tasks = [asyncio.create_task(scheduler.loop()), asyncio.create_task(check_bridge())]
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(mcp_running())
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                await runner.close()
                await agent.close()
                await bridge.close()
                store.close()

    app = FastAPI(title="Evaluations · Iceberg Data Platform", version=VERSION, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url="/api/v1/openapi.json",
                  description="Question sets with known answers for the platform's AI agent, scored runs, LLM "
                              "comparisons, schedules and live checks of real conversations. Authenticate with a "
                              "Keycloak bearer token for the iceberg-bridge audience (client iceberg-evaluations-mcp), "
                              "or sign in with the browser. Every operation is also an MCP tool at /mcp.")
    app.state.services, app.state.runner, app.state.scheduler = services, runner, scheduler
    app.state.live = live
    mcp_running = mount(app, mcp, settings)

    @app.exception_handler(EvalError)
    async def eval_error(request, exc):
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
        except EvalError:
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
        except EvalError:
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
        except EvalError:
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
        if await try_silently(request):
            return to_keycloak("/", silent=True)
        return FileResponse(PUBLIC / "index.html")

    @app.get("/fonts/{name}", include_in_schema=False)
    def fonts(name: str):
        if not re.match(r"^[a-z0-9-]+\.ttf$", name) or not (PUBLIC / "fonts" / name).is_file():
            raise EvalError(404, "Not found.", "not_found")
        return FileResponse(PUBLIC / "fonts" / name, headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/{name}", include_in_schema=False)
    def static(name: str):
        if not re.match(r"^[a-z0-9-]+\.(js|css|svg)$", name) or not (PUBLIC / name).is_file():
            raise EvalError(404, "Not found.", "not_found")
        return FileResponse(PUBLIC / name)

    return app
