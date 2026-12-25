"""MCP endpoint: Keycloak bearer tokens, catalog reads and team database management."""

import asyncio
import json
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient

pytest.importorskip("mcp")
pytest.importorskip("authlib")
from joserfc import jwt
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

from server.mcp_auth import MCP_MAX_BODY, KeycloakVerifier, protected_resource
from server.models import DatabaseInput, ServiceError, ShareUpdate, TeamInput, UserInput
from test.conftest import SEMANTIC_MODEL, MemoryPolaris, members
from test.test_oidc import ISSUER, issuer  # noqa: F401 - fixture
from test.test_user_portal import SNAPSHOT, TABLE_METADATA
from user_portal.app import create_app
from user_portal.directory import UserDirectory, UserSession

ORIGIN = "http://localhost:13000"
METADATA = {
    "resource": ORIGIN + "/mcp",
    "authorization_servers": [ISSUER],
    "bearer_methods_supported": ["header"],
    "scopes_supported": ["openid", "profile"],
    "resource_name": "Iceberg Workspaces",
}


def sign(state, account, **changes):
    now = int(time.time())
    claims = {
        "iss": ISSUER, "sub": "subject-123", "exp": now + 900, "iat": now, "aud": ["polaris", "account"],
        "azp": "iceberg-user-mcp", "scope": "openid profile",
        "polaris": {"principal_id": 0, "principal_name": account}, **changes,
    }
    return jwt.encode({"alg": "RS256", "kid": "test"}, claims, state["signing_key"])


@pytest.fixture
def stack(issuer):  # noqa: F811 - pytest fixture
    oidc, state = issuer
    p = MemoryPolaris()
    p.http = Mock()
    teams = [p.save_team(TeamInput(name=f"team-{i}"))["id"] for i in range(2)]
    databases = [p.create_database(DatabaseInput(name=f"data_{i}", team=t))["id"] for i, t in enumerate(teams)]
    account = p.create_user(UserInput(name="alice", memberships=members(teams[:1])))["user"]
    principal = p.resources["principals"][account["id"]]
    principal["properties"].update({"portal.oidc-subject": "subject-123", "portal.oidc-issuer": ISSUER})
    directory = UserDirectory({})
    directory.metadata.http.close()
    directory.metadata = p
    expected = {"token": None}
    calls = []

    def wire(request):
        calls.append(request)
        assert request.headers["Authorization"] == "Bearer " + expected["token"]
        if request.url.path.endswith("/tables/events"):
            return httpx.Response(200, json={"metadata": TABLE_METADATA, "config": {"s3.secret-access-key": "hidden-storage-secret"}})
        if request.url.path.endswith("/views/report"):
            return httpx.Response(200, json={"metadata": {
                "format-version": 1, "view-uuid": "view-uuid", "location": "s3://bucket/view",
                "schemas": TABLE_METADATA["schemas"], "current-version-id": 1,
                "versions": [{"version-id": 1, "schema-id": 0, "timestamp-ms": 1700000000000,
                              "default-namespace": ["analytics"],
                              "representations": [{"type": "sql", "dialect": "spark", "sql": "SELECT * FROM events"}]}],
            }})
        if request.url.path.endswith("/semantic-models/revenue"):
            return httpx.Response(200, json=SEMANTIC_MODEL)
        if request.url.path.endswith("/semantic-models"):
            return httpx.Response(200, json={"identifiers": [{"namespace": ["analytics"], "name": "revenue"}]})
        if request.url.path.endswith("/tables"):
            return httpx.Response(200, json={"identifiers": [{"namespace": ["analytics"], "name": "events"}]})
        if request.url.path.endswith("/views"):
            return httpx.Response(200, json={"identifiers": [{"namespace": ["analytics"], "name": "report"}]})
        return httpx.Response(200, json={"namespaces": [["analytics"]]})

    directory.http.close()
    directory.http = httpx.Client(transport=httpx.MockTransport(wire))
    app = create_app(directory, oidc=oidc)
    token = sign(state, account["id"])
    expected["token"] = token
    return SimpleNamespace(
        app=app, oidc=oidc, state=state, provider=p, principal=principal, account=account, directory=directory,
        teams=teams, databases=databases, token=token, expected=expected, calls=calls,
    )


def verify(stack, token):
    return asyncio.run(KeycloakVerifier(stack.oidc, "iceberg-user-mcp").verify_token(token))


def test_verifier_accepts_only_mcp_client_tokens_for_platform_users(stack, caplog):
    access = verify(stack, stack.token)
    assert access.client_id == "iceberg-user-mcp" and access.subject == "subject-123"
    assert access.claims == {"iss": ISSUER, "polaris": {"principal_name": stack.account["id"]}, "roles": []}
    assert access.expires_at > time.time()
    state, account = stack.state, stack.account["id"]
    rejected = [
        sign(state, account, aud="wrong"),
        sign(state, account, azp="iceberg-users"),
        # A token for the administration MCP server, or the shared client of earlier versions.
        sign(state, account, azp="iceberg-admin-mcp"),
        sign(state, account, azp="iceberg-mcp"),
        sign(state, account, exp=int(time.time()) - 10),
        sign(state, "portal-x", iss="http://localhost:18080/realms/other"),
        stack.token[:-8] + "AAAAAAAA",
        "not-a-token",
    ]
    for token in rejected:
        assert verify(stack, token) is None
    # A Keycloak account without a platform link is authenticated but has no principal.
    unlinked = [
        sign(state, account, polaris={}),
        sign(state, account, polaris={"principal_id": 1, "principal_name": account}),
        sign(state, account, polaris={"principal_id": 0, "principal_name": "alice"}),
    ]
    for token in unlinked:
        assert verify(stack, token).claims["polaris"]["principal_name"] == ""
        result = call(stack, token, "list_databases", {})
        assert result.is_error and "not linked" in text(result)
    assert "eyJ" not in caplog.text


def test_metadata_routes_and_bearer_challenge(stack):
    assert protected_resource(stack.oidc, "Iceberg Workspaces") == METADATA
    with TestClient(stack.app) as c:
        for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            response = c.get(path)
            assert response.status_code == 200 and response.json() == METADATA
            assert response.headers["cache-control"] == "no-store"
        # No cookie, CSRF header or same-origin check applies to the bearer-token API.
        for headers in ({}, {"Authorization": "Bearer nonsense"}, {"Origin": "http://evil.example"}):
            response = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers)
            assert response.status_code == 401
            assert f'resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource/mcp"' in response.headers["www-authenticate"]
            assert "eyJ" not in response.text
        assert c.get("/missing").status_code == 404  # The static catch-all still follows the MCP routes.


def test_mcp_request_body_is_bounded(stack):
    headers = {"Authorization": "Bearer " + stack.token, "Content-Type": "application/json"}
    with TestClient(stack.app) as c:
        declared = c.post("/mcp", content=b" " * (MCP_MAX_BODY + 1), headers=headers)
        assert declared.status_code == 413 and declared.json() == {"error": "Request is too large."}
        # Without Content-Length the body is counted as it streams in.
        streamed = c.post("/mcp", content=iter([b" " * MCP_MAX_BODY, b" "]), headers=headers)
        assert streamed.status_code == 413
        # A body within the limit reaches the transport unchanged.
        listed = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                        headers={**headers, "Accept": "application/json, text/event-stream"})
        assert listed.status_code == 200 and listed.json()["result"]["tools"]


def test_metadata_absent_without_keycloak():
    directory = UserDirectory({})
    directory.metadata.http.close()
    directory.metadata = MemoryPolaris()
    directory.metadata.http = Mock()
    with TestClient(create_app(directory)) as c:
        assert c.get("/.well-known/oauth-protected-resource").status_code == 404
        assert c.post("/mcp", json={}).status_code in (404, 405)


