"""`whoami` over the real Bridge client: how often it calls the Bridge, and that only the caller's teams come back."""

import asyncio
import logging
from types import SimpleNamespace

import httpx
import pytest

from ml.agent.capability import Teaching
from ml.agent.deps import MlDeps, MlState
from ml.bridge_client import BridgeClient
from tests.conftest import ToolRefused

ALL = "/automation-principals"
TEAMS = ["team-" + f"{n:032x}" for n in range(1, 21)]
FOREIGN = "team-" + "f" * 32
SECRETS = (FOREIGN, "svc-" + "f" * 32, "Foreign principal", "Foreign admin")


class HttpBridge:
    """The Bridge's three operations behind `whoami`, with its own checks; `broken` answers a path another way."""

    def __init__(self):
        self.teams = []
        self.principals = [self.principal(t, "development") for t in TEAMS]
        self.principals.append({**self.principal(FOREIGN, "production"), "id": SECRETS[1], "name": SECRETS[2],
                                "createdBy": SECRETS[3]})
        self.broken = {}
        self.calls = []

    @staticmethod
    def principal(team, environment):
        return {"id": "svc-" + team[5:], "name": "p", "team": team, "environment": environment,
                "extension": "ml", "status": "active", "createdAt": None, "createdBy": "alice"}

    def refuse(self, status, code):
        return httpx.Response(status, json={"error": "Refused.", "code": code})

    async def handler(self, request):
        if request.url.path.endswith("/openid-connect/token"):
            return self.broken.get("token") or httpx.Response(200, json={"access_token": "service", "expires_in": 300})
        path = request.url.path.removeprefix("/bridge/v1")
        self.calls.append(path)
        if path in self.broken:
            answer = self.broken[path]
            if isinstance(answer, Exception):
                raise answer
            return answer
        if path == ALL:
            assert request.headers["Authorization"] == "Bearer service"
            return httpx.Response(200, json={"automationPrincipals": self.principals})
        assert request.headers["Authorization"] == "Bearer alice"
        if path == "/me":
            if not self.teams:
                return self.refuse(403, "no_teams")
            return httpx.Response(200, json={
                "user": {"id": "portal-alice", "name": "alice"}, "databases": [], "sharedDatabases": [],
                "memberships": [{"team": t, "teamName": "Team " + t[-2:], "role": "reader"} for t in self.teams]})
        team = path.split("/")[2]
        if team not in self.teams:
            return self.refuse(403, "not_a_member")
        return httpx.Response(200, json={"automationPrincipals": [p for p in self.principals if p["team"] == team]})

    def counted(self):
        calls, self.calls = sorted(self.calls), []
        return calls


@pytest.fixture
def real(stack, caplog):
    caplog.set_level(logging.DEBUG)
    platform = HttpBridge()
    settings = SimpleNamespace(bridge_url="http://bridge:3005", internal_issuer="http://keycloak:8080/realms/iceberg",
                               client_id="ext-ml", client_secret="s")
    client = BridgeClient(settings, http=httpx.AsyncClient(transport=httpx.MockTransport(platform.handler)))
    client.discovery = stack.bridge.discovery
    stack.services.bridge = client
    yield SimpleNamespace(platform=platform, call=lambda: stack.call("GET", "/me"),
                          tool=lambda: stack.tool("whoami"), client=client)
    assert not [s for s in SECRETS if s in caplog.text]


def enabled(body):
    assert [m["team"] for m in body["memberships"]] == [e["team"] for e in body["enabledEnvironments"]]
    return {e["team"]: e["environments"] for e in body["enabledEnvironments"]}


@pytest.mark.parametrize("count", [2, 20])
def test_any_number_of_teams_costs_two_fresh_bridge_calls(real, count):
    real.platform.teams = TEAMS[:count]
    for ask in (lambda: real.call().json(), real.tool):
        body = ask()
        assert enabled(body) == {t: ["development"] for t in TEAMS[:count]}
        assert not [s for s in SECRETS if s in str(body)]
        assert real.platform.counted() == [ALL, "/me"]
    # Neither answer is a cached one: what changed a moment ago shows.
    real.platform.principals = [real.platform.principal(TEAMS[0], "production")]
    assert enabled(real.call().json()) == {t: ["production"] if t == TEAMS[0] else [] for t in TEAMS[:count]}


