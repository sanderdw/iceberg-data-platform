"""The API and MCP surface: who may do what, the shared shapes, and that both sides stay the same."""

import asyncio
import json
import re
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from ml.api import OPERATIONS
from ml.auth import IDLE_SECONDS, BrowserLogin
from ml.bridge_client import in_range
from ml.config import ROOT, contract_range
from ml.errors import MlError
from tests.conftest import DATABASES, TEAM, FakeVerifier, ToolRefused, settings

TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")


def test_whoami_and_environments(stack):
    me = stack.call("GET", "/me").json()
    # Built field by field: nothing else the Bridge says about the caller (such as sharedDatabases) comes along.
    assert set(me) == {"user", "memberships", "databases", "extension", "origin", "environments",
                       "enabledEnvironments", "userPortalUrl", "apps", "limits"}
    assert me["user"] == {"id": "portal-alice" + "0" * 27, "name": "alice"}
    assert me["memberships"] == [{"team": TEAM, "teamName": TEAM[:9], "role": "admin"}]
    assert me["extension"] == "ml" and me["limits"]["maxRows"] == 2_000_000
    assert me["enabledEnvironments"] == [{"team": TEAM, "environments": []}]
    assert me["apps"]["workspace"] == [{"id": "portal", "title": "User portal", "url": "http://localhost:3002"}]
    path = f"/teams/{TEAM}/environments"
    assert stack.call("POST", f"{path}/development", "bob").json()["code"] == "forbidden_role"
    enabled = stack.call("POST", f"{path}/development")
    assert enabled.status_code == 200
    databases = [{"id": DATABASES[("sales", "development")], "name": "sales"},
                 {"id": DATABASES[("raw-data", "development")], "name": "raw-data"}]
    assert enabled.json() == {"team": TEAM, "environment": "development", "enabled": True, "enabledBy": "alice",
                              "databases": databases}
    envs = stack.call("GET", path, "carol").json()
    assert list(envs) == ["environments"] and envs["environments"][0] == enabled.json()
    assert stack.call("GET", "/me").json()["enabledEnvironments"] == [{"team": TEAM, "environments": ["development"]}]
    assert stack.call("GET", path, "dave").json()["code"] == "not_a_member"
    disabled = stack.call("DELETE", f"{path}/development")
    assert disabled.json() == {**enabled.json(), "enabled": False, "enabledBy": None}
    again = stack.call("DELETE", f"{path}/development")
    assert again.status_code == 409 and again.json()["code"] == "environment_not_enabled"


def test_every_error_has_the_same_body(stack, monkeypatch):
    def refused(response, status, code):
        body = response.json()
        assert response.status_code == status and body["code"] == code, response.text
        assert isinstance(body["error"], str) and body["error"] and set(body) <= {"error", "code", "detail"}

    refused(stack.call("GET", "/nothing-here"), 404, "not_found")
    refused(stack.client.get("/nothing/here"), 404, "not_found")
    refused(stack.call("PUT", "/me"), 405, "method_not_allowed")
    refused(stack.call("GET", "/me", "mallory"), 401, "unauthorized")
    refused(stack.call("POST", f"/teams/{TEAM}/environments/test"), 422, "invalid_request")

    async def broken(caller):
        raise RuntimeError("boom")
    monkeypatch.setattr(stack.services, "whoami", broken)
    refused(stack.call("GET", "/me"), 500, "internal_error")
    assert MlError(418, "x").code == "internal_error" and MlError(405, "x").code == "method_not_allowed"


def test_browser_writes_need_the_api_header(stack):
    response = stack.client.post(f"/api/v1/teams/{TEAM}/environments/development")
    assert response.status_code == 403 and response.json()["code"] == "csrf"


def test_tools_return_what_the_api_returns(stack):
    for tool, arguments, path in (("whoami", {}, "/me"),
                                  ("list_environments", {"team": TEAM}, f"/teams/{TEAM}/environments")):
        assert stack.tool(tool, "carol", **arguments) == stack.call("GET", path, "carol").json(), tool
    with pytest.raises(ToolRefused, match=r"\[forbidden_role\]"):
        stack.tool("enable_environment", "bob", team=TEAM, environment="development")
    environment = stack.tool("enable_environment", team=TEAM, environment="development")
    assert environment["enabled"] and environment["enabledBy"] == "alice"
    assert stack.tool("disable_environment", team=TEAM, environment="development")["enabled"] is False


