"""Gateway client for `nb-launcher`: starts, polls readiness, tracks and stops isolated marimo sessions."""

import asyncio
import json
import logging
import secrets
import time
from dataclasses import dataclass, field
from hashlib import sha256

import httpx

from .errors import NotebooksError

LOG = logging.getLogger(__name__)


def filespace_key(team: str, environment: str) -> str:
    return sha256(json.dumps([team, environment]).encode()).hexdigest()[:32]


@dataclass
class Workspace:
    id: str
    owner_subject: str
    session_id: str | None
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
    bearer_token: str = field(default="", repr=False)
    server_token: str = field(default="", repr=False)
    created_at: float = field(default_factory=time.time)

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
            timeout=60,
            trust_env=False,
        )
        self.probe_http = probe_http or httpx.AsyncClient(timeout=2, trust_env=False)
        self.workspaces: dict[str, Workspace] = {}
        self._lock = asyncio.Lock()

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

    async def start(
        self,
        *,
        owner_subject: str,
        session_id: str | None,
        bearer_token: str,
        team: str,
        team_name: str,
        environment: str,
        database: str,
        database_name: str,
        namespace: list[str],
        table: str,
        shared_objects: list[dict] | None,
        access: str,
        access_token: str,
    ) -> Workspace:
        key = filespace_key(team, environment)
        async with self._lock:
            for existing in self.workspaces.values():
                if (
                    existing.owner_subject == owner_subject
                    and existing.key == key
                    and existing.database == database
                    and existing.access == access
                ):
                    return existing
            if len(self.workspaces) >= self.settings.max_notebooks:
                raise NotebooksError(409, "All notebook slots are in use. Close a notebook first.", "conflict")

        id = secrets.token_hex(16)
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
            "accessToken": access_token,
        }
        try:
            response = await self.http.post("/notebooks", json=payload)
        except httpx.HTTPError as exc:
            raise NotebooksError(
                503, "The notebook launcher is unavailable. Try again shortly.", "unavailable"
            ) from exc
        if response.is_error:
            try:
                message = response.json().get("error") or "Marimo could not start."
            except ValueError:
                message = "Marimo could not start."
            raise NotebooksError(response.status_code, message)

        upstream = response.json()["upstream"]
        workspace = Workspace(
            id=id,
            owner_subject=owner_subject,
            session_id=session_id,
            team=team,
            team_name=team_name,
            environment=environment,
            database=database,
            database_name=database_name or database,
            key=key,
            upstream=upstream,
            token=token,
            access=access,
            shared=shared_objects is not None,
            bearer_token="" if session_id else bearer_token,
        )
        if not await self._wait_ready(workspace):
            await self._delete_launcher(id)
            raise NotebooksError(
                503, "Marimo could not start. Check the notebook runner image and try again.", "unavailable"
            )
        async with self._lock:
            self.workspaces[id] = workspace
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

    async def stop_session(self, session_id: str):
        ids = [w.id for w in list(self.workspaces.values()) if w.session_id == session_id]
        for id in ids:
            await self.stop(id)

    async def stop_environment(self, team: str, environment: str):
        ids = [
            w.id
            for w in list(self.workspaces.values())
            if w.team == team and w.environment == environment
        ]
        for id in ids:
            await self.stop(id)
