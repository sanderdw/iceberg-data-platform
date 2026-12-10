"""MCP server: the Machine Learning extension for AI agents, with the same capabilities and rules as the REST API.

Agents sign in through Keycloak with the public `iceberg-<id>-mcp` client (PKCE, loopback redirect), so
every tool runs with the signed-in user's team roles; runs execute as the team's automation
principal. Destructive tools are annotated so clients ask the user first.
"""

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi.responses import JSONResponse
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field

from .auth import Caller
from .errors import MlError

LOG = logging.getLogger(__name__)
MAX_BODY = 512 * 1024
READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
# Deletes something, or overwrites what cannot be read back: clients ask the user first.
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False,
                              open_world_hint=False)
INSTRUCTIONS = (Path(__file__).with_name("instructions.md").read_text().strip())

Environment = Literal["development", "acceptance", "production"]
TeamId = Annotated[str, Field(pattern=r"^team-[a-f0-9]{32}$", description="Team id from whoami.")]
RunId = Annotated[str, Field(pattern=r"^run-[a-f0-9]{24}$", description="Run id.")]
ProfileId = Annotated[str, Field(pattern=r"^run-[a-f0-9]{24}$",
                                 description="The profile's id (as profile_table returns it).")]
PlanId = Annotated[str, Field(pattern=r"^plan-[a-f0-9]{24}$", description="Plan id from list_plans.")]
Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9_\-]{1,128}$")]
Wait = Annotated[int, Field(ge=0, le=600, description="Seconds to wait for the run to finish.")]
Kind = Literal["profile", "train", "score", "delete"]
ModelId = Annotated[str, Field(pattern=r"^model-[a-f0-9]{24}$", description="Model id from list_models.")]
Document = Annotated[dict[str, Any], Field(description=(
    "The plan: problem (classification or regression), source {database, namespace, table}, row, target, targetRule "
    "{above}, positiveClass, predictionTime, features {include, exclude [{column, finding}]}, keys, split {kind: "
    "random, group or time, column, test}, search {minutes}, metric and costs {falsePositive, falseNegative}. Start "
    "from the draft in get_profile."))]
Answers = Annotated[dict[str, str | None], Field(description="The person's answers per interview topic: target, row, "
                                                             "prediction_time, costs, current_practice.")]


class Verifier:
    def __init__(self, verifier):
        self.verifier = verifier

    async def verify_token(self, token):
        try:
            caller = await self.verifier.verify(token)
        except MlError:
            return None
        return AccessToken(token=token, client_id=caller.client, scopes=[], expires_at=int(caller.expires_at),
                           subject=caller.subject, claims={"name": caller.name, "azp": caller.client})


def current():
    access = get_access_token()
    if access is None:
        raise ToolError("Sign in through Keycloak to use these tools.")
    return Caller(access.token, access.subject, access.claims.get("name", ""), access.client_id,
                  float(access.expires_at or 0))