def test_tool_annotations(stack):
    tools = stack.tools()
    for name, tool in tools.items():
        annotations = tool["annotations"]
        assert annotations["openWorldHint"] is False, name
        if name.startswith(("get_", "list_", "whoami", "validate_")):
            assert annotations["readOnlyHint"] is True, name
    assert tools["disable_environment"]["annotations"]["destructiveHint"] is True


def test_the_contract_describes_errors_and_the_shared_shapes(stack):
    schema = stack.app.openapi()
    schemas = schema["components"]["schemas"]
    assert {"Error", "Me", "Environment", "EnvironmentList"} <= set(schemas)
    assert "HTTPValidationError" not in schemas
    assert set(schemas["Error"]["properties"]) == {"error", "code", "detail"}
    operations = {op["operationId"]: op for item in schema["paths"].values() for op in item.values()}
    for id, op in operations.items():
        for status in ("401", "403", "404", "409", "422", "500", "502", "503"):
            assert op["responses"][status]["content"]["application/json"]["schema"]["$ref"].endswith("/Error"), id
    # No path parameter is called id.
    assert not [path for path in schema["paths"] if "{id}" in path]


def test_every_operation_has_an_mcp_tool_and_the_contract_is_current(stack):
    schema = stack.app.openapi()
    operations = {op["operationId"] for path in schema["paths"].values() for op in path.values()}
    assert operations == set(OPERATIONS)
    assert set(OPERATIONS.values()) == set(stack.tools())
    contract = ROOT / "contracts" / "ml-api" / "v1" / "openapi.yaml"
    assert json.loads(contract.read_text()) == json.loads(json.dumps(schema)), (
        "Regenerate extensions/ml/contracts/ml-api/v1/openapi.yaml with `uv run python -m scripts.api_contract`")


def test_supports_the_platforms_bridge_contract():
    supported = contract_range()
    assert in_range("1.0.0", supported) and in_range("1.4.2", supported)
    assert not in_range("0.1.4", supported) and not in_range("2.0.0", supported)


def test_a_sign_in_belongs_to_the_browser_that_started_it(tmp_path):
    """A callback URL sent to another browser signs nobody in (login CSRF)."""
    token = httpx.MockTransport(lambda request: httpx.Response(200, json={"access_token": "alice",
                                                                          "refresh_token": "r"}))
    login = BrowserLogin(settings(tmp_path), FakeVerifier(), httpx.AsyncClient(transport=token))
    url, binding = login.start("/#/models")
    state = dict(part.split("=", 1) for part in url.split("?", 1)[1].split("&"))["state"]
    with pytest.raises(MlError):
        asyncio.run(login.finish(state, "code", "someone-elses-binding"))
    with pytest.raises(MlError):
        asyncio.run(login.finish(state, "code", binding))
    url, binding = login.start("/#/models")
    state = dict(part.split("=", 1) for part in url.split("?", 1)[1].split("&"))["state"]
    session, target = asyncio.run(login.finish(state, "code", binding))
    assert session in login.sessions and target == "/#/models"
    # A session the browser left unused for 30 days goes at the next sign-in.
    login.sessions[session].used -= IDLE_SECONDS
    url, binding = login.start("/")
    state = dict(part.split("=", 1) for part in url.split("?", 1)[1].split("&"))["state"]
    newer, _ = asyncio.run(login.finish(state, "code", binding))
    assert list(login.sessions) == [newer]


