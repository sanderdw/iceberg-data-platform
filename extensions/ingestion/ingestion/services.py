"""Every capability of the Ingestion extension, shared by the REST API and the MCP server.

Authorization mirrors the platform's team roles, read from the Bridge on every call:

| Role in the ingestion's team | Allowed |
| --- | --- |
| reader | View ingestions, runs, logs and schedules; validate a definition |
| writer | Also run and preview ingestions and stop runs |
| admin, bucket-admin | Also create, change and delete ingestions, set their secrets and schedules, enable |
|  | environments |

Runs always execute as the team's automation principal for the ingestion's environment, never as
the person or agent that starts them.
"""

import asyncio
import time
from datetime import UTC, datetime

from croniter import croniter

from . import templates, validate
from .config import ENVIRONMENTS
from .errors import IngestionError
from .runs import PREVIEW_TIMEOUT, result_file, written

WRITERS = ("writer", "admin", "bucket-admin")
ADMINS = ("admin", "bucket-admin")
DLT_TABLES = "dlt adds the columns _dlt_load_id and _dlt_id to each table, and child tables named <table>__<field> " \
             "for nested lists. Its own bookkeeping stays with the run, never in your namespace."


def timestamp(value):
    """A stored time (seconds since 1970) as every response shows it: RFC 3339 in UTC with milliseconds."""
    if value is None:
        return None
    return datetime.fromtimestamp(value, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def apps(discovery):
    """The Apps menu's entries (Bridge capability `app-directory`); with an older core, just the user portal."""
    pages = discovery.get("userPortalPages") or (
        [{"id": "portal", "title": "User portal", "url": discovery["userPortalUrl"]}]
        if discovery.get("userPortalUrl") else [])
    return {"workspace": [{k: str(p.get(k, "")) for k in ("id", "title", "url")} for p in pages],
            "extensions": [{k: str(e.get(k) or "") for k in ("id", "title", "purpose", "origin")}
                           for e in discovery.get("extensions") or []]}


class Services:
    def __init__(self, settings, store, bridge, runs, secrets):
        self.settings = settings
        self.store = store
        self.bridge = bridge
        self.runs = runs
        self.secrets = secrets

    # Context and authorization

    async def me(self, caller):
        return await self.bridge.me(caller.token)

    @staticmethod
    def role(me, team):
        return next((m["role"] for m in me["memberships"] if m["team"] == team), None)

    @staticmethod
    def require(role, minimum, what="the ingestion's team"):
        if minimum == "writer" and role not in WRITERS:
            raise IngestionError(403, f"This needs the writer or administrator role in {what}.", "forbidden_role")
        if minimum == "admin" and role not in ADMINS:
            raise IngestionError(403, f"This needs the administrator role in {what}.", "forbidden_role")

    async def ingestion_for(self, caller, ingestion_id, minimum="reader"):
        ingestion = self.store.ingestion(ingestion_id)
        me = await self.me(caller)
        role = self.role(me, ingestion["team"]) if ingestion else None
        if not ingestion or not role:
            raise IngestionError(404, "No such ingestion in your teams.", "unknown_ingestion")
        self.require(role, minimum)
        return ingestion, me, role

    async def run_for(self, caller, run_id, minimum="reader"):
        run = self.store.run(run_id)
        if not run:
            raise IngestionError(404, "No such run in your teams.", "unknown_run")
        try:
            ingestion, me, role = await self.ingestion_for(caller, run["ingestion"], minimum)
        except IngestionError as exc:
            if exc.code == "unknown_ingestion":
                raise IngestionError(404, "No such run in your teams.", "unknown_run") from None
            raise
        return run, ingestion, me, role

    @staticmethod
    def triggered(caller, me):
        return me["user"]["name"], caller.client if caller.agent else ""

    def url(self, ingestion_id):
        return f"{self.settings.origin}/#/ingestions/{ingestion_id}"

    @staticmethod
    def database_name(me, database_id):
        return next((d["name"] for d in me["databases"] if d["id"] == database_id), None)

    def public(self, ingestion, me=None, role=None, last_run=None):
        needed = set(validate.refs(ingestion["source"]))
        stored = set(ingestion["secrets"])
        schedule = self.store.schedule(ingestion["id"])
        return {
            "id": ingestion["id"], "name": ingestion["name"], "description": ingestion["description"],
            "team": ingestion["team"], "environment": ingestion["environment"], "database": ingestion["database"],
            "databaseName": self.database_name(me, ingestion["database"]) if me else None,
            "namespace": ingestion["namespace"], "sourceType": ingestion["source_type"], "source": ingestion["source"],
            "resources": ingestion["resources"], "secretsSet": sorted(stored & needed),
            "secretsMissing": sorted(needed - stored), "revision": ingestion["revision"],
            "createdAt": timestamp(ingestion["created_at"]), "createdBy": ingestion["created_by"],
            "updatedAt": timestamp(ingestion["updated_at"]), "updatedBy": ingestion["updated_by"],
            "role": role, "url": self.url(ingestion["id"]), "schedule": self.public_schedule(schedule),
            "lastRun": self.public_run(last_run) if last_run else None,
        }

    @staticmethod
    def public_schedule(schedule):
        if not schedule:
            return None
        enabled = bool(schedule["enabled"])
        return {"cron": schedule["cron"], "enabled": enabled,
                "nextRunAt": timestamp(schedule["next_run_at"]) if enabled else None,
                "lastRun": schedule["last_run"] or None, "createdBy": schedule["created_by"],
                "createdAt": timestamp(schedule["created_at"])}

    @staticmethod
    def public_run(run, results=False):
        """A run as every response shows it. `results` adds the tables it loaded: for one run, never in a list."""
        summary = run["summary"]
        # The runner's totals. The account the run acted as is not shown, and the tables are the run's results.
        hidden = ("principal", "tables", "preview")
        shown = {
            "id": run["id"], "ingestion": run["ingestion"], "environment": run["environment"], "status": run["status"],
            "preview": bool(summary.get("preview")),
            "triggeredBy": run["triggered_by"], "agent": run["agent"] or None, "scheduled": bool(run["schedule"]),
            "revision": run["revision"], "fullRefresh": bool(run["full_refresh"]),
            "createdAt": timestamp(run["created_at"]), "startedAt": timestamp(run["started_at"]),
            "finishedAt": timestamp(run["finished_at"]), "exitCode": run["exit_code"],
            "summary": {k: (v or None) if k == "error" else v for k, v in summary.items() if k not in hidden},
            "error": run["error"] or None,
        }
        return {**shown, "results": summary.get("tables") or []} if results else shown

    def public_me(self, me, discovery, enabled):
        """Who the caller is, built field by field: the Bridge's answer holds more than this API shows."""
        return {
            "user": {"id": me["user"]["id"], "name": me["user"]["name"]},
            "memberships": [{"team": m["team"], "teamName": m["teamName"], "role": m["role"]}
                            for m in me["memberships"]],
            "databases": [{k: d[k] for k in ("id", "name", "team", "environment", "status")}
                          for d in me["databases"]],
            "extension": self.settings.extension_id, "origin": self.settings.origin,
            "environments": list(ENVIRONMENTS),
            "enabledEnvironments": [{"team": team, "environments": envs} for team, envs in enabled.items()],
            "userPortalUrl": discovery.get("userPortalUrl", ""), "apps": apps(discovery),
        }

    @staticmethod
    def public_environment(me, team, environment, principal):
        """One team environment: whether Ingestion is enabled there, by whom, and the databases it can load into."""
        return {"team": team, "environment": environment, "enabled": principal is not None,
                "enabledBy": principal.get("createdBy") if principal else None,
                "databases": [{"id": d["id"], "name": d["name"]} for d in me["databases"]
                              if d["team"] == team and d["environment"] == environment]}

    # Discovery

    async def enabled(self, caller, teams):
        found = {}
        for team in teams:
            envs = {p["environment"] for p in await self.bridge.team_automation(caller.token, team)}
            found[team] = [env for env in ENVIRONMENTS if env in envs]
        return found

    async def whoami(self, caller):
        me = await self.me(caller)
        discovery = await self.bridge.discovery()
        enabled = await self.enabled(caller, [m["team"] for m in me["memberships"]])
        return {**self.public_me(me, discovery, enabled), "sourceTypes": list(validate.SOURCE_TYPES),
                "allowPrivateSources": self.settings.allow_private}

    async def environments(self, caller, team):
        me = await self.me(caller)
        if not self.role(me, team):
            raise IngestionError(403, "You are not a member of this team.", "not_a_member")
        enabled = {p["environment"]: p for p in await self.bridge.team_automation(caller.token, team)}
        return {"environments": [self.public_environment(me, team, env, enabled.get(env)) for env in ENVIRONMENTS]}

    async def enable_environment(self, caller, team, environment):
        if environment not in ENVIRONMENTS:
            raise IngestionError(422, "Choose development, acceptance or production.", "invalid_request")
        me = await self.me(caller)
        # The Bridge checks that the caller administers the team.
        principal = await self.bridge.enable(caller.token, team, environment)
        return self.public_environment(me, team, environment, principal)

    async def disable_environment(self, caller, team, environment):
        me = await self.me(caller)
        enabled = {p["environment"]: p for p in await self.bridge.team_automation(caller.token, team)}
        if environment not in enabled:
            raise IngestionError(409, "Ingestion is not enabled for this environment.", "environment_not_enabled")
        await self.bridge.revoke(caller.token, enabled[environment]["id"])
        return self.public_environment(me, team, environment, None)

    async def list_templates(self, caller):
        await self.me(caller)
        return {"templates": [{**t, "note": DLT_TABLES} for t in templates.TEMPLATES]}

    # Ingestions

    async def list_ingestions(self, caller, team=None, environment=None):
        me = await self.me(caller)
        roles = {m["team"]: m["role"] for m in me["memberships"]}
        ingestions = [p for p in self.store.ingestions(list(roles))
                     if team in (None, p["team"]) and environment in (None, p["environment"])]
        last = self.store.last_runs([p["id"] for p in ingestions])
        return {"ingestions": [self.public(p, me, roles[p["team"]], last.get(p["id"])) for p in ingestions]}

    async def get_ingestion(self, caller, ingestion_id):
        ingestion, me, role = await self.ingestion_for(caller, ingestion_id)
        runs = self.store.runs(ingestion_id, 10)
        return {**self.public(ingestion, me, role, runs[0] if runs else None),
                "recentRuns": [self.public_run(r) for r in runs], "note": DLT_TABLES}

    def check(self, data, existing=None):
        """An ingestion definition with a change applied, checked as a whole."""
        merged = {"sourceType": existing["source_type"], "source": existing["source"],
                  "resources": existing["resources"]} if existing else {}
        merged.update({k: v for k, v in data.items() if k in ("sourceType", "source", "resources") and v is not None})
        if not merged.get("sourceType") or merged.get("source") is None:
            raise IngestionError(422, "An ingestion needs sourceType and source.", "invalid_ingestion")
        return validate.definition(merged["sourceType"], merged["source"], merged.get("resources"),
                                   allow_private=self.settings.allow_private)

    async def validate_ingestion(self, caller, data):
        me = await self.me(caller)
        checked = await asyncio.to_thread(self.check, data)
        problems = []
        if data.get("team"):
            if not self.role(me, data["team"]):
                problems.append("You are not a member of this team.")
            elif data.get("environment") and data.get("database") and not self.database(
                    me, data["team"], data["environment"], data["database"], raise_=False):
                problems.append("The database is not one of the team's databases in this environment.")
        if data.get("namespace") is not None:
            try:
                validate.namespace(data["namespace"])
            except IngestionError as exc:
                problems.append(str(exc))
        return {"valid": not problems, "problems": problems, "source": checked["source"],
                "resources": checked["resources"], "secretsNeeded": checked["secrets"],
                "resourceNames": checked["resourceNames"], "note": DLT_TABLES}

    @staticmethod
    def database(me, team, environment, database, raise_=True):
        """A team database in one environment, by id or display name."""
        for d in me["databases"]:
            if d["team"] == team and d["environment"] == environment and database in (d["id"], d["name"]):
                return d
        if raise_:
            raise IngestionError(422, "Choose one of the team's databases in this environment.", "invalid_database")
        return None

    async def create_ingestion(self, caller, data):
        me = await self.me(caller)
        team, environment = data["team"], data["environment"]
        self.require(self.role(me, team), "admin", "this team")
        if environment not in ENVIRONMENTS:
            raise IngestionError(422, "Choose development, acceptance or production.", "invalid_request")
        database = self.database(me, team, environment, data["database"])
        checked = await asyncio.to_thread(self.check, data)
        name = validate.ingestion_name(data["name"])
        ingestion = self.store.create_ingestion(
            team=team, environment=environment, name=name, description=(data.get("description") or "")[:500],
            database=database["id"], namespace=validate.namespace(data["namespace"]),
            source_type=data["sourceType"], source=checked["source"], resources=checked["resources"], secrets={},
            created_by=me["user"]["name"])
        if ingestion is None:
            raise IngestionError(409, "An ingestion with this name already exists in this team and environment.",
                                 "name_taken")
        result = self.public(ingestion, me, self.role(me, team))
        if checked["secrets"]:
            result["hint"] = (f"Set {', '.join(checked['secrets'])} with set_secrets before the first run. "
                              "Secrets are write-only.")
        return result

    async def update_ingestion(self, caller, ingestion_id, data, expected_revision=None):
        ingestion, me, role = await self.ingestion_for(caller, ingestion_id, "admin")
        if self.store.active_run(ingestion_id):
            raise IngestionError(409, "The ingestion is running. Change it after the run.", "run_in_progress")
        checked = await asyncio.to_thread(self.check, data, ingestion)
        fields = {"source": checked["source"], "resources": checked["resources"],
                  "updated_by": me["user"]["name"]}
        if data.get("sourceType"):
            fields["source_type"] = data["sourceType"]
        if data.get("name") is not None:
            fields["name"] = validate.ingestion_name(data["name"])
        if data.get("description") is not None:
            fields["description"] = data["description"][:500]
        if data.get("namespace") is not None:
            fields["namespace"] = validate.namespace(data["namespace"])
        if data.get("database") is not None:
            fields["database"] = self.database(me, ingestion["team"], ingestion["environment"], data["database"])["id"]
        hints = []
        # Secrets belong to the place an ingestion connects to: a new host gets none of the old ones.
        before = validate.endpoint_identity(ingestion["source_type"], ingestion["source"])
        if ingestion["secrets"] and checked["endpoint"] != before:
            fields["secrets"] = {}
            hints.append("The ingestion now connects elsewhere, so its secrets were removed. Set them again.")
        else:
            fields["secrets"] = {k: v for k, v in ingestion["secrets"].items() if k in checked["secrets"]}
        # dlt's state describes the old tables; the next run starts from scratch.
        moved = (fields.get("namespace", ingestion["namespace"]) != ingestion["namespace"] or
                 fields.get("database", ingestion["database"]) != ingestion["database"] or
                 fields.get("source_type", ingestion["source_type"]) != ingestion["source_type"])
        if moved:
            hints.append("The ingestion loads into a new place, so its next run starts from scratch.")
        updated = self.store.update_ingestion(ingestion_id, expected_revision, forget_state=moved, **fields)
        if updated is None:
            raise IngestionError(409, "An ingestion with this name already exists in this team and environment.",
                                 "name_taken")
        if updated is False:
            if moved and self.store.active_run(ingestion_id):
                raise IngestionError(409, "The ingestion is running. Change it after the run.", "run_in_progress")
            raise IngestionError(409, "The ingestion changed since you read it. Read it again.", "revision_conflict")
        result = self.public(updated, me, role)
        return {**result, "hint": " ".join(hints)} if hints else result

    async def delete_ingestion(self, caller, ingestion_id, confirm_name):
        ingestion, _, _ = await self.ingestion_for(caller, ingestion_id, "admin")
        if confirm_name != ingestion["name"]:
            raise IngestionError(422, "The confirmation must be the ingestion's exact name.", "confirmation_mismatch")
        if self.store.active_run(ingestion_id):
            raise IngestionError(409, "The ingestion is running. Stop the run first.", "run_in_progress")
        for run in self.store.runs(ingestion_id, 100_000):
            await self.runs.discard(run["id"])
        self.store.delete_ingestion(ingestion_id)
        return {"deleted": True, "ingestion": ingestion_id,
                "note": "Tables the ingestion loaded stay in the database, with their data and properties."}

    async def set_secrets(self, caller, ingestion_id, values):
        """Set, replace or (with null) remove secrets. Their values are never returned."""
        ingestion, me, role = await self.ingestion_for(caller, ingestion_id, "admin")
        needed = set(validate.refs(ingestion["source"]))
        validate.secret_values(values, needed)
        validate.secret_url(ingestion["source_type"], ingestion["source"], values, self.settings.allow_private)
        stored = dict(ingestion["secrets"])
        for name, value in values.items():
            if value is None:
                stored.pop(name, None)
            else:
                stored[name] = self.secrets.seal(name, value)
        self.store.update_ingestion(ingestion_id, None, secrets=stored, updated_by=me["user"]["name"])
        return self.public(self.store.ingestion(ingestion_id), me, role)

    # Runs

    async def run_ingestion(self, caller, ingestion_id, full_refresh=False, wait=0):
        ingestion, me, _ = await self.ingestion_for(caller, ingestion_id, "writer")
        triggered_by, agent = self.triggered(caller, me)
        run = await self.start_run(ingestion, triggered_by=triggered_by, agent=agent, full_refresh=full_refresh)
        if wait:
            run = await self.runs.wait(run["id"], wait)
        return self.public_run(run, results=True)

    async def preview_ingestion(self, caller, ingestion_id, limit=10):
        """Fetch the first page of each resource with the ingestion's secrets and show the tables a run would write,
        without writing them. The preview is recorded as a run, with a read-only catalog token."""
        ingestion, me, _ = await self.ingestion_for(caller, ingestion_id, "writer")
        triggered_by, agent = self.triggered(caller, me)
        run = await self.start_run(ingestion, triggered_by=triggered_by, agent=agent, preview=limit)
        run = await self.runs.wait(run["id"], PREVIEW_TIMEOUT + 60)
        result = await asyncio.to_thread(result_file, self.runs.artifacts / run["id"])
        tables = [{**{k: v for k, v in written(t).items() if k != "rows"}, "rowsFetched": int(t.get("rows") or 0),
                   "rows": t.get("sample") or []}
                  for t in (result.get("tables") or [])[:500] if isinstance(t, dict)] if result.get("preview") else []
        return {"run": run["id"], "status": run["status"], "tables": tables, "error": run["error"] or None}

    async def start_run(self, ingestion, *, triggered_by, agent="", schedule="", full_refresh=False, preview=0):
        missing = sorted(set(validate.refs(ingestion["source"])) - set(ingestion["secrets"]))
        if missing:
            raise IngestionError(409, f"Set the secrets {', '.join(missing)} first.", "secrets_missing")
        if self.store.active_run(ingestion["id"]):
            raise IngestionError(409, "This ingestion is already running.", "run_in_progress")
        # The definition is checked again: the platform's address rules may have changed since it was saved.
        await asyncio.to_thread(validate.definition, ingestion["source_type"], ingestion["source"],
                                ingestion["resources"], allow_private=self.settings.allow_private)
        principal = await self.bridge.principal_for(ingestion["team"], ingestion["environment"])
        return self.runs.start(ingestion=ingestion, principal=principal, triggered_by=triggered_by, agent=agent,
                               schedule=schedule, full_refresh=full_refresh, preview=preview)

    async def list_runs(self, caller, ingestion_id, limit=20):
        await self.ingestion_for(caller, ingestion_id)
        return {"runs": [self.public_run(r) for r in self.store.runs(ingestion_id, limit)]}

    async def get_run(self, caller, run_id, wait=0):
        """The run with its results. `wait` holds the answer until the run is final, for at most that many seconds."""
        run, _, _, _ = await self.run_for(caller, run_id)
        if wait and run["status"] in ("queued", "running"):
            run = await self.runs.wait(run_id, wait)
        return self.public_run(run, results=True)

    async def get_run_logs(self, caller, run_id, limit=500):
        run, _, _, _ = await self.run_for(caller, run_id)
        return {"run": run_id, "status": run["status"], "lines": await self.runs.logs(run_id, limit)}

    async def cancel_run(self, caller, run_id):
        run, _, _, _ = await self.run_for(caller, run_id, "writer")
        if run["status"] not in ("queued", "running"):
            raise IngestionError(409, "The run has already finished.", "run_finished")
        await self.runs.cancel(run_id)
        return {"cancelling": True, "run": run_id}

    # Schedules

    async def set_schedule(self, caller, ingestion_id, cron, enabled=True):
        _, me, _ = await self.ingestion_for(caller, ingestion_id, "admin")
        if not croniter.is_valid(cron) or len(cron.split()) != 5:
            raise IngestionError(422, "Give a five-field cron expression in UTC, such as '0 5 * * *'.",
                                 "invalid_cron")
        now = time.time()
        if self.too_often(cron, now):
            raise IngestionError(422, "Schedules run at most every 5 minutes.", "invalid_cron")
        schedule = self.store.set_schedule(ingestion_id, cron=cron, enabled=int(enabled),
                                           next_run_at=croniter(cron, now).get_next(float),
                                           created_by=me["user"]["name"])
        return self.public_schedule(schedule)

    @staticmethod
    def too_often(cron, now):
        times = croniter(cron, now)
        first, second = times.get_next(float), times.get_next(float)
        return second - first < 300

    async def delete_schedule(self, caller, ingestion_id):
        await self.ingestion_for(caller, ingestion_id, "admin")
        if not self.store.delete_schedule(ingestion_id):
            raise IngestionError(404, "This ingestion has no schedule.", "no_schedule")
        return {"deleted": True, "ingestion": ingestion_id}