def call(stack, token, name, arguments):
    async def run():
        access = await KeycloakVerifier(stack.oidc, "iceberg-user-mcp").verify_token(token)
        auth_context_var.set(AuthenticatedUser(access))
        async with Client(stack.app.state.mcp) as client:
            return await client.call_tool(name, arguments)

    return asyncio.run(run())


def text(result):
    return "".join(getattr(block, "text", "") for block in result.content)


def test_tools_use_the_callers_grants(stack, monkeypatch):
    stack.expected["token"] = stack.token
    result = call(stack, stack.token, "list_databases", {})
    assert not result.is_error, text(result)
    listing = result.structured_content
    assert listing["user"]["id"] == stack.account["id"]
    assert listing["teams"] == [{"id": stack.teams[0], "name": "team-0", "role": "reader"}]
    assert [d["id"] for d in listing["databases"]] == stack.databases[:1]
    assert set(listing["databases"][0]) == {"id", "name", "team", "environment", "description", "status"}
    database = stack.databases[0]
    result = call(stack, stack.token, "list_namespaces", {"database": database})
    assert result.structured_content["namespaces"] == [["analytics"]]
    result = call(stack, stack.token, "list_tables", {"database": database, "namespace": ["analytics"]})
    assert result.structured_content["tables"] == [{"name": "events", "namespace": ["analytics"]}]
    assert result.structured_content["views"] == [{"name": "report", "namespace": ["analytics"]}]
    result = call(stack, stack.token, "describe_table", {"database": database, "namespace": ["analytics"], "table": "events"})
    table = result.structured_content
    assert table["columns"][0]["doc"] == "Event ID" and table["currentSnapshotId"] == SNAPSHOT
    assert table["snapshotCount"] == 1 and table["properties"] == {"owner": "analytics"} and table["rowCount"] == 3
    assert "comment" in table and "producer" in table
    assert "hidden-" not in text(result)
    result = call(stack, stack.token, "describe_view", {"database": database, "namespace": ["analytics"], "view": "report"})
    assert result.structured_content["versions"][0]["representations"][0]["sql"] == "SELECT * FROM events"
    assert "comment" in result.structured_content
    result = call(stack, stack.token, "list_semantic_models", {"database": database, "namespace": ["analytics"]})
    assert result.structured_content["semanticModels"] == [{"name": "revenue", "namespace": ["analytics"]}]
    result = call(stack, stack.token, "describe_semantic_model", {"database": database, "namespace": ["analytics"], "model": "revenue"})
    model = result.structured_content["model"]
    assert result.structured_content["entityVersion"] == "3"
    assert model["metrics"][0]["expression"] == "COUNT(*)" and "expressions" not in model["metrics"][0]
    # A dataset's own metrics join the one list, named as query_semantic_model takes them.
    assert [m["name"] for m in model["metrics"]] == ["event_count", "EVENTS.users"]
    assert "metrics" not in model["datasets"][0]
    assert model["datasets"][0]["table"] == {"namespace": ["analytics"], "name": "events"}
    assert "definition" not in result.structured_content and "matched" not in result.structured_content
    result = call(stack, stack.token, "describe_semantic_model", {
        "database": database, "namespace": ["analytics"], "model": "revenue", "detail": "full"})
    model = result.structured_content["model"]
    assert model["metrics"][0]["expressions"] == [{"dialect": "OSSIE_SQL_2026", "expression": "COUNT(*)"},
                                                  {"dialect": "DUCKDB", "expression": "count(*)"}]
    result = call(stack, stack.token, "describe_semantic_model", {
        "database": database, "namespace": ["analytics"], "model": "revenue", "include_definition": True,
    })
    assert '"EVENTS"' in result.structured_content["definition"]
    run = Mock(return_value={"columns": [{"name": "id", "type": "INTEGER"}], "rows": [["1"]], "snapshotId": SNAPSHOT, "limit": 3})
    monkeypatch.setattr("user_portal.mcp_server.run_preview", run)
    result = call(stack, stack.token, "preview_rows", {"database": database, "namespace": ["analytics"], "table": "events", "limit": 3})
    assert result.structured_content["rows"] == [["1"]]
    prepared = run.call_args.args[0]
    assert prepared["token"] == stack.token and prepared["limit"] == 3 and prepared["snapshotId"] == SNAPSHOT
    assert stack.token not in text(result)


def lineage_catalog(stack):
    """A chain as the walkthrough built it: a REST API → bronze → silver → gold → predictions.

    silver also reads a table of team-1's database, which alice cannot read.
    """
    own, other = stack.databases
    p = "iceberg-data-platform."

    def table(producer, node, inputs=(), source=None):
        values = {p + "producer": producer, p + "producer.node": node, p + "producer.run-at": "2026-12-01T06:00:00+01:00",
                  p + "producer.run-id": f"run-{node}"}
        if inputs:
            values[p + "lineage.inputs"] = json.dumps(
                [{"database": d, "namespace": [n], "name": t} for d, n, t in inputs], separators=(",", ":"))
        if source:
            values[p + "lineage.source"] = json.dumps(source, separators=(",", ":"))
        return {**TABLE_METADATA, "properties": values}

    tables = {
        ("bronze", "energy_readings"): table(
            "ingestion", "energy_readings", source={"type": "rest_api", "name": "energy-readings"}),
        ("silver", "daily_energy_weather"): table(
            "dbt", "model.energy.daily_energy_weather",
            [(own, "bronze", "energy_readings"), (other, "raw", "weather")]),
        ("gold", "daily_gas_weather"): table("dbt", "model.energy.daily_gas_weather",
                                             [(own, "silver", "daily_energy_weather")]),
        ("ml_predictions", "gas_forecast"): table("ml", "model-gas", [(own, "gold", "daily_gas_weather")]),
    }

    def wire(request):
        stack.calls.append(request)
        assert request.headers["Authorization"] == "Bearer " + stack.expected["token"]
        path = request.url.path
        assert f"/{other}/" not in path, "the unreadable database is never asked"
        prefix = f"/api/catalog/v1/{own}/namespaces"
        if path == prefix:
            parent = request.url.params.get("parent")
            return httpx.Response(200, json={"namespaces": [] if parent else [[n] for n, _ in tables]})
        namespace, _, rest = path.removeprefix(prefix + "/").partition("/")
        if rest == "tables":
            return httpx.Response(200, json={"identifiers": [
                {"namespace": [namespace], "name": name} for n, name in tables if n == namespace]})
        name = rest.removeprefix("tables/")
        if (namespace, name) in tables:
            return httpx.Response(200, json={"metadata": tables[namespace, name]})
        return httpx.Response(404, json={})

    stack.directory.http.close()
    stack.directory.http = httpx.Client(transport=httpx.MockTransport(wire))
    return own, other


