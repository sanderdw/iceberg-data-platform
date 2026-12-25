"""Tests for the Notebooks extension: REST API, OpenAPI contract, MCP parity, Bridge user-tokens, browser
sessions and owner credentials, the marimo proxy, internal token renewal, the launcher client and both launchers."""

import asyncio
import gzip
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import httpx
import marimo
import pytest
from docker.errors import NotFound
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.server import serve

from launcher.app import RUNTIME_LABEL, SESSION_LABEL, DockerLauncher, StartSessionInput
from launcher.app import create_app as create_launcher_app
from launcher.kubernetes import KubernetesLauncher
from notebooks_portal import api
from notebooks_portal.app import MARIMO_ASSETS, create_app, read_assets, same_origin, upstream_path
from notebooks_portal.auth import COOKIE, IDLE_SECONDS, BrowserLogin, Caller, Credentials, Session
from notebooks_portal.config import ROOT, Settings
from notebooks_portal.errors import NotebooksError
from notebooks_portal.launcher_client import LauncherClient, Workspace, filespace_key
from notebooks_portal.mcp_server import create_mcp
from notebooks_portal.notebook_files import EXAMPLE_TITLES, NotebookFiles, examples
from notebooks_portal.services import Services
from scripts.marimo_assets import render

TEAM = "team-" + "a" * 32
OTHER_TEAM = "team-" + "b" * 32
DB_OWNED = "db-" + "1" * 32
DB_SHARED = "db-" + "2" * 32
NB_ID = "f" * 32
ORIGIN = "http://localhost:3016"
MARIMO_TOKEN = "marimo-gateway-secret-token"


def make_settings(**overrides):
    base = {
        "OIDC_ISSUER": "http://localhost:8080/realms/iceberg",
        "BRIDGE_CLIENT_ID": "ext-notebooks",
        "BRIDGE_MCP_CLIENT_ID": "iceberg-notebooks-mcp",
        "BRIDGE_CLIENT_SECRET": "secret",
        "LAUNCHER_TOKEN": "a" * 48,
        "EXTENSION_ORIGIN": ORIGIN,
    }
    base.update(overrides)
    return Settings.from_env(base)


class FakeBridge:
    def __init__(self, *, role="writer", enabled_envs=("development",)):
        self.role = role
        self.enabled = {TEAM: set(enabled_envs)}
        self.minted = []

    async def close(self):
        pass

    async def discovery(self, *, refresh=False):
        return {
            "contractVersion": "1.1.0",
            "capabilities": ["app-directory", "shared-data", "user-tokens"],
            "userPortalUrl": "http://localhost:3002",
            "userPortalPages": [{"id": "sql", "title": "SQL", "url": "http://localhost:3002/#sql"}],
            "extensions": [{"id": "notebooks", "origin": ORIGIN, "title": "Notebooks"}],
        }

    async def me(self, token, *, fresh=False):
        return {
            "user": {"id": "portal-alex", "name": "alex"},
            "memberships": [{"team": TEAM, "teamName": "Analytics", "role": self.role}],
            "databases": [
                {"id": DB_OWNED, "name": "warehouse", "team": TEAM, "environment": "development", "status": "ready"}
            ],
            "sharedDatabases": [
                {
                    "id": DB_SHARED,
                    "name": "partner_sales",
                    "team": OTHER_TEAM,
                    "environment": "development",
                    "status": "ready",
                    "sharedWithTeam": TEAM,
                    "ownerTeamName": "Sales",
                    "recipientTeams": [TEAM],
                    "sharedObjects": [{"kind": "table", "namespace": ["curated"], "name": "orders"}],
                }
            ],
        }

    async def team_automation(self, token, team):
        return [
            {
                "id": f"auto-{env}",
                "team": team,
                "environment": env,
                "extension": "notebooks",
                "status": "active",
                "createdAt": "2026-01-01T00:00:00Z",
                "createdBy": "alex",
            }
            for env in sorted(self.enabled.get(team, set()))
        ]

    async def enable(self, token, team, environment):
        self.enabled.setdefault(team, set()).add(environment)
        return {"id": f"auto-{environment}", "environment": environment, "status": "active"}

    async def revoke(self, token, id):
        env = id.removeprefix("auto-")
        for envs in self.enabled.values():
            envs.discard(env)
        return {"deleted": True}

    async def user_catalog_token(self, token, team, environment, access, purpose):
        if environment not in self.enabled.get(team, set()):
            # Bridge 1.1: an extension that is not enabled for the team environment is a conflict.
            raise NotebooksError(
                409, "This extension is not enabled for this team and environment.", "extension_not_enabled"
            )
        self.minted.append((team, environment, access, purpose, token))
        return {
            "accessToken": f"polaris-personal-{access}-{len(self.minted)}",
            "tokenType": "bearer",
            "expiresIn": 3600,
            "access": access,
            "user": "portal-alex",
            "team": team,
            "environment": environment,
            "catalog": {"internalUri": "http://polaris:8181/api/catalog"},
        }


class FakeVerifier:
    def __init__(self, subject="sub-alex", name="alex", lifetime=3600):
        self.subject = subject
        self.name = name
        self.lifetime = lifetime

    async def close(self):
        pass

    async def verify(self, token):
        if token == "bad":
            raise NotebooksError(401, "Invalid token.", "unauthorized")
        return Caller(token, self.subject, self.name, "iceberg-notebooks-mcp", time.time() + self.lifetime)


def workspace(id=NB_ID, owner="sub-alex", access="write", upstream="http://testclient:2718"):
    return Workspace(
        id=id,
        owner_subject=owner,
        team=TEAM,
        team_name="Analytics",
        environment="development",
        database=DB_OWNED,
        database_name="warehouse",
        key=filespace_key(TEAM, "development"),
        upstream=upstream,
        token=MARIMO_TOKEN,
        access=access,
    )


class FakeLauncher:
    def __init__(self):
        self.workspaces: dict[str, Workspace] = {}
        self.starting: dict[str, str] = {}
        self.started = []
        self.stopped = []
        self.reconciled = 0

    async def close(self):
        pass

    async def recover(self):
        pass

    async def start(self, **kwargs):
        self.started.append(kwargs)
        key = filespace_key(kwargs["team"], kwargs["environment"])
        for existing in self.workspaces.values():
            if (
                existing.owner_subject == kwargs["owner_subject"]
                and existing.key == key
                and existing.database == kwargs["database"]
                and existing.access == kwargs["access"]
            ):
                return existing
        ws = workspace(f"{len(self.started):032x}", kwargs["owner_subject"], kwargs["access"])
        ws.database, ws.database_name, ws.shared = kwargs["database"], kwargs["database_name"], (
            kwargs["shared_objects"] is not None
        )
        self.workspaces[ws.id] = ws
        return ws

    async def stop(self, id):
        self.stopped.append(id)
        return self.workspaces.pop(id, None) is not None

    async def stop_owner(self, subject):
        for wid in [w.id for w in list(self.workspaces.values()) if w.owner_subject == subject]:
            await self.stop(wid)

    async def stop_environment(self, team, environment):
        for wid in [
            w.id for w in list(self.workspaces.values()) if w.team == team and w.environment == environment
        ]:
            await self.stop(wid)

    async def reconcile(self):
        self.reconciled += 1


