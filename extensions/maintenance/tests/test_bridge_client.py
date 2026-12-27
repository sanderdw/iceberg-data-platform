"""The Bridge client against Bridge contract 1.x (contracts/bridge in the core)."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from maintenance.bridge_client import BridgeClient
from maintenance.errors import MaintenanceError


@pytest.mark.parametrize(("status", "body", "expected"), [
    (404, {"error": "Gone.", "code": "unknown_automation_principal"}, (404, "unknown_automation_principal")),
    (503, {"error": "Polaris is down.", "code": "unavailable"}, (503, "unavailable")),
    (502, {"error": "Refused.", "code": "platform_error"}, (502, "platform_error")),
    (500, {"error": "Failed.", "code": "internal_error"}, (500, "internal_error")),
    # Not a Bridge answer, such as a proxy's error page: the platform failed.
    (504, None, (502, "platform_error")),
])
def test_a_bridge_error_keeps_its_status_and_code(status, body, expected):
    def handler(request):
        return httpx.Response(status, json=body) if body else httpx.Response(status, text="Gateway Timeout")

    client = BridgeClient(SimpleNamespace(bridge_url="http://bridge:3005"),
                          http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(MaintenanceError) as refused:
        asyncio.run(client.request("DELETE", "/automation-principals/svc-" + "0" * 32, "token"))
    assert (refused.value.status, refused.value.code) == expected


def principal(team, environment, status="active"):
    return {"id": f"svc-{team}-{environment}", "team": team, "environment": environment, "status": status}


class Bridge:
    """The Bridge's list of automation principals: `reads` counts how often it was read, `answers` can replace the
    next reads with a failure."""

    def __init__(self, *items):
        self.items = list(items)
        self.reads = 0
        self.answers = []
        self.gates = []

    async def handler(self, request):
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "service"})
        self.reads += 1
        listed = list(self.items)
        if self.gates:
            await self.gates.pop(0).wait()
        if self.answers:
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            if answer is not None:
                return answer
        return httpx.Response(200, json={"automationPrincipals": listed})

    def client(self):
        settings = SimpleNamespace(bridge_url="http://bridge:3005", internal_issuer="http://keycloak", client_id="id",
                                   client_secret="secret")
        return BridgeClient(settings, http=httpx.AsyncClient(transport=httpx.MockTransport(self.handler)))


WANTED = {(f"team-{i}", environment) for i in range(20) for environment in ("development", "production")}


def test_a_request_reads_the_principals_once_however_many_environments_miss():
    async def check():
        bridge = Bridge(principal("team-1", "development"), principal("team-2", "production", "revoked"))
        client = bridge.client()
        assert set(await client.principals_for(WANTED)) == {("team-1", "development")}
        # The cached list, and one read after it for whatever was enabled since.
        assert bridge.reads == 2
        assert set(await client.principals_for(WANTED)) == {("team-1", "development")}
        assert bridge.reads == 3
        # Nothing missing: the cached list answers.
        assert set(await client.principals_for({("team-1", "development")})) == {("team-1", "development")}
        assert bridge.reads == 3
    asyncio.run(check())


def test_an_environment_enabled_during_another_requests_read_counts_at_once():
    async def check():
        bridge = Bridge()
        client = bridge.client()
        await client.automation()
        started = asyncio.Event()
        bridge.gates = [started]
        earlier = asyncio.create_task(client.principals_for(WANTED))
        while bridge.reads < 2:
            await asyncio.sleep(0)
        # The first request's read is under way with the old list. A later request must not use it.
        bridge.items.append(principal("team-3", "production"))
        assert set(await client.principals_for(WANTED)) == {("team-3", "production")}
        # A request that goes away takes only its own read with it.
        earlier.cancel()
        with pytest.raises(asyncio.CancelledError):
            await earlier
        assert set(await client.principals_for(WANTED)) == {("team-3", "production")}
    asyncio.run(check())


@pytest.mark.parametrize("failure", [httpx.Response(503, json={"error": "Down.", "code": "unavailable"}),
                                     httpx.ReadError("dropped")])
def test_a_failed_second_read_keeps_what_the_cached_list_has_and_reaches_no_other_request(failure):
    async def check():
        bridge = Bridge(principal("team-1", "development"))
        client = bridge.client()
        bridge.answers = [None, failure]
        assert set(await client.principals_for(WANTED)) == {("team-1", "development")}
        bridge.answers = [failure]
        with pytest.raises(MaintenanceError) as refused:
            await client.principal_for("team-2", "production")
        # Unknown, not "not enabled".
        assert refused.value.status == 503
        bridge.items.append(principal("team-2", "production"))
        assert (await client.principal_for("team-2", "production"))["team"] == "team-2"
    asyncio.run(check())