def test_table_lineage_follows_every_producer_with_the_callers_grants(stack):
    own, other = lineage_catalog(stack)
    where = {"database": own, "namespace": ["ml_predictions"], "table": "gas_forecast"}
    result = call(stack, stack.token, "get_table_lineage", where)
    assert not result.is_error, text(result)
    lineage = result.structured_content
    assert (lineage["direction"], lineage["depth"], lineage["truncated"], lineage["notes"]) == ("upstream", 3, False, [])
    assert lineage["searched"] is None
    nodes = {n["id"]: n for n in lineage["nodes"]}
    gold, silver = f"{own}.gold.daily_gas_weather", f"{own}.silver.daily_energy_weather"
    bronze, weather = f"{own}.bronze.energy_readings", f"{other}.raw.weather"
    source = "source-system:rest_api:energy-readings"
    assert list(nodes) == [f"{own}.ml_predictions.gas_forecast", gold, silver, bronze, weather, source]
    assert [(e["from"], e["to"]) for e in lineage["edges"]] == [
        (gold, f"{own}.ml_predictions.gas_forecast"), (silver, gold), (bronze, silver), (weather, silver),
        (source, bronze)]
    assert nodes[silver] == {
        "id": silver, "kind": "table", "database": own, "databaseName": "data_0", "namespace": ["silver"],
        "name": "daily_energy_weather", "visible": True, "depth": 2,
        "producer": {"name": "dbt", "node": "model.energy.daily_energy_weather",
                     "runId": "run-model.energy.daily_energy_weather", "runAt": "2026-12-01T05:00:00.000Z"},
        "sourceSystem": None, "inputsTruncated": False}
    assert nodes[bronze]["sourceSystem"] == {"type": "rest_api", "name": "energy-readings"}
    assert nodes[source] == {"id": source, "kind": "source-system", "type": "rest_api",
                             "name": "energy-readings", "depth": 4}
    # An input the caller cannot read is a node without its details.
    assert nodes[weather] == {
        "id": weather, "kind": "table", "database": other, "databaseName": None, "namespace": ["raw"], "name": "weather",
        "visible": False, "depth": 3, "producer": None, "sourceSystem": None, "inputsTruncated": False}

    # A shallower walk says where it stopped.
    lineage = call(stack, stack.token, "get_table_lineage", {**where, "depth": 1}).structured_content
    assert [n["id"] for n in lineage["nodes"]] == [f"{own}.ml_predictions.gas_forecast", gold]
    assert lineage["truncated"] and "Stopped at depth 1" in lineage["notes"][0]

    # Downstream finds the tables that read it among the databases the caller can read.
    start = {"database": own, "namespace": ["bronze"], "table": "energy_readings"}
    lineage = call(stack, stack.token, "get_table_lineage", {**start, "direction": "downstream"}).structured_content
    assert [(n["id"], n["depth"]) for n in lineage["nodes"]] == [
        (bronze, 0), (silver, 1), (gold, 2), (f"{own}.ml_predictions.gas_forecast", 3)]
    assert [(e["from"], e["to"]) for e in lineage["edges"]] == [
        (bronze, silver), (silver, gold), (gold, f"{own}.ml_predictions.gas_forecast")]
    assert lineage["searched"] == {"databases": 1, "tables": 3, "complete": True} and not lineage["truncated"]

    # Both ways from the middle, with the source system where the chain starts.
    lineage = call(stack, stack.token, "get_table_lineage", {
        "database": own, "namespace": ["gold"], "table": "daily_gas_weather", "direction": "both", "depth": 10,
    }).structured_content
    assert {n["id"] for n in lineage["nodes"]} == {
        gold, silver, bronze, weather, source, f"{own}.ml_predictions.gas_forecast"}

    # The search is bounded, and says so.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("user_portal.lineage.SCAN_TABLES", 1)
        lineage = call(stack, stack.token, "get_table_lineage", {**start, "direction": "downstream"}).structured_content
    assert lineage["truncated"] and lineage["searched"]["complete"] is False
    assert "may be missing downstream" in lineage["notes"][0]


def test_table_lineage_refuses_what_the_caller_cannot_read(stack):
    own, other = lineage_catalog(stack)
    result = call(stack, stack.token, "get_table_lineage", {"database": other, "namespace": ["raw"], "table": "weather"})
    assert result.is_error and "not available" in text(result)
    result = call(stack, stack.token, "get_table_lineage", {"database": own, "namespace": ["gold"], "table": "missing"})
    assert result.is_error and "not available with your permissions" in text(result)
    for depth in (0, 11):
        result = call(stack, stack.token, "get_table_lineage", {
            "database": own, "namespace": ["gold"], "table": "daily_gas_weather", "depth": depth})
        assert result.is_error
    result = call(stack, stack.token, "get_table_lineage", {
        "database": own, "namespace": ["gold"], "table": "daily_gas_weather", "direction": "sideways"})
    assert result.is_error


EVENTS_MODEL = {
    "name": "Events", "description": "Events. One row in EVENTS per event, identified by id.",
    "ai_context": {"instructions": "Time: UTC.\nGrain: one row per event.\nMissing values: none.\n"
                                   "Owner: Analytics. Refresh: hourly.\nClassification: internal."},
    "datasets": [{
        "name": "EVENTS", "source": "analytics.events", "description": "An event.", "primary_key": ["id"],
        "fields": [
            {"name": "id", "description": "Event id.", "expression": {"sql": "id"}},
            {"name": "event", "description": "Event kind.", "dimension": {"is_time": False},
             "expression": {"sql": "event"}},
        ],
        "metrics": [{"name": "kinds", "description": "Distinct event kinds. Unit: count.",
                     "expression": {"sql": "count(DISTINCT event)"}}],
    }],
    "metrics": [{"name": "events", "description": "Number of events. Unit: count.",
                 "expression": {"sql": "count(*)"}}],
}


@pytest.fixture
def stored_models(stack):
    """A catalog that keeps semantic models: create, versioned replace and delete, as Polaris does."""
    store, writes = {}, []

    def wire(request):
        assert request.headers["Authorization"] == "Bearer " + stack.expected["token"]
        path = request.url.path
        if path.endswith("/tables/events"):
            return httpx.Response(200, json={"metadata": TABLE_METADATA, "config": {}})
        if "/semantic-models" not in path:
            return httpx.Response(404)
        name = path.rsplit("/", 1)[1] if not path.endswith("/semantic-models") else None
        body = json.loads(request.content) if request.content else None
        if request.method != "GET":
            writes.append((request.method, name, body))
        if request.method == "POST":
            store[body["name"]] = {"document": body["document"], "entity-version": 1}
            return httpx.Response(200, json=store[body["name"]])
        if name not in store:
            return httpx.Response(404)
        if request.method == "PUT":
            if body["entity-version"] != store[name]["entity-version"]:
                return httpx.Response(409)
            store[name] = {"document": body["document"], "entity-version": store[name]["entity-version"] + 1}
        if request.method == "DELETE":
            del store[name]
            return httpx.Response(204)
        return httpx.Response(200, json=store[name])

    stack.directory.http = httpx.Client(transport=httpx.MockTransport(wire))
    return store, writes