def keycloak(calls, status=200):
    """A Keycloak token and revocation endpoint that records what it was sent."""

    state = status if isinstance(status, dict) else {"value": status}

    def handler(request: httpx.Request):
        calls.append((request.url.path, dict(httpx.QueryParams(request.content.decode()))))
        if state["value"] != 200:
            return httpx.Response(state["value"], json={"error": "invalid_grant"})
        return httpx.Response(200, json={"access_token": "fresh", "refresh_token": "refresh-2"})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def session(subject="sub-alex", *, due=False, used=None, token="session-token"):
    now = time.monotonic()
    return Session(token, "refresh-1", now - 1 if due else now + 600, subject, now if used is None else used)


def browser_app(launcher=None, bridge=None, proxy_transport=None, login_http=None, verifier=None):
    settings = make_settings()
    verifier = verifier or FakeVerifier()
    login = BrowserLogin(settings, verifier, http=login_http) if login_http else None
    app = create_app(
        settings,
        bridge=bridge or FakeBridge(),
        verifier=verifier,
        launcher=launcher or FakeLauncher(),
        login=login,
        proxy_transport=proxy_transport,
    )
    app.state.login.sessions["sid-1"] = session()
    return app


# Contract and conventions


def test_websocket_origin_matches_public_origin():
    # Browsers send an http(s) Origin on ws(s) upgrades; the check must compare with the public origin.
    assert same_origin("http://localhost:3016", "http://localhost:3016")
    assert same_origin("HTTPS://Notebooks.Example.com", "https://notebooks.example.com")
    assert not same_origin("https://evil.example.com", "https://notebooks.example.com")
    assert not same_origin("http://notebooks.example.com", "https://notebooks.example.com")
    assert not same_origin(None, "http://localhost:3016")
    assert not same_origin("null", "http://localhost:3016")


def test_openapi_contract_matches_app():
    from scripts.api_contract import CONTRACT, render

    assert CONTRACT.read_text() == render()
    spec = json.loads(CONTRACT.read_text())
    op_ids = {
        op["operationId"]
        for path in spec["paths"].values()
        for op in path.values()
        if isinstance(op, dict) and "operationId" in op
    }
    assert op_ids == set(api.OPERATIONS)
    # The conventions: GET /me, resource-named path parameters, never {id}.
    assert "/api/v1/me" in spec["paths"] and "/api/v1/whoami" not in spec["paths"]
    assert not any("{id}" in path for path in spec["paths"])
    assert "/api/v1/sessions/{session}" in spec["paths"]
    assert "/api/v1/sessions/{session}/notebooks" in spec["paths"]
    assert not any("{notebook}" in path for path in spec["paths"])


def test_mcp_tool_parity():
    settings = make_settings()
    services = Services(settings, FakeBridge(), FakeLauncher(), NotebookFiles(True))
    login = BrowserLogin(settings, FakeVerifier())
    mcp = create_mcp(settings, services, FakeVerifier(), Credentials(login))
    tools = asyncio.run(mcp.list_tools())
    assert {t.name for t in tools} == set(api.OPERATIONS.values())
    for tool in tools:
        assert "id" not in tool.input_schema.get("properties", {}), tool.name
    # Every parameter that holds a session id is `session`.
    params = {t.name: list(t.input_schema["properties"]) for t in tools}
    assert params["stop_session"] == ["session"]
    assert params["list_notebooks"] == ["session"]
    assert params["create_notebook"] == ["session", "name"]
    assert params["copy_example"] == ["session", "example"]


def test_me_and_environments_follow_the_conventions():
    app = create_app(make_settings(), bridge=FakeBridge(role="admin"), verifier=FakeVerifier(), launcher=FakeLauncher())
    headers = {"Authorization": "Bearer good-token"}
    with TestClient(app) as client:
        me = client.get("/api/v1/me", headers=headers).json()
        assert me["extension"] == "notebooks" and me["origin"] == ORIGIN
        assert me["environments"] == ["development", "acceptance", "production"]
        assert me["enabledEnvironments"] == [{"team": TEAM, "environments": ["development"]}]
        assert me["userPortalUrl"] == "http://localhost:3002"
        assert me["apps"]["workspace"][0]["id"] == "sql" and me["apps"]["extensions"][0]["id"] == "notebooks"
        assert me["sharedDatabases"][0]["recipientTeams"] == [TEAM]
        assert client.get("/api/v1/whoami", headers=headers).status_code == 404

        listing = client.get(f"/api/v1/teams/{TEAM}/environments", headers=headers).json()
        assert listing["environments"][0] == {
            "team": TEAM,
            "environment": "development",
            "enabled": True,
            "enabledBy": "alex",
            "databases": [{"id": DB_OWNED, "name": "warehouse"}],
        }
        res = client.get(f"/api/v1/teams/{OTHER_TEAM}/environments", headers=headers)
        assert (res.status_code, res.json()["code"]) == (403, "not_a_member")


# Starting and stopping