def test_a_browser_session_lasts_until_keycloak_refuses_a_refresh(tmp_path):
    """Like Snowflake OAuth: the sign-in asks for an offline refresh token, and the session lasts until Keycloak
    refuses a refresh or the browser leaves it unused for 30 days. Keycloak being unavailable ends nothing."""
    replies, calls = [], []

    def keycloak(request):
        calls.append(request)
        reply = replies.pop(0) if replies else httpx.Response(200, json={"access_token": "alice",
                                                                         "refresh_token": "r", "id_token": "id-alice"})
        if isinstance(reply, Exception):
            raise reply
        return reply

    login = BrowserLogin(settings(tmp_path), FakeVerifier(), httpx.AsyncClient(transport=httpx.MockTransport(keycloak)))

    def sign_in():
        url, binding = login.start("/")
        query = parse_qs(urlsplit(url).query)
        assert query["scope"] == ["openid profile offline_access"]
        return asyncio.run(login.finish(query["state"][0], "code", binding))[0]

    def refresh(session):
        login.sessions[session].access_until = 0
        return asyncio.run(login.caller(session))

    session = sign_in()
    # Keycloak failing or out of reach: a 503 the page tries again, and the session stays.
    for outage in (httpx.Response(503), httpx.ConnectError("down")):
        replies.append(outage)
        with pytest.raises(MlError) as unavailable:
            refresh(session)
        assert (unavailable.value.status, unavailable.value.code) == (503, "unavailable")
        assert session in login.sessions
    assert refresh(session).name == "alice"
    # Keycloak refused the refresh (its offline session ended): the person signs in again.
    replies.append(httpx.Response(400, json={"error": "invalid_grant"}))
    with pytest.raises(MlError) as refused:
        refresh(session)
    assert (refused.value.status, refused.value.code) == (401, "unauthorized") and session not in login.sessions
    # A session the browser left unused for 30 days goes at the next lookup; one in use stays.
    idle, kept = sign_in(), sign_in()
    login.sessions[idle].used -= IDLE_SECONDS
    assert asyncio.run(login.caller(kept)).name == "alice" and list(login.sessions) == [kept]
    # Signing out revokes the refresh token, so Keycloak's offline session ends too.
    calls.clear()
    ended = urlsplit(asyncio.run(login.logout(kept)))
    assert ended.path.endswith("/protocol/openid-connect/logout") and kept not in login.sessions
    # With the ID token Keycloak signs out at once, without its "Do you want to log out?" page.
    assert parse_qs(ended.query)["id_token_hint"] == ["id-alice"]
    assert "id_token_hint" not in parse_qs(urlsplit(asyncio.run(login.logout("unknown"))).query)
    assert [call.url.path.rsplit("/", 1)[-1] for call in calls] == ["revoke"]
    revoked = parse_qs(calls[0].content.decode())
    assert revoked["token"] == ["r"] and revoked["token_type_hint"] == ["refresh_token"]
    assert revoked["client_id"] == [login.settings.client_id]
    # Keycloak failing or out of reach never stops a sign-out.
    for outage in (httpx.Response(503), httpx.ConnectError("down")):
        session = sign_in()
        replies.append(outage)
        assert "/protocol/openid-connect/logout?" in asyncio.run(login.logout(session))
        assert session not in login.sessions


def test_the_login_route_sets_the_binding_cookie(stack):
    response = stack.client.get("/auth/login", follow_redirects=False)
    assert response.status_code == 303
    cookie = response.headers["set-cookie"]
    assert "iceberg_ml_login=" in cookie and "HttpOnly" in cookie and "Path=/auth/callback" in cookie


def test_opening_the_page_signs_in_silently_once(stack, tmp_path, monkeypatch):
    """Opened from the user portal's Apps menu: Keycloak's session signs the person in without the button."""
    # The chat UI is built into public/, which a test run may not have.
    (tmp_path / "index.html").write_text("<!doctype html>")
    monkeypatch.setattr("ml.app.PUBLIC", tmp_path)
    stack.client.cookies.clear()
    response = stack.client.get("/", follow_redirects=False)
    location = response.headers["location"]
    assert response.status_code == 303 and "prompt=none" in location
    assert any(c.startswith("iceberg_ml_silent=") for c in response.headers.get_list("set-cookie"))
    # No Keycloak session: back to the page, which shows its sign-in button and does not try again.
    state = location.split("state=", 1)[1].split("&", 1)[0]
    missed = stack.client.get(f"/auth/callback?state={state}&error=login_required", follow_redirects=False)
    assert missed.status_code == 303 and missed.headers["location"] == "/"
    assert stack.client.get("/", follow_redirects=False).status_code == 200
    # A sign-in that just failed is not tried again, and a refused one that was not silent says it failed.
    stack.client.cookies.clear()
    assert stack.client.get("/?signin=failed", follow_redirects=False).status_code == 200
    refused = stack.client.get("/auth/callback?state=other&error=access_denied", follow_redirects=False)
    assert refused.headers["location"] == "/?signin=failed"
    # The button never asks silently.
    assert "prompt=" not in stack.client.get("/auth/login", follow_redirects=False).headers["location"]

