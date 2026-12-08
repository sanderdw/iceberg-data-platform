"""Gateway client for `nb-launcher`: starts, polls readiness, tracks, reconciles and stops isolated marimo sessions."""

import asyncio
import json
import logging
import secrets
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from hashlib import sha256

import httpx

from .errors import NotebooksError

LOG = logging.getLogger(__name__)
# The gateway waits this much longer for the launcher than the launcher waits for a container or pod.
LAUNCH_MARGIN_SECONDS = 30


def filespace_key(team: str, environment: str) -> str:
    return sha256(json.dumps([team, environment]).encode()).hexdigest()[:32]


@dataclass
class Workspace:
    id: str
    owner_subject: str
    team: str
    team_name: str
    environment: str
    database: str
    database_name: str
    key: str
    upstream: str
    token: str = field(repr=False)
    access: str = "read"
    shared: bool = False
    server_token: str = field(default="", repr=False)

    @property
    def url(self) -> str:
        return f"/workspaces/{self.id}/"

    def public(self) -> dict:
        return {
            "id": self.id,
            "team": self.team,
            "teamName": self.team_name,
            "environment": self.environment,
            "database": self.database,
            "databaseName": self.database_name,
            "filespace": self.key,
            "access": self.access,
            "shared": self.shared,
            "url": self.url + ("?file=shared_workspace.py" if self.shared else "?file=workspace.py"),
            "filesUrl": self.url,
        }