def test_start_session_scopes_access_by_role_and_ownership():
    bridge = FakeBridge(role="writer", enabled_envs=("development",))
    launcher = FakeLauncher()
    app = create_app(make_settings(), bridge=bridge, verifier=FakeVerifier(), launcher=launcher)
    headers = {"Authorization": "Bearer good-token"}
    with TestClient(app) as client:
        # Owned DB as writer -> write token
        res = client.post(
            "/api/v1/sessions",
            json={"team": TEAM, "environment": "development", "database": DB_OWNED},
            headers=headers,
        )
        assert res.status_code == 201
        owned = res.json()
        assert owned["access"] == "write"
        assert owned["shared"] is False
        assert bridge.minted[-1][:3] == (TEAM, "development", "write")
        # The launcher gets no catalog token: the session asks the gateway for one.
        assert "access_token" not in launcher.started[-1] and "bearer_token" not in launcher.started[-1]

        # Shared DB as writer -> read token only!
        res = client.post(
            "/api/v1/sessions",
            json={"team": TEAM, "environment": "development", "database": DB_SHARED},
            headers=headers,
        )
        assert res.status_code == 201
        shared = res.json()
        assert shared["access"] == "read"
        assert shared["shared"] is True
        assert shared["url"].endswith("?file=shared_workspace.py")
        assert bridge.minted[-1][:3] == (TEAM, "development", "read")

        # Reader on owned DB -> read token only!
        bridge.role = "reader"
        res = client.post(
            "/api/v1/sessions",
            json={"team": TEAM, "environment": "development", "database": DB_OWNED},
            headers=headers,
        )
        assert res.status_code == 201
        assert res.json()["access"] == "read"
        assert bridge.minted[-1][:3] == (TEAM, "development", "read")

        # A database the team cannot use is a body field that does not resolve.
        res = client.post(
            "/api/v1/sessions",
            json={"team": TEAM, "environment": "acceptance", "database": DB_OWNED},
            headers=headers,
        )
        assert (res.status_code, res.json()["code"]) == (422, "invalid_database")

        listed = client.get("/api/v1/sessions", headers=headers).json()
        assert list(listed) == ["sessions"]
        assert {owned["id"], shared["id"]} <= {s["id"] for s in listed["sessions"]}

        res = client.delete(f"/api/v1/sessions/{owned['id']}", headers=headers)
        assert res.json() == {"deleted": True, "session": owned["id"]}
        res = client.delete(f"/api/v1/sessions/{owned['id']}", headers=headers)
        assert (res.status_code, res.json()["code"]) == (404, "unknown_session")
        res = client.get(f"/api/v1/sessions/{owned['id']}/notebooks", headers=headers)
        assert (res.status_code, res.json()["code"]) == (404, "unknown_session")


def test_disable_environment_stops_running_sessions_and_blocks_new_ones():
    bridge = FakeBridge(role="admin", enabled_envs=("development",))
    launcher = FakeLauncher()
    app = create_app(make_settings(), bridge=bridge, verifier=FakeVerifier(), launcher=launcher)
    headers = {"Authorization": "Bearer good-token"}
    with TestClient(app) as client:
        nb = client.post(
            "/api/v1/sessions",
            json={"team": TEAM, "environment": "development", "database": DB_OWNED},
            headers=headers,
        ).json()
        assert nb["id"] in launcher.workspaces

        res = client.delete(f"/api/v1/teams/{TEAM}/environments/development", headers=headers)
        assert res.status_code == 200
        assert res.json()["enabled"] is False
        assert nb["id"] not in launcher.workspaces

        res = client.post(
            "/api/v1/sessions",
            json={"team": TEAM, "environment": "development", "database": DB_OWNED},
            headers=headers,
        )
        assert res.status_code == 409
        assert res.json()["code"] == "extension_not_enabled"


def launcher_client(settings, launches, delay=0.0):
    async def launcher_handler(request: httpx.Request):
        if request.method == "POST" and request.url.path == "/sessions":
            launches.append(json.loads(request.content))
            await asyncio.sleep(delay)
            return httpx.Response(201, json={"id": launches[-1]["id"], "upstream": "http://10.0.0.7:2718"})
        if request.method == "DELETE":
            return httpx.Response(200, json={"stopped": True})
        return httpx.Response(200, json={"alive": True})

    return LauncherClient(
        settings,
        http=httpx.AsyncClient(base_url="http://nb-launcher:3026", transport=httpx.MockTransport(launcher_handler)),
        probe_http=httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200))),
    )


def start_args(database=DB_OWNED, access="write"):
    return {
        "owner_subject": "sub-alex",
        "team": TEAM,
        "team_name": "Analytics",
        "environment": "development",
        "database": database,
        "database_name": "warehouse",
        "namespace": [],
        "table": "",
        "shared_objects": None,
        "access": access,
    }


def test_launcher_client_waits_for_ready_and_waits_longer_than_the_launcher():
    seen = {}

    async def run():
        settings = make_settings(NOTEBOOK_START_SECONDS="180")
        launches = []
        lc = launcher_client(settings, launches)
        original = lc.http.post

        async def post(url, **kwargs):
            seen[url] = kwargs.get("timeout")
            return await original(url, **kwargs)

        lc.http.post = post
        ws = await lc.start(**start_args())
        assert ws.upstream == "http://10.0.0.7:2718"
        assert "accessToken" not in launches[0]
        assert await lc.stop(ws.id) is True
        await lc.close()

    asyncio.run(run())
    assert seen["/sessions"] > 180


def test_launcher_client_removes_a_start_it_gave_up_on():
    deleted = []

    def handler(request: httpx.Request):
        if request.method == "POST":
            raise httpx.ReadTimeout("slow", request=request)
        deleted.append(request.url.path)
        return httpx.Response(200, json={"stopped": True})

    async def run():
        lc = LauncherClient(
            make_settings(),
            http=httpx.AsyncClient(base_url="http://nb-launcher:3026", transport=httpx.MockTransport(handler)),
        )
        with pytest.raises(NotebooksError) as error:
            await lc.start(**start_args())
        assert error.value.status == 503
        assert lc.workspaces == {} and lc.starting == {}
        await lc.close()

    asyncio.run(run())
    assert len(deleted) == 1 and deleted[0].startswith("/sessions/")


@pytest.mark.parametrize(("refusal", "expected"), [
    ((409, "All session slots are in use. Stop a session first."), (409, "All session slots are in use.")),
    # A wrong launcher token is the installation's fault: a 401 would sign the person out.
    ((401, "Launcher token required."), (503, "The notebook launcher is unavailable.")),
    ((422, "Invalid request."), (503, "The notebook launcher is unavailable.")),
])
def test_a_launcher_refusal_reaches_the_person_only_as_a_conflict(refusal, expected):
    def handler(request: httpx.Request):
        if request.method == "POST":
            return httpx.Response(refusal[0], json={"error": refusal[1]})
        return httpx.Response(200, json={"stopped": True})

    async def run():
        lc = LauncherClient(
            make_settings(),
            http=httpx.AsyncClient(base_url="http://nb-launcher:3026", transport=httpx.MockTransport(handler)),
        )
        with pytest.raises(NotebooksError) as error:
            await lc.start(**start_args())
        assert error.value.status == expected[0] and str(error.value).startswith(expected[1])
        await lc.close()

    asyncio.run(run())


def test_concurrent_starts_of_the_same_session_start_once():
    async def run():
        launches = []
        lc = launcher_client(make_settings(), launches, delay=0.05)
        first, second = await asyncio.gather(lc.start(**start_args()), lc.start(**start_args()))
        assert first is second and len(launches) == 1
        # Another database is another session.
        await lc.start(**start_args(database=DB_SHARED))
        assert len(launches) == 2 and lc._starts == {}
        await lc.close()

    asyncio.run(run())


