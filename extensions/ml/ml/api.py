"""REST API v1. Every operation has an MCP tool of the same capability (OPERATIONS), so agents and scripts
can do everything; the chat UI uses the same API with the browser session.
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, Field

from .errors import MlError

# operationId → MCP tool name. tests/test_api.py keeps both sides complete.
OPERATIONS = {
    "whoami": "whoami", "listEnvironments": "list_environments", "enableEnvironment": "enable_environment",
    "disableEnvironment": "disable_environment", "profileTable": "profile_table", "getProfile": "get_profile",
    "listRuns": "list_runs", "getRun": "get_run", "getRunLogs": "get_run_logs", "cancelRun": "cancel_run",
    "validatePlan": "validate_plan", "createPlan": "create_plan", "updatePlan": "update_plan",
    "listPlans": "list_plans", "getPlan": "get_plan", "trainPlan": "train_plan", "listModels": "list_models",
    "getModel": "get_model", "setThreshold": "set_threshold", "scoreTable": "score_table",
    "deleteModel": "delete_model", "promotePlan": "promote_plan", "deletePlan": "delete_plan",
    "listSourceTables": "list_source_tables", "getGlossary": "get_glossary",
}

EnvironmentName = Literal["development", "acceptance", "production"]
TeamId = Annotated[str, PathParam(pattern=r"^team-[a-f0-9]{32}$")]
RunId = Annotated[str, PathParam(pattern=r"^run-[a-f0-9]{24}$")]
ProfileId = Annotated[str, PathParam(pattern=r"^run-[a-f0-9]{24}$",
                                     description="The profile's id (as profileTable returns it).")]
Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9_\-]{1,128}$")]
RunKind = Literal["profile", "train", "score", "delete"]
PlanId = Annotated[str, PathParam(pattern=r"^plan-[a-f0-9]{24}$")]
ModelId = Annotated[str, PathParam(pattern=r"^model-[a-f0-9]{24}$")]
PLAN_HELP = ("The plan: problem (classification or regression), source {database, namespace, table}, row, target, "
             "targetRule {above}, positiveClass, predictionTime, features {include, exclude [{column, finding}]}, "
             "keys, split {kind: random, group or time, column, test}, search {minutes}, metric and costs "
             "{falsePositive, falseNegative}. Start from the draft in the profile.")
Interview = Annotated[dict[str, str | None], Field(description="The person's answers per interview topic: target, row, "
                                                               "prediction_time, costs and current_practice.")]
RunStatus = Literal["queued", "running", "success", "failed", "error", "cancelled"]
WAIT_HELP = "Seconds to wait for the run to finish. The answer is the run as it is then, final or not."
Timestamp = Annotated[str, Field(description="RFC 3339 in UTC with milliseconds, such as 2026-11-24T09:15:02.123Z.")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProfileInput(Input):
    team: str = Field(pattern=r"^team-[a-f0-9]{32}$")
    environment: EnvironmentName = "development"
    database: str = Field(max_length=100, description="A team database in this environment, or one shared with the "
                                                      "team there, by id or name.")
    namespace: list[Name] = Field(min_length=1, max_length=8, description="The namespace as a list of names.")
    table: Name = Field(description="A table or view.")
    target: Name | None = Field(default=None, description="The column to predict, once the person has said it. With "
                                                          "a target, the profile checks every column against it.")
    predictionTime: Name | None = Field(default=None, description="The date or time column of the moment the "
                                                                  "prediction is made: later columns are leakage.")
    wait: int = Field(default=0, ge=0, le=600, description=WAIT_HELP)


class ValidateInput(Input):
    document: dict[str, Any] = Field(description=PLAN_HELP)
    team: str | None = Field(default=None, pattern=r"^team-[a-f0-9]{32}$")
    environment: EnvironmentName | None = None
    profile: str | None = Field(default=None, pattern=r"^run-[a-f0-9]{24}$",
                                description="The profile's id (as profileTable returns it), of the same table: its "
                                            "findings are checked against the plan.")


class PlanInput(Input):
    team: str = Field(pattern=r"^team-[a-f0-9]{32}$")
    environment: EnvironmentName = "development"
    name: str = Field(max_length=64, description="Up to 64 letters, digits, spaces, '.', '_' or '-'.")
    document: dict[str, Any] = Field(description=PLAN_HELP)
    interview: Interview | None = None
    database: str | None = Field(default=None, max_length=100,
                                 description="The team's own database for the model and its results; by default the "
                                             "source's.")


class PlanChange(Input):
    document: dict[str, Any] | None = Field(default=None, description="A changed plan: a new version.")
    name: str | None = Field(default=None, max_length=64)
    interview: Interview | None = None
    expectedVersion: int | None = Field(default=None, description="Fail if the plan changed since this version.")


class TrainInput(Input):
    version: int | None = Field(default=None, ge=1, description="The version to approve and train; the latest by "
                                                                "default.")
    wait: int = Field(default=0, ge=0, le=600, description=WAIT_HELP)


class Output(Input):
    namespace: list[Name] = Field(min_length=1, max_length=8)
    table: Name


class ScoreInput(Input):
    database: str = Field(max_length=100, description="The database of the table to score, in the model's "
                                                      "environment.")
    namespace: list[Name] = Field(min_length=1, max_length=8)
    table: Name = Field(description="A table or view with the columns the model was trained on.")
    output: Output = Field(description="Where the predictions go, in the model's database. An existing predictions "
                                       "table of this extension is replaced.")
    acceptVerdict: Literal["weak", "suspicious", "not_better_than_baseline",
                           "not_better_than_current_practice"] | None = Field(
        default=None, description="Score with a model that is not usable: the person's choice, after reading why.")
    wait: int = Field(default=0, ge=0, le=600, description=WAIT_HELP)


class PromoteInput(Input):
    environment: Literal["acceptance", "production"] | None = Field(
        default=None, description="The next environment; it is always the one after the plan's.")
    version: int | None = Field(default=None, ge=1)
    wait: int = Field(default=0, ge=0, le=600, description=WAIT_HELP)


class ThresholdInput(Input):
    threshold: float = Field(gt=0, lt=1, description="The cut-off above which a row counts as yes.")


# Responses. Every key a service returns is declared here; a key that is not always there has a default and is
# left out of the response when the service did not return it (response_model_exclude_unset).

class Error(BaseModel):
    error: str = Field(description="What went wrong, for a person.")
    code: str = Field(description="A stable code for programs, such as unknown_plan.")
    detail: dict | None = None


class User(BaseModel):
    id: str
    name: str


class Membership(BaseModel):
    team: str
    teamName: str
    role: str


class Database(BaseModel):
    id: str
    name: str
    team: str
    environment: str
    status: str


class EnabledEnvironments(BaseModel):
    team: str
    environments: list[EnvironmentName]


class WorkspacePage(BaseModel):
    id: str
    title: str
    url: str


class ExtensionLink(BaseModel):
    id: str
    title: str
    purpose: str
    origin: str


class Apps(BaseModel):
    workspace: list[WorkspacePage]
    extensions: list[ExtensionLink]


class Limits(BaseModel):
    maxRows: int = Field(description="Rows a training run reads; above it a sample, reported as SAMPLED.")
    maxColumns: int
    searchMinutes: int = Field(description="The longest search a plan may ask for.")
    maxModelMb: int


class Me(BaseModel):
    user: User
    memberships: list[Membership]
    databases: list[Database]
    extension: str
    origin: str
    environments: list[EnvironmentName]
    enabledEnvironments: list[EnabledEnvironments]
    userPortalUrl: str
    apps: Apps
    limits: Limits


class DatabaseName(BaseModel):
    id: str
    name: str


class Environment(BaseModel):
    team: str
    environment: EnvironmentName
    enabled: bool
    enabledBy: str | None = Field(description="Who enabled it; null when it is not enabled.")
    databases: list[DatabaseName]


class EnvironmentList(BaseModel):
    environments: list[Environment]


class Source(BaseModel):
    database: str
    databaseName: str | None = None
    namespace: list[str]
    table: str
    shared: bool | None = None


class Run(BaseModel):
    id: str
    kind: RunKind
    team: str
    environment: EnvironmentName
    status: RunStatus
    source: Source | None
    plan: str | None
    planVersion: int | None
    model: str | None
    output: dict[str, Any] | None = Field(description="Where a scoring run writes its predictions.")
    acceptedVerdict: str | None = Field(description="The verdict a person accepted to score with a model that is not "
                                                    "usable.")
    triggeredBy: str = Field(description="The person's name.")
    agent: str | None = Field(description="The MCP client when an agent started the run.")
    createdAt: Timestamp
    startedAt: Timestamp | None
    finishedAt: Timestamp | None
    summary: dict[str, Any] = Field(description="The run's totals, such as rows read and the verdict.")
    inspection: dict[str, Any] | None = Field(
        default=None, description="Bounded series and distributions for visual inspection of a completed scoring run.")
    error: str | None
    url: str


class RunList(BaseModel):
    runs: list[Run]


class RunLogs(BaseModel):
    run: str
    status: RunStatus
    lines: list[str]


class CancelResult(BaseModel):
    run: str
    cancelling: bool


class Finding(BaseModel):
    id: str = Field(description="Cite it as [F-…] in explanations.")
    code: str = Field(description="What was found, such as LEAKAGE_SUSPECT. The same code always means the same.")
    stage: Literal["data", "plan", "training", "evaluation", "scoring"]
    severity: Literal["high", "medium", "low", "info"]
    column: str | None
    evidence: dict[str, Any] = Field(description="The numbers the code computed. Only these may be quoted.")
    reading: str = Field(description="What was found, which way it points and what follows, written by code from "
                                     "the evidence. Rephrase it; do not draw another conclusion from the numbers.")
    suggestion: dict[str, Any] | None = Field(description="The plan change the finding suggests, such as excluding "
                                                          "the column.")


class Profile(BaseModel):
    run: Run
    table: dict[str, Any] | None = Field(description="Rows, rows profiled, snapshot and description. Null until the "
                                                     "profile is ready.")
    columns: list[dict[str, Any]] = Field(description="Per column: type, kind, role, missing share, distinct values, "
                                                      "statistics, a few example values (none for identifiers, e-mail "
                                                      "addresses and free text) and, with a target, its relation to "
                                                      "the target.")
    target: dict[str, Any] | None
    findings: list[Finding]
    draft: dict[str, Any] | None = Field(description="A plan the code drafted from the findings, with a target.")


class Problem(BaseModel):
    field: str | None = None
    message: str
    code: str | None = None
    finding: str | None = None


class Warning(BaseModel):
    message: str
    finding: str | None = None
    code: str | None = None
    column: str | None = None


class Validation(BaseModel):
    valid: bool
    problems: list[Problem]
    warnings: list[Warning] = Field(description="What the profile's findings say against the plan: it can still "
                                                "train.")
    plan: dict[str, Any] | None = Field(description="The plan as it would be saved: normalised, with defaults.")


class Model(BaseModel):
    id: str
    name: str
    team: str
    environment: EnvironmentName
    plan: str
    planVersion: int
    run: str
    database: str
    databaseName: str | None
    problem: Literal["classification", "regression"]
    target: str | None
    candidate: str | None = Field(description="baseline, linear or xgboost: the one the rule chose.")
    verdict: Literal["usable", "weak", "suspicious", "not_better_than_baseline", "not_better_than_current_practice"]
    metric: str | None
    testScore: float | None = Field(description="The chosen model on the held-out test part.")
    baselineScore: float | None
    skill: float | None = Field(description="0 is no better than the baseline, 1 is perfect.")
    threshold: float | None = Field(description="Yes/no models: the cut-off used for scoring.")
    thresholdBy: str | None = Field(description="Who chose the threshold; null while it is the suggested one.")
    createdAt: Timestamp
    createdBy: str
    url: str


class Comparison(BaseModel):
    model: str
    environment: EnvironmentName
    verdict: str
    metric: str | None
    testScore: float | None
    skill: float | None
    skillDifference: float | None = Field(description="This model's skill minus the earlier one's.")
    clearDifference: bool = Field(description="True when the skills differ by more than 0.1.")


class ModelDetail(Model):
    comparison: Comparison | None = Field(description="For a promoted plan: its model in the environment it came "
                                                      "from.")
    report: dict[str, Any] = Field(description="The model report: data (columns, roles, split), metric, candidates "
                                               "with their cross-validated and test scores, choice, verdict, test "
                                               "(with the range of the score and of the lead over the baseline), "
                                               "currentPractice (the comparison with what is done today, when the "
                                               "plan names it), "
                                               "importance, calibration, threshold (with the curve for every "
                                               "cut-off), segments and learning curve.")
    findings: list[Finding]


class ModelList(BaseModel):
    models: list[Model]


class PlanVersion(BaseModel):
    version: int
    createdAt: Timestamp
    createdBy: str


class Plan(BaseModel):
    id: str
    name: str
    team: str
    environment: EnvironmentName
    database: str = Field(description="The team's database for the model, its results and predictions.")
    databaseName: str | None
    version: int
    document: dict[str, Any]
    interview: dict[str, str]
    promotedFrom: str | None = Field(description="The plan in the previous environment this one came from.")
    createdAt: Timestamp
    createdBy: str
    updatedAt: Timestamp
    updatedBy: str
    role: str | None
    url: str
    lastRun: Run | None
    latestModel: Model | None


class PlanDetail(Plan):
    versions: list[PlanVersion]
    models: list[Model]


class PlanList(BaseModel):
    plans: list[Plan]


class Promotion(BaseModel):
    plan: Plan = Field(description="The plan in the next environment.")
    run: Run = Field(description="Its training run there.")


class Deleted(BaseModel):
    deleted: bool
    model: str
    note: str


class PlanDeleted(BaseModel):
    deleted: bool
    plan: str
    note: str


class TableEntry(BaseModel):
    namespace: list[str]
    name: str
    kind: Literal["table", "view"]


class TableList(BaseModel):
    database: str
    databaseName: str
    shared: bool = Field(description="True for a database shared with the team: only its shared objects are listed.")
    tables: list[TableEntry]


class Concept(BaseModel):
    concept: str
    title: str
    text: str
    example: str | None = Field(description="The finding code whose evidence makes the person's own example.")


class Meaning(BaseModel):
    code: str
    meaning: str


class Glossary(BaseModel):
    concepts: list[Concept]
    findings: list[Meaning]


ERRORS = {status: {"model": Error, "description": description} for status, description in {
    401: "No, invalid or expired sign-in", 403: "Not allowed", 404: "No such resource in your teams",
    409: "Not possible in the current state", 422: "The request is not valid", 500: "Unexpected error",
    502: "The platform refused or failed", 503: "Temporarily unavailable"}.items()}


def router(services, caller_dependency):
    api = APIRouter(prefix="/api/v1", responses=ERRORS)
    Caller = Annotated[object, Depends(caller_dependency)]
    # A response holds exactly what the service returned: an optional key it left out stays out.
    shape = {"response_model_exclude_unset": True}

    @api.get("/me", operation_id="whoami", response_model=Me, **shape,
             summary="Your teams, roles, databases, where Machine Learning is enabled, and its limits")
    async def whoami(caller: Caller):
        return await services.whoami(caller)

    @api.get("/teams/{team}/environments", operation_id="listEnvironments", response_model=EnvironmentList, **shape,
             summary="Where Machine Learning is enabled for a team, with each environment's databases")
    async def environments(team: TeamId, caller: Caller):
        return await services.environments(caller, team)

    @api.post("/teams/{team}/environments/{environment}", operation_id="enableEnvironment",
              response_model=Environment, **shape,
              summary="Enable Machine Learning for a team environment (team administrators)")
    async def enable(team: TeamId, environment: EnvironmentName, caller: Caller):
        return await services.enable_environment(caller, team, environment)

    @api.delete("/teams/{team}/environments/{environment}", operation_id="disableEnvironment",
                response_model=Environment, **shape,
                summary="Disable Machine Learning for a team environment (team administrators)")
    async def disable(team: TeamId, environment: EnvironmentName, caller: Caller):
        return await services.disable_environment(caller, team, environment)

    @api.get("/source-tables", operation_id="listSourceTables", response_model=TableList, **shape,
             summary="The tables and views of a team database, to pick one to learn from")
    async def list_source_tables(caller: Caller, team: Annotated[str, Query(pattern=r"^team-[a-f0-9]{32}$")],
                          database: Annotated[str, Query(max_length=100)],
                          environment: EnvironmentName = "development"):
        return await services.list_source_tables(caller, team, environment, database)

    @api.get("/glossary", operation_id="getGlossary", response_model=Glossary, **shape,
             summary="What every finding code means, and the concept cards")
    async def get_glossary(caller: Caller):
        return await services.get_glossary(caller)

    @api.post("/profiles", operation_id="profileTable", status_code=202, response_model=Run, **shape,
              summary="Profile a table or view as machine learning sees it (writers)")
    async def profile_table(data: Annotated[ProfileInput, Body()], caller: Caller):
        return await services.profile_table(caller, data.team, data.environment, data.database, data.namespace,
                                            data.table, data.target, data.predictionTime, data.wait)

    @api.get("/profiles/{profile}", operation_id="getProfile", response_model=Profile, **shape,
             summary="A profile: columns, roles, statistics, findings and a drafted plan")
    async def get_profile(profile: ProfileId, caller: Caller,
                          wait: Annotated[int, Query(ge=0, le=600, description=WAIT_HELP)] = 0):
        return await services.get_profile(caller, profile, wait)

    @api.get("/runs", operation_id="listRuns", response_model=RunList, **shape,
             summary="Runs of your teams, newest first")
    async def list_runs(caller: Caller, team: Annotated[str | None, Query(pattern=r"^team-[a-f0-9]{32}$")] = None,
                        environment: EnvironmentName | None = None,
                        plan: Annotated[str | None, Query(pattern=r"^plan-[a-f0-9]{24}$")] = None,
                        kind: RunKind | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 20):
        return await services.list_runs(caller, team, environment, plan, kind, limit)

    @api.get("/runs/{run}", operation_id="getRun", response_model=Run, **shape, summary="A run")
    async def get_run(run: RunId, caller: Caller,
                      wait: Annotated[int, Query(ge=0, le=600, description=WAIT_HELP)] = 0):
        return await services.get_run(caller, run, wait)

    @api.get("/runs/{run}/logs", operation_id="getRunLogs", response_model=RunLogs, **shape,
             summary="The last lines of a run's log")
    async def logs(run: RunId, caller: Caller, limit: Annotated[int, Query(ge=1, le=5000)] = 500):
        return await services.get_run_logs(caller, run, limit)

    @api.post("/runs/{run}/cancel", operation_id="cancelRun", response_model=CancelResult, **shape,
              summary="Stop a run (writers)")
    async def cancel(run: RunId, caller: Caller):
        return await services.cancel_run(caller, run)

    @api.post("/plans/validate", operation_id="validatePlan", response_model=Validation, **shape,
              summary="Check a plan, and what a profile's findings say about it, without saving it")
    async def validate_plan(data: Annotated[ValidateInput, Body()], caller: Caller):
        return await services.validate_plan(caller, data.document, data.team, data.environment, data.profile)

    @api.post("/plans", operation_id="createPlan", status_code=201, response_model=Plan, **shape,
              summary="Save a plan as version 1 (writers)")
    async def create_plan(data: Annotated[PlanInput, Body()], caller: Caller):
        return await services.create_plan(caller, data.team, data.environment, data.name, data.document,
                                          data.interview, data.database)

    @api.get("/plans", operation_id="listPlans", response_model=PlanList, **shape,
             summary="Plans of your teams, with their last training and latest model")
    async def list_plans(caller: Caller, team: Annotated[str | None, Query(pattern=r"^team-[a-f0-9]{32}$")] = None,
                         environment: EnvironmentName | None = None):
        return await services.list_plans(caller, team, environment)

    @api.get("/plans/{plan}", operation_id="getPlan", response_model=PlanDetail, **shape,
             summary="A plan with its versions and models")
    async def get_plan(plan: PlanId, caller: Caller):
        return await services.get_plan(caller, plan)

    @api.patch("/plans/{plan}", operation_id="updatePlan", response_model=Plan, **shape,
               summary="Change a plan: a changed document is a new version (writers)")
    async def update_plan(plan: PlanId, data: Annotated[PlanChange, Body()], caller: Caller):
        return await services.update_plan(caller, plan, data.document, data.name, data.interview,
                                          data.expectedVersion)

    @api.delete("/plans/{plan}", operation_id="deletePlan", response_model=PlanDeleted, **shape,
                summary="Delete a plan with its versions, runs and models; the database keeps what it wrote")
    async def delete_plan(plan: PlanId, caller: Caller, confirm_name: Annotated[str, Query(
            alias="confirmName", max_length=64, description="The plan's exact name.")]):
        return await services.delete_plan(caller, plan, confirm_name)

    @api.post("/plans/{plan}/train", operation_id="trainPlan", status_code=202, response_model=Run, **shape,
              summary="Approve a plan version and train it (writers)")
    async def train_plan(plan: PlanId, caller: Caller, data: Annotated[TrainInput | None, Body()] = None):
        data = data or TrainInput()
        return await services.train_plan(caller, plan, data.version, data.wait)

    @api.get("/models", operation_id="listModels", response_model=ModelList, **shape,
             summary="Models of your teams, newest first")
    async def list_models(caller: Caller, team: Annotated[str | None, Query(pattern=r"^team-[a-f0-9]{32}$")] = None,
                          environment: EnvironmentName | None = None,
                          plan: Annotated[str | None, Query(pattern=r"^plan-[a-f0-9]{24}$")] = None):
        return await services.list_models(caller, team, environment, plan)

    @api.get("/models/{model}", operation_id="getModel", response_model=ModelDetail, **shape,
             summary="A model with its report and findings")
    async def get_model(model: ModelId, caller: Caller):
        return await services.get_model(caller, model)

    @api.put("/models/{model}/threshold", operation_id="setThreshold", response_model=Model, **shape,
             summary="Save the cut-off of a yes/no model, used when it scores (writers)")
    async def set_threshold(model: ModelId, data: Annotated[ThresholdInput, Body()], caller: Caller):
        return await services.set_threshold(caller, model, data.threshold)

    @api.post("/models/{model}/score", operation_id="scoreTable", status_code=202, response_model=Run, **shape,
              summary="Write a model's predictions for a table to an Iceberg table (writers)")
    async def score_table(model: ModelId, data: Annotated[ScoreInput, Body()], caller: Caller):
        return await services.score_table(caller, model, data.database, data.namespace, data.table,
                                          data.output.model_dump(), data.acceptVerdict, data.wait)

    @api.delete("/models/{model}", operation_id="deleteModel", response_model=Deleted, **shape,
                summary="Delete a model and its file; its history stays (team administrators)")
    async def delete_model(model: ModelId, caller: Caller, confirm_name: Annotated[str, Query(
            alias="confirmName", max_length=80, description="The model's exact name.")]):
        return await services.delete_model(caller, model, confirm_name)

    @api.post("/plans/{plan}/promote", operation_id="promotePlan", response_model=Promotion, **shape,
              summary="Promote a plan to the next environment and train it there on that environment's data")
    async def promote_plan(plan: PlanId, caller: Caller, data: Annotated[PromoteInput | None, Body()] = None):
        data = data or PromoteInput()
        return await services.promote_plan(caller, plan, data.environment, data.version, data.wait)

    return api


def require_json_write(request: Request):
    """Cookie-authenticated writes need the API header: a browser form cannot set it."""
    if request.method not in ("GET", "HEAD") and not request.headers.get("authorization"):
        if request.headers.get("x-iceberg-ml") != "1":
            raise MlError(403, "Send the X-Iceberg-Ml: 1 header with browser requests.", "csrf")