def create_mcp(settings, services, verifier):
    mcp = MCPServer(
        "iceberg-ml", title="Machine Learning", instructions=INSTRUCTIONS, token_verifier=Verifier(verifier),
        auth=AuthSettings(issuer_url=settings.issuer, resource_server_url=settings.origin + "/mcp",
                          validate_token_resource=False),
        log_level="WARNING",
    )

    async def call(fn, *args, **kwargs):
        try:
            return await fn(current(), *args, **kwargs)
        except MlError as exc:
            detail = f" Detail: {exc.detail}" if exc.detail else ""
            raise ToolError(f"{exc} [{exc.code}]{detail}") from None

    @mcp.tool(annotations=READ)
    async def whoami() -> dict[str, Any]:
        """Your teams with your role in each, their databases per environment, where Machine Learning is enabled,
        and its limits."""
        return await call(services.whoami)

    @mcp.tool(annotations=READ)
    async def list_environments(team: TeamId) -> dict[str, Any]:
        """Where Machine Learning is enabled for a team, and the databases of each environment."""
        return await call(services.environments, team)

    @mcp.tool(annotations=WRITE)
    async def enable_environment(team: TeamId, environment: Environment) -> dict[str, Any]:
        """Enable Machine Learning for a team environment (team administrators). Runs there act as the team's
        service account, which writes models and predictions to the team's databases. Returns the environment, as
        list_environments shows it. Ask the user first."""
        return await call(services.enable_environment, team, environment)

    @mcp.tool(annotations=DESTRUCTIVE)
    async def disable_environment(team: TeamId, environment: Environment) -> dict[str, Any]:
        """Disable Machine Learning for a team environment (team administrators): nothing trains or scores there
        any more. Returns the environment, as list_environments shows it."""
        return await call(services.disable_environment, team, environment)

    @mcp.tool(annotations=READ)
    async def list_source_tables(team: TeamId, database: Annotated[str, Field(max_length=100)],
                                 environment: Environment = "development") -> dict[str, Any]:
        """The tables and views of one of the team's databases (or one shared with it), to pick one to learn from."""
        return await call(services.list_source_tables, team, environment, database)

    @mcp.tool(annotations=READ)
    async def get_glossary() -> dict[str, Any]:
        """What every finding code means, and the concept cards to explain terms such as leakage and the baseline
        with the person's own findings as examples."""
        return await call(services.get_glossary)

    @mcp.tool(annotations=WRITE)
    async def profile_table(team: TeamId, database: Annotated[str, Field(max_length=100)],
                            namespace: Annotated[list[Name], Field(min_length=1, max_length=8)], table: Name,
                            environment: Environment = "development", target: Name | None = None,
                            prediction_time: Name | None = None, wait: Wait = 0) -> dict[str, Any]:
        """Profile a table or view as machine learning sees it (writers): each column's kind, role, statistics and a
        few example values, and the findings, such as identifiers and columns that leak the answer. Start it as soon
        as the person picks a table; profile again with `target` (and `prediction_time`) once they said what to
        predict, for the relation of every column to the target and a drafted plan. Returns the run, whose id is the
        profile's id; read the profile with get_profile."""
        return await call(services.profile_table, team, environment, database, namespace, table, target,
                          prediction_time, wait)

    @mcp.tool(annotations=READ)
    async def get_profile(profile: ProfileId, wait: Wait = 0) -> dict[str, Any]:
        """A profile: the table, its columns with roles and statistics, the target, the findings with their ids and
        evidence, and the plan the code drafted from them. Cite findings by id when you explain them."""
        return await call(services.get_profile, profile, wait)

    @mcp.tool(annotations=READ)
    async def list_runs(team: TeamId | None = None, environment: Environment | None = None, plan: PlanId | None = None,
                        kind: Kind | None = None,
                        limit: Annotated[int, Field(ge=1, le=200)] = 20) -> dict[str, Any]:
        """Runs of your teams, newest first: profiles, trainings and scorings."""
        return await call(services.list_runs, team, environment, plan, kind, limit)

    @mcp.tool(annotations=READ)
    async def get_run(run: RunId, wait: Wait = 0) -> dict[str, Any]:
        """A run with its status and totals. `wait` holds the answer until the run is final, at most that long."""
        return await call(services.get_run, run, wait)

    @mcp.tool(annotations=READ)
    async def get_run_logs(run: RunId, limit: Annotated[int, Field(ge=1, le=5000)] = 500) -> dict[str, Any]:
        """The last lines of a run's log."""
        return await call(services.get_run_logs, run, limit)

    @mcp.tool(annotations=WRITE)
    async def cancel_run(run: RunId) -> dict[str, Any]:
        """Stop a run (writers)."""
        return await call(services.cancel_run, run)

    @mcp.tool(annotations=READ)
    async def validate_plan(document: Document, team: TeamId | None = None, environment: Environment | None = None,
                            profile: ProfileId | None = None) -> dict[str, Any]:
        """Check a plan without saving it: problems that stop it from training, and warnings from the profile's
        findings (pass the profile's id, as profile_table returns it), such as an included column that leaks the
        answer."""
        return await call(services.validate_plan, document, team, environment, profile)

    @mcp.tool(annotations=WRITE)
    async def create_plan(team: TeamId, name: Annotated[str, Field(max_length=64)], document: Document,
                          environment: Environment = "development", interview: Answers | None = None,
                          database: Annotated[str | None, Field(max_length=100)] = None) -> dict[str, Any]:
        """Save a plan as version 1 (writers), with the person's interview answers. Nothing trains yet: show the
        plan to the person and train it with train_plan only after they approve it."""
        return await call(services.create_plan, team, environment, name, document, interview, database)

    @mcp.tool(annotations=WRITE)
    async def update_plan(plan: PlanId, document: Document | None = None,
                          name: Annotated[str | None, Field(max_length=64)] = None, interview: Answers | None = None,
                          expected_version: int | None = None) -> dict[str, Any]:
        """Change a plan (writers). A changed document becomes the next version; earlier versions stay."""
        return await call(services.update_plan, plan, document, name, interview, expected_version)

    @mcp.tool(annotations=READ)
    async def list_plans(team: TeamId | None = None, environment: Environment | None = None) -> dict[str, Any]:
        """Plans of your teams, with their last training run and latest model."""
        return await call(services.list_plans, team, environment)

    @mcp.tool(annotations=READ)
    async def get_plan(plan: PlanId) -> dict[str, Any]:
        """A plan with its document, interview answers, versions and models."""
        return await call(services.get_plan, plan)

    @mcp.tool(annotations=DESTRUCTIVE)
    async def delete_plan(plan: PlanId, confirm_name: Annotated[str, Field(max_length=64)]) -> dict[str, Any]:
        """Delete a plan with its versions, runs and models in this extension (writers in development, team
        administrators elsewhere). What it wrote to the database stays: the ml tables, model files and predictions.
        confirm_name is the plan's exact name. Ask the user first."""
        return await call(services.delete_plan, plan, confirm_name)

    @mcp.tool(annotations=WRITE)
    async def train_plan(plan: PlanId, version: Annotated[int | None, Field(ge=1)] = None,
                         wait: Wait = 0) -> dict[str, Any]:
        """Approve a plan version and train it in the background (writers): the baseline, a linear model and XGBoost,
        chosen by rule and evaluated once on the held-out test part. Call it only after the person approved the plan.
        Returns the run; when it succeeded, summary.model is the model to read with get_model."""
        return await call(services.train_plan, plan, version, wait)

    @mcp.tool(annotations=READ)
    async def list_models(team: TeamId | None = None, environment: Environment | None = None,
                          plan: PlanId | None = None) -> dict[str, Any]:
        """Models of your teams, newest first, with their verdict and test score."""
        return await call(services.list_models, team, environment, plan)

    @mcp.tool(annotations=READ)
    async def get_model(model: ModelId) -> dict[str, Any]:
        """A model with its report and findings: the data as the model saw it, why this model (the candidates and
        the rule), the verdict and how to read the results. Quote only figures from the report and the findings, and
        cite the findings by id."""
        return await call(services.get_model, model)

    @mcp.tool(annotations=WRITE)
    async def set_threshold(model: ModelId, threshold: Annotated[float, Field(gt=0, lt=1)]) -> dict[str, Any]:
        """Save the cut-off of a yes/no model (writers): rows with a probability at or above it are yes when the
        model scores. The report's threshold curve shows what each cut-off flags, gets wrong and misses."""
        return await call(services.set_threshold, model, threshold)

    @mcp.tool(annotations=WRITE)
    async def score_table(model: ModelId, database: Annotated[str, Field(max_length=100)],
                          namespace: Annotated[list[Name], Field(min_length=1, max_length=8)], table: Name,
                          output: Annotated[dict[str, Any], Field(description=(
                              "Where the predictions go, in the model's database: {\"namespace\": [names], "
                              "\"table\": name}. An existing predictions table of this extension is replaced."))],
                          accept_verdict: Literal["weak", "suspicious", "not_better_than_baseline",
                                                  "not_better_than_current_practice"] | None = None,
                          wait: Wait = 0) -> dict[str, Any]:
        """Write a model's predictions for a table to an Iceberg table in the model's database (writers): the
        prediction, its probability and the three columns that pushed it most. A model whose verdict is not usable
        scores only with accept_verdict equal to its verdict, after the person read why and chose to use it anyway;
        never pass it on your own. Ask the user before scoring in acceptance or production."""
        return await call(services.score_table, model, database, namespace, table, output, accept_verdict, wait)

    @mcp.tool(annotations=DESTRUCTIVE)
    async def delete_model(model: ModelId, confirm_name: Annotated[str, Field(max_length=80)]) -> dict[str, Any]:
        """Delete a model (team administrators): its file in ml.models and its report. Its training runs, metrics,
        findings and predictions stay. confirm_name is the model's exact name. Ask the user first."""
        return await call(services.delete_model, model, confirm_name)

    @mcp.tool(annotations=WRITE)
    async def promote_plan(plan: PlanId, environment: Literal["acceptance", "production"] | None = None,
                           version: Annotated[int | None, Field(ge=1)] = None, wait: Wait = 0) -> dict[str, Any]:
        """Promote a plan to the next environment and train it there on that environment's own data (writers to
        acceptance, team administrators to production). The team needs a database of the same name there. A model
        never leaves its environment. Ask the user first."""
        return await call(services.promote_plan, plan, environment, version, wait)

    return mcp