def test_per_user_cap_refuses_with_busy():
    bridge = FakeBridge()
    launches = []
    settings = make_settings(NOTEBOOKS_MAX_PER_USER="1")
    assert make_settings().max_per_user == 3
    app = create_app(settings, bridge=bridge, verifier=FakeVerifier(), launcher=launcher_client(settings, launches))
    headers = {"Authorization": "Bearer good-token"}
    with TestClient(app) as client:
        body = {"team": TEAM, "environment": "development", "database": DB_OWNED}
        assert client.post("/api/v1/sessions", json=body, headers=headers).status_code == 201
        # The same session again is not a second one.
        assert client.post("/api/v1/sessions", json=body, headers=headers).status_code == 201
        res = client.post("/api/v1/sessions", json={**body, "database": DB_SHARED}, headers=headers)
        assert res.status_code == 429
        assert res.json()["code"] == "busy" and "Stop one" in res.json()["error"]
        assert len(launches) == 1


def test_launcher_client_reconciles_with_the_launcher():
    asked = []

    def handler(request: httpx.Request):
        if request.method == "DELETE":
            return httpx.Response(200, json={"stopped": True})
        asked.append(json.loads(request.content))
        return httpx.Response(200, json={"alive": ["a" * 32]})

    async def run():
        lc = LauncherClient(
            make_settings(),
            http=httpx.AsyncClient(base_url="http://nb-launcher:3026", transport=httpx.MockTransport(handler)),
        )
        lc.workspaces = {"a" * 32: workspace("a" * 32), "b" * 32: workspace("b" * 32)}
        lc.starting = {"c" * 32: "sub-alex"}
        await lc.reconcile()
        assert asked == [{"keep": ["a" * 32, "b" * 32, "c" * 32]}]
        # The dead one is forgotten; one still starting is not.
        assert list(lc.workspaces) == ["a" * 32]
        await lc.close()

    asyncio.run(run())


# Browser sessions and owner credentials


def test_browser_sign_in_asks_for_offline_access_and_a_long_cookie():
    app = browser_app()
    login = app.state.login
    url, _ = login.start("/")
    assert "scope=openid+profile+offline_access" in url

    async def finish(state, code, binding=""):
        return "sid-2", "/"

    login.finish = finish
    with TestClient(app) as client:
        res = client.get("/auth/callback?state=s&code=c", follow_redirects=False)
        cookie = next(v for k, v in res.headers.multi_items() if k == "set-cookie" and v.startswith(COOKIE))
        assert f"Max-Age={90 * 86400}" in cookie


def test_sessions_unused_for_30_days_are_dropped_and_use_is_tracked():
    calls = []

    async def run():
        login = BrowserLogin(make_settings(), FakeVerifier(), http=keycloak(calls))
        now = time.monotonic()
        login.sessions["idle"] = session(used=now - IDLE_SECONDS - 1)
        login.sessions["recent"] = session(used=now - IDLE_SECONDS + 3600)
        with pytest.raises(NotebooksError):
            await login.caller("idle")
        assert "idle" not in login.sessions
        before = login.sessions["recent"].used
        await login.caller("recent")
        assert login.sessions["recent"].used > before

        login.sessions["idle"] = session(used=now - IDLE_SECONDS - 1)
        await login.sweep(set())
        assert list(login.sessions) == ["recent"]

    asyncio.run(run())
    assert calls == []


def test_sweep_refreshes_only_browser_sessions_of_session_owners_and_survives_an_outage():
    calls, status = [], {"value": 400}

    async def run():
        login = BrowserLogin(make_settings(), FakeVerifier(), http=keycloak(calls, status))
        login.sessions["owner"] = session("sub-alex", due=True)
        login.sessions["idle-user"] = session("sub-sam", due=True)

        # Keycloak refuses the owner's refresh (signed out, disabled, unlinked): the session ends.
        await login.sweep({"sub-alex"})
        assert list(login.sessions) == ["idle-user"] and len(calls) == 1

        # Keycloak unavailable: nothing ends, the session is refreshed on a later sweep.
        login.sessions["owner"] = session("sub-alex", due=True)
        status["value"] = 503
        await login.sweep({"sub-alex"})
        assert "owner" in login.sessions
        status["value"] = 200
        await login.sweep({"sub-alex"})
        assert login.sessions["owner"].refresh_token == "refresh-2"

    asyncio.run(run())
    assert all(path.endswith("/token") for path, _ in calls)


def test_sweep_stops_sessions_of_owners_without_a_credential():
    calls = []
    launcher = FakeLauncher()
    app = browser_app(launcher=launcher, login_http=keycloak(calls, 400))
    login, credentials = app.state.login, app.state.credentials
    login.sessions.clear()
    for owner in ("sub-session", "sub-ended", "sub-idle", "sub-bearer", "sub-grace", "sub-gone"):
        launcher.workspaces[owner] = workspace(owner, owner)
    login.sessions["s1"] = session("sub-session")
    login.sessions["s2"] = session("sub-ended", due=True)  # Keycloak refuses its refresh.
    login.sessions["s3"] = session("sub-idle", used=time.monotonic() - IDLE_SECONDS - 1)
    credentials.seen(Caller("t", "sub-bearer", "b", "iceberg-notebooks-mcp", time.time() + 600))
    credentials.seen(Caller("t", "sub-grace", "g", "iceberg-notebooks-mcp", time.time() - 60))
    credentials.seen(Caller("t", "sub-gone", "x", "iceberg-notebooks-mcp", time.time() - 600))

    asyncio.run(app.state.reap())
    assert sorted(launcher.stopped) == ["sub-ended", "sub-gone", "sub-idle"]
    assert sorted(launcher.workspaces) == ["sub-bearer", "sub-grace", "sub-session"]
    assert "sub-gone" not in credentials.bearers and launcher.reconciled == 1


def test_sign_out_revokes_the_refresh_token_and_stops_sessions_without_another_credential():
    calls = []
    launcher = FakeLauncher()
    launcher.workspaces[NB_ID] = workspace()
    app = browser_app(launcher=launcher, login_http=keycloak(calls))
    with TestClient(app) as client:
        app.state.login.sessions["sid-1"].id_token = "id-owner"
        client.cookies.set(COOKIE, "sid-1")
        res = client.post("/auth/logout", json={})
        assert res.status_code == 200
        # With the ID token Keycloak signs out at once, without its "Do you want to log out?" page.
        ended = urlsplit(res.json()["logoutUrl"])
        assert ended.path.endswith("/protocol/openid-connect/logout")
        assert parse_qs(ended.query)["id_token_hint"] == ["id-owner"]
        assert "id_token_hint" not in parse_qs(urlsplit(client.post("/auth/logout", json={}).json()["logoutUrl"]).query)
    assert app.state.login.sessions == {}
    assert launcher.stopped == [NB_ID]
    path, form = calls[0]
    assert path.endswith("/protocol/openid-connect/revoke")
    assert form == {
        "token": "refresh-1",
        "token_type_hint": "refresh_token",
        "client_id": "ext-notebooks",
        "client_secret": "secret",
    }