def test_semantic_models_are_published_queried_and_deleted_as_the_caller(stack, stored_models, monkeypatch):
    store, writes = stored_models
    where = {"database": stack.databases[0], "namespace": ["analytics"], "model": "events"}
    result = call(stack, stack.token, "publish_semantic_model", {**where, "definition": EVENTS_MODEL})
    assert not result.is_error, text(result)
    assert result.structured_content == {"action": "created", "model": "events", "namespace": ["analytics"],
                                         "entityVersion": 1, "warnings": []}
    # The model is named by `model` and its document is `definition`; the earlier parameter names are refused.
    old = {"database": where["database"], "namespace": ["analytics"], "name": "events", "model": EVENTS_MODEL}
    assert call(stack, stack.token, "publish_semantic_model", old).is_error
    stored = json.loads(store["events"]["document"]["semantic_model"])
    assert stored == {"version": "0.3.0.dev0", **EVENTS_MODEL} and store["events"]["document"]["version"] == "0.3.0.dev0"
    # A document in the earlier shape, with a semantic_model list, is refused.
    result = call(stack, stack.token, "publish_semantic_model",
                  {**where, "definition": {"version": "0.2.0", "semantic_model": [EVENTS_MODEL]}})
    assert result.is_error and "no semantic_model list" in text(result)
    # Replacing needs the version that was read, so a teammate's change is never overwritten unseen.
    result = call(stack, stack.token, "publish_semantic_model", {**where, "definition": EVENTS_MODEL})
    assert result.is_error and "exists at version 1" in text(result)
    result = call(stack, stack.token, "publish_semantic_model",
                  {**where, "definition": EVENTS_MODEL, "expected_version": 1})
    assert result.structured_content["action"] == "updated" and result.structured_content["entityVersion"] == 2
    broken = {**EVENTS_MODEL, "description": "", "metrics": [{"name": "x", "description": "X. Unit: count.",
                                                              "expression": "count(*)"}],
              "datasets": [{**EVENTS_MODEL["datasets"][0], "fields": [
                  {"name": "id", "dimension": True, "expression": "id"}]}]}
    result = call(stack, stack.token, "publish_semantic_model", {**where, "definition": broken, "expected_version": 2})
    assert result.is_error and "no description" in text(result) and '"is_time"' in text(result)
    assert [w[0] for w in writes] == ["POST", "PUT"]

    described = call(stack, stack.token, "describe_semantic_model", {
        "database": where["database"], "namespace": ["analytics"], "model": "events"}).structured_content
    assert described["queryable"]["metrics"] == {"events": "EVENTS", "EVENTS.kinds": "EVENTS"}
    assert described["queryable"]["dimensions"] == {"EVENTS": ["EVENTS.event"]}

    run = Mock(return_value={"columns": [{"name": "event", "type": "VARCHAR"}, {"name": "events", "type": "BIGINT"}],
                             "rows": [["door", 7]], "truncated": False,
                             "snapshots": {"EVENTS": {"id": 1, "committedAt": 1790000000000}}})
    monkeypatch.setattr("user_portal.mcp_server.run_preview", run)
    question = {"database": where["database"], "namespace": ["analytics"], "model": "events", "metrics": ["events"],
                "dimensions": [{"field": "EVENTS.event"}], "filters": [{"field": "EVENTS.event", "op": "!=", "value": "test"}]}
    result = call(stack, stack.token, "query_semantic_model", question)
    assert not result.is_error, text(result)
    answer = result.structured_content
    assert answer["rows"] == [["door", 7]] and answer["dataAsOf"].startswith("2026-")
    assert answer["metrics"][0]["name"] == "events" and "count(*)" in answer["sql"].lower()
    job, module = run.call_args.args[0], run.call_args.args[1]
    assert module == "user_portal.semantic.worker"
    assert job["token"] == stack.token and job["params"] == ["test"] and "'test'" not in job["sql"]
    assert job["bindings"] == [{"view": "EVENTS", "namespace": ["analytics"], "table": "events"}]
    assert stack.token not in text(result)
    result = call(stack, stack.token, "query_semantic_model", {**question, "metrics": ["events", "EVENTS.kinds"]})
    assert not result.is_error, text(result)
    assert "COUNT(DISTINCT" in run.call_args.args[0]["sql"] and result.structured_content["metrics"][1]["name"] == "EVENTS.kinds"
    result = call(stack, stack.token, "query_semantic_model", {**question, "metrics": ["revenue"]})
    assert result.is_error and "no metric 'revenue'" in text(result) and "events" in text(result)

    result = call(stack, stack.token, "delete_semantic_model", {**where, "confirm_name": "event"})
    assert result.is_error and "events" in store
    # The name is typed twice on purpose: once to address the model, once to confirm.
    assert call(stack, stack.token, "delete_semantic_model", where).is_error and "events" in store
    result = call(stack, stack.token, "delete_semantic_model", {**where, "confirm_name": "events"})
    assert result.structured_content == {"deleted": True, "model": "events", "namespace": ["analytics"]}
    assert "events" not in store


def test_describe_summarises_and_narrows_a_model(stack, stored_models):
    where = {"database": stack.databases[0], "namespace": ["analytics"]}
    call(stack, stack.token, "publish_semantic_model", {**where, "model": "events", "definition": EVENTS_MODEL})
    summary = call(stack, stack.token, "describe_semantic_model", {**where, "model": "events"}).structured_content
    metric = summary["model"]["metrics"][0]
    assert metric == {"name": "events", "dataset": "EVENTS", "unit": "count", "expression": "count(*)",
                      "synonyms": [], "summary": "Number of events."}
    assert summary["model"]["metrics"][1]["name"] == "EVENTS.kinds"
    field = summary["model"]["datasets"][0]["fields"][1]
    assert field == {"name": "event", "datatype": "", "dimension": True, "timeDimension": False, "summary": "Event kind."}
    # search keeps matching fields and metrics and says how many of each it kept.
    found = call(stack, stack.token, "describe_semantic_model", {**where, "model": "events", "search": "KIND"})
    found = found.structured_content
    assert [f["name"] for f in found["model"]["datasets"][0]["fields"]] == ["event"]
    assert [m["name"] for m in found["model"]["metrics"]] == ["EVENTS.kinds"]
    assert found["matched"] == {"fields": {"shown": 1, "of": 2}, "metrics": {"shown": 1, "of": 2}}
    other = call(stack, stack.token, "describe_semantic_model", {**where, "model": "events", "dataset": "OTHER"})
    other = other.structured_content
    assert other["model"]["datasets"] == [] and other["model"]["metrics"] == []
    assert other["queryable"]["dimensions"] == {} and other["matched"]["metrics"] == {"shown": 0, "of": 0}


def test_dimension_values_help_pick_exact_filter_values(stack, stored_models, monkeypatch):
    where = {"database": stack.databases[0], "namespace": ["analytics"]}
    call(stack, stack.token, "publish_semantic_model", {**where, "model": "events", "definition": EVENTS_MODEL})
    run = Mock(return_value={"columns": [], "rows": [["door", 7], ["Doorbell", 2]], "truncated": True,
                             "snapshots": {"EVENTS": {"id": 1, "committedAt": 1790000000000}}})
    monkeypatch.setattr("user_portal.mcp_server.run_preview", run)
    lookup = {**where, "model": "events", "field": "EVENTS.event", "search": "DOOR", "limit": 2}
    result = call(stack, stack.token, "list_dimension_values", lookup)
    assert not result.is_error, text(result)
    answer = result.structured_content
    assert answer["values"] == [{"value": "door", "rows": 7}, {"value": "Doorbell", "rows": 2}]
    assert answer["truncated"] and answer["dataAsOf"].startswith("2026-")
    job, module = run.call_args.args[0], run.call_args.args[1]
    assert module == "user_portal.semantic.worker" and job["params"] == ["DOOR"] and job["limit"] == 2
    assert "DOOR" not in job["sql"] and job["bindings"] == [{"view": "EVENTS", "namespace": ["analytics"],
                                                            "table": "events"}]
    refused = [({"field": "EVENTS.id"}, "no dimension 'id'"), ({"limit": 201}, "limit"),
               ({"field": "EVENTS.event; DROP"}, "field")]
    for change, message in refused:
        result = call(stack, stack.token, "list_dimension_values", {**lookup, **change})
        assert result.is_error and message in text(result), text(result)


