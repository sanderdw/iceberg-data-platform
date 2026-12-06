"""Client for the core's Extension Bridge v1.1: this extension's only door into the platform.

Every notebook runs with a short-lived, scoped personal Polaris token minted via Bridge `user-tokens`
(`POST /bridge/v1/teams/{team}/tokens`) against the signed-in person's Keycloak token.
"""

import asyncio
import hashlib
import logging
import time

import httpx

from .errors import NotebooksError

LOG = logging.getLogger(__name__)


def version_tuple(value: str):
    return tuple(int(part) for part in value.split(".")[:3])


def in_range(version: str, spec: str) -> bool:
    """`version` against a comma-separated range such as `>=1.1,<2`."""
    current = version_tuple(version)
    for clause in (c.strip() for c in spec.split(",") if c.strip()):
        for op in (">=", "<=", "==", ">", "<"):
            if clause.startswith(op):
                bound = (version_tuple(clause[len(op):]) + (0,) * 3)[:3]
                ok = {
                    ">=": current >= bound,
                    "<=": current <= bound,
                    "==": current == bound,
                    ">": current > bound,
                    "<": current < bound,
                }[op]
                if not ok:
                    return False
                break
    return True


class BridgeClient:
    def __init__(self, settings, http=None):
        self.settings = settings
        self.http = http or httpx.AsyncClient(timeout=30, trust_env=False)
        self.base = settings.bridge_url + "/bridge/v1"
        self._discovery = None
        self._service_token = None
        self._service_until = 0.0
        self._me: dict[str, tuple[float, dict]] = {}
        self._automation = None
        self._lock = asyncio.Lock()

    async def close(self):
        await self.http.aclose()

    async def request(self, method: str, path: str, token: str, **kwargs):
        try:
            response = await self.http.request(
                method, self.base + path, headers={"Authorization": f"Bearer {token}"}, **kwargs
            )
        except httpx.HTTPError as exc:
            raise NotebooksError(
                503, "The platform bridge is unavailable. Try again shortly.", "bridge_unavailable"
            ) from exc
        if response.is_error:
            try:
                body = response.json()
            except ValueError:
                body = {}
            status = response.status_code if body.get("code") else 502
            raise NotebooksError(
                status, body.get("error", "The platform refused the request."), body.get("code") or None
            )
        return response.json()

    async def discovery(self, *, refresh: bool = False):
        if self._discovery is None or refresh:
            try:
                response = await self.http.get(self.base)
                response.raise_for_status()
            except httpx.HTTPError as exc:
                raise NotebooksError(503, "The platform bridge is unavailable.", "bridge_unavailable") from exc
            discovery = response.json()
            version = discovery.get("contractVersion", "0")
            caps = set(discovery.get("capabilities", []))
            if not in_range(version, self.settings.contract) or "user-tokens" not in caps:
                raise NotebooksError(
                    503,
                    f"The platform offers Bridge contract {version}; Notebooks needs {self.settings.contract} "
                    "with the user-tokens capability. Upgrade the platform.",
                    "incompatible_contract",
                )
            self._discovery = discovery
        return self._discovery

    async def service_token(self) -> str:
        async with self._lock:
            if self._service_token and self._service_until > time.monotonic():
                return self._service_token
            try:
                response = await self.http.post(
                    self.settings.internal_issuer + "/protocol/openid-connect/token",
                    data={
                        "grant_type": "client_credentials",
                        "client_id": self.settings.client_id,
                        "client_secret": self.settings.client_secret,
                    },
                )
                response.raise_for_status()
            except httpx.HTTPError as exc:
                raise NotebooksError(
                    503, "This extension could not sign in to the platform.", "bridge_unavailable"
                ) from exc
            issued = response.json()
            self._service_token = issued["access_token"]
            self._service_until = time.monotonic() + max(0, issued.get("expires_in", 60) - 30)
            return self._service_token

    async def me(self, token: str, *, fresh: bool = False) -> dict:
        """The caller's teams, roles, owned databases and shared databases; cached for 30s unless `fresh`."""
        key = hashlib.sha256(token.encode()).hexdigest()
        now = time.monotonic()
        cached = self._me.get(key)
        if cached and cached[0] > now and not fresh:
            return cached[1]
        result = await self.request("GET", "/me", token)
        self._me = {k: v for k, v in self._me.items() if v[0] > now}
        self._me[key] = (now + 30, result)
        return result

    async def team_automation(self, token: str, team: str) -> list[dict]:
        return (await self.request("GET", f"/teams/{team}/automation-principals", token))["automationPrincipals"]

    async def enable(self, token: str, team: str, environment: str) -> dict:
        self._automation = None
        return await self.request(
            "POST", f"/teams/{team}/automation-principals", token, json={"environment": environment}
        )

    async def revoke(self, token: str, id: str) -> dict:
        self._automation = None
        return await self.request("DELETE", f"/automation-principals/{id}", token)

    async def user_catalog_token(
        self, token: str, team: str, environment: str, access: str, purpose: str
    ) -> dict:
        """Mint a short-lived scoped personal Polaris token for this user in one team and environment."""
        return await self.request(
            "POST",
            f"/teams/{team}/tokens",
            token,
            json={"environment": environment, "access": access, "purpose": purpose[:120]},
        )