def test_sign_out_survives_a_failed_revocation_and_keeps_sessions_with_a_bearer():
    calls = []
    launcher = FakeLauncher()
    launcher.workspaces[NB_ID] = workspace()
    app = browser_app(launcher=launcher, login_http=keycloak(calls, 500))
    with TestClient(app) as client:
        # The owner also works through MCP or the REST API with a bearer token.
        assert client.get("/api/v1/sessions", headers={"Authorization": "Bearer agent-token"}).status_code == 200
        client.cookies.set(COOKIE, "sid-1")
        assert client.post("/auth/logout", json={}).status_code == 200
    assert app.state.login.sessions == {} and len(calls) == 1
    assert launcher.stopped == []


def test_internal_token_renewal_uses_the_owners_session_then_their_bearer():
    bridge = FakeBridge(role="writer", enabled_envs=("development",))
    launcher = FakeLauncher()
    launcher.workspaces[NB_ID] = workspace()
    app = browser_app(launcher=launcher, bridge=bridge)
    app.state.login.sessions.clear()
    url = f"/internal/sessions/{NB_ID}/token"
    renew = {"Authorization": f"Bearer {MARIMO_TOKEN}"}
    with TestClient(app) as client:
        # Missing token, forwarded request -> 401
        assert client.get(url).status_code == 401
        assert client.get(url, headers={**renew, "X-Forwarded-For": "10.0.0.1"}).status_code == 401
        # The owner has no credential at all -> 401
        res = client.get(url, headers=renew)
        assert (res.status_code, res.json()["code"]) == (401, "unauthorized")

        # A bearer call (REST or MCP) from the owner makes renewal possible.
        assert client.get("/api/v1/sessions", headers={"Authorization": "Bearer agent-token"}).status_code == 200
        res = client.get(url, headers=renew)
        assert res.status_code == 200
        assert res.json() == {"access_token": "polaris-personal-write-1", "expires_in": 3600}
        assert bridge.minted[-1][4] == "agent-token"

        # A browser session of the same owner is preferred.
        app.state.login.sessions["sid-1"] = session(token="session-token")
        assert client.get(url, headers=renew).status_code == 200
        assert bridge.minted[-1][4] == "session-token"

        # Downgrade user to reader -> renewal of write workspace refused (403)
        bridge.role = "reader"
        res = client.get(url, headers=renew)
        assert (res.status_code, res.json()["code"]) == (403, "forbidden_role")


def test_credentials_skip_ended_sessions_and_expired_bearers():
    calls = []

    async def run():
        login = BrowserLogin(make_settings(), FakeVerifier(), http=keycloak(calls, 400))
        credentials = Credentials(login)
        login.sessions["ended"] = session(due=True)
        credentials.seen(Caller("old", "sub-alex", "alex", "iceberg-notebooks-mcp", time.time() - 10))
        with pytest.raises(NotebooksError) as error:
            await credentials.caller("sub-alex")
        assert error.value.status == 401 and login.sessions == {}
        # The newest token wins, and an older one never replaces it.
        credentials.seen(Caller("new", "sub-alex", "alex", "iceberg-notebooks-mcp", time.time() + 600))
        credentials.seen(Caller("older", "sub-alex", "alex", "iceberg-notebooks-mcp", time.time() + 60))
        assert (await credentials.caller("sub-alex")).token == "new"

    asyncio.run(run())


# The marimo proxy


def test_upstream_path_is_built_from_the_validated_route_path():
    assert upstream_path(NB_ID, "assets/index.js") == f"/workspaces/{NB_ID}/assets/index.js"
    # marimo serves virtual files under /@file/; the path always follows /workspaces/<id>/.
    assert upstream_path(NB_ID, "@file/12-a b.csv") == f"/workspaces/{NB_ID}/@file/12-a%20b.csv"
    assert upstream_path(NB_ID, "") == f"/workspaces/{NB_ID}/"
    for bad in ("/evil.example.com", "a//b", "..", "a/../b", "./a", "a\\b", "a\r\nb"):
        with pytest.raises(NotebooksError):
            upstream_path(NB_ID, bad)


def test_http_proxy_strips_credentials_checks_origin_and_limits_framing():
    seen = []

    def marimo(request: httpx.Request):
        seen.append(request)
        return httpx.Response(
            200,
            stream=httpx.ByteStream(b"ok"),
            headers={"set-cookie": "marimo=1", "x-frame-options": "DENY", "content-security-policy": "script-src x"},
        )

    launcher = FakeLauncher()
    launcher.workspaces[NB_ID] = workspace()
    app = browser_app(launcher=launcher, proxy_transport=httpx.MockTransport(marimo))
    with TestClient(app) as client:
        client.cookies.set(COOKIE, "sid-1")
        res = client.get(
            f"/workspaces/{NB_ID}/@file/1-x.csv?a=1",
            headers={"Authorization": "Bearer user-token", "X-Forwarded-For": "1.2.3.4"},
        )
        assert res.status_code == 200 and res.text == "ok"
        sent = seen[-1]
        assert str(sent.url) == f"http://testclient:2718/workspaces/{NB_ID}/@file/1-x.csv?a=1"
        assert sent.headers["authorization"] == f"Bearer {MARIMO_TOKEN}"
        assert sent.headers["origin"] == "http://testclient:2718"
        assert "cookie" not in sent.headers and "x-forwarded-for" not in sent.headers
        assert "set-cookie" not in res.headers and "x-frame-options" not in res.headers
        policies = res.headers.get_list("content-security-policy")
        assert "frame-ancestors 'self'" in policies and "script-src x" in policies

        # Writes from a foreign origin never reach marimo; same origin and no Origin do.
        count = len(seen)
        res = client.post(f"/workspaces/{NB_ID}/api/kernel/run", json={}, headers={"Origin": "https://evil.example"})
        assert (res.status_code, res.json()["code"]) == (403, "forbidden") and len(seen) == count
        assert res.headers["content-security-policy"] == "frame-ancestors 'self'"
        assert client.post(f"/workspaces/{NB_ID}/api/kernel/run", json={}, headers={"Origin": ORIGIN}).status_code == 200
        assert client.post(f"/workspaces/{NB_ID}/api/kernel/run", json={}).status_code == 200
        # A foreign Origin on a read is allowed (browsers send none on navigation anyway).
        assert client.get(f"/workspaces/{NB_ID}/", headers={"Origin": "https://evil.example"}).status_code == 200

        # Encoded traversal is refused before anything is forwarded.
        count = len(seen)
        assert client.get(f"/workspaces/{NB_ID}/a/%2e%2e/b").status_code == 404
        assert len(seen) == count

        # Someone else's session, or no sign-in, is not proxied.
        client.cookies.clear()
        assert client.get(f"/workspaces/{NB_ID}/").status_code == 401