class LauncherClient:
    """Talks to `nb-launcher` over the internal launch network and polls marimo on the session network."""

    def __init__(self, settings, http=None, probe_http=None):
        self.settings = settings
        self.http = http or httpx.AsyncClient(
            base_url=settings.launcher_url,
            headers={"X-Launcher-Token": settings.launcher_token},
            timeout=30,
            trust_env=False,
        )
        self.probe_http = probe_http or httpx.AsyncClient(timeout=2, trust_env=False)
        self.workspaces: dict[str, Workspace] = {}
        # Starts in flight: notebook id -> owner. Counted against the limits and never reconciled away.
        self.starting: dict[str, str] = {}
        self._lock = asyncio.Lock()
        self._starts: dict[tuple, list] = {}

    async def close(self):
        for id in list(self.workspaces):
            try:
                await self.stop(id)
            except NotebooksError:
                pass
        await self.http.aclose()
        await self.probe_http.aclose()

    async def recover(self):
        try:
            response = await self.http.post("/recover")
            response.raise_for_status()
        except httpx.HTTPError as exc:
            LOG.warning("Launcher recovery did not complete: %s", type(exc).__name__)
        self.workspaces.clear()

    async def _wait_ready(self, workspace: Workspace) -> bool:
        deadline = time.monotonic() + self.settings.start_seconds
        while time.monotonic() < deadline:
            try:
                response = await self.probe_http.get(
                    workspace.upstream + workspace.url,
                    headers={"Authorization": f"Bearer {workspace.token}"},
                )
                if response.status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            try:
                status = await self.http.get(f"/notebooks/{workspace.id}")
                if status.status_code == 200 and not status.json().get("alive", True):
                    return False
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.25)
        return False

    @asynccontextmanager
    async def _serialized(self, key: tuple):
        """One start at a time per (owner, filespace, database, access)."""
        entry = self._starts.setdefault(key, [asyncio.Lock(), 0])
        entry[1] += 1
        try:
            async with entry[0]:
                yield
        finally:
            entry[1] -= 1
            if not entry[1]:
                del self._starts[key]

    def _find(self, owner_subject: str, key: str, database: str, access: str) -> Workspace | None:
        for existing in self.workspaces.values():
            if (
                existing.owner_subject == owner_subject
                and existing.key == key
                and existing.database == database
                and existing.access == access
            ):
                return existing
        return None

    async def start(
        self,
        *,
        owner_subject: str,
        team: str,
        team_name: str,
        environment: str,
        database: str,
        database_name: str,
        namespace: list[str],
        table: str,
        shared_objects: list[dict] | None,
        access: str,
    ) -> Workspace:
        key = filespace_key(team, environment)
        async with self._serialized((owner_subject, key, database, access)):
            if existing := self._find(owner_subject, key, database, access):
                return existing
            id = secrets.token_hex(16)
            async with self._lock:
                owned = sum(w.owner_subject == owner_subject for w in self.workspaces.values())
                owned += sum(owner == owner_subject for owner in self.starting.values())
                if owned >= self.settings.max_per_user:
                    raise NotebooksError(
                        429,
                        f"You already have {owned} notebooks running, the most one person can have. "
                        "Stop one of them first.",
                        "busy",
                    )
                if len(self.workspaces) + len(self.starting) >= self.settings.max_notebooks:
                    raise NotebooksError(429, "All notebook slots are in use. Try again later.", "busy")
                self.starting[id] = owner_subject
            try:
                workspace = await self._launch(
                    id, owner_subject, team, team_name, environment, database, database_name, key,
                    namespace, table, shared_objects, access,
                )
                async with self._lock:
                    self.workspaces[id] = workspace
                return workspace
            finally:
                self.starting.pop(id, None)

    async def _launch(
        self, id, owner_subject, team, team_name, environment, database, database_name, key,
        namespace, table, shared_objects, access,
    ) -> Workspace:
        token = secrets.token_urlsafe(32)
        payload = {
            "id": id,
            "token": token,
            "filespace": key,
            "database": database,
            "databaseName": database_name or database,
            "environment": environment,
            "namespace": namespace,
            "table": table or "",
            "sharedObjects": shared_objects,
        }
        try:
            response = await self.http.post(
                "/notebooks", json=payload, timeout=self.settings.start_seconds + LAUNCH_MARGIN_SECONDS
            )
        except httpx.HTTPError as exc:
            # The launcher may have started it after all: remove whatever it made.
            await self._delete_launcher(id)
            raise NotebooksError(
                503, "The notebook launcher is unavailable. Try again shortly.", "unavailable"
            ) from exc
        if response.is_error:
            try:
                message = response.json().get("error") or "Marimo could not start."
            except ValueError:
                message = "Marimo could not start."
            if response.status_code == 409:  # A conflict the person can act on: slots in use, already starting.
                raise NotebooksError(409, message)
            # Anything else (a wrong launcher token, a refused payload) is this installation's fault, never the
            # person's: a 401 here would sign them out.
            LOG.warning("The launcher refused a start (%s): %s", response.status_code, message)
            raise NotebooksError(503, "The notebook launcher is unavailable. Try again shortly.", "unavailable")
        workspace = Workspace(
            id=id,
            owner_subject=owner_subject,
            team=team,
            team_name=team_name,
            environment=environment,
            database=database,
            database_name=database_name or database,
            key=key,
            upstream=response.json()["upstream"],
            token=token,
            access=access,
            shared=shared_objects is not None,
        )
        if not await self._wait_ready(workspace):
            await self._delete_launcher(id)
            raise NotebooksError(
                503, "Marimo could not start. Check the notebook runner image and try again.", "unavailable"
            )
        return workspace

    async def _delete_launcher(self, id: str):
        try:
            await self.http.delete(f"/notebooks/{id}")
        except httpx.HTTPError:
            pass

    async def stop(self, id: str) -> bool:
        async with self._lock:
            workspace = self.workspaces.pop(id, None)
        if workspace is None:
            return False
        await self._delete_launcher(id)
        return True

    async def stop_owner(self, subject: str):
        for id in [w.id for w in list(self.workspaces.values()) if w.owner_subject == subject]:
            await self.stop(id)

    async def stop_environment(self, team: str, environment: str):
        ids = [
            w.id
            for w in list(self.workspaces.values())
            if w.team == team and w.environment == environment
        ]
        for id in ids:
            await self.stop(id)

    async def reconcile(self):
        """Forget notebooks whose container or pod is gone; the launcher stops the ones nobody tracks."""
        keep = sorted({*self.workspaces, *self.starting})
        try:
            response = await self.http.post("/reconcile", json={"keep": keep})
            response.raise_for_status()
            alive = set(response.json()["alive"])
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            LOG.warning("Launcher reconciliation did not complete: %s", type(exc).__name__)
            return
        async with self._lock:
            # Only what was asked about: a notebook that started meanwhile is not in `alive`.
            for id in [id for id in keep if id in self.workspaces and id not in alive]:
                LOG.info("Notebook %s is gone; forgetting it", id[:8])
                self.workspaces.pop(id, None)