def test_publish_checks_fields_against_the_table_columns(stack, stored_models):
    where = {"database": stack.databases[0], "namespace": ["analytics"], "model": "events"}
    dataset = EVENTS_MODEL["datasets"][0]
    typo = {**EVENTS_MODEL, "datasets": [{**dataset, "fields": [*dataset["fields"], {
        "name": "kind", "description": "A misspelt column.",
        "expression": {"sql": "kind"}}]}]}
    result = call(stack, stack.token, "publish_semantic_model", {**where, "definition": typo})
    assert result.is_error and "EVENTS.kind is not a column of the table" in text(result)
    # Polaris resolves every source when it stores a model, so a table that does not exist yet is refused.
    missing = {**typo, "datasets": [{**typo["datasets"][0], "source": "analytics.later"}]}
    result = call(stack, stack.token, "publish_semantic_model", {**where, "definition": missing})
    assert result.is_error and "There is no table analytics.later" in text(result)


# A fact table with four dimension tables: five datasets, all in one database, as every model's are.
STAR_TABLES = ["events", "dim1", "dim2", "dim3", "dim4"]
STAR_MODEL = {
    "version": "0.3.0.dev0", "name": "star", "description": "Star.",
    "datasets": [{"name": t.upper(), "source": f"analytics.{t}", "primary_key": ["id"], "fields": [
        {"name": n, "expression": {"sql": n}, "dimension": {"is_time": False}} for n in ("id", "event")]}
        for t in STAR_TABLES],
    # DIM4 is only reachable through DIM3.
    "relationships": [{"name": f"{a}_{b}", "from": a.upper(), "to": b.upper(), "from_columns": ["id"],
                       "to_columns": ["id"]}
                      for a, b in [("events", "dim1"), ("events", "dim2"), ("events", "dim3"), ("dim3", "dim4")]],
    "metrics": [{"name": "total", "expression": {"sql": "count(EVENTS.id)"}}],
}
STAR_QUERY = {"model": "star", "metrics": ["total"], "dimensions": [{"field": "DIM1.event"}]}
AFTER_A_WORKER = [("preview_rows", {"table": "events"}), ("query_semantic_model", STAR_QUERY),
                  ("list_dimension_values", {"model": "star", "field": "DIM1.event"})]


@pytest.fixture
def star(stack, monkeypatch):
    """Serves STAR_MODEL. `log` lists each read of the caller's profile, catalog request and worker run, in
    order; `during` runs while the worker does; `broken` gives a table's requests an error status."""
    log, during, broken = [], [], {}

    def wire(request):
        log.append(name := request.url.path.rsplit("/", 1)[1])
        if name in broken:
            return httpx.Response(broken[name])
        if name in STAR_TABLES:
            return httpx.Response(200, json={"metadata": TABLE_METADATA, "config": {}})
        if name == "star":
            return httpx.Response(200, json={"document": {"semantic_model": json.dumps(STAR_MODEL)}, "entity-version": 1})
        return httpx.Response(200, json={"namespaces": [], "identifiers": []})

    def run(*args):
        log.append("worker")
        for change in during:
            change()
        return {"columns": [], "rows": [["door", 7]], "truncated": False, "snapshots": {}}

    profile = stack.directory.profile

    def counted(session):
        log.append("profile")
        return profile(session)

    monkeypatch.setattr(stack.directory, "profile", counted)
    monkeypatch.setattr("user_portal.mcp_server.run_preview", run)
    stack.directory.http = httpx.Client(transport=httpx.MockTransport(wire))
    return SimpleNamespace(log=log, during=during, broken=broken)


def share_star(stack, tables=STAR_TABLES):
    """Share the model and `tables` of the other team's database with alice's team."""
    from test.test_shares import CREATOR, share_input

    objects = [{"kind": "semantic-model", "namespace": ["analytics"], "name": "star"},
               *({"kind": "table", "namespace": ["analytics"], "name": t} for t in tables)]
    database = stack.databases[1]
    share = stack.provider.create_share(share_input(database, objects=objects, recipientTeam=stack.teams[0]), CREATOR)
    return database, share["share"]["id"]


@pytest.mark.parametrize("received", [False, True])
@pytest.mark.parametrize(("tool", "arguments"), [
    ("list_namespaces", {}), ("list_tables", {}), ("list_semantic_models", {}),
    ("describe_table", {"table": "events"}), ("describe_semantic_model", {"model": "star"}), *AFTER_A_WORKER,
])
def test_a_tool_reads_the_profile_once_and_again_after_a_worker(stack, star, tool, arguments, received):
    database = share_star(stack)[0] if received else stack.databases[0]
    for _ in range(2):  # Every call reads access itself; nothing is kept from the call before.
        star.log.clear()
        result = call(stack, stack.token, tool, {"database": database, "namespace": ["analytics"], **arguments})
        assert not result.is_error, text(result)
        before, _, after = " ".join(star.log).partition("worker")
        assert before.split()[0] == "profile" and before.split().count("profile") == 1
        # The second read comes first after the worker, before anything else is asked or returned.
        assert after.split()[:1] == (["profile"] if "worker" in star.log else [])
        assert after.split().count("profile") == ("worker" in star.log)


def test_publishing_a_model_reads_the_profile_once_for_all_its_tables(stack, star):
    # The checks before a write read access again, once instead of once per dataset.
    result = call(stack, stack.token, "publish_semantic_model", {
        "database": stack.databases[0], "namespace": ["analytics"], "model": "star", "definition": STAR_MODEL})
    assert result.is_error and "not valid" in text(result)
    assert star.log == ["profile", "profile", *STAR_TABLES]


@pytest.mark.parametrize(("tool", "arguments"), AFTER_A_WORKER)
@pytest.mark.parametrize("change", ["share revoked", "removed from the team", "identity unlinked", "outage"])
def test_access_lost_while_a_worker_runs_discards_its_result(stack, star, monkeypatch, tool, arguments, change):
    database, share = share_star(stack)
    other = stack.provider.save_team(TeamInput(name="elsewhere"))["id"]

    def outage(*args, **kwargs):
        raise ServiceError(503, "The data provider is unavailable.")

    star.during.append({
        "share revoked": lambda: stack.provider.delete_share(share),
        "removed from the team": lambda: stack.provider.update_memberships(stack.account["id"], {other: "reader"}),
        "identity unlinked": lambda: stack.principal["properties"].update({"portal.oidc-subject": "someone-else"}),
        "outage": lambda: monkeypatch.setattr(stack.provider, "list_databases", outage),
    }[change])
    result = call(stack, stack.token, tool, {"database": database, "namespace": ["analytics"], **arguments})
    assert "worker" in star.log and result.is_error and "door" not in text(result)
    # The refusal comes from the access check itself, not from a later catalog request.
    assert star.log[-2:] == ["worker", "profile"]


def test_a_received_model_reads_only_the_tables_its_share_names(stack, star):
    database, _ = share_star(stack, ["events", "dim1"])
    where = {"database": database, "namespace": ["analytics"]}
    assert not call(stack, stack.token, "query_semantic_model", {**where, **STAR_QUERY}).is_error
    assert not {"dim2", "dim3", "dim4"} & set(star.log), "a table outside the share is never asked for"
    star.log.clear()
    refused = call(stack, stack.token, "query_semantic_model", {
        **where, **STAR_QUERY, "dimensions": [{"field": "DIM2.event"}]})
    assert refused.is_error and "analytics.dim2" in text(refused) and "worker" not in star.log


def test_a_governed_query_reads_every_table_it_binds_and_no_other(stack, star):
    where = {"database": stack.databases[0], "namespace": ["analytics"], **STAR_QUERY}
    for field, tables in [("DIM1.event", ["dim1", "events"]), ("dim1.event", ["dim1", "events"]),
                          # No field names DIM3, but the join to DIM4 passes through it.
                          ("DIM4.event", ["dim4", "events", "dim3"])]:
        star.log.clear()
        result = call(stack, stack.token, "query_semantic_model", {**where, "dimensions": [{"field": field}]})
        assert not result.is_error, text(result)
        assert star.log[:star.log.index("worker")] == ["profile", "star", *tables]
    star.log.clear()
    result = call(stack, stack.token, "query_semantic_model", {
        **where, "dimensions": [], "filters": [{"field": "DIM2.id", "op": ">", "value": 1}]})
    assert not result.is_error and star.log[2:4] == ["dim2", "events"] and "BIGINT" in result.structured_content["sql"]