def proxied(marimo, bridge=None):
    launcher = FakeLauncher()
    launcher.workspaces[NB_ID] = workspace()
    client = TestClient(browser_app(launcher=launcher, bridge=bridge, proxy_transport=httpx.MockTransport(marimo)))
    client.cookies.set(COOKIE, "sid-1")
    return client


IMMUTABLE = "public, max-age=31536000, immutable"
KEPT = "private, max-age=31536000, immutable"
MARIMO_STATIC = Path(marimo.__file__).parent / "_static"
ASSET = next(name for name in read_assets() if name.startswith("assets/index-") and name.endswith(".js"))


def test_the_asset_list_is_the_pinned_marimos():
    assert MARIMO_ASSETS.read_text() == render(), "Run uv run python -m scripts.marimo_assets"
    assert len(read_assets()) > 100


def test_proxy_passes_marimos_compressed_build_files_through_unchanged():
    plain = (MARIMO_STATIC / ASSET).read_bytes()
    packed = gzip.compress(plain)
    seen = []

    def upstream(request: httpx.Request):
        seen.append(request.headers["accept-encoding"])
        headers = {"vary": "Accept-Encoding", "etag": '"1"'}
        if "gzip" not in seen[-1]:
            return httpx.Response(200, stream=httpx.ByteStream(plain), headers=headers)
        headers["content-encoding"] = "gzip"
        return httpx.Response(200, stream=httpx.ByteStream(packed), headers=headers)

    with proxied(upstream) as client:
        url = f"/workspaces/{NB_ID}/{ASSET}"
        with client.stream("GET", url, headers={"accept-encoding": "gzip, br"}) as res:
            assert b"".join(res.iter_raw()) == packed
        assert res.headers["content-encoding"] == "gzip" and res.headers["content-length"] == str(len(packed))
        assert res.headers["vary"] == "Accept-Encoding" and res.headers["etag"] == '"1"'
        assert res.headers["cache-control"] == KEPT
        assert "frame-ancestors 'self'" in res.headers["content-security-policy"]
        # A client that names no encoding is never sent one it did not ask for.
        del client.headers["accept-encoding"]
        res = client.get(url)
        assert res.content == plain and res.headers["cache-control"] == KEPT
        assert seen == ["gzip, br", "identity"]


@pytest.mark.parametrize(
    ("method", "path", "status", "expected"),
    [
        ("GET", ASSET, 200, KEPT),
        ("GET", ASSET, 304, KEPT),
        ("GET", ASSET, 206, "no-store"),
        ("GET", ASSET, 303, "no-store"),
        ("GET", ASSET, 404, "no-store"),
        ("HEAD", ASSET, 200, "no-store"),
        ("POST", ASSET, 200, "no-store"),
        # The same bytes at any other address: a page, notebook output, a team file, a name that looks hashed.
        ("GET", "", 200, "no-store"),
        ("GET", "", 304, "no-store"),
        ("GET", "@file/12-sales-B7hhvZxj.js", 200, "no-store"),
        ("GET", "public/" + ASSET, 200, "no-store"),
        ("GET", "assets/sales-B7hhvZxj.js", 200, "no-store"),
        ("GET", "assets/sales-B7hhvZxj.js", 304, "no-store"),
        ("GET", ASSET.replace("assets/", "assets/..%5c"), 404, "no-store"),
        ("GET", ASSET.replace("assets/", "assets%2f..%2f"), 404, "no-store"),
    ],
)
def test_browser_keeps_only_marimos_build_files(method, path, status, expected):
    body = b"" if status == 304 or method == "HEAD" else (MARIMO_STATIC / ASSET).read_bytes()

    def upstream(request: httpx.Request):
        return httpx.Response(status, stream=httpx.ByteStream(body), headers={"cache-control": IMMUTABLE})

    with proxied(upstream) as client:
        res = client.request(method, f"/workspaces/{NB_ID}/{path}", follow_redirects=False)
        assert (res.status_code, res.headers["cache-control"]) == (status, expected)


@pytest.mark.parametrize("encoding", ["", "gzip"])
def test_other_content_at_a_build_files_address_is_not_kept(encoding):
    plain = (MARIMO_STATIC / ASSET).read_bytes()
    pack = gzip.compress if encoding else bytes
    for body in (pack(b"customer,revenue"), pack(plain + b" "), pack(plain)[:-2000], b""):

        def upstream(request: httpx.Request, body=body):
            headers = {"cache-control": IMMUTABLE, **({"content-encoding": encoding} if encoding else {})}
            return httpx.Response(200, stream=httpx.ByteStream(body), headers=headers)

        with proxied(upstream) as client:
            with client.stream("GET", f"/workspaces/{NB_ID}/{ASSET}") as res:
                assert (res.status_code, res.headers["cache-control"]) == (200, "no-store")
                assert b"".join(res.iter_raw()) == body


def test_a_build_file_cut_off_halfway_is_an_error_and_is_not_kept():
    async def half():
        yield b"export const"
        raise httpx.ReadError("marimo is gone")

    with proxied(lambda request: httpx.Response(200, content=half())) as client:
        res = client.get(f"/workspaces/{NB_ID}/{ASSET}")
        assert (res.status_code, res.json()["code"]) == (503, "unavailable")
        assert res.headers["cache-control"] == "no-store"


def test_every_build_file_request_is_authorized():
    seen = []

    def marimo(request: httpx.Request):
        seen.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(b"ok"), headers={"cache-control": IMMUTABLE})

    class Bridge(FakeBridge):
        member = True

        async def me(self, token, *, fresh=False):
            me = await super().me(token, fresh=fresh)
            return me if self.member else {**me, "memberships": []}

    bridge = Bridge()
    with proxied(marimo, bridge) as client:
        url = f"/workspaces/{NB_ID}/{ASSET}"
        assert client.get(url).status_code == 200 and len(seen) == 1
        bridge.member = False  # Removed from the team.
        res = client.get(url)
        assert res.status_code in (403, 404) and res.headers["cache-control"] == "no-store"
        client.cookies.clear()  # Signed out.
        res = client.get(url)
        assert res.status_code == 401 and res.headers["cache-control"] == "no-store"
        assert len(seen) == 1