def test_principals_of_other_teams_never_leave_the_bridge_client(real):
    real.platform.teams = TEAMS[:3]
    me, principals = asyncio.run(real.client.me_with_automation("alice"))
    assert [m["team"] for m in me["memberships"]] == [p["team"] for p in principals] == TEAMS[:3]


def test_one_team_asks_again_with_one_call(real):
    real.platform.teams = TEAMS[:1]
    first = real.call().json()
    assert enabled(first) == {TEAMS[0]: ["development"]} and real.platform.counted() == [ALL, "/me"]
    assert real.call().json() == first
    assert real.platform.counted() == [f"/teams/{TEAMS[0]}/automation-principals"]
    # The Bridge checks the membership in that call too.
    real.platform.teams = []
    refused = real.call()
    assert (refused.status_code, refused.json()["code"]) == (403, "not_a_member")


def test_a_removed_member_keeps_only_the_other_teams(real):
    real.platform.teams = TEAMS[:2]
    assert set(enabled(real.call().json())) == set(TEAMS[:2])
    # The service call still lists the principal of the team they left.
    real.platform.teams = TEAMS[:1]
    left = real.call()
    assert left.status_code == 200 and enabled(left.json()) == {TEAMS[0]: ["development"]}
    assert TEAMS[1] not in left.text and TEAMS[1][5:] not in left.text


def test_a_member_removed_from_every_team_is_refused(real):
    real.platform.teams = TEAMS[:2]
    assert real.call().status_code == 200
    real.platform.teams = []
    refused = real.call()
    assert (refused.status_code, refused.json()["code"]) == (403, "no_teams")


@pytest.mark.parametrize(("path", "answer", "expected"), [
    ("/me", (403, "not_linked"), (403, "not_linked")),
    ("/me", (401, "unauthorized"), (401, "unauthorized")),
    ("/me", (503, "unavailable"), (503, "unavailable")),
    ("/me", None, (503, "bridge_unavailable")),
    (ALL, (503, "unavailable"), (503, "unavailable")),
    (ALL, (401, "unauthorized"), (503, "bridge_unavailable")),
    (ALL, None, (503, "bridge_unavailable")),
    ("token", (503, "unavailable"), (503, "bridge_unavailable")),
])
def test_one_failed_call_answers_an_error_and_nothing_else(real, path, answer, expected):
    real.platform.teams = TEAMS[:3]
    real.platform.broken[path] = real.platform.refuse(*answer) if answer else httpx.ReadError("Dropped.")
    failed = real.call()
    assert (failed.status_code, failed.json()["code"]) == expected
    assert set(failed.json()) <= {"error", "code"}
    assert not [s for s in (*SECRETS, *TEAMS) if s in failed.text]
    with pytest.raises(ToolRefused) as refused:
        real.tool()
    assert not [s for s in (*SECRETS, *TEAMS) if s in str(refused.value)]


def test_the_callers_own_refusal_comes_before_a_failed_service_call(real):
    real.platform.teams = TEAMS[:3]

    async def late(request):
        if request.url.path.endswith("/me"):
            await asyncio.sleep(0.01)
        return await real.platform.handler(request)

    real.client.http = httpx.AsyncClient(transport=httpx.MockTransport(late))
    real.platform.broken = {ALL: real.platform.refuse(503, "unavailable"),
                            "/me": real.platform.refuse(401, "unauthorized")}
    assert real.call().status_code == 401


def test_the_chat_learns_where_it_is_enabled_the_same_way(real, stack):
    real.platform.teams = TEAMS[:3]
    me = asyncio.run(real.client.me("alice"))
    real.platform.counted()
    # Left the third team after the chat's turn began.
    real.platform.teams = TEAMS[:2]
    deps = MlDeps(state=MlState(), caller=SimpleNamespace(token="alice"), services=stack.services, me=me)
    prompt = asyncio.run(Teaching().get_instructions()(SimpleNamespace(deps=deps)))
    assert real.platform.counted() == [ALL, "/me"]
    assert prompt.count("enabled in development") == 2 and prompt.count("no environment yet") == 1
    assert not [s for s in SECRETS if s in prompt]
