"""HTTP client to internal sql-worker with global and per-user concurrency limits."""

import asyncio
import os
from collections import defaultdict

import httpx

from server.models import ServiceError


class SqlExecutor:
    def __init__(self, env=None, http=None):
        env = os.environ if env is None else env
        self.worker_url = (env.get("SQL_WORKER_URL") or "http://sql-worker:3021").rstrip("/")
        self.worker_token = env.get("SQL_WORKER_TOKEN", "")
        self.max_concurrent = max(1, int(float(env.get("SQL_MAX_CONCURRENT") or 4)))
        self.max_per_user = max(1, int(float(env.get("SQL_MAX_PER_USER") or 2)))
        self.max_query_timeout = max(10, int(float(env.get("SQL_MAX_QUERY_TIMEOUT") or 300)))
        self.http = http or httpx.AsyncClient(
            base_url=self.worker_url,
            timeout=httpx.Timeout(30.0, read=float(self.max_query_timeout) + 30.0),
            trust_env=False,
        )
        self._global_active = 0
        self._user_active: dict[str, int] = defaultdict(int)
        self._lock = asyncio.Lock()

    async def close(self):
        await self.http.aclose()

    def _headers(self) -> dict[str, str]:
        return {"X-Worker-Token": self.worker_token}

    async def execute(self, user_id: str, payload: dict) -> dict:
        async with self._lock:
            if self._global_active >= self.max_concurrent:
                raise ServiceError(429, "Too many SQL queries are running right now. Try again shortly.")
            if self._user_active[user_id] >= self.max_per_user:
                raise ServiceError(429, "You already have the maximum number of concurrent queries running.")
            self._global_active += 1
            self._user_active[user_id] += 1
        try:
            response = await self.http.post("/run", json=payload, headers=self._headers())
            if response.is_error:
                raise ServiceError(502, "The SQL query worker failed to run this query.")
            # The size of the result as received, which the result cache counts against its budget.
            return {**response.json(), "responseBytes": len(response.content)}
        except httpx.HTTPError as exc:
            raise ServiceError(503, "The SQL query worker is unavailable. Try again shortly.") from exc
        finally:
            async with self._lock:
                self._global_active = max(0, self._global_active - 1)
                self._user_active[user_id] = max(0, self._user_active[user_id] - 1)
                if self._user_active[user_id] == 0:
                    self._user_active.pop(user_id, None)

    async def cancel(self, query_id: str) -> bool:
        try:
            response = await self.http.post(f"/cancel/{query_id}", headers=self._headers(), timeout=10.0)
            if response.is_error:
                return False
            return bool(response.json().get("cancelled"))
        except httpx.HTTPError:
            return False