class Upstream:
    """A real WebSocket server standing in for marimo, on its own thread and loop."""

    def __init__(self):
        self.seen = {}
        self.loop = asyncio.new_event_loop()
        ready = threading.Event()

        async def handler(connection):
            self.seen["path"] = connection.request.path
            self.seen["headers"] = connection.request.headers
            async for message in connection:
                await connection.send(f"echo:{message}")

        async def start():
            self.server = await serve(handler, "127.0.0.1", 0)
            self.port = self.server.sockets[0].getsockname()[1]
            ready.set()

        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        asyncio.run_coroutine_threadsafe(start(), self.loop)
        ready.wait(5)

    def close(self):
        async def stop():
            self.server.close()
            await self.server.wait_closed()

        asyncio.run_coroutine_threadsafe(stop(), self.loop).result(5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)


def test_websocket_proxy_relays_to_marimo_and_refuses_foreign_origins():
    upstream = Upstream()
    try:
        launcher = FakeLauncher()
        launcher.workspaces[NB_ID] = workspace(upstream=f"http://127.0.0.1:{upstream.port}")
        app = browser_app(launcher=launcher)
        cookie = {"cookie": f"{COOKIE}=sid-1"}
        with TestClient(app) as client:
            with client.websocket_connect(f"/workspaces/{NB_ID}/ws?session_id=s1", headers={**cookie, "origin": ORIGIN}) as ws:
                ws.send_text("hello")
                assert ws.receive_text() == "echo:hello"
            assert upstream.seen["path"] == f"/workspaces/{NB_ID}/ws?session_id=s1"
            assert upstream.seen["headers"]["authorization"] == f"Bearer {MARIMO_TOKEN}"
            assert "cookie" not in upstream.seen["headers"]

            upstream.seen.clear()
            for headers in ({**cookie, "origin": "https://evil.example"}, cookie, {"origin": ORIGIN}):
                with pytest.raises(WebSocketDisconnect):
                    with client.websocket_connect(f"/workspaces/{NB_ID}/ws", headers=headers) as ws:
                        ws.receive_text()
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect(f"/workspaces/{NB_ID}/a//ws", headers={**cookie, "origin": ORIGIN}) as ws:
                    ws.receive_text()
            assert upstream.seen == {}
    finally:
        upstream.close()


# Files


def test_notebooks_list_create_and_copy_example():
    ws = workspace(upstream="http://10.0.0.5:2718")
    created_uploads = []

    def handler(request: httpx.Request):
        if request.method == "GET" and request.url.path == f"/workspaces/{NB_ID}/":
            return httpx.Response(200, text='<marimo-server-token data-token="srv-tok"></marimo-server-token>')
        if request.url.path.endswith("/api/files/list_files"):
            folder = json.loads(request.content)["path"]
            if folder == "/work":
                return httpx.Response(
                    200,
                    json={
                        "files": [
                            {"name": "workspace.py", "isMarimoFile": True, "lastModified": 10},
                            {"name": "examples", "isDirectory": True},
                        ]
                    },
                )
            return httpx.Response(200, json={"files": []})
        if request.url.path.endswith("/api/files/create"):
            created_uploads.append(request.content.decode(errors="replace"))
            return httpx.Response(200, json={"success": True})
        raise AssertionError(f"Unexpected {request.method} {request.url}")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            nf = NotebookFiles(True, http=http)
            listing = await nf.files(ws)
            assert len(listing["notebooks"]) == 1
            assert len(listing["examples"]) == len(EXAMPLE_TITLES)

            created = await nf.create(ws, "my_report")
            assert created["path"] == "my_report.py"
            with pytest.raises(NotebooksError) as exc:
                await nf.create(ws, "workspace")
            assert exc.value.code == "name_taken"

            with pytest.raises(NotebooksError) as exc:
                await nf.create(ws, "../escape")
            assert exc.value.status == 422

            copied = await nf.copy_example(ws, "01_pyiceberg_neighborhood.py")
            assert copied["path"] == "examples/01_pyiceberg_neighborhood.py"
            assert len(created_uploads) >= 2
            with pytest.raises(NotebooksError) as exc:
                await nf.copy_example(ws, "99_missing.py")
            assert (exc.value.status, exc.value.code) == (404, "unknown_example")

    asyncio.run(run())
    assert examples(False) == []


# Launchers


def test_docker_launcher_hardening_and_auth():
    daemon = MagicMock()
    daemon.containers.list.side_effect = lambda **kw: (
        []
        if kw.get("all")
        else [SimpleNamespace(id="gw-1")]
        if isinstance(kw.get("filters", {}).get("label"), list)
        else [SimpleNamespace(id="svc-1")]
    )
    daemon.volumes.get.side_effect = NotFound("missing")
    net = MagicMock()
    net.name = "z-iceberg-notebooks-session-" + NB_ID
    net.attrs = {"Containers": {"gw-1": {}}}
    daemon.networks.create.return_value = net
    container = MagicMock()
    container.status = "running"
    container.attrs = {"NetworkSettings": {"Networks": {net.name: {"IPAddress": "172.25.0.9"}}}}
    daemon.containers.run.return_value = container

    launcher = DockerLauncher({"NOTEBOOK_STACK_NAME": "iceberg-notebooks", "RUNNER_IMAGE": "nb:0.1.0"}, client=daemon)
    app = create_launcher_app(launcher=launcher, env={"LAUNCHER_TOKEN": "x" * 48})
    payload = {
        "id": NB_ID,
        "token": "t" * 32,
        "filespace": "c" * 32,
        "database": DB_OWNED,
        "databaseName": "warehouse",
        "environment": "development",
        "namespace": [],
        "table": "",
        "sharedObjects": None,
    }
    with TestClient(app) as client:
        assert client.post("/sessions", json=payload).status_code == 401
        res = client.post("/sessions", json=payload, headers={"X-Launcher-Token": "x" * 48})
        assert res.status_code == 201
        assert res.json() == {"id": NB_ID, "upstream": "http://172.25.0.9:2718"}
        kwargs = daemon.containers.run.call_args.kwargs
        assert kwargs["read_only"] is True
        assert kwargs["cap_drop"] == ["ALL"]
        assert kwargs["user"] == "10001:10001"
        environment = kwargs["environment"]
        # No catalog token in the container's environment (visible in `docker inspect`).
        assert "ICEBERG_ACCESS_TOKEN" not in environment and "ICEBERG_TOKEN_URI" not in environment
        assert environment["ICEBERG_SESSION_TOKEN_URL"] == (
            f"http://workspace-gateway:3016/internal/sessions/{NB_ID}/token"
        )
        # The gateway may not hand the launcher a token either.
        res = client.post(
            "/sessions", json={**payload, "id": "e" * 32, "accessToken": "x"}, headers={"X-Launcher-Token": "x" * 48}
        )
        assert res.status_code == 422
        assert client.delete(f"/sessions/{NB_ID}", headers={"X-Launcher-Token": "x" * 48}).json() == {"stopped": True}


