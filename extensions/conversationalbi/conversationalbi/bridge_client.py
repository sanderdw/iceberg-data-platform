"""Client for the core's Extension Bridge v1: this extension's only door into the platform.

User calls forward the caller's own Keycloak token; service calls use the service account of
this extension's confidential client. Responses are handled by their stable `code`.
"""

import asyncio
import hashlib
import logging
import time

import httpx

from .errors import CbiError

LOG = logging.getLogger(__name__)


def version_tuple(value):
    return tuple(int(part) for part in value.split(".")[:3])


def in_range(version, spec):
    """`version` against a comma-separated range such as `>=1.0,<2`."""
    current = version_tuple(version)
    for clause in (c.strip() for c in spec.split(",") if c.strip()):
        for op in (">=", "<=", "==", ">", "<"):
            if clause.startswith(op):
                bound = version_tuple(clause[len(op):]) + (0,) * 3
                bound = bound[:3]
                ok = {">=": current >= bound, "<=": current <= bound, "==": current == bound,
                      ">": current > bound, "<": current < bound}[op]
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
        self._rejected_token = None
        self._service_until = 0.0
        self._me = {}
        self._automation = None
        self._scopes = {}
        self._teams = {}
        self._lock = asyncio.Lock()

    async def close(self):
        await self.http.aclose()

    async def send(self, method, path, token, **kwargs):
        try:
            return await self.http.request(method, self.base + path, headers={"Authorization": f"Bearer {token}"},
                                           **kwargs)
        except httpx.HTTPError as exc:
            raise CbiError(503, "The platform bridge is unavailable. Try again shortly.",
                           "bridge_unavailable") from exc

    async def request(self, method, path, token, **kwargs):
        response = await self.send(method, path, token, **kwargs)
        if response.status_code == 401 and token in (self._service_token, self._rejected_token):
            # The platform no longer accepts this extension's own token (its Keycloak keys changed, say): sign in
            # again once. A refusal then is the platform's problem, never a reason to sign the person out.
            self._rejected_token, self._service_token = token, None
            response = await self.send(method, path, await self.service_token(), **kwargs)
            if response.status_code == 401:
                raise CbiError(503, "This extension could not sign in to the platform.", "bridge_unavailable")
        if response.is_error:
            try:
                body = response.json()
            except ValueError:
                body = {}
            # A Bridge error keeps its status and code; any other failure is the platform's.
            status = response.status_code if body.get("code") else 502
            raise CbiError(status, body.get("error", "The platform refused the request."),
                           body.get("code") or None)
        return response.json()

    async def discovery(self, *, refresh=False):
        if self._discovery is None or refresh:
            try:
                response = await self.http.get(self.base)
                response.raise_for_status()
            except httpx.HTTPError as exc:
                raise CbiError(503, "The platform bridge is unavailable.", "bridge_unavailable") from exc
            discovery = response.json()
            version = discovery.get("contractVersion", "0")
            if not in_range(version, self.settings.contract):
                raise CbiError(503, f"The platform offers Bridge contract {version}; Conversational BI supports "
                                    f"{self.settings.contract}. Upgrade Conversational BI or the platform.",
                               "incompatible_contract")
            self._discovery = discovery
        return self._discovery

    async def service_token(self):
        async with self._lock:
            if self._service_token and self._service_until > time.monotonic():
                return self._service_token
            try:
                response = await self.http.post(
                    self.settings.internal_issuer + "/protocol/openid-connect/token",
                    data={"grant_type": "client_credentials", "client_id": self.settings.client_id,
                          "client_secret": self.settings.client_secret},
                )
                response.raise_for_status()
            except httpx.HTTPError as exc:
                raise CbiError(503, "This extension could not sign in to the platform.", "bridge_unavailable") from exc
            issued = response.json()
            self._service_token = issued["access_token"]
            self._service_until = time.monotonic() + max(0, issued.get("expires_in", 60) - 30)
            return self._service_token

    # User context

    async def capabilities(self):
        return set((await self.discovery()).get("capabilities", []))

    def cached_me(self, token):
        cached = self._me.get(hashlib.sha256(token.encode()).hexdigest())
        return cached[1] if cached and cached[0] > time.monotonic() else None

    async def me(self, token, *, fresh=False):
        """The caller's teams, roles and databases; cached for 30 seconds per token unless `fresh`."""
        cached = None if fresh else self.cached_me(token)
        if cached:
            return cached
        key = hashlib.sha256(token.encode()).hexdigest()
        now = time.monotonic()
        result = await self.request("GET", "/me", token)
        self._me = {k: v for k, v in self._me.items() if v[0] > now}
        self._me[key] = (now + 30, result)
        return result

    async def team_automation(self, token, team):
        return (await self.request("GET", f"/teams/{team}/automation-principals", token))["automationPrincipals"]

    async def me_with_automation(self, token):
        """The caller's context and this extension's automation principals in the caller's own teams.

        The Bridge checks the token, the account link and the memberships on every call: in one team's operation
        when a cached context names that team, else for all teams at once in a fresh `/me`. The service call beside
        it knows no caller and lists every team, so only what `/me` names now leaves this method.
        """
        me = self.cached_me(token)
        if me and len(me["memberships"]) == 1:
            return me, await self.team_automation(token, me["memberships"][0]["team"])
        # Both always finish, and the caller's own refusal goes first: a 401 has to reach the page as one.
        me, principals = await asyncio.gather(self.me(token, fresh=True), self.automation(fresh=True),
                                              return_exceptions=True)
        for answer in (me, principals):
            if isinstance(answer, BaseException):
                raise answer
        teams = {m["team"] for m in me["memberships"]}
        return me, [p for p in principals if p["team"] in teams]

    async def enable(self, token, team, environment):
        self._automation = None
        return await self.request("POST", f"/teams/{team}/automation-principals", token,
                                  json={"environment": environment})

    async def revoke(self, token, id):
        self._automation = None
        return await self.request("DELETE", f"/automation-principals/{id}", token)

    # Service calls

    async def automation(self, *, fresh=False):
        """This extension's automation principals; cached for 15 seconds."""
        now = time.monotonic()
        if fresh or self._automation is None or self._automation[0] <= now:
            token = await self.service_token()
            items = (await self.request("GET", "/automation-principals", token))["automationPrincipals"]
            self._automation = (now + 15, items)
        return self._automation[1]

    async def principal_for(self, team, environment):
        for item in await self.automation():
            if item["team"] == team and item["environment"] == environment and item["status"] == "active":
                return item
        # A team administrator may have enabled it seconds ago.
        for item in await self.automation(fresh=True):
            if item["team"] == team and item["environment"] == environment and item["status"] == "active":
                return item
        raise CbiError(409, f"Conversational BI is not enabled for {environment} in this team. A team "
                            "administrator enables it with enable_environment.", "environment_not_enabled")

    async def scope(self, id):
        """What one automation principal can read, including received shares; cached for 15 seconds."""
        now = time.monotonic()
        cached = self._scopes.get(id)
        if cached is None or cached[0] <= now:
            cached = (now + 15, await self.request("GET", f"/automation-principals/{id}", await self.service_token()))
            self._scopes = {k: v for k, v in self._scopes.items() if v[0] > now}
            self._scopes[id] = cached
        return cached[1]

    async def team_extensions(self, team, environment):
        """Capability team-extensions: the extensions a team enabled in an environment; cached for 15 seconds."""
        now = time.monotonic()
        key = (team, environment)
        cached = self._teams.get(key)
        if cached is None or cached[0] <= now:
            found = await self.request("GET", f"/teams/{team}/extensions", await self.service_token(),
                                       params={"environment": environment})
            self._teams = {k: v for k, v in self._teams.items() if v[0] > now}
            cached = self._teams[key] = (now + 15, {e["extension"] for e in found["extensions"]})
        return cached[1]

    async def catalog_token(self, id, access, purpose):
        return await self.request("POST", f"/automation-principals/{id}/tokens", await self.service_token(),
                                  json={"access": access, "purpose": purpose[:120]})