@pytest.mark.parametrize("target", ["https://evil.example", "//evil.example", "/\\evil.example", "/\\\\evil", "evil"])
def test_a_sign_in_never_returns_to_another_site(tmp_path, target):
    login = BrowserLogin(settings(tmp_path), FakeVerifier())
    login.start(target)
    assert [pending["return_to"] for pending in login.pending.values()] == ["/"]


def test_times_are_rfc3339():
    from ml.services import timestamp
    assert TIMESTAMP.match(timestamp(1764300000.5)) and timestamp(None) is None


def test_source_tables_and_the_glossary(stack):
    from evals.traps import by_name
    from tests.lakehouse import put

    put(stack.catalog, "marts", "customers", by_name("clean").table)
    put(stack.catalog, "ml", "runs", by_name("clean").table)
    stack.call("POST", f"/teams/{TEAM}/environments/development")
    found = stack.call("GET", f"/source-tables?team={TEAM}&database=sales", "carol").json()
    assert found["databaseName"] == "sales" and found["shared"] is False
    assert found["tables"] == [{"namespace": ["marts"], "name": "customers", "kind": "table"}]  # never ml itself
    assert stack.call("GET", f"/source-tables?team={TEAM}&database=nope").json()["code"] == "invalid_database"
    glossary = stack.call("GET", "/glossary", "carol").json()
    assert {c["concept"] for c in glossary["concepts"]} >= {"leakage", "baseline", "holdout", "threshold"}
    assert stack.tool("get_glossary", "carol") == glossary


def test_cancelling_a_production_run_needs_a_team_administrator(stack):
    store = stack.services.store
    run = store.create_run(kind="profile", team=TEAM, environment="production", triggered_by="alice",
                           status="running")
    refused = stack.call("POST", f"/runs/{run['id']}/cancel", "bob")
    assert refused.status_code == 403 and refused.json()["code"] == "forbidden_role"
    assert stack.call("POST", f"/runs/{run['id']}/cancel").json() == {"cancelling": True, "run": run["id"]}
    development = store.create_run(kind="profile", team=TEAM, environment="development", triggered_by="bob",
                                   status="running")
    assert stack.call("POST", f"/runs/{development['id']}/cancel", "bob").status_code == 200


def test_old_runs_lose_their_logs_but_keep_their_row(tmp_path, monkeypatch):
    from tests.conftest import make_stack

    _, _, app = make_stack(tmp_path, monkeypatch, run_retention=10)
    runs, store = app.state.services.runs, app.state.services.store
    ids = []
    for i in range(13):
        run = store.create_run(kind="profile", team=TEAM, environment="development", triggered_by="bob",
                               status="success")
        store.update_run(run["id"], created_at=1000 + i)
        (runs.artifacts / run["id"] / "out").mkdir(parents=True)
        ids.append(run["id"])

    async def prune():
        await runs.prune(TEAM)
        await runs.http.aclose()

    asyncio.run(prune())
    assert [(runs.artifacts / id).exists() for id in ids] == [False] * 3 + [True] * 10
    assert all(store.run(id) for id in ids)


def test_number_settings_read_as_a_chart_writes_them():
    from ml.config import number

    assert number({"ML_MAX_ROWS": "2e+06"}, "ML_MAX_ROWS", 5, 1000, 50_000_000) == 2_000_000
    assert number({}, "ML_MAX_ROWS", 5000, 1000, 50_000_000) == 5000
    assert number({"ML_MAX_ROWS": "1"}, "ML_MAX_ROWS", 5000, 1000, 50_000_000) == 1000


def test_serves_its_agent_skill_to_workspaces_without_sign_in(stack):
    # `iceberg_connect.py init` copies it next to the user portal's skills on people's computers.
    response = stack.client.get("/workspace/SKILL.md")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    assert response.text.startswith("---\nname: machine-learning\n")