@pytest.mark.parametrize("status", [403, 404])
@pytest.mark.parametrize("table", ["dim4", "events", "dim3"])  # selected, counted, and only joined through
def test_a_query_that_binds_an_unreadable_table_never_starts(stack, star, table, status):
    star.broken[table] = status
    where = {"database": stack.databases[0], "namespace": ["analytics"], **STAR_QUERY}
    result = call(stack, stack.token, "query_semantic_model", {**where, "dimensions": [{"field": "DIM4.event"}]})
    assert result.is_error and f"analytics.{table}." in text(result) and "worker" not in star.log


def test_an_outage_of_a_table_fails_only_the_queries_that_bind_it(stack, star):
    where = {"database": stack.databases[0], "namespace": ["analytics"], **STAR_QUERY}
    star.broken["dim3"] = 503
    assert not call(stack, stack.token, "query_semantic_model", where).is_error
    star.log.clear()
    result = call(stack, stack.token, "query_semantic_model", {**where, "dimensions": [{"field": "DIM4.event"}]})
    assert result.is_error and "temporarily unavailable" in text(result) and "worker" not in star.log
    # A mistake in the query is reported before a table it would only join through.
    result = call(stack, stack.token, "query_semantic_model", {
        **where, "dimensions": [{"field": "DIM4.event", "grain": "day"}]})
    assert result.is_error and "no day grain" in text(result)


@pytest.mark.parametrize("table", ["dim4", "events", "dim3"])
@pytest.mark.parametrize("change", ["no longer shared", "no longer granted"])
def test_a_table_lost_while_a_query_runs_discards_its_result(stack, star, table, change):
    database, share = share_star(stack)
    rest = ShareUpdate.model_validate({"objects": [
        {"kind": "semantic-model", "namespace": ["analytics"], "name": "star"},
        *({"kind": "table", "namespace": ["analytics"], "name": t} for t in STAR_TABLES if t != table)]})
    star.during.append({"no longer shared": lambda: stack.provider.update_share(share, rest),
                        "no longer granted": lambda: star.broken.update({table: 403})}[change])
    result = call(stack, stack.token, "query_semantic_model", {
        "database": database, "namespace": ["analytics"], **STAR_QUERY, "dimensions": [{"field": "DIM4.event"}]})
    assert "worker" in star.log and result.is_error and "door" not in text(result)


def test_owned_and_received_databases_combine_over_all_teams_of_the_caller(stack, star):
    third = stack.provider.save_team(TeamInput(name="team-2"))["id"]
    stack.provider.update_memberships(stack.account["id"], {stack.teams[0]: "reader", third: "reader"})
    database, share = share_star(stack)
    for db in (stack.databases[0], database):
        result = call(stack, stack.token, "query_semantic_model", {"database": db, "namespace": ["analytics"], **STAR_QUERY})
        assert not result.is_error, text(result)
    # A member of the owning team keeps the database when the share between their own teams ends.
    stack.provider.update_memberships(stack.account["id"], {t: "reader" for t in (*stack.teams, third)})
    star.during.append(lambda: stack.provider.delete_share(share))
    result = call(stack, stack.token, "query_semantic_model", {
        "database": database, "namespace": ["analytics"], **STAR_QUERY})
    assert not result.is_error, text(result)


def test_a_profile_answers_only_for_its_own_user_and_team(stack):
    profile = stack.directory.profile
    own, other = stack.databases
    share_star(stack)
    until = time.monotonic() + 60
    alice = UserSession("a", stack.account["id"], "alice", "", "", stack.token, until, until, stack.teams[0])
    bob = stack.provider.create_user(UserInput(name="bob", memberships=members(stack.teams)))["user"]
    with pytest.raises(ValueError, match="another user"):
        stack.directory.database(alice, own, profile(replace(alice, user_id=bob["id"])))
    # After a team switch the earlier team's profile refuses what only that team received.
    before = profile(alice)
    assert stack.directory.database(alice, other, before)["shared"]
    with pytest.raises(ServiceError, match="active team"):
        stack.directory.database(replace(alice, team="team-elsewhere"), other, before)


def test_query_slots_wait_briefly_before_reporting_busy(stack, monkeypatch):
    monkeypatch.setenv("USER_QUERY_SLOTS", "1")
    monkeypatch.setenv("USER_QUERY_WAIT_SECONDS", "0.3")
    arguments = {"database": stack.databases[0], "namespace": ["analytics"], "table": "events"}

    def both(seconds):
        """Two previews at once, while the preview in a slot takes `seconds`."""
        def run(prepared):
            time.sleep(seconds)
            return {"columns": [{"name": "id", "type": "INTEGER"}], "rows": [["1"]], "snapshotId": SNAPSHOT, "limit": 3}

        async def calls():
            access = await KeycloakVerifier(stack.oidc, "iceberg-user-mcp").verify_token(stack.token)
            auth_context_var.set(AuthenticatedUser(access))
            async with Client(app.state.mcp) as client:
                return await asyncio.gather(*(client.call_tool("preview_rows", arguments) for _ in range(2)))

        monkeypatch.setattr("user_portal.mcp_server.run_preview", run)
        # A fresh app per event loop, as the portal has one loop for its whole life.
        app = create_app(stack.directory, oidc=stack.oidc)
        return asyncio.run(calls())

    # The second call waits for the first one's slot when it frees up in time.
    assert not any(r.is_error for r in both(0.05))
    # It reports busy when the slot stays taken for longer than the wait.
    results = both(1.0)
    assert [r.is_error for r in results].count(True) == 1
    assert "Preview slots are busy" in text(next(r for r in results if r.is_error))


def test_tools_refuse_other_teams_invalid_input_and_unlinked_identity(stack, monkeypatch):
    database = stack.databases[0]
    denied = [
        ("list_tables", {"database": stack.databases[1], "namespace": ["analytics"]}, "not available to you"),
        ("list_tables", {"database": "db-" + "f" * 32, "namespace": ["analytics"]}, "not available to you"),
        ("list_tables", {"database": database, "namespace": []}, "Select a namespace"),
        ("list_tables", {"database": database, "namespace": [".."]}, "Invalid namespace"),
        ("describe_table", {"database": database, "namespace": ["analytics"], "table": "a\x1fb"}, "Invalid namespace"),
        ("preview_rows", {"database": database, "namespace": ["analytics"], "table": "events", "limit": 101}, "limit"),
        ("preview_rows", {"database": database, "namespace": ["analytics"], "table": "events", "snapshot_id": "1; DROP"}, "snapshot_id"),
        ("list_namespaces", {"database": "data_0"}, "database"),
    ]
    run = Mock(side_effect=AssertionError("must not run"))
    monkeypatch.setattr("user_portal.mcp_server.run_preview", run)
    for name, arguments, message in denied:
        result = call(stack, stack.token, name, arguments)
        assert result.is_error and message in text(result), (name, text(result))
    before = len(stack.calls)
    monkeypatch.setattr(stack.provider, "request", Mock(side_effect=AssertionError("no catalog call")))
    assert len(stack.calls) == before
    stack.principal["properties"]["portal.oidc-subject"] = "different-subject"
    result = call(stack, stack.token, "list_databases", {})
    assert result.is_error and "no longer linked" in text(result)
    stack.principal["properties"]["portal.oidc-subject"] = "subject-123"
    stack.principal["properties"]["portal.memberships"] = "{}"
    result = call(stack, stack.token, "list_databases", {})
    assert result.is_error and "teams" in text(result)


