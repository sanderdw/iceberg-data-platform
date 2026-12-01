"""Polaris, read with read tokens of a team's automation principal: which namespaces, tables and views exist.

Metadata only, so a person can pick a table. Rows are read by runs, never here. Tokens come from the
Bridge and are cached per principal until ten minutes before they expire.
"""

import asyncio
import time
from urllib.parse import quote

import httpx

from .errors import MlError

HEADERS = {"Polaris-Realm": "POLARIS"}
MAX_NAMESPACES = 200


class Catalog:
    def __init__(self, bridge, http=None):
        self.bridge = bridge
        self.http = http or httpx.AsyncClient(timeout=20, trust_env=False)
        self._tokens = {}
        self._locks = {}

    async def close(self):
        await self.http.aclose()

    async def token(self, principal):
        cached = self._tokens.get(principal)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        async with self._locks.setdefault(principal, asyncio.Lock()):
            cached = self._tokens.get(principal)
            if cached and cached[0] > time.monotonic():
                return cached[1]
            issued = await self.bridge.catalog_token(principal, "read", "ml catalog")
            self._tokens[principal] = (time.monotonic() + max(60, int(issued.get("expiresIn", 3600)) - 600),
                                       issued["accessToken"])
            return issued["accessToken"]

    async def get(self, principal, url, **kwargs):
        for attempt in (1, 2):
            token = await self.token(principal)
            try:
                response = await self.http.get(url, headers={**HEADERS, "Authorization": f"Bearer {token}"}, **kwargs)
            except httpx.HTTPError as exc:
                raise MlError(503, "The catalog is unavailable. Try again shortly.", "catalog_unavailable") from exc
            if response.status_code == 401 and attempt == 1:
                self._tokens.pop(principal, None)
                continue
            return response
        return response

    async def base(self, principal, database):
        uri = (await self.bridge.discovery())["catalog"]["internalUri"].rstrip("/")
        response = await self.get(principal, f"{uri}/v1/config", params={"warehouse": database})
        if response.is_error:
            raise MlError(403, "The team's Machine Learning account cannot read this database.",
                          "database_not_readable")
        config = response.json()
        prefix = {**config.get("defaults", {}), **config.get("overrides", {})}.get("prefix", "")
        return f"{uri}/v1" + (f"/{quote(prefix, safe='/')}" if prefix else "")

    async def tables(self, principal, database):
        """Every table and view of a database the principal can list: [{namespace, name, kind}]."""
        base, found, queue = await self.base(principal, database), [], [None]
        namespaces = 0
        while queue and namespaces < MAX_NAMESPACES:
            parent = queue.pop(0)
            response = await self.get(principal, f"{base}/namespaces",
                                      params={"parent": chr(31).join(parent)} if parent else None)
            if response.is_error:
                continue
            for namespace in response.json().get("namespaces", []):
                namespaces += 1
                path = quote(chr(31).join(namespace), safe="")
                for kind, key in (("table", "tables"), ("view", "views")):
                    listed = await self.get(principal, f"{base}/namespaces/{path}/{key}")
                    if listed.is_error:
                        continue
                    found += [{"namespace": list(namespace), "name": item["name"], "kind": kind}
                              for item in listed.json().get("identifiers", [])]
                if len(namespace) < 4:
                    queue.append(list(namespace))
        return sorted(found, key=lambda t: (t["namespace"], t["name"]))