def test_docker_launcher_reconciles_dead_untracked_and_orphan_runtimes():
    daemon = MagicMock()
    running, dead, untracked = MagicMock(status="running"), MagicMock(status="exited"), MagicMock(status="running")
    orphan = MagicMock(labels={SESSION_LABEL: "d" * 32})
    orphan.name = "orphan"
    orphan_net = MagicMock(attrs={"Labels": {SESSION_LABEL: "d" * 32}, "Containers": {}})
    daemon.containers.list.return_value = [orphan, MagicMock(labels={SESSION_LABEL: "a" * 32})]
    daemon.networks.list.return_value = [orphan_net]
    launcher = DockerLauncher({}, client=daemon)
    old = time.monotonic() - 3600
    launcher.sessions = {
        "a" * 32: {"state": "running", "started": old, "container": running, "network": MagicMock()},
        "b" * 32: {"state": "running", "started": old, "container": dead, "network": MagicMock()},
        "c" * 32: {"state": "running", "started": old, "container": untracked, "network": MagicMock()},
        "e" * 32: {"state": "running", "started": time.monotonic(), "container": MagicMock(status="running")},
        "f" * 32: {"state": "starting", "started": old},
    }
    assert launcher.reconcile({"a" * 32, "b" * 32, "f" * 32}) == ["a" * 32]
    dead.remove.assert_called_once()
    untracked.remove.assert_called_once()
    orphan.remove.assert_called_once()
    orphan_net.remove.assert_called_once()
    # A recent start the gateway does not know yet, and one still starting, stay.
    assert sorted(launcher.sessions) == ["a" * 32, "e" * 32, "f" * 32]


class FakeKube:
    def __init__(self, pods=()):
        self.calls = []
        self.pods = list(pods)
        self.phase = "Running"

    def get(self, path, missing_ok=False):
        if "persistentvolumeclaims" in path:
            return None
        if "pods/" in path:
            return {"status": {"phase": self.phase, **({"podIP": "10.244.0.15"} if self.phase == "Running" else {})}}
        return None

    def list(self, path, selector=None):
        self.calls.append(("list", path, selector))
        return self.pods

    def create(self, path, body):
        self.calls.append(("create", path, body))
        return {"metadata": {"uid": "uid-1"}}

    def patch(self, path, body):
        self.calls.append(("patch", path, body))

    def delete(self, path, grace_seconds=None):
        self.calls.append(("delete", path))

    def delete_collection(self, path, selector):
        self.calls.append(("delete_collection", path, selector))

    def close(self):
        pass


def test_kubernetes_launcher_pod_security_labels_and_cleanup():
    kube = FakeKube()
    kl = KubernetesLauncher({"NOTEBOOK_NAMESPACE": "iceberg-notebooks", "RUNNER_IMAGE": "nb:0.1.0"}, kube=kube)
    data = StartSessionInput(
        id=NB_ID,
        token="t" * 32,
        filespace="c" * 32,
        database=DB_OWNED,
        databaseName="warehouse",
        environment="development",
    )
    res = kl.start(data)
    assert res == {"id": NB_ID, "upstream": "http://10.244.0.15:2718"}
    created = {path.rsplit("/", 1)[-1]: body for op, path, body in (c for c in kube.calls if c[0] == "create")}
    pod = created["pods"]
    assert pod["spec"]["automountServiceAccountToken"] is False
    assert pod["spec"]["securityContext"]["runAsNonRoot"] is True
    assert pod["spec"]["containers"][0]["securityContext"]["readOnlyRootFilesystem"] is True
    labels = pod["metadata"]["labels"]
    assert labels[RUNTIME_LABEL] == "iceberg-notebooks"
    assert labels["io.iceberg-platform.extension"] == "notebooks"
    assert labels[SESSION_LABEL] == NB_ID
    for kind in ("secrets", "persistentvolumeclaims"):
        assert created[kind]["metadata"]["labels"]["io.iceberg-platform.extension"] == "notebooks"
    assert "ICEBERG_ACCESS_TOKEN" not in created["secrets"]["stringData"]
    assert kl.stop(NB_ID) is True


def test_kubernetes_launcher_removes_the_pod_of_a_start_it_abandons():
    kube = FakeKube()
    kube.phase = "Failed"
    kl = KubernetesLauncher({"NOTEBOOK_NAMESPACE": "nb", "NOTEBOOK_START_SECONDS": "1"}, kube=kube)
    data = StartSessionInput(id=NB_ID, token="t" * 32, filespace="c" * 32, database=DB_OWNED, environment="development")
    with pytest.raises(Exception):  # noqa: B017 - LauncherError
        kl.start(data)
    deleted = [path for op, path, *_ in kube.calls if op == "delete"]
    assert any(path.endswith(f"/pods/iceberg-notebooks-marimo-{NB_ID}") for path in deleted)
    assert kl.sessions == {}


def test_kubernetes_launcher_reconciles_untracked_pods():
    orphan = {"metadata": {"name": "iceberg-notebooks-marimo-orphan", "labels": {SESSION_LABEL: "d" * 32}}}
    kube = FakeKube(pods=[orphan])
    kl = KubernetesLauncher({"NOTEBOOK_NAMESPACE": "nb"}, kube=kube)
    old = time.monotonic() - 3600
    kl.sessions = {
        "a" * 32: {"state": "running", "started": old, "pod": "pod-a"},
        "c" * 32: {"state": "running", "started": old, "pod": "pod-c"},
    }
    assert kl.reconcile({"a" * 32}) == ["a" * 32]
    deleted = [path for op, path, *_ in kube.calls if op == "delete"]
    assert any(path.endswith("/pods/pod-c") for path in deleted)
    assert any(path.endswith("/pods/iceberg-notebooks-marimo-orphan") for path in deleted)
    assert list(kl.sessions) == ["a" * 32]


def test_release_check_passes():
    from scripts.release import check

    version, _ = check(ROOT)
    assert version == "0.1.1"


def test_serves_its_agent_skill_to_workspaces_without_sign_in():
    # `iceberg_connect.py init` copies it next to the user portal's skills on people's computers.
    app = create_app(make_settings(), bridge=FakeBridge(role="admin"), verifier=FakeVerifier(), launcher=FakeLauncher())
    with TestClient(app) as client:
        response = client.get("/workspace/SKILL.md")
    assert response.status_code == 200
    assert response.text.startswith("---\nname: notebooks\n")