def test_database_management_tools_follow_current_team_role(stack):
    team, other = stack.teams
    refused = call(stack, stack.token, "create_database", {"team": team, "name": "new_data"})
    assert refused.is_error and "Only team administrators" in text(refused)
    stack.provider.update_memberships(stack.account["id"], {team: "writer"})
    refused = call(stack, stack.token, "rename_database", {"database": stack.databases[0], "name": "renamed"})
    assert refused.is_error and "Only team administrators" in text(refused)
    stack.provider.update_memberships(stack.account["id"], {team: "admin"})
    refused = call(stack, stack.token, "create_database", {"team": other, "name": "new_data"})
    assert refused.is_error and "Only team administrators" in text(refused)
    created = call(stack, stack.token, "create_database", {
        "team": team, "name": "new_data", "environment": "production", "description": "MCP database",
    })
    assert not created.is_error, text(created)
    db = created.structured_content
    assert (db["team"], db["environment"]) == (team, "production")
    renamed = call(stack, stack.token, "rename_database", {"database": db["id"], "name": "renamed_data"})
    assert not renamed.is_error, text(renamed)
    assert renamed.structured_content["id"] == db["id"] and renamed.structured_content["bucket"] == db["bucket"]
    refused = call(stack, stack.token, "delete_database", {"database": db["id"], "confirm_name": "new_data"})
    assert refused.is_error and "exactly" in text(refused)
    stack.provider.update_memberships(stack.account["id"], {team: "reader"})
    refused = call(stack, stack.token, "delete_database", {"database": db["id"], "confirm_name": "renamed_data"})
    assert refused.is_error and "Only team administrators" in text(refused)
    stack.provider.update_memberships(stack.account["id"], {team: "admin"})
    marker = f"/catalogs/{db['id']}/catalog-roles/catalog_admin/grants"
    stack.provider.fail = lambda path, method, body: path == marker and method == "PUT"
    interrupted = call(stack, stack.token, "delete_database", {"database": db["id"], "confirm_name": "renamed_data"})
    assert interrupted.is_error
    listing = call(stack, stack.token, "list_databases", {}).structured_content["databases"]
    assert next(d for d in listing if d["id"] == db["id"])["status"] == "deleting"
    stack.provider.fail = None
    deleted = call(stack, stack.token, "delete_database", {"database": db["id"], "confirm_name": "renamed_data"})
    assert not deleted.is_error, text(deleted)
    assert deleted.structured_content["deleted"] and db["id"] not in {d["id"] for d in stack.provider.list_databases()}


def test_delete_refuses_a_rename_after_confirmation(stack, monkeypatch):
    team = stack.teams[0]
    stack.provider.update_memberships(stack.account["id"], {team: "admin"})
    database = stack.databases[0]
    authorize = UserDirectory.manage_database

    def renamed_meanwhile(self, session, id, **kwargs):
        record = authorize(self, session, id, **kwargs)
        # The administration portal has its own lock and may rename in between.
        stack.provider.rename_database(id, "renamed_data")
        return record

    monkeypatch.setattr(UserDirectory, "manage_database", renamed_meanwhile)
    refused = call(stack, stack.token, "delete_database", {"database": database, "confirm_name": "data_0"})
    assert refused.is_error and "renamed" in text(refused)
    catalog = stack.provider.resources["catalogs"][database]["properties"]
    assert catalog["portal.name"] == "renamed_data" and "portal.deleting" not in catalog


def test_shared_databases_are_listed_and_read_only(stack):
    from test.test_shares import CREATOR, share_input

    team, owner = stack.teams
    database = stack.databases[1]
    events = {"kind": "table", "namespace": ["analytics"], "name": "events"}
    stack.provider.create_share(share_input(database, objects=[events], recipientTeam=team), CREATOR)
    listing = call(stack, stack.token, "list_databases", {}).structured_content
    assert [d["id"] for d in listing["databases"]] == stack.databases[:1]
    shared = listing["sharedDatabases"]
    assert [(d["id"], d["team"], d["sharedWithTeam"], d["ownerTeamName"]) for d in shared] == [
        (database, owner, team, "team-1")
    ]
    assert shared[0]["readOnly"] and shared[0]["shared"]
    result = call(stack, stack.token, "list_namespaces", {"database": database})
    assert not result.is_error, text(result)
    assert result.structured_content["namespaces"] == [["analytics"]]
    result = call(stack, stack.token, "list_tables", {"database": database, "namespace": ["analytics"]})
    assert result.structured_content["tables"] == [{"name": "events", "namespace": ["analytics"]}]
    assert result.structured_content["views"] == []
    result = call(stack, stack.token, "describe_table", {"database": database, "namespace": ["analytics"], "table": "events"})
    assert not result.is_error, text(result)
    result = call(stack, stack.token, "describe_view", {"database": database, "namespace": ["analytics"], "view": "report"})
    assert result.is_error and "not shared" in text(result)
    for name, arguments in [
        ("rename_database", {"database": database, "name": "renamed"}),
        ("delete_database", {"database": database, "confirm_name": "data_1"}),
    ]:
        refused = call(stack, stack.token, name, arguments)
        assert refused.is_error and "read-only" in text(refused), (name, text(refused))
    assert database in stack.provider.resources["catalogs"]


def test_renamed_shared_object_stays_visible_under_its_new_name(stack):
    from test.test_shares import CREATOR, share_input

    team, database = stack.teams[0], stack.databases[1]
    events = {"kind": "table", "namespace": ["analytics"], "name": "events"}
    share = stack.provider.create_share(share_input(database, objects=[events], recipientTeam=team), CREATOR)
    # Polaris keeps the grant on the renamed entity, so the recipient can still read it.
    stack.provider.catalog_roles[database][share["share"]["id"]][0]["tableName"] = "events_v2"
    result = call(stack, stack.token, "list_tables", {"database": database, "namespace": ["analytics"]})
    assert not result.is_error, text(result)
    assert result.structured_content["tables"] == [{"name": "events_v2", "namespace": ["analytics"]}]