class Endpoint:
    """ASGI endpoint for /mcp that forwards to the transport of the running lifespan, with a body cap."""

    def __init__(self):
        self.app = None

    async def __call__(self, scope, receive, send):
        if self.app is None:
            await JSONResponse({"error": "The MCP transport is not running.", "code": "unavailable"},
                               status_code=503)(scope, receive, send)
            return
        body, more = bytearray(), True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                break
            body.extend(message.get("body", b""))
            more = message.get("more_body", False)
            if len(body) > MAX_BODY:
                await JSONResponse({"error": "Request is too large.", "code": "too_large"},
                                   status_code=413)(scope, receive, send)
                return
        replayed = False

        async def replay():
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)


def mount(app, mcp, settings):
    endpoint = Endpoint()
    app.add_route("/mcp", endpoint)
    metadata = {"resource": settings.origin + "/mcp", "authorization_servers": [settings.issuer],
                "bearer_methods_supported": ["header"], "scopes_supported": ["openid", "profile"],
                "resource_name": "Machine Learning"}

    @app.get("/.well-known/oauth-protected-resource", include_in_schema=False)
    @app.get("/.well-known/oauth-protected-resource/mcp", include_in_schema=False)
    def resource_metadata():
        return metadata

    @asynccontextmanager
    async def running():
        endpoint.app = mcp.streamable_http_app(
            streamable_http_path="/mcp", stateless_http=True, json_response=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            endpoint.app = None

    return running
