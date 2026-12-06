"""Business logic shared by the REST API, MCP server and browser proxy."""

import logging

from .config import ENVIRONMENTS, VERSION
from .errors import NotebooksError
from .notebook_files import examples as list_example_catalog

LOG = logging.getLogger(__name__)
WRITERS = ("writer", "admin", "bucket-admin")
ADMINS = ("admin", "bucket-admin")


class Services:
    def __init__(self, settings, bridge, launcher, files):
        self.settings = settings
        self.bridge = bridge
        self.launcher = launcher
        self.files = files

    def _membership(self, me: dict, team: str) -> dict:
        for item in me["memberships"]:
            if item["team"] == team:
                return item
        raise NotebooksError(403, "You are not a member of that team.", "forbidden")

    def _resolve_database(self, me: dict, team: str, environment: str, database: str):
        """Find an owned or shared database accessible to this team in this environment."""
        for db in me.get("databases", []):
            if db["team"] == team and db["environment"] == environment and db["id"] == database:
                return db, False, None
        for db in me.get("sharedDatabases", []):
            if db["environment"] == environment and db["id"] == database:
                recipients = db.get("recipientTeams") or [db.get("sharedWithTeam")]
                if team in recipients:
                    return db, True, db.get("sharedObjects", [])
        raise NotebooksError(404, "That database is not available in this team and environment.", "not_found")

    async def whoami(self, caller) -> dict:
        discovery = await self.bridge.discovery()
        me = await self.bridge.me(caller.token)
        enabled = []
        for membership in me["memberships"]:
            principals = await self.bridge.team_automation(caller.token, membership["team"])
            envs = sorted({p["environment"] for p in principals if p["status"] == "active"})
            enabled.append({"team": membership["team"], "environments": envs})
        return {
            "user": me["user"],
            "memberships": me["memberships"],
            "databases": me["databases"],
            "sharedDatabases": me.get("sharedDatabases", []),
            "enabledEnvironments": enabled,
            "examples": list_example_catalog(self.settings.examples_enabled),
            "extension": {
                "id": self.settings.extension_id,
                "version": VERSION,
                "bridgeContract": discovery["contractVersion"],
            },
            "platform": {
                "userPortalUrl": discovery["userPortalUrl"],
                "userPortalPages": discovery.get("userPortalPages", []),
                "extensions": discovery.get("extensions", []),
            },
        }

    async def environments(self, caller, team: str) -> dict:
        me = await self.bridge.me(caller.token)
        membership = self._membership(me, team)
        principals = {
            p["environment"]: p
            for p in await self.bridge.team_automation(caller.token, team)
            if p["status"] == "active"
        }
        items = []
        for env in ENVIRONMENTS:
            principal = principals.get(env)
            dbs = [
                {"id": d["id"], "name": d["name"], "status": d["status"]}
                for d in me["databases"]
                if d["team"] == team and d["environment"] == env
            ]
            items.append(
                {
                    "environment": env,
                    "enabled": principal is not None,
                    "enabledAt": principal.get("createdAt") if principal else None,
                    "enabledBy": principal.get("createdBy") if principal else None,
                    "databases": dbs,
                }
            )
        return {"team": team, "teamName": membership["teamName"], "environments": items}

    async def enable_environment(self, caller, team: str, environment: str) -> dict:
        me = await self.bridge.me(caller.token)
        membership = self._membership(me, team)
        if membership["role"] not in ADMINS:
            raise NotebooksError(403, "Only a team administrator can enable Notebooks.", "forbidden")
        await self.bridge.enable(caller.token, team, environment)
        result = await self.environments(caller, team)
        return next(item for item in result["environments"] if item["environment"] == environment)

    async def disable_environment(self, caller, team: str, environment: str) -> dict:
        me = await self.bridge.me(caller.token)
        membership = self._membership(me, team)
        if membership["role"] not in ADMINS:
            raise NotebooksError(403, "Only a team administrator can disable Notebooks.", "forbidden")
        for principal in await self.bridge.team_automation(caller.token, team):
            if principal["environment"] == environment and principal["status"] == "active":
                await self.bridge.revoke(caller.token, principal["id"])
        await self.launcher.stop_environment(team, environment)
        result = await self.environments(caller, team)
        return next(item for item in result["environments"] if item["environment"] == environment)

    async def list_examples(self, caller) -> dict:
        return {"examples": list_example_catalog(self.settings.examples_enabled)}

    async def list_notebooks(self, caller, team: str | None = None, environment: str | None = None) -> dict:
        items = [
            w.public()
            for w in self.launcher.workspaces.values()
            if w.owner_subject == caller.subject
            and (team is None or w.team == team)
            and (environment is None or w.environment == environment)
        ]
        return {"notebooks": items}

    async def start_notebook(
        self,
        caller,
        *,
        team: str,
        environment: str,
        database: str,
        namespace: list[str] | None = None,
        table: str = "",
    ) -> dict:
        me = await self.bridge.me(caller.token, fresh=True)
        membership = self._membership(me, team)
        db, shared, shared_objects = self._resolve_database(me, team, environment, database)
        if db.get("status") not in (None, "ready"):
            raise NotebooksError(409, "This database is not ready yet.", "conflict")
        access = "read" if (shared or membership["role"] not in WRITERS) else "write"
        issued = await self.bridge.user_catalog_token(
            caller.token, team, environment, access, f"marimo notebook for {db['name']}"
        )
        workspace = await self.launcher.start(
            owner_subject=caller.subject,
            session_id=caller.session_id,
            bearer_token=caller.token,
            team=team,
            team_name=membership["teamName"],
            environment=environment,
            database=db["id"],
            database_name=db["name"],
            namespace=namespace or [],
            table=table or "",
            shared_objects=shared_objects if shared else None,
            access=access,
            access_token=issued["accessToken"],
        )
        return workspace.public()

    async def authorize_workspace(self, caller, id: str, *, fresh: bool = False):
        workspace = self.launcher.workspaces.get(id)
        if not workspace or workspace.owner_subject != caller.subject:
            raise NotebooksError(404, "This notebook is unavailable in your session.", "not_found")
        me = await self.bridge.me(caller.token, fresh=fresh)
        membership = self._membership(me, workspace.team)
        self._resolve_database(me, workspace.team, workspace.environment, workspace.database)
        if workspace.access == "write" and (workspace.shared or membership["role"] not in WRITERS):
            raise NotebooksError(403, "Your write access in this team was removed.", "forbidden")
        return workspace

    async def stop_notebook(self, caller, id: str) -> dict:
        workspace = self.launcher.workspaces.get(id)
        if not workspace or workspace.owner_subject != caller.subject:
            raise NotebooksError(404, "This notebook is unavailable in your session.", "not_found")
        await self.launcher.stop(id)
        return {"stopped": True, "id": id}

    async def list_files(self, caller, id: str) -> dict:
        workspace = await self.authorize_workspace(caller, id)
        return await self.files.files(workspace)

    async def create_file(self, caller, id: str, name: str) -> dict:
        workspace = await self.authorize_workspace(caller, id)
        return await self.files.create(workspace, name)

    async def copy_example(self, caller, id: str, example: str) -> dict:
        workspace = await self.authorize_workspace(caller, id)
        return await self.files.copy_example(workspace, example)

    async def renew_token(self, workspace, caller) -> dict:
        """Mint a fresh scoped personal Polaris token for an active notebook container."""
        await self.authorize_workspace(caller, workspace.id, fresh=True)
        issued = await self.bridge.user_catalog_token(
            caller.token,
            workspace.team,
            workspace.environment,
            workspace.access,
            f"renew notebook {workspace.id[:8]}",
        )
        return {"access_token": issued["accessToken"]}