def test_share_tools_manage_the_whole_lifecycle_for_administrators(stack):
    team, other = stack.teams
    database = stack.databases[0]
    model = {"kind": "semantic-model", "namespace": ["analytics"], "name": "revenue"}
    sessions = {"kind": "table", "namespace": ["analytics"], "name": "sessions"}
    arguments = {"database": database, "name": "partner", "objects": [sessions, model], "recipient_team": other}
    refused = call(stack, stack.token, "create_share", arguments)
    assert refused.is_error and "Only team administrators" in text(refused)
    stack.provider.update_memberships(stack.account["id"], {team: "admin"})
    teams = call(stack, stack.token, "list_share_teams", {"database": database}).structured_content["teams"]
    assert [t["id"] for t in teams] == [other]
    created = call(stack, stack.token, "create_share", arguments)
    assert not created.is_error, text(created)
    result = created.structured_content
    # Selecting a model selects the tables it reads, as in the portal.
    assert result["addedTables"] == [{"kind": "table", "namespace": ["analytics"], "name": "events"}]
    assert {o["name"] for o in result["share"]["objects"]} == {"events", "sessions", "revenue"}
    secret = result["credentials"]["clientSecret"]
    id = result["share"]["id"]
    listed = call(stack, stack.token, "list_shares", {"database": database})
    assert [s["id"] for s in listed.structured_content["shares"]] == [id] and secret not in text(listed)
    assert any(o["kind"] == "semantic-model" for o in listed.structured_content["shares"][0]["objects"])
    updated = call(stack, stack.token, "update_share", {
        "database": database, "share": id, "objects": [sessions, model], "include_model_tables": False,
        "description": "Revenue model",
    })
    assert not updated.is_error, text(updated)
    # objects replaces the selection: the table that create_share added is no longer shared.
    assert {o["name"] for o in updated.structured_content["share"]["objects"]} == {"sessions", "revenue"}
    assert updated.structured_content["warnings"] == ["revenue reads analytics.events, which is not selected."]
    assert updated.structured_content["share"]["description"] == "Revenue model"
    assert call(stack, stack.token, "update_share", {"database": database, "share": id}).is_error
    elsewhere = call(stack, stack.token, "rotate_share_credential", {"database": stack.databases[1], "share": id})
    assert elsewhere.is_error and "not available to you" in text(elsewhere)
    rotated = call(stack, stack.token, "rotate_share_credential", {"database": database, "share": id})
    assert not rotated.is_error, text(rotated)
    assert rotated.structured_content["credentials"]["clientSecret"] != secret
    refused = call(stack, stack.token, "delete_share", {"database": database, "share": id, "confirm_name": "other"})
    assert refused.is_error and "exactly" in text(refused)
    assert call(stack, stack.token, "delete_share", {"database": database, "share": id}).is_error
    deleted = call(stack, stack.token, "delete_share", {"database": database, "share": id, "confirm_name": "partner"})
    assert not deleted.is_error, text(deleted)
    assert deleted.structured_content == {"deleted": True, "share": id, "name": "partner"}
    assert call(stack, stack.token, "list_shares", {"database": database}).structured_content["shares"] == []


def test_received_shares_cover_every_team_and_owners_alone_manage_them(stack):
    from test.test_shares import CREATOR, share_input

    team, owner = stack.teams
    database = stack.databases[1]
    model = {"kind": "semantic-model", "namespace": ["analytics"], "name": "revenue"}
    events = {"kind": "table", "namespace": ["analytics"], "name": "events"}
    share = stack.provider.create_share(
        share_input(database, objects=[events, model], recipientTeam=team), CREATOR
    )["share"]
    received = call(stack, stack.token, "list_received_shares", {})
    assert not received.is_error, text(received)
    [found] = received.structured_content["shares"]
    assert (found["id"], found["recipientTeam"], found["ownerTeam"]) == (share["id"], team, owner)
    assert model in [{k: o[k] for k in ("kind", "namespace", "name")} for o in found["objects"]]
    assert "clientId" not in found
    for name, arguments in [
        ("list_shares", {"database": database}),
        ("delete_share", {"database": database, "share": share["id"], "confirm_name": share["name"]}),
    ]:
        refused = call(stack, stack.token, name, arguments)
        assert refused.is_error and "read-only" in text(refused), (name, text(refused))


def test_streamable_http_round_trip_authenticates_each_request(stack):
    async def run():
        async with stack.app.router.lifespan_context(stack.app):
            transport = httpx2.ASGITransport(app=stack.app)
            headers = {"Authorization": "Bearer " + stack.token}
            async with (
                httpx2.AsyncClient(transport=transport, base_url=ORIGIN, headers=headers) as http,
                Client(streamable_http_client(ORIGIN + "/mcp", http_client=http)) as client,
            ):
                tools = await client.list_tools()
                return tools, await client.call_tool("list_databases", {})

    tools, result = asyncio.run(run())
    tools = getattr(tools, "tools", tools)
    assert sorted(t.name for t in tools) == sorted(
        ["list_databases", "list_namespaces", "list_tables", "describe_table", "describe_view", "get_table_lineage",
         "preview_rows", "list_semantic_models", "describe_semantic_model", "query_semantic_model", "list_dimension_values",
         "publish_semantic_model",
         "delete_semantic_model", "create_database", "rename_database", "delete_database",
         "list_share_teams", "list_shares", "list_received_shares", "create_share", "update_share",
         "rotate_share_credential", "delete_share",
         "query_sql", "execute_sql", "list_saved_queries", "get_saved_query", "create_saved_query",
         "delete_saved_query"]
    )
    # Hints as (readOnly, destructive, idempotent); openWorld is false for every tool.
    reads = {
        "list_databases", "list_namespaces", "list_tables", "describe_table", "describe_view", "get_table_lineage",
        "preview_rows", "list_semantic_models", "describe_semantic_model", "query_semantic_model",
        "list_dimension_values", "list_share_teams", "list_shares", "list_received_shares",
        "query_sql", "list_saved_queries", "get_saved_query",
    }
    expected = {
        **dict.fromkeys(reads, (True, False, True)),
        **dict.fromkeys(("create_database", "create_share", "create_saved_query"), (False, False, False)),
        "rename_database": (False, False, True),
        # Replaces the selection of objects, so it can withdraw access; a repeat changes nothing further.
        "update_share": (False, True, True),
        # Replaces the stored model; a repeat with the same version is refused.
        "publish_semantic_model": (False, True, False),
        **dict.fromkeys(
            ("delete_database", "rotate_share_credential", "delete_share", "delete_semantic_model",
             "execute_sql", "delete_saved_query"),
            (False, True, False),
        ),
    }
    hints = {t.name: (t.annotations.read_only_hint, t.annotations.destructive_hint, t.annotations.idempotent_hint)
             for t in tools}
    assert hints == expected
    assert all(t.annotations.open_world_hint is False for t in tools)
    schemas = {t.name: t.input_schema for t in tools}
    assert schemas["publish_semantic_model"]["required"] == ["database", "namespace", "model", "definition"]
    assert set(schemas["publish_semantic_model"]["properties"]) == {
        "database", "namespace", "model", "definition", "expected_version"}
    assert schemas["delete_semantic_model"]["required"] == ["database", "namespace", "model", "confirm_name"]
    assert schemas["delete_share"]["required"] == ["database", "share", "confirm_name"]
    assert not result.is_error, text(result)
    assert [d["id"] for d in result.structured_content["databases"]] == stack.databases[:1]


def test_share_tools_list_a_share_in_the_data_catalog(stack, monkeypatch):
    team = stack.teams[0]
    database = stack.databases[0]
    stack.provider.update_memberships(stack.account["id"], {team: "admin"})
    sessions = {"kind": "table", "namespace": ["analytics"], "name": "sessions"}
    arguments = {"database": database, "name": "catalog", "objects": [sessions], "external": False,
                 "listed": True, "contact": "data@example.test"}
    refused = call(stack, stack.token, "create_share", arguments)
    assert refused.is_error and "data catalog extension" in text(refused)
    monkeypatch.setenv("PLATFORM_EXTENSIONS", "openmetadata=http://localhost:3011")
    monkeypatch.setenv("PLATFORM_LISTING_EXTENSIONS", "openmetadata")
    created = call(stack, stack.token, "create_share", arguments)
    assert not created.is_error, text(created)
    share = created.structured_content["share"]
    assert "credentials" not in created.structured_content
    assert (share["listed"], share["contact"], share["external"]) == (True, "data@example.test", False)
    last = call(stack, stack.token, "update_share", {"database": database, "share": share["id"], "listed": False})
    assert last.is_error and "Revoke it instead" in text(last)
    updated = call(stack, stack.token, "update_share", {"database": database, "share": share["id"], "contact": "ops"})
    assert not updated.is_error and updated.structured_content["share"]["contact"] == "ops"
