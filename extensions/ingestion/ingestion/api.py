"""REST API v1. Every operation has an MCP tool of the same capability (OPERATIONS), so agents
and scripts can do everything; the Ingestion page uses the same API with the browser session.
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, Field

from .errors import IngestionError

# operationId → MCP tool name. tests/test_api.py keeps both sides complete.
OPERATIONS = {
    "whoami": "whoami", "listEnvironments": "list_environments", "enableEnvironment": "enable_environment",
    "disableEnvironment": "disable_environment", "listTemplates": "list_templates",
    "listIngestions": "list_ingestions", "getIngestion": "get_ingestion", "validateIngestion": "validate_ingestion",
    "createIngestion": "create_ingestion", "updateIngestion": "update_ingestion", "deleteIngestion": "delete_ingestion",
    "setSecrets": "set_secrets", "previewIngestion": "preview_ingestion", "runIngestion": "run_ingestion",
    "listRuns": "list_runs",
    "getRun": "get_run", "getRunLogs": "get_run_logs", "cancelRun": "cancel_run", "setSchedule": "set_schedule",
    "deleteSchedule": "delete_schedule",
}

EnvironmentName = Literal["development", "acceptance", "production"]
SourceType = Literal["rest_api", "sql_database", "filesystem"]
IngestionId = Annotated[str, PathParam(pattern=r"^pl-[a-f0-9]{24}$")]
RunId = Annotated[str, PathParam(pattern=r"^run-[a-f0-9]{24}$")]
TeamId = Annotated[str, PathParam(pattern=r"^team-[a-f0-9]{32}$")]
SOURCE_HELP = ("The source definition for the source type, as list_templates shows it. Secret values never go here: "
               "refer to them as \"$secret:<name>\" and set them with set_secrets.")
WAIT_HELP = "Seconds to wait for the run to finish. The answer is the run as it is then, final or not."
RESOURCES_HELP = ("Per resource (endpoint, table or file): writeDisposition append, replace or merge (merge needs "
                  "primaryKey), and partition columns.")


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Definition(Input):
    sourceType: SourceType | None = None
    source: dict[str, Any] | None = Field(default=None, description=SOURCE_HELP)
    resources: dict[str, Any] | None = Field(default=None, description=RESOURCES_HELP)


class ValidateInput(Definition):
    team: str | None = Field(default=None, pattern=r"^team-[a-f0-9]{32}$")
    environment: EnvironmentName | None = None
    database: str | None = Field(default=None, max_length=100)
    namespace: str | None = Field(default=None, max_length=64)


class IngestionInput(Definition):
    team: str = Field(pattern=r"^team-[a-f0-9]{32}$")
    environment: EnvironmentName = "development"
    name: str = Field(max_length=64, description="Up to 64 letters, digits, spaces, '.', '_' or '-'.")
    description: str = Field(default="", max_length=500)
    database: str = Field(max_length=100, description="A team database in this environment, by id or name.")
    namespace: str = Field(max_length=64, description="Where tables land, such as raw_crm (dlt's dataset).")
    sourceType: SourceType
    source: dict[str, Any] = Field(description=SOURCE_HELP)


class IngestionChange(Definition):
    name: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=500)
    database: str | None = Field(default=None, max_length=100)
    namespace: str | None = Field(default=None, max_length=64)
    expectedRevision: int | None = Field(default=None, description="Fail if the ingestion changed since this revision.")


class SecretsInput(Input):
    secrets: dict[str, str | None] = Field(description="Secret name → value, or null to remove it. Write-only.")


class RunInput(Input):
    fullRefresh: bool = Field(default=False, description="Load everything again: ignore incremental state and "
                                                         "replace the tables' rows.")
    wait: int = Field(default=0, ge=0, le=600, description=WAIT_HELP)


class PreviewInput(Input):
    limit: int = Field(default=10, ge=1, le=100, description="Rows to show per table.")


class ScheduleInput(Input):
    cron: str = Field(max_length=100, description="Five-field cron expression in UTC, at most every 5 minutes.")
    enabled: bool = True


# Responses. Every key a service returns is declared here; a key that is not always there has a default and is
# left out of the response when the service did not return it (response_model_exclude_unset).

Timestamp = Annotated[str, Field(description="RFC 3339 in UTC with milliseconds, such as 2026-11-24T09:15:02.123Z.")]
RunStatus = Literal["queued", "running", "success", "incomplete", "partial", "failed", "error", "cancelled"]


class Error(BaseModel):
    error: str = Field(description="What went wrong, for a person.")
    code: str = Field(description="A stable code for programs, such as unknown_ingestion.")
    detail: dict[str, Any] | None = None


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
    sourceTypes: list[SourceType]
    allowPrivateSources: bool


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


class Template(BaseModel):
    id: str
    title: str
    description: str
    sourceType: SourceType
    namespace: str
    source: dict[str, Any]
    resources: dict[str, Any]
    secrets: list[str]
    note: str


class TemplateList(BaseModel):
    templates: list[Template]


class Schedule(BaseModel):
    cron: str
    enabled: bool
    nextRunAt: Timestamp | None = Field(description="Null while the schedule is not enabled.")
    lastRun: str | None = Field(description="The id of the last run the schedule started.")
    createdBy: str
    createdAt: Timestamp


class RunItem(BaseModel):
    id: str
    ingestion: str
    environment: EnvironmentName
    status: RunStatus
    preview: bool = Field(description="A preview: it fetched the first page of each resource and wrote nothing.")
    triggeredBy: str = Field(description="The person's name, or \"schedule\".")
    agent: str | None = Field(description="The MCP client when an agent started the run.")
    scheduled: bool
    revision: int = Field(description="The ingestion's revision the run used.")
    fullRefresh: bool
    createdAt: Timestamp
    startedAt: Timestamp | None
    finishedAt: Timestamp | None
    exitCode: int | None
    summary: dict[str, Any] = Field(description="The run's totals: rows, the dlt load id and version, and the "
                                                "table properties it published.")
    error: str | None
    hint: str | None = None


class TableColumn(BaseModel):
    name: str
    type: str = Field(description="dlt's data type, such as text, bigint, double, timestamp or json.")


class TableWarning(BaseModel):
    code: Literal["only_keys", "list_of_values", "empty_columns"] = Field(description=(
        "only_keys: values only in keys and dlt's own columns; list_of_values: each row is one plain value from "
        "a list, as parallel lists give without lists_to_rows; empty_columns: columns that received no values in "
        "this run."))
    message: str
    columns: list[str]


class TableAddress(BaseModel):
    database: str = Field(description="The database id: the user portal's describe_table and preview_rows take it.")
    namespace: str
    table: str


class WrittenTable(TableAddress):
    rows: int = Field(description="Rows written in this run (a preview: rows fetched).")
    columns: list[TableColumn]
    warnings: list[TableWarning] = Field(description="Shapes that point at a wrong definition.")


class Run(RunItem):
    results: list[WrittenTable] = Field(description="Per table it wrote: the catalog address, rows, columns and "
                                                    "warnings. Empty until the run has results.")


class PreviewTable(TableAddress):
    columns: list[TableColumn]
    warnings: list[TableWarning]
    rowsFetched: int = Field(description="Rows the first page gave this table; rows shows up to limit of them.")
    rows: list[dict[str, Any]]


class Preview(BaseModel):
    run: str = Field(description="The run that records the preview; get_run_logs shows its log.")
    status: RunStatus
    tables: list[PreviewTable] = Field(description="The tables a run would write, from the first page of each "
                                                   "resource. Empty when the preview failed.")
    error: str | None


class RunList(BaseModel):
    runs: list[RunItem]


class RunLogs(BaseModel):
    run: str
    status: RunStatus
    lines: list[str]


class CancelResult(BaseModel):
    run: str
    cancelling: bool


class Ingestion(BaseModel):
    id: str
    name: str
    description: str
    team: str
    environment: EnvironmentName
    database: str
    databaseName: str | None
    namespace: str
    sourceType: SourceType
    source: dict[str, Any]
    resources: dict[str, Any]
    secretsSet: list[str]
    secretsMissing: list[str]
    revision: int
    createdAt: Timestamp
    createdBy: str
    updatedAt: Timestamp
    updatedBy: str
    role: str | None = Field(description="Your role in the ingestion's team.")
    url: str
    schedule: Schedule | None
    lastRun: RunItem | None
    hint: str | None = None


class IngestionDetail(Ingestion):
    recentRuns: list[RunItem]
    note: str


class IngestionList(BaseModel):
    ingestions: list[Ingestion]


class Validation(BaseModel):
    valid: bool
    problems: list[str]
    source: dict[str, Any]
    resources: dict[str, Any]
    secretsNeeded: list[str]
    resourceNames: list[str]
    note: str


class Deleted(BaseModel):
    deleted: bool
    ingestion: str
    note: str | None = None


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
             summary="Your teams, roles, databases and this extension")
    async def whoami(caller: Caller):
        return await services.whoami(caller)

    @api.get("/teams/{team}/environments", operation_id="listEnvironments", response_model=EnvironmentList, **shape,
             summary="Where Ingestion is enabled for a team, with each environment's databases")
    async def environments(team: TeamId, caller: Caller):
        return await services.environments(caller, team)

    @api.post("/teams/{team}/environments/{environment}", operation_id="enableEnvironment",
              response_model=Environment, **shape,
              summary="Enable Ingestion for a team environment (team administrators)")
    async def enable(team: TeamId, environment: EnvironmentName, caller: Caller):
        return await services.enable_environment(caller, team, environment)

    @api.delete("/teams/{team}/environments/{environment}", operation_id="disableEnvironment",
                response_model=Environment, **shape,
                summary="Disable Ingestion for a team environment (team administrators)")
    async def disable(team: TeamId, environment: EnvironmentName, caller: Caller):
        return await services.disable_environment(caller, team, environment)

    @api.get("/templates", operation_id="listTemplates", response_model=TemplateList, **shape,
             summary="Ingestion templates to start from")
    async def list_templates(caller: Caller):
        return await services.list_templates(caller)

    @api.get("/ingestions", operation_id="listIngestions", response_model=IngestionList, **shape,
             summary="Ingestions of your teams, with their last run")
    async def ingestions(caller: Caller, team: Annotated[str | None, Query(pattern=r"^team-[a-f0-9]{32}$")] = None,
                        environment: EnvironmentName | None = None):
        return await services.list_ingestions(caller, team, environment)

    @api.post("/ingestions/validate", operation_id="validateIngestion", response_model=Validation, **shape,
              summary="Check an ingestion definition without saving it")
    async def validate_ingestion(data: Annotated[ValidateInput, Body()], caller: Caller):
        return await services.validate_ingestion(caller, data.model_dump(exclude_none=True))

    @api.post("/ingestions", operation_id="createIngestion", status_code=201, response_model=Ingestion, **shape,
              summary="Create an ingestion (team administrators)")
    async def create_ingestion(data: Annotated[IngestionInput, Body()], caller: Caller):
        return await services.create_ingestion(caller, data.model_dump())

    @api.get("/ingestions/{ingestion}", operation_id="getIngestion", response_model=IngestionDetail, **shape,
             summary="An ingestion with its definition, secrets set, schedule and recent runs")
    async def get_ingestion(ingestion: IngestionId, caller: Caller):
        return await services.get_ingestion(caller, ingestion)

    @api.patch("/ingestions/{ingestion}", operation_id="updateIngestion", response_model=Ingestion, **shape,
               summary="Change an ingestion; what is left out stays (team administrators)")
    async def update_ingestion(ingestion: IngestionId, data: Annotated[IngestionChange, Body()], caller: Caller):
        change = data.model_dump(exclude_none=True)
        return await services.update_ingestion(caller, ingestion, change, change.pop("expectedRevision", None))

    @api.delete("/ingestions/{ingestion}", operation_id="deleteIngestion", response_model=Deleted, **shape,
                summary="Delete an ingestion, its runs and schedule; its tables stay (team administrators)")
    async def delete_ingestion(ingestion: IngestionId, caller: Caller, confirm_name: Annotated[str, Query(
            alias="confirmName", max_length=64, description="The ingestion's exact name.")]):
        return await services.delete_ingestion(caller, ingestion, confirm_name)

    @api.patch("/ingestions/{ingestion}/secrets", operation_id="setSecrets", response_model=Ingestion, **shape,
               summary="Set or remove an ingestion's secrets; they are never returned (team administrators)")
    async def set_secrets(ingestion: IngestionId, data: Annotated[SecretsInput, Body()], caller: Caller):
        return await services.set_secrets(caller, ingestion, data.secrets)

    @api.post("/ingestions/{ingestion}/preview", operation_id="previewIngestion", response_model=Preview, **shape,
              summary="Fetch the first page of each resource and show the tables a run would write, without "
                      "writing them (writers)")
    async def preview_ingestion(ingestion: IngestionId, caller: Caller,
                                data: Annotated[PreviewInput | None, Body()] = None):
        return await services.preview_ingestion(caller, ingestion, (data or PreviewInput()).limit)

    @api.post("/ingestions/{ingestion}/runs", operation_id="runIngestion", status_code=202, response_model=Run, **shape,
              summary="Run an ingestion now (writers)")
    async def run_ingestion(ingestion: IngestionId, caller: Caller, data: Annotated[RunInput | None, Body()] = None):
        data = data or RunInput()
        return await services.run_ingestion(caller, ingestion, data.fullRefresh, data.wait)

    @api.get("/ingestions/{ingestion}/runs", operation_id="listRuns", response_model=RunList, **shape,
             summary="An ingestion's runs, newest first")
    async def runs(ingestion: IngestionId, caller: Caller, limit: Annotated[int, Query(ge=1, le=200)] = 20):
        return await services.list_runs(caller, ingestion, limit)

    @api.get("/runs/{run}", operation_id="getRun", response_model=Run, **shape,
             summary="A run with the tables it wrote: address, rows, columns and warnings")
    async def run(run: RunId, caller: Caller,
                  wait: Annotated[int, Query(ge=0, le=600, description=WAIT_HELP)] = 0):
        return await services.get_run(caller, run, wait)

    @api.get("/runs/{run}/logs", operation_id="getRunLogs", response_model=RunLogs, **shape,
             summary="The last lines of a run's log, with secrets masked")
    async def logs(run: RunId, caller: Caller, limit: Annotated[int, Query(ge=1, le=5000)] = 500):
        return await services.get_run_logs(caller, run, limit)

    @api.post("/runs/{run}/cancel", operation_id="cancelRun", response_model=CancelResult, **shape,
              summary="Stop a run (writers)")
    async def cancel(run: RunId, caller: Caller):
        return await services.cancel_run(caller, run)

    @api.put("/ingestions/{ingestion}/schedule", operation_id="setSchedule", response_model=Schedule, **shape,
             summary="Run an ingestion on a cron schedule in UTC (team administrators)")
    async def set_schedule(ingestion: IngestionId, data: Annotated[ScheduleInput, Body()], caller: Caller):
        return await services.set_schedule(caller, ingestion, data.cron, data.enabled)

    @api.delete("/ingestions/{ingestion}/schedule", operation_id="deleteSchedule", response_model=Deleted, **shape,
                summary="Remove an ingestion's schedule (team administrators)")
    async def delete_schedule(ingestion: IngestionId, caller: Caller):
        return await services.delete_schedule(caller, ingestion)

    return api


def require_json_write(request: Request):
    """Cookie-authenticated writes need the API header: a browser form cannot set it."""
    if request.method not in ("GET", "HEAD") and not request.headers.get("authorization"):
        if request.headers.get("x-iceberg-ingestion") != "1":
            raise IngestionError(403, "Send the X-Iceberg-Ingestion: 1 header with browser requests.", "csrf")
