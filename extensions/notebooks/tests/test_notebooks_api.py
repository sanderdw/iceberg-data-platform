"""Tests for the Notebooks extension: REST API, OpenAPI contract, MCP parity, Bridge user-tokens,
files API, internal token renewal, Docker launcher and Kubernetes launcher."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from docker.errors import NotFound
from fastapi.testclient import TestClient

from launcher.app import RUNTIME_LABEL, DockerLauncher, StartNotebookInput
from launcher.app import create_app as create_launcher_app
from launcher.kubernetes import KubernetesLauncher
from notebooks_portal import api
from notebooks_portal.app import create_app
from notebooks_portal.auth import Caller, Session
from notebooks_portal.config import ROOT, Settings
from notebooks_portal.errors import NotebooksError
from notebooks_portal.launcher_client import LauncherClient, Workspace, filespace_key
from notebooks_portal.mcp_server import create_mcp
from notebooks_portal.notebook_files import EXAMPLE_TITLES, NotebookFiles, examples
from notebooks_portal.services import Services

TEAM = "team-" + "a" * 32
OTHER_TEAM = "team-" + "b" * 32
DB_OWNED = "db-" + "1" * 32
DB_SHARED = "db-" + "2" * 32
NB_ID = "f" * 32


def make_settings(**overrides):
    base = {
        "OIDC_ISSUER": "http://localhost:8080/realms/iceberg",
        "BRIDGE_CLIENT_ID": "ext-notebooks",
        "BRIDGE_MCP_CLIENT_ID": "iceberg-notebooks-mcp",
        "BRIDGE_CLIENT_SECRET": "secret",
        "LAUNCHER_TOKEN": "a" * 48,
        "EXTENSION_ORIGIN": "http://localhost:3016",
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
            "extensions": [{"id": "notebooks", "origin": "http://localhost:3016", "title": "Notebooks"}],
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
            raise NotebooksError(409, "Notebooks is not enabled for this environment.", "environment_not_enabled")
        self.minted.append((team, environment, access, purpose))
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
    def __init__(self, subject="sub-alex", name="alex"):
        self.subject = subject
        self.name = name

    async def close(self):
        pass

    async def verify(self, token, session_id=None):
        if token == "bad":
            raise NotebooksError(401, "Invalid token.", "unauthorized")
        return Caller(token, self.subject, self.name, "iceberg-notebooks-mcp", time.time() + 3600, session_id)


class FakeLauncher:
    def __init__(self):
        self.workspaces: dict[str, Workspace] = {}
        self.started = []
        self.stopped = []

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
        wid = f"{len(self.started):032x}"
        ws = Workspace(
            id=wid,
            owner_subject=kwargs["owner_subject"],
            session_id=kwargs["session_id"],
            team=kwargs["team"],
            team_name=kwargs["team_name"],
            environment=kwargs["environment"],
            database=kwargs["database"],
            database_name=kwargs["database_name"],
            key=key,
            upstream="http://testclient:2718",
            token="marimo-gateway-secret-token",
            access=kwargs["access"],
            shared=kwargs["shared_objects"] is not None,
            bearer_token="" if kwargs["session_id"] else kwargs["bearer_token"],
        )
        self.workspaces[wid] = ws
        return ws

    async def stop(self, id):
        self.stopped.append(id)
        return self.workspaces.pop(id, None) is not None

    async def stop_session(self, session_id):
        for wid in [w.id for w in list(self.workspaces.values()) if w.session_id == session_id]:
            await self.stop(wid)

    async def stop_environment(self, team, environment):
        for wid in [
            w.id for w in list(self.workspaces.values()) if w.team == team and w.environment == environment
        ]:
            await self.stop(wid)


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


def test_mcp_tool_parity():
    settings = make_settings()
    bridge = FakeBridge()
    launcher = FakeLauncher()
    files = NotebookFiles(True)
    services = Services(settings, bridge, launcher, files)
    mcp = create_mcp(settings, services, FakeVerifier())
    tools = asyncio.run(mcp.list_tools())
    assert {t.name for t in tools} == set(api.OPERATIONS.values())


def test_start_notebook_scopes_access_by_role_and_ownership():
    settings = make_settings()
    bridge = FakeBridge(role="writer", enabled_envs=("development",))
    launcher = FakeLauncher()
    app = create_app(settings, bridge=bridge, verifier=FakeVerifier(), launcher=launcher)
    headers = {"Authorization": "Bearer good-token"}
    with TestClient(app) as client:
        # Owned DB as writer -> write token
        res = client.post(
            "/api/v1/notebooks",
            json={"team": TEAM, "environment": "development", "database": DB_OWNED},
            headers=headers,
        )
        assert res.status_code == 201
        owned_nb = res.json()
        assert owned_nb["access"] == "write"
        assert owned_nb["shared"] is False
        assert bridge.minted[-1][:3] == (TEAM, "development", "write")

        # Shared DB as writer -> read token only!
        res = client.post(
            "/api/v1/notebooks",
            json={"team": TEAM, "environment": "development", "database": DB_SHARED},
            headers=headers,
        )
        assert res.status_code == 201
        shared_nb = res.json()
        assert shared_nb["access"] == "read"
        assert shared_nb["shared"] is True
        assert shared_nb["url"].endswith("?file=shared_workspace.py")
        assert bridge.minted[-1][:3] == (TEAM, "development", "read")

        # Reader on owned DB -> read token only!
        bridge.role = "reader"
        res = client.post(
            "/api/v1/notebooks",
            json={"team": TEAM, "environment": "development", "database": DB_OWNED},
            headers=headers,
        )
        assert res.status_code == 201
        assert res.json()["access"] == "read"
        assert bridge.minted[-1][:3] == (TEAM, "development", "read")


def test_disable_environment_stops_active_notebooks_and_blocks_new_ones():
    settings = make_settings()
    bridge = FakeBridge(role="admin", enabled_envs=("development",))
    launcher = FakeLauncher()
    app = create_app(settings, bridge=bridge, verifier=FakeVerifier(), launcher=launcher)
    headers = {"Authorization": "Bearer good-token"}
    with TestClient(app) as client:
        nb = client.post(
            "/api/v1/notebooks",
            json={"team": TEAM, "environment": "development", "database": DB_OWNED},
            headers=headers,
        ).json()
        assert nb["id"] in launcher.workspaces

        res = client.delete(f"/api/v1/teams/{TEAM}/environments/development", headers=headers)
        assert res.status_code == 200
        assert res.json()["enabled"] is False
        assert nb["id"] not in launcher.workspaces

        res = client.post(
            "/api/v1/notebooks",
            json={"team": TEAM, "environment": "development", "database": DB_OWNED},
            headers=headers,
        )
        assert res.status_code == 409
        assert res.json()["code"] == "environment_not_enabled"


def test_internal_token_renewal_checks_ip_token_and_live_permissions():
    settings = make_settings()
    bridge = FakeBridge(role="writer", enabled_envs=("development",))
    launcher = FakeLauncher()
    app = create_app(settings, bridge=bridge, verifier=FakeVerifier(), launcher=launcher)
    # Seed a browser session so renewal uses login.caller(session_id)
    app.state.login.sessions["sid-1"] = Session("good-token", "refresh-1", time.monotonic() + 600, time.monotonic() + 3600)
    ws = Workspace(
        id=NB_ID,
        owner_subject="sub-alex",
        session_id="sid-1",
        team=TEAM,
        team_name="Analytics",
        environment="development",
        database=DB_OWNED,
        database_name="warehouse",
        key=filespace_key(TEAM, "development"),
        upstream="http://testclient:2718",
        token="ws-secret-token-1234567890",
        access="write",
    )
    launcher.workspaces[NB_ID] = ws
    with TestClient(app) as client:
        # Missing token -> 401
        assert client.get(f"/internal/notebooks/{NB_ID}/token").status_code == 401
        # Forwarded header -> 401
        assert (
            client.get(
                f"/internal/notebooks/{NB_ID}/token",
                headers={"Authorization": f"Bearer {ws.token}", "X-Forwarded-For": "10.0.0.1"},
            ).status_code
            == 401
        )
        # Direct valid request -> mints fresh personal token
        res = client.get(
            f"/internal/notebooks/{NB_ID}/token", headers={"Authorization": f"Bearer {ws.token}"}
        )
        assert res.status_code == 200
        assert res.json()["access_token"].startswith("polaris-personal-write-")

        # Downgrade user to reader -> renewal of write workspace refused (403)
        bridge.role = "reader"
        res = client.get(
            f"/internal/notebooks/{NB_ID}/token", headers={"Authorization": f"Bearer {ws.token}"}
        )
        assert res.status_code == 403


def test_notebook_files_list_create_and_copy_example():
    ws = Workspace(
        id=NB_ID,
        owner_subject="sub-alex",
        session_id=None,
        team=TEAM,
        team_name="Analytics",
        environment="development",
        database=DB_OWNED,
        database_name="warehouse",
        key="k" * 32,
        upstream="http://10.0.0.5:2718",
        token="gateway-secret",
    )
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
                await nf.create(ws, "../escape")
            assert exc.value.status == 422

            copied = await nf.copy_example(ws, "01_pyiceberg_neighborhood.py")
            assert copied["path"] == "examples/01_pyiceberg_neighborhood.py"
            assert len(created_uploads) >= 2

    asyncio.run(run())
    assert examples(False) == []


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
        "accessToken": "polaris-scoped-token",
    }
    with TestClient(app) as client:
        assert client.post("/notebooks", json=payload).status_code == 401
        res = client.post("/notebooks", json=payload, headers={"X-Launcher-Token": "x" * 48})
        assert res.status_code == 201
        assert res.json() == {"id": NB_ID, "upstream": "http://172.25.0.9:2718"}
        kwargs = daemon.containers.run.call_args.kwargs
        assert kwargs["read_only"] is True
        assert kwargs["cap_drop"] == ["ALL"]
        assert kwargs["user"] == "10001:10001"
        assert kwargs["environment"]["ICEBERG_ACCESS_TOKEN"] == "polaris-scoped-token"
        assert kwargs["environment"]["ICEBERG_SESSION_TOKEN_URL"] == (
            f"http://workspace-gateway:3016/internal/notebooks/{NB_ID}/token"
        )
        assert client.delete(f"/notebooks/{NB_ID}", headers={"X-Launcher-Token": "x" * 48}).json() == {"stopped": True}


def test_kubernetes_launcher_pod_security_and_cleanup():
    calls = []

    class FakeKube:
        def get(self, path, missing_ok=False):
            if "persistentvolumeclaims" in path:
                return None
            if "pods/" in path:
                return {"status": {"phase": "Running", "podIP": "10.244.0.15"}}
            return None

        def create(self, path, body):
            calls.append(("create", path, body))
            return {"metadata": {"uid": "uid-1"}}

        def patch(self, path, body):
            calls.append(("patch", path, body))

        def delete(self, path, grace_seconds=None):
            calls.append(("delete", path))

        def delete_collection(self, path, selector):
            calls.append(("delete_collection", path, selector))

        def close(self):
            pass

    kl = KubernetesLauncher({"NOTEBOOK_NAMESPACE": "iceberg-notebooks", "RUNNER_IMAGE": "nb:0.1.0"}, kube=FakeKube())
    data = StartNotebookInput(
        id=NB_ID,
        token="t" * 32,
        filespace="c" * 32,
        database=DB_OWNED,
        databaseName="warehouse",
        environment="development",
        accessToken="polaris-scoped-token",
    )
    res = kl.start(data)
    assert res == {"id": NB_ID, "upstream": "http://10.244.0.15:2718"}
    pod_create = next(body for op, path, body in calls if op == "create" and path.endswith("/pods"))
    assert pod_create["spec"]["automountServiceAccountToken"] is False
    assert pod_create["spec"]["securityContext"]["runAsNonRoot"] is True
    assert pod_create["spec"]["containers"][0]["securityContext"]["readOnlyRootFilesystem"] is True
    assert pod_create["metadata"]["labels"][RUNTIME_LABEL] == "iceberg-notebooks"
    assert kl.stop(NB_ID) is True


def test_launcher_client_waits_for_ready():
    def launcher_handler(request: httpx.Request):
        if request.method == "POST" and request.url.path == "/notebooks":
            return httpx.Response(201, json={"id": json.loads(request.content)["id"], "upstream": "http://10.0.0.7:2718"})
        if request.method == "DELETE":
            return httpx.Response(200, json={"stopped": True})
        return httpx.Response(200, json={"alive": True})

    def probe_handler(request: httpx.Request):
        return httpx.Response(200, text="ok")

    async def run():
        settings = make_settings()
        lc = LauncherClient(
            settings,
            http=httpx.AsyncClient(base_url="http://nb-launcher:3026", transport=httpx.MockTransport(launcher_handler)),
            probe_http=httpx.AsyncClient(transport=httpx.MockTransport(probe_handler)),
        )
        ws = await lc.start(
            owner_subject="sub-alex",
            session_id="sid-1",
            bearer_token="",
            team=TEAM,
            team_name="Analytics",
            environment="development",
            database=DB_OWNED,
            database_name="warehouse",
            namespace=[],
            table="",
            shared_objects=None,
            access="write",
            access_token="tok",
        )
        assert ws.upstream == "http://10.0.0.7:2718"
        assert await lc.stop(ws.id) is True
        await lc.close()

    asyncio.run(run())


def test_release_check_passes():
    from scripts.release import check

    version, _ = check(ROOT)
    assert version == "0.1.0"
