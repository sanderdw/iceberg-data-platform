"""Every capability of the Machine Learning extension, shared by the REST API, the MCP server and the chat agent.

Authorization mirrors the platform's team roles, read from the Bridge on every call:

| Role in the team | Allowed |
| --- | --- |
| reader | View profiles, plans, runs, models and their reports; validate a plan |
| writer | Also profile tables, write plans, train, set thresholds, score tables and promote to acceptance |
| admin, bucket-admin | Also enable environments, promote to production and delete models |

Runs always execute as the team's automation principal for the environment, never as the person or
agent that starts them.
"""

import re
import time
from datetime import UTC, datetime

from . import plan as plans
from .config import ENVIRONMENTS, VERSION
from .errors import MlError
from .glossary import glossary
from .store import new_id

WRITERS = ("writer", "admin", "bucket-admin")
ADMINS = ("admin", "bucket-admin")
NAME = re.compile(r"^[A-Za-z0-9_\-]{1,128}$")
PLAN_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._\-]{0,63}$")
VERSION_SUFFIX = re.compile(r"[\s_-]+v(?:ersion)?[\s_-]*\d+$", re.IGNORECASE)
NEXT = {"development": "acceptance", "acceptance": "production"}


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
    def __init__(self, settings, store, bridge, runs=None, catalog=None):
        self.settings = settings
        self.store = store
        self.bridge = bridge
        self.runs = runs
        self.catalog = catalog
        if runs is not None:
            runs.on_success["train"] = self.trained

    # Context and authorization

    async def me(self, caller, *, fresh=False):
        return await self.bridge.me(caller.token, fresh=fresh)

    @staticmethod
    def role(me, team):
        return next((m["role"] for m in me["memberships"] if m["team"] == team), None)

    @staticmethod
    def require(role, minimum, what="the team"):
        if minimum == "writer" and role not in WRITERS:
            raise MlError(403, f"This needs the writer or administrator role in {what}.", "forbidden_role")
        if minimum == "admin" and role not in ADMINS:
            raise MlError(403, f"This needs the administrator role in {what}.", "forbidden_role")

    def member(self, me, team, minimum="reader", environment=None):
        """The caller's role; writing in production needs a team administrator, as promoting there does."""
        role = self.role(me, team)
        if not role:
            raise MlError(403, "You are not a member of this team.", "not_a_member")
        self.require(role, "admin" if minimum == "writer" and environment == "production" else minimum,
                     "the team" + (" for production" if environment == "production" else ""))
        return role

    @staticmethod
    def environment(value):
        if value not in ENVIRONMENTS:
            raise MlError(422, "Choose development, acceptance or production.", "invalid_request")
        return value

    @staticmethod
    def triggered(caller, me):
        return me["user"]["name"], caller.client if caller.agent else ""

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
        """One team environment: whether Machine Learning is enabled there, by whom, and its databases."""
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
        return {**self.public_me(me, discovery, enabled),
                "limits": {"maxRows": self.settings.max_rows, "maxColumns": self.settings.max_columns,
                           "searchMinutes": self.settings.search_minutes, "maxModelMb": self.settings.max_model_mb}}

    async def environments(self, caller, team):
        me = await self.me(caller)
        self.member(me, team)
        enabled = {p["environment"]: p for p in await self.bridge.team_automation(caller.token, team)}
        return {"environments": [self.public_environment(me, team, env, enabled.get(env)) for env in ENVIRONMENTS]}

    async def enable_environment(self, caller, team, environment):
        self.environment(environment)
        me = await self.me(caller)
        # The Bridge checks that the caller administers the team.
        principal = await self.bridge.enable(caller.token, team, environment)
        return self.public_environment(me, team, environment, principal)

    async def disable_environment(self, caller, team, environment):
        me = await self.me(caller)
        enabled = {p["environment"]: p for p in await self.bridge.team_automation(caller.token, team)}
        if environment not in enabled:
            raise MlError(409, "Machine Learning is not enabled for this environment.", "environment_not_enabled")
        await self.bridge.revoke(caller.token, enabled[environment]["id"])
        return self.public_environment(me, team, environment, None)

    async def list_source_tables(self, caller, team, environment, database):
        """The tables and views of one of the team's databases, or of one shared with it, in an environment."""
        self.environment(environment)
        me = await self.me(caller)
        self.member(me, team)
        own = self.own_database(me, team, environment, database)
        shared = next((d for d in me.get("sharedDatabases") or [] if d.get("sharedWithTeam") == team and
                       d["environment"] == environment and database in (d["id"], d["name"])), None)
        if not own and not shared:
            me = await self.me(caller, fresh=True)
            own = self.own_database(me, team, environment, database)
        found = own or shared
        if not found:
            raise MlError(422, "Choose one of the team's databases in this environment, or one shared with the team "
                               "there.", "invalid_database")
        principal = await self.bridge.principal_for(team, environment)
        tables = await self.catalog.tables(principal["id"], found["id"])
        if shared and not own:
            allowed = {(tuple(o["namespace"]), o["name"]) for o in shared["sharedObjects"]}
            tables = [t for t in tables if (tuple(t["namespace"]), t["name"]) in allowed]
        return {"database": found["id"], "databaseName": found["name"], "shared": bool(shared and not own),
                "tables": [t for t in tables if t["namespace"] != ["ml"]]}

    async def get_glossary(self, caller):
        await self.me(caller)
        return glossary()

    # Sources: a table or view of the team's own databases in the environment, or one shared with the team there.

    @staticmethod
    def own_database(me, team, environment, database):
        for d in me["databases"]:
            if d["team"] == team and d["environment"] == environment and database in (d["id"], d["name"]):
                return d
        return None

    def source_for(self, me, team, environment, database, namespace, table):
        namespace = [str(p) for p in namespace]
        if not namespace or not all(NAME.fullmatch(p) for p in namespace) or not NAME.fullmatch(table or ""):
            raise MlError(422, "Give the namespace as a list of names and the table's name.", "invalid_source")
        own = self.own_database(me, team, environment, database)
        if own:
            return {"database": own["id"], "databaseName": own["name"], "namespace": namespace, "table": table,
                    "shared": False}
        for shared in me.get("sharedDatabases") or []:
            if shared.get("sharedWithTeam") == team and shared["environment"] == environment and \
                    database in (shared["id"], shared["name"]):
                if not any(o["namespace"] == namespace and o["name"] == table for o in shared["sharedObjects"]):
                    raise MlError(404, "That table is not shared with this team.", "unknown_source")
                return {"database": shared["id"], "databaseName": shared["name"], "namespace": namespace,
                        "table": table, "shared": True}
        raise MlError(422, "Choose one of the team's databases in this environment, or one shared with the team "
                           "there.", "invalid_database")

    async def fresh_source(self, caller, me, team, environment, database, namespace, table):
        """source_for, asking the Bridge again when the database is unknown: it may have been created just now."""
        try:
            return self.source_for(me, team, environment, database, namespace, table), me
        except MlError as exc:
            if exc.code != "invalid_database":
                raise
        me = await self.me(caller, fresh=True)
        return self.source_for(me, team, environment, database, namespace, table), me

    def limits(self):
        s = self.settings
        return {"maxRows": s.max_rows, "profileRows": s.profile_rows, "maxColumns": s.max_columns,
                "examples": s.llm_examples, "searchMinutes": s.search_minutes, "maxModelMb": s.max_model_mb,
                "maxTrials": s.max_trials}

    def url(self, kind, id):
        return f"{self.settings.origin}/#/{kind}/{id}"

    def public_run(self, run):
        """A run as every response shows it."""
        summary = {k: v for k, v in (run["summary"] or {}).items() if v is not None}
        return {
            "id": run["id"], "kind": run["kind"], "team": run["team"], "environment": run["environment"],
            "status": run["status"], "source": run["source"] or None, "plan": run["plan"] or None,
            "planVersion": run["plan_version"], "model": run["model"] or None, "output": run["target"] or None,
            "acceptedVerdict": run["accepted_verdict"] or None, "triggeredBy": run["triggered_by"],
            "agent": run["agent"] or None, "createdAt": timestamp(run["created_at"]),
            "startedAt": timestamp(run["started_at"]), "finishedAt": timestamp(run["finished_at"]),
            "summary": summary, "error": run["error"] or None, "url": self.url("runs", run["id"]),
        }

    async def run_for(self, caller, run_id, minimum="reader"):
        run = self.store.run(run_id)
        me = await self.me(caller)
        role = self.role(me, run["team"]) if run else None
        if not run or not role:
            raise MlError(404, "No such run in your teams.", "unknown_run")
        self.member(me, run["team"], minimum, run["environment"])
        return run, me

    async def launch(self, kind, me, caller, team, environment, job, access, **fields):
        principal = await self.bridge.principal_for(team, environment)
        triggered_by, agent = self.triggered(caller, me)
        run = self.store.create_run(kind=kind, team=team, environment=environment, triggered_by=triggered_by,
                                    agent=agent, **fields)
        if run is None:
            raise MlError(409, "This plan is already training. Wait for it, or cancel that run.", "run_in_progress")
        scope = await self.bridge.scope(principal["id"])
        readable = {d["id"] for d in scope.get("databases", [])} | {d["id"] for d in scope.get("sharedDatabases", [])}
        if job["source"]["database"] not in readable:
            self.store.update_run(run["id"], status="error", finished_at=time.time(),
                                  error="The team's service account cannot read that database.")
            raise MlError(409, "The team's service account cannot read that database in this environment.",
                          "database_gone")
        self.runs.start(run, principal, {"kind": kind, "environment": environment, "limits": self.limits(),
                                         "extensionVersion": VERSION, **job}, access)
        return run

    # Profiles

    async def profile_table(self, caller, team, environment, database, namespace, table, target=None,
                            prediction_time=None, wait=0):
        self.environment(environment)
        me = await self.me(caller)
        self.member(me, team, "writer", environment)
        source, me = await self.fresh_source(caller, me, team, environment, database, namespace, table)
        for name in (target, prediction_time):
            if name is not None and not NAME.fullmatch(name):
                raise MlError(422, "Name the target and the prediction time by their column names.", "invalid_request")
        job = {"source": {k: source[k] for k in ("database", "namespace", "table")},
               "profile": {"target": target, "predictionTime": prediction_time}}
        run = await self.launch("profile", me, caller, team, environment, job, "read", source=source,
                                summary={"target": target, "predictionTime": prediction_time})
        if wait:
            run = await self.runs.wait(run["id"], wait)
        return self.public_run(self.store.run(run["id"]))

    async def profile_for(self, caller, profile_id, status=404, code="unknown_profile"):
        """A profile's run, by the profile's id (its run's id); `code` when it is no profile of the caller's teams."""
        try:
            run, _ = await self.run_for(caller, profile_id)
        except MlError as exc:
            if exc.code != "unknown_run":
                raise
            run = None
        if not run or run["kind"] != "profile":
            raise MlError(status, "No such profile in your teams.", code)
        return run

    async def get_profile(self, caller, profile_id, wait=0):
        run = await self.profile_for(caller, profile_id)
        if wait and run["status"] in ("queued", "running"):
            run = await self.runs.wait(profile_id, wait)
        result = self.store.result(profile_id) if run["status"] == "success" else None
        return {"run": self.public_run(run), **profile_view(result)}

    # Runs

    async def list_runs(self, caller, team=None, environment=None, plan=None, kind=None, limit=20):
        me = await self.me(caller)
        teams = [m["team"] for m in me["memberships"] if team in (None, m["team"])]
        runs = self.store.runs(teams, plan=plan, kind=kind, environment=environment, limit=limit)
        return {"runs": [self.public_run(r) for r in runs]}

    async def get_run(self, caller, run_id, wait=0):
        run, _ = await self.run_for(caller, run_id)
        if wait and run["status"] in ("queued", "running"):
            run = await self.runs.wait(run_id, wait)
        shown = self.public_run(run)
        if run["kind"] == "score" and run["status"] == "success":
            result = self.store.result(run_id)
            if isinstance(result, dict) and result.get("inspection"):
                shown["inspection"] = result["inspection"]
        return shown

    async def get_run_logs(self, caller, run_id, limit=500):
        run, _ = await self.run_for(caller, run_id)
        return {"run": run_id, "status": run["status"], "lines": await self.runs.logs(run_id, limit)}

    async def cancel_run(self, caller, run_id):
        run, _ = await self.run_for(caller, run_id, "writer")
        if run["status"] not in ("queued", "running"):
            raise MlError(409, "The run has already finished.", "run_finished")
        await self.runs.cancel(run_id)
        return {"cancelling": True, "run": run_id}

    # Plans

    def check_plan(self, document):
        return plans.check(document, self.settings.search_minutes)

    async def validate_plan(self, caller, document, team=None, environment=None, profile=None):
        """Whether a plan can train, and what the profile's findings say about it. Nothing is saved."""
        me = await self.me(caller)
        problems, warnings = [], []
        try:
            plan = self.check_plan(document)
        except MlError as exc:
            return {"valid": False, "problems": [{"field": (exc.detail or {}).get("field", "plan"),
                                                  "message": str(exc), "code": exc.code}],
                    "warnings": [], "plan": None}
        if team and environment and plan.get("source"):
            try:
                self.member(me, team)
                self.source_for(me, team, environment, plan["source"]["database"], plan["source"]["namespace"],
                                plan["source"]["table"])
            except MlError as exc:
                problems.append({"field": "source", "message": str(exc), "code": exc.code})
        if profile:
            run = await self.profile_for(caller, profile, 422, "invalid_profile")
            found, warned = plans.against_profile(plan, self.store.result(profile) if run["status"] == "success"
                                                  else None)
            problems += found
            warnings += warned
        return {"valid": not problems, "problems": problems, "warnings": warnings, "plan": plan}

    def latest_profile(self, team, environment, plan):
        """The newest successful profile of the plan's table with its target, as the runner stored it, or None."""
        source = plan.get("source") or {}
        wanted = (source.get("database"), tuple(source.get("namespace") or ()), source.get("table"))
        for run in self.store.runs([team], kind="profile", environment=environment, limit=50):
            found = run.get("source") or {}
            if run["status"] == "success" and (run.get("summary") or {}).get("target") == plan["target"] and \
                    (found.get("database"), tuple(found.get("namespace") or ()), found.get("table")) == wanted:
                return self.store.result(run["id"])
        return None

    def fits_profile(self, team, environment, plan):
        """Refuse a plan whose metric cannot judge its target, before it is saved or trained."""
        problem = plans.metric_fit(plan, (self.latest_profile(team, environment, plan) or {}).get("target") or {})
        if problem:
            raise MlError(422, problem["message"], "invalid_plan", {"field": "metric"})

    def plan_for_view(self, plan, me, role, versions=False):
        version = self.store.version(plan["id"], plan["version"])
        runs = self.store.runs([plan["team"]], plan=plan["id"], kind="train", limit=1)
        models = self.store.models([plan["team"]], plan=plan["id"])
        shown = {
            "id": plan["id"], "name": plan["name"], "team": plan["team"], "environment": plan["environment"],
            "database": plan["database"], "databaseName": next((d["name"] for d in me["databases"]
                                                                if d["id"] == plan["database"]), None),
            "version": plan["version"], "document": version["document"], "interview": plan["interview"],
            "promotedFrom": plan["promoted_from"] or None, "createdAt": timestamp(plan["created_at"]),
            "createdBy": plan["created_by"], "updatedAt": timestamp(plan["updated_at"]),
            "updatedBy": plan["updated_by"], "role": role, "url": self.url("plans", plan["id"]),
            "lastRun": self.public_run(runs[0]) if runs else None,
            "latestModel": self.public_model(models[0], me) if models else None,
        }
        if versions:
            shown["versions"] = [{"version": v["version"], "createdAt": timestamp(v["created_at"]),
                                  "createdBy": v["created_by"]} for v in self.store.versions(plan["id"])]
            shown["models"] = [self.public_model(m, me) for m in models]
        return shown

    async def plan_for(self, caller, plan_id, minimum="reader"):
        plan = self.store.plan(plan_id)
        me = await self.me(caller)
        role = self.role(me, plan["team"]) if plan else None
        if not plan or not role:
            raise MlError(404, "No such plan in your teams.", "unknown_plan")
        self.member(me, plan["team"], minimum, plan["environment"])
        return plan, me, role

    @staticmethod
    def interview(answers):
        if answers is None:
            return None
        if not isinstance(answers, dict) or set(answers) - set(plans.TOPICS):
            raise MlError(422, f"The interview has the topics {', '.join(plans.TOPICS)}.", "invalid_request")
        return {k: str(v)[:1000] for k, v in answers.items() if v is not None}

    def plan_name(self, value):
        if not isinstance(value, str) or not PLAN_NAME.fullmatch(value.strip()):
            raise MlError(422, "A plan's name is up to 64 letters, digits, spaces, '.', '_' or '-'.", "invalid_request")
        # A model is named "<plan> v<version>", so a version at the end of the plan's name would show twice.
        name = value.strip()
        while (shorter := VERSION_SUFFIX.sub("", name)) != name and shorter:
            name = shorter
        return name

    async def create_plan(self, caller, team, environment, name, document, interview=None, database=None):
        self.environment(environment)
        me = await self.me(caller)
        role = self.member(me, team, "writer", environment)
        plan = self.check_plan(document)
        if not plan.get("source"):
            raise MlError(422, "source: the plan needs the table it trains on.", "invalid_plan", {"field": "source"})
        source, me = await self.fresh_source(caller, me, team, environment, plan["source"]["database"],
                                             plan["source"]["namespace"], plan["source"]["table"])
        plan["source"]["database"] = source["database"]
        self.fits_profile(team, environment, plan)
        output = database or (None if source["shared"] else source["database"])
        found = self.own_database(me, team, environment, output) if output else None
        if not found:
            raise MlError(422, "Choose one of the team's own databases in this environment for the model and its "
                               "results (database).", "invalid_database")
        created = self.store.create_plan(plan, team=team, environment=environment, name=self.plan_name(name),
                                         database=found["id"], interview=self.interview(interview) or {},
                                         created_by=me["user"]["name"])
        if created is None:
            raise MlError(409, "A plan with this name already exists in this team and environment.", "name_taken")
        return self.plan_for_view(created, me, role)

    async def update_plan(self, caller, plan_id, document=None, name=None, interview=None, expected_version=None):
        current, me, role = await self.plan_for(caller, plan_id, "writer")
        fields = {}
        if name is not None:
            fields["name"] = self.plan_name(name)
        if interview is not None:
            fields["interview"] = {**current["interview"], **self.interview(interview)}
        checked = None
        if document is not None:
            checked = self.check_plan(document)
            if not checked.get("source"):
                checked["source"] = self.store.version(plan_id, current["version"])["document"].get("source")
            source = self.source_for(me, current["team"], current["environment"], checked["source"]["database"],
                                     checked["source"]["namespace"], checked["source"]["table"])
            checked["source"]["database"] = source["database"]
            self.fits_profile(current["team"], current["environment"], checked)
            if checked == self.store.version(plan_id, current["version"])["document"]:
                checked = None  # the same plan: no new version
        updated = self.store.update_plan(plan_id, me["user"]["name"], checked, expected_version, **fields)
        if updated is None:
            raise MlError(409, "A plan with this name already exists in this team and environment.", "name_taken")
        if updated is False:
            raise MlError(409, "The plan changed since you read it. Read it again.", "version_conflict")
        return self.plan_for_view(updated, me, role)

    async def list_plans(self, caller, team=None, environment=None):
        me = await self.me(caller)
        roles = {m["team"]: m["role"] for m in me["memberships"]}
        found = [p for p in self.store.plans(list(roles)) if team in (None, p["team"]) and
                 environment in (None, p["environment"])]
        return {"plans": [self.plan_for_view(p, me, roles[p["team"]]) for p in found]}

    async def get_plan(self, caller, plan_id):
        plan, me, role = await self.plan_for(caller, plan_id)
        return self.plan_for_view(plan, me, role, versions=True)

    async def delete_plan(self, caller, plan_id, confirm_name):
        """Delete a plan with its versions, runs and models here; what it wrote to the database stays."""
        plan, me, _ = await self.plan_for(caller, plan_id)
        self.member(me, plan["team"], "writer" if plan["environment"] == "development" else "admin")
        if confirm_name != plan["name"]:
            raise MlError(422, "The confirmation must be the plan's exact name.", "confirmation_mismatch")
        if self.store.active_training(plan_id) or any(
                r["status"] in ("queued", "running") for r in self.store.runs([plan["team"]], plan=plan_id)):
            raise MlError(409, "The plan has a run in progress. Wait for it or cancel it first.", "run_in_progress")
        self.store.delete_plan(plan_id)
        return {"deleted": True, "plan": plan_id,
                "note": "Its tables in the ml namespace, its model files and its predictions stay in the database."}

    async def train_plan(self, caller, plan_id, version=None, wait=0):
        """Approve a plan version and train it: the person who calls this approves the plan."""
        plan, me, _ = await self.plan_for(caller, plan_id, "writer")
        version = version or plan["version"]
        stored = self.store.version(plan_id, version)
        if not stored:
            raise MlError(404, "The plan has no such version.", "unknown_version")
        document = self.check_plan(stored["document"])  # the rules may be stricter now than when it was saved
        source = self.source_for(me, plan["team"], plan["environment"], document["source"]["database"],
                                 document["source"]["namespace"], document["source"]["table"])
        if not self.own_database(me, plan["team"], plan["environment"], plan["database"]):
            raise MlError(409, "The plan's database is not one of the team's in this environment any more.",
                          "database_gone")
        self.fits_profile(plan["team"], plan["environment"], document)
        model_id = new_id("model")
        job = {"source": {k: source[k] for k in ("database", "namespace", "table")}, "modelId": model_id,
               "team": plan["team"], "plan": {"id": plan["id"], "name": plan["name"], "version": version,
                                              "document": document},
               "output": {"database": plan["database"]}, "approvedBy": me["user"]["name"],
               "triggeredBy": me["user"]["name"], "url": self.url("models", model_id)}
        run = await self.launch("train", me, caller, plan["team"], plan["environment"], job, "write", source=source,
                                plan=plan_id, plan_version=version, model=model_id,
                                summary={"approvedBy": me["user"]["name"]})
        if wait:
            run = await self.runs.wait(run["id"], wait)
        return self.public_run(self.store.run(run["id"]))

    async def trained(self, run, result):
        """After a successful training run: the model, with its report, in this extension's store."""
        model = result.get("model") or {}
        plan = self.store.plan(run["plan"])
        if not plan or not model.get("id"):
            return {}
        self.store.create_model(
            model["id"], team=run["team"], environment=run["environment"], plan=run["plan"],
            plan_version=run["plan_version"], run=run["id"], database=plan["database"],
            name=f"{plan['name']} v{run['plan_version']}", problem=model["problem"], verdict=model["verdict"],
            threshold=model.get("threshold"), report={**result.get("report", {}), "model": model,
                                                      "published": result.get("published")},
            created_by=run["triggered_by"])
        return {"model": model["id"], "published": result.get("published")}

    # Models

    def public_model(self, model, me=None):
        report = model["report"] or {}
        test = report.get("test") or {}
        return {
            "id": model["id"], "name": model["name"], "team": model["team"], "environment": model["environment"],
            "plan": model["plan"], "planVersion": model["plan_version"], "run": model["run"],
            "database": model["database"], "databaseName": next((d["name"] for d in (me or {}).get("databases", [])
                                                                 if d["id"] == model["database"]), None),
            "problem": model["problem"], "target": (report.get("data") or {}).get("target"),
            "candidate": (report.get("model") or {}).get("candidate"), "verdict": model["verdict"],
            "metric": test.get("metric"), "testScore": test.get("value"), "baselineScore": test.get("baseline"),
            "skill": test.get("skill"), "threshold": model["threshold"], "thresholdBy": model["threshold_by"] or None,
            "createdAt": timestamp(model["created_at"]), "createdBy": model["created_by"],
            "url": self.url("models", model["id"]),
        }

    async def model_for(self, caller, model_id, minimum="reader"):
        model = self.store.model(model_id)
        me = await self.me(caller)
        role = self.role(me, model["team"]) if model else None
        if not model or not role:
            raise MlError(404, "No such model in your teams.", "unknown_model")
        self.member(me, model["team"], minimum, model["environment"])
        return model, me

    async def list_models(self, caller, team=None, environment=None, plan=None):
        me = await self.me(caller)
        teams = [m["team"] for m in me["memberships"] if team in (None, m["team"])]
        return {"models": [self.public_model(m, me) for m in self.store.models(teams, plan=plan,
                                                                               environment=environment)]}

    async def get_model(self, caller, model_id):
        """A model with its report: the data as the model saw it, the candidates, the verdict, the findings, and
        for a promoted plan the same plan's model in the environment it came from."""
        model, me = await self.model_for(caller, model_id)
        report = dict(model["report"] or {})
        report.pop("model", None)
        plan = self.store.plan(model["plan"])
        comparison = None
        if plan and plan["promoted_from"]:
            earlier = next(iter(self.store.models([model["team"]], plan=plan["promoted_from"])), None)
            if earlier:
                comparison = self.compare(model, earlier, me)
        return {**self.public_model(model, me), "report": report,
                "findings": public_findings(report.pop("findings", [])), "comparison": comparison}

    def compare(self, model, earlier, me):
        """This model next to the one in the previous environment; a skill difference above 0.1 is clear."""
        mine, theirs = self.public_model(model, me), self.public_model(earlier, me)
        difference = None
        if mine["skill"] is not None and theirs["skill"] is not None:
            difference = round(mine["skill"] - theirs["skill"], 4)
        return {"model": theirs["id"], "environment": theirs["environment"], "verdict": theirs["verdict"],
                "metric": theirs["metric"], "testScore": theirs["testScore"], "skill": theirs["skill"],
                "skillDifference": difference, "clearDifference": difference is not None and abs(difference) > 0.1}

    async def set_threshold(self, caller, model_id, threshold):
        model, me = await self.model_for(caller, model_id, "writer")
        if model["problem"] != "classification" or (model["report"].get("model") or {}).get("threshold") is None:
            raise MlError(409, "Only a yes/no model has a threshold.", "no_threshold")
        if not 0.0 < threshold < 1.0:
            raise MlError(422, "A threshold lies between 0 and 1.", "invalid_request")
        updated = self.store.update_model(model_id, threshold=round(float(threshold), 4),
                                          threshold_by=me["user"]["name"])
        return self.public_model(updated, me)

    async def score_table(self, caller, model_id, database, namespace, table, output, accept_verdict=None, wait=0):
        """Write the model's predictions for a table; a model that is not usable only when the verdict is accepted."""
        model, me = await self.model_for(caller, model_id, "writer")
        source, me = await self.fresh_source(caller, me, model["team"], model["environment"], database, namespace,
                                             table)
        target = {"namespace": [str(p) for p in output.get("namespace") or []], "table": output.get("table")}
        if not target["namespace"] or not all(NAME.fullmatch(p) for p in target["namespace"]) or \
                not NAME.fullmatch(target["table"] or "") or target["namespace"] == ["ml"]:
            raise MlError(422, "output: a namespace and a table name for the predictions, not in the ml namespace.",
                          "invalid_request")
        if model["verdict"] != "usable" and accept_verdict != model["verdict"]:
            raise MlError(409, f"This model's verdict is {model['verdict']}. Read why in its report first; to score "
                               f"with it anyway, pass accept_verdict={model['verdict']}. The predictions table is "
                               "then marked with a warning.", "verdict_not_accepted",
                          {"verdict": model["verdict"]})
        plan = self.store.plan(model["plan"])
        document = self.store.version(model["plan"], model["plan_version"])["document"] if plan else {}
        report = model["report"] or {}
        split = document.get("split") or {}
        time_column = split.get("column") if split.get("kind") == "time" else None
        job = {"source": {k: source[k] for k in ("database", "namespace", "table")}, "team": model["team"],
               "model": {"id": model["id"], "name": model["name"], "database": model["database"],
                         "target": (report.get("data") or {}).get("target"),
                         "residualQuantiles": (report.get("inspection") or {}).get("residualQuantiles"),
                         "threshold": model["threshold"], "verdict": model["verdict"],
                         "accepted": me["user"]["name"] if model["verdict"] != "usable" else None},
               "output": {"database": model["database"], **target}, "keys": document.get("keys") or [],
               "timeColumn": time_column,
               "importance": report.get("importance") or [], "url": self.url("models", model["id"]),
               "trainingTable": {"database": document["source"]["database"], "namespace": document["source"][
                   "namespace"], "name": document["source"]["table"]} if document.get("source") else None}
        run = await self.launch("score", me, caller, model["team"], model["environment"], job, "write", source=source,
                                plan=model["plan"], plan_version=model["plan_version"], model=model["id"],
                                target={"database": model["database"], **target},
                                accepted_verdict=model["verdict"] if model["verdict"] != "usable" else "")
        if wait:
            run = await self.runs.wait(run["id"], wait)
        return self.public_run(self.store.run(run["id"]))

    async def delete_model(self, caller, model_id, confirm_name):
        """Remove a model: its row in ml.models and its report here. Its runs, metrics and findings stay as history,
        and so do predictions it wrote."""
        model, me = await self.model_for(caller, model_id, "admin")
        if confirm_name != model["name"]:
            raise MlError(422, "The confirmation must be the model's exact name.", "confirmation_mismatch")
        job = {"source": {"database": model["database"], "namespace": ["ml"], "table": "models"}, "team": model["team"],
               "model": {"id": model["id"]}, "output": {"database": model["database"]}}
        run = await self.launch("delete", me, caller, model["team"], model["environment"], job, "write",
                                plan=model["plan"], model=model["id"])
        run = await self.runs.wait(run["id"], 120)
        if run["status"] != "success":
            raise MlError(502, "The model's row in ml.models could not be removed: " + (run["error"] or run["status"]),
                          "delete_failed")
        self.store.delete_model(model_id)
        return {"deleted": True, "model": model_id,
                "note": "Its training runs, metrics, findings and any predictions it wrote stay in the database."}

    # Promotion: the plan moves, and the next environment trains it on its own data.

    @staticmethod
    def named(me, team, environment, database_id, name=None, shared=True):
        """The database of the same name in another environment: the team's own, or with `shared` also one
        shared with the team."""
        everything = [*me["databases"], *[{**d, "team": d.get("sharedWithTeam")} for d in
                                          (me.get("sharedDatabases") or []) if shared]]
        name = name or next((d["name"] for d in everything if d["id"] == database_id), None)
        return next((d for d in everything if d["team"] == team and d["environment"] == environment and
                     d["name"] == name), None), name

    async def promote_plan(self, caller, plan_id, environment=None, version=None, wait=0):
        plan, me, _ = await self.plan_for(caller, plan_id)
        following = NEXT.get(plan["environment"])
        if following is None or environment not in (None, following):
            raise MlError(422, f"A plan in {plan['environment']} moves to {following or 'nowhere further'}, one "
                               "environment at a time.", "invalid_environment")
        environment = following
        self.member(me, plan["team"], "writer", environment)
        version = version or plan["version"]
        stored = self.store.version(plan_id, version)
        if not stored:
            raise MlError(404, "The plan has no such version.", "unknown_version")
        document = self.check_plan(stored["document"])
        me = await self.me(caller, fresh=True)
        source, name = self.named(me, plan["team"], environment, document["source"]["database"])
        output, output_name = self.named(me, plan["team"], environment, plan["database"], shared=False)
        if not source or not output:
            missing = name if not source else output_name
            raise MlError(409, f"The team has no database {missing} in {environment}. Create it there, with the same "
                               "tables, before promoting.", "database_missing")
        document["source"]["database"] = source["id"]
        existing = self.store.plan_named(plan["team"], environment, plan["name"])
        if existing:
            target = self.store.update_plan(existing["id"], me["user"]["name"],
                                            None if self.store.version(existing["id"], existing["version"])[
                                                "document"] == document else document,
                                            promoted_from=plan_id, database=output["id"])
        else:
            target = self.store.create_plan(document, team=plan["team"], environment=environment, name=plan["name"],
                                            database=output["id"], interview=plan["interview"],
                                            promoted_from=plan_id, created_by=me["user"]["name"])
        run = await self.train_plan(caller, target["id"], wait=wait)
        return {"plan": self.plan_for_view(self.store.plan(target["id"]), me, self.role(me, plan["team"])),
                "run": run}


def profile_view(result):
    """A profile as the API shows it: the table, its columns, the target, the findings and the drafted plan."""
    if not result:
        return {"table": None, "columns": [], "target": None, "findings": [], "draft": None}
    return {"table": result["table"], "columns": result["columns"], "target": result.get("target"),
            "findings": public_findings(result.get("findings", [])), "draft": result.get("draft")}


def public_findings(findings):
    """Findings as every response shows them."""
    return [{"id": f["id"], "code": f["code"], "stage": f["stage"], "severity": f["severity"],
             "column": f.get("column"), "evidence": f.get("evidence") or {}, "suggestion": f.get("suggestion"),
             "reading": f.get("reading") or ""} for f in findings]
