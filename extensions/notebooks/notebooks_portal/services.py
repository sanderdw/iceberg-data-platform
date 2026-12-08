"""Business logic shared by the REST API, MCP server and browser proxy."""

import logging

from .config import ENVIRONMENTS
from .errors import NotebooksError
from .notebook_files import examples as list_example_catalog

LOG = logging.getLogger(__name__)
WRITERS = ("writer", "admin", "bucket-admin")
ADMINS = ("admin", "bucket-admin")


def apps(discovery: dict) -> dict:
    """The Apps menu's entries (Bridge capability `app-directory`)."""
    return {
        "workspace": [
            {k: str(p.get(k) or "") for k in ("id", "title", "url")} for p in discovery.get("userPortalPages") or []
        ],
        "extensions": [
            {k: str(e.get(k) or "") for k in ("id", "title", "purpose", "origin")}
            for e in discovery.get("extensions") or []
        ],
    }


def shared_database(db: dict) -> dict:
    return {
        "id": db["id"],
        "name": db["name"],
        "team": db["team"],
        "environment": db["environment"],
        "status": db["status"],
        "ownerTeamName": db.get("ownerTeamName"),
        "recipientTeams": list(db.get("recipientTeams") or [db.get("sharedWithTeam")]),
        "sharedObjects": [
            {"kind": o["kind"], "namespace": list(o["namespace"]), "name": o["name"]}
            for o in db.get("sharedObjects") or []
        ],
    }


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
        raise NotebooksError(403, "You are not a member of that team.", "not_a_member")

    def _resolve_database(self, me: dict, team: str, environment: str, database: str):
        """Find an owned or shared database accessible to this team in this environment, or None."""
        for db in me.get("databases", []):
            if db["team"] == team and db["environment"] == environment and db["id"] == database:
                return db, False, None
        for db in me.get("sharedDatabases", []):
            if db["environment"] == environment and db["id"] == database:
                recipients = db.get("recipientTeams") or [db.get("sharedWithTeam")]
                if team in recipients:
                    return db, True, db.get("sharedObjects", [])
        return None

    async def _enabled(self, caller, team: str) -> dict:
        return {
            p["environment"]: p
            for p in await self.bridge.team_automation(caller.token, team)
            if p["status"] == "active"
        }

    @staticmethod
    def _environment(me: dict, team: str, environment: str, principal: dict | None) -> dict:
        return {
            "team": team,
            "environment": environment,
            "enabled": principal is not None,
            "enabledBy": principal.get("createdBy") if principal else None,
            "databases": [
                {"id": d["id"], "name": d["name"]}
                for d in me["databases"]
                if d["team"] == team and d["environment"] == environment
            ],
        }

    async def whoami(self, caller) -> dict:
        discovery = await self.bridge.discovery()
        me = await self.bridge.me(caller.token)
        enabled = []
        for membership in me["memberships"]:
            envs = await self._enabled(caller, membership["team"])
            enabled.append({"team": membership["team"], "environments": [e for e in ENVIRONMENTS if e in envs]})
        return {
            "user": {"id": me["user"]["id"], "name": me["user"]["name"]},
            "memberships": [
                {"team": m["team"], "teamName": m["teamName"], "role": m["role"]} for m in me["memberships"]
            ],
            "databases": [
                {k: d[k] for k in ("id", "name", "team", "environment", "status")} for d in me["databases"]
            ],
            "extension": self.settings.extension_id,
            "origin": self.settings.origin,
            "environments": list(ENVIRONMENTS),
            "enabledEnvironments": enabled,
            "userPortalUrl": discovery.get("userPortalUrl", ""),
            "apps": apps(discovery),
            "sharedDatabases": [shared_database(d) for d in me.get("sharedDatabases", [])],
            "examples": list_example_catalog(self.settings.examples_enabled),
        }

    async def environments(self, caller, team: str) -> dict:
        me = await self.bridge.me(caller.token)
        self._membership(me, team)
        enabled = await self._enabled(caller, team)
        return {"environments": [self._environment(me, team, env, enabled.get(env)) for env in ENVIRONMENTS]}

    async def enable_environment(self, caller, team: str, environment: str) -> dict:
        me = await self.bridge.me(caller.token)
        membership = self._membership(me, team)
        if membership["role"] not in ADMINS:
            raise NotebooksError(403, "Only a team administrator can enable Notebooks.", "forbidden_role")
        await self.bridge.enable(caller.token, team, environment)
        enabled = await self._enabled(caller, team)
        return self._environment(me, team, environment, enabled.get(environment))

    async def disable_environment(self, caller, team: str, environment: str) -> dict:
        me = await self.bridge.me(caller.token)
        membership = self._membership(me, team)
        if membership["role"] not in ADMINS:
            raise NotebooksError(403, "Only a team administrator can disable Notebooks.", "forbidden_role")
        principal = (await self._enabled(caller, team)).get(environment)
        if principal:
            await self.bridge.revoke(caller.token, principal["id"])
        await self.launcher.stop_environment(team, environment)
        return self._environment(me, team, environment, None)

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
        found = self._resolve_database(me, team, environment, database)
        if not found:
            raise NotebooksError(
                422, "That database is not available in this team and environment.", "invalid_database"
            )
        db, shared, shared_objects = found
        if db.get("status") not in (None, "ready"):
            raise NotebooksError(409, "This database is not ready yet.", "database_not_ready")
        access = "read" if (shared or membership["role"] not in WRITERS) else "write"
        # The Bridge mints this notebook's tokens later; asking now refuses a start it would never serve.
        await self.bridge.user_catalog_token(
            caller.token, team, environment, access, f"start notebook for {db['name']}"
        )
        workspace = await self.launcher.start(
            owner_subject=caller.subject,
            team=team,
            team_name=membership["teamName"],
            environment=environment,
            database=db["id"],
            database_name=db["name"],
            namespace=namespace or [],
            table=table or "",
            shared_objects=shared_objects if shared else None,
            access=access,
        )
        return workspace.public()

    def _owned(self, caller, notebook: str):
        workspace = self.launcher.workspaces.get(notebook)
        if not workspace or workspace.owner_subject != caller.subject:
            raise NotebooksError(404, "You have no running notebook with that id.", "unknown_notebook")
        return workspace

    async def authorize_workspace(self, caller, notebook: str, *, fresh: bool = False):
        workspace = self._owned(caller, notebook)
        me = await self.bridge.me(caller.token, fresh=fresh)
        membership = self._membership(me, workspace.team)
        if not self._resolve_database(me, workspace.team, workspace.environment, workspace.database):
            raise NotebooksError(403, "You no longer have access to this notebook's database.", "forbidden_role")
        if workspace.access == "write" and (workspace.shared or membership["role"] not in WRITERS):
            raise NotebooksError(403, "Your write access in this team was removed.", "forbidden_role")
        return workspace

    async def stop_notebook(self, caller, notebook: str) -> dict:
        self._owned(caller, notebook)
        await self.launcher.stop(notebook)
        return {"deleted": True, "notebook": notebook}

    async def list_files(self, caller, notebook: str) -> dict:
        workspace = await self.authorize_workspace(caller, notebook)
        return await self.files.files(workspace)

    async def create_file(self, caller, notebook: str, name: str) -> dict:
        workspace = await self.authorize_workspace(caller, notebook)
        return await self.files.create(workspace, name)

    async def copy_example(self, caller, notebook: str, example: str) -> dict:
        workspace = await self.authorize_workspace(caller, notebook)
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
        return {"access_token": issued["accessToken"], "expires_in": int(issued["expiresIn"])}
