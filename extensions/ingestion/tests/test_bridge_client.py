"""The Bridge client against Bridge contract 1.x (contracts/bridge in the core)."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from ingestion.bridge_client import BridgeClient
from ingestion.errors import IngestionError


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
    with pytest.raises(IngestionError) as refused:
        asyncio.run(client.request("DELETE", "/automation-principals/svc-" + "0" * 32, "token"))
    assert (refused.value.status, refused.value.code) == expected


def test_a_rejected_service_token_is_replaced_once_and_never_signs_the_person_out():
    issued, seen = [], []

    def handler(request):
        if request.url.path.endswith("/token"):
            issued.append(f"service-{len(issued) + 1}")
            return httpx.Response(200, json={"access_token": issued[-1], "expires_in": 300})
        seen.append(request.headers["Authorization"])
        # The Bridge accepts only the second service token; a person's token stays refused.
        if request.headers["Authorization"] == "Bearer service-2":
            return httpx.Response(200, json={"automationPrincipals": []})
        return httpx.Response(401, json={"error": "The token is invalid or expired.", "code": "unauthorized"})

    settings = SimpleNamespace(bridge_url="http://bridge:3005", internal_issuer="http://keycloak:8080/realms/iceberg",
                               client_id="ext-ingestion", client_secret="s")
    client = BridgeClient(settings, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    async def run():
        token = await client.service_token()
        assert await client.request("GET", "/automation-principals", token) == {"automationPrincipals": []}
        assert seen == ["Bearer service-1", "Bearer service-2"]
        # A person's own token that the Bridge refuses stays a 401: they sign in again.
        with pytest.raises(IngestionError) as person:
            await client.request("GET", "/me", "someone")
        assert person.value.status == 401
        # A service token refused again after a fresh one (service-3, then service-4) is the platform's
        # problem: 503, not 401.
        client._service_token = None
        with pytest.raises(IngestionError) as service:
            await client.request("GET", "/automation-principals", await client.service_token())
        assert (service.value.status, service.value.code) == (503, "bridge_unavailable")

    asyncio.run(run())
