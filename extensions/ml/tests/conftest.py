"""Fakes for the platform side: the Bridge, Keycloak tokens and the launcher.

The launcher fake runs the real runner code in this process against a local SQLite Iceberg catalog
(tests/lakehouse.py), so the gateway, the job it stages and the runner are tested together without
Docker or a platform.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ml.app import create_app
from ml.auth import Caller
from ml.config import Settings
from ml.errors import MlError

TEAM = "team-" + "a" * 32
OTHER = "team-" + "b" * 32
ISSUER = "http://localhost:8080/realms/iceberg"
DATABASES = {
    ("sales", "development"): "db-" + "1" * 32, ("sales", "acceptance"): "db-" + "4" * 32,
    ("sales", "production"): "db-" + "2" * 32, ("raw-data", "development"): "db-" + "3" * 32,
}


class ToolRefused(Exception):
    """An MCP tool answered with an error."""


def settings(tmp_path, **overrides):
    values = {"bridge_url": "http://bridge:3005", "extension_id": "ml", "client_id": "ext-ml",
              "client_secret": "s" * 48, "mcp_client_id": "iceberg-ml-mcp", "issuer": ISSUER,
              "internal_issuer": ISSUER, "origin": "http://localhost:3015", "state_dir": Path(tmp_path),
              "launcher_url": "http://launcher", "launcher_token": "l" * 40, "runtime_key": "r" * 40,
              "search_minutes": 1, "max_trials": 2, **overrides}
    return Settings(**values)


class FakeBridge:
    def __init__(self):
        self.roles = {"alice": {TEAM: "admin"}, "bob": {TEAM: "writer"}, "carol": {TEAM: "reader"},
                      "dave": {OTHER: "admin"}}
        self.automation = []
        self.tokens = []
        self.token_lifetime = 3600

    async def discovery(self, refresh=False):
        return {"contractVersion": "1.0.0",
                "catalog": {"uri": "http://localhost:8181/api/catalog",
                            "internalUri": "http://polaris-control-plane:8181/api/catalog"},
                "storage": {"endpoint": "http://localhost:9000", "internalEndpoint": "http://rustfs:9000"},
                "userPortalUrl": "http://localhost:3002"}

    async def close(self):
        pass

    async def me(self, token, fresh=False):
        roles = self.roles[token]
        return {
            "user": {"id": "portal-" + token.ljust(32, "0")[:32], "name": token},
            "memberships": [{"team": t, "teamName": t[:9], "role": r} for t, r in roles.items()],
            "databases": [{"id": id, "name": name, "team": TEAM, "environment": env, "status": "ready"}
                          for (name, env), id in DATABASES.items() if TEAM in roles],
            "sharedDatabases": [],
        }

    async def team_automation(self, token, team):
        return [a for a in self.automation if a["team"] == team]

    async def me_with_automation(self, token):
        me = await self.me(token)
        return me, [p for m in me["memberships"] for p in await self.team_automation(token, m["team"])]

    async def enable(self, token, team, environment):
        if self.roles[token].get(team) not in ("admin", "bucket-admin"):
            raise MlError(403, "Only team administrators can enable an extension.", "forbidden_role")
        item = {"id": "svc-" + str(len(self.automation)).rjust(32, "0"), "team": team, "environment": environment,
                "extension": "ml", "status": "active", "createdBy": token}
        self.automation.append(item)
        return item

    async def revoke(self, token, id):
        self.automation = [a for a in self.automation if a["id"] != id]
        return {"deleted": True, "automationPrincipal": id}

    async def principal_for(self, team, environment):
        for item in self.automation:
            if item["team"] == team and item["environment"] == environment:
                return item
        raise MlError(409, "Machine Learning is not enabled.", "environment_not_enabled")

    async def scope(self, id):
        item = next(a for a in self.automation if a["id"] == id)
        return {**item, "databases": [
            {"id": db, "name": name, "environment": env, "team": TEAM, "status": "ready", "storageLocation": "s3://x/"}
            for (name, env), db in DATABASES.items() if env == item["environment"]], "sharedDatabases": []}

    async def catalog_token(self, id, access, purpose):
        self.tokens.append((id, access, purpose))
        return {"accessToken": f"token-{access}", "expiresIn": self.token_lifetime,
                "catalog": {"internalUri": "http://polaris-control-plane:8181/api/catalog"}}


class FakeCatalog:
    """The catalog listing, from the local SQLite catalog: one catalog stands in for every database."""

    def __init__(self, catalog):
        self.catalog = catalog

    async def tables(self, principal, database):
        found = []
        for namespace in self.catalog.list_namespaces():
            found += [{"namespace": list(namespace), "name": t[-1], "kind": "table"}
                      for t in self.catalog.list_tables(namespace)]
        return sorted(found, key=lambda t: (t["namespace"], t["name"]))

    async def close(self):
        pass


class FakeVerifier:
    async def verify(self, token):
        if token not in ("alice", "bob", "carol", "dave"):
            raise MlError(401, "Sign in again.", "unauthorized")
        return Caller(token, "sub-" + token, token, "iceberg-ml-mcp", 4102444800.0)


def make_stack(tmp_path, monkeypatch, **overrides):
    import httpx

    from tests.lakehouse import RunnerLauncher, local_catalog

    monkeypatch.setattr(asyncio, "sleep", _fast_sleep(asyncio.sleep))
    config = settings(tmp_path, **overrides)
    bridge, verifier = FakeBridge(), FakeVerifier()
    catalog = local_catalog(tmp_path / "lakehouse")
    app = create_app(config, bridge=bridge, verifier=verifier, catalog=FakeCatalog(catalog))
    launcher = RunnerLauncher(tmp_path / "artifacts", catalog)
    runs = app.state.services.runs
    runs.http = httpx.AsyncClient(base_url="http://launcher", transport=httpx.MockTransport(launcher.handler))
    app.state.catalog, app.state.launcher = catalog, launcher
    return config, bridge, app


def client_helpers(client, app):
    def call(method, path, user="alice", **kwargs):
        return client.request(method, "/api/v1" + path, headers={"Authorization": f"Bearer {user}"}, **kwargs)

    def rpc(method, user, **params):
        response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                               headers={"Authorization": f"Bearer {user}",
                                        "Accept": "application/json, text/event-stream"})
        return response.json()["result"]

    def tool(name, user="alice", **arguments):
        """Calls an MCP tool as an agent does. Returns its result; a refusal raises ToolRefused with its text."""
        result = rpc("tools/call", user, name=name, arguments=arguments)
        text = "".join(block.get("text", "") for block in result["content"])
        if result.get("isError"):
            raise ToolRefused(text)
        return json.loads(text)

    def tools():
        return {t["name"]: t for t in rpc("tools/list", "alice")["tools"]}

    return call, tool, tools


@pytest.fixture
def stack(tmp_path, monkeypatch):
    config, bridge, app = make_stack(tmp_path, monkeypatch)
    with TestClient(app) as client:
        call, tool, tools = client_helpers(client, app)
        yield SimpleNamespace(client=client, call=call, tool=tool, tools=tools, bridge=bridge, app=app,
                              services=app.state.services, settings=config, catalog=app.state.catalog,
                              launcher=app.state.launcher)


def _fast_sleep(original):
    async def sleep(delay, *args, **kwargs):
        # Polling loops finish at once.
        return await original(min(delay, 0.01), *args, **kwargs)
    return sleep
