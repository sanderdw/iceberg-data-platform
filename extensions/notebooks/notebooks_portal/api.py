"""REST API v1. Every operation has an MCP tool of the same capability (OPERATIONS), so agents
and scripts can do everything; the Notebooks page uses the same API with the browser's sign-in cookie.
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, Field

from .errors import NotebooksError

OPERATIONS = {
    "whoami": "whoami",
    "listEnvironments": "list_environments",
    "enableEnvironment": "enable_environment",
    "disableEnvironment": "disable_environment",
    "listExamples": "list_examples",
    "listSessions": "list_sessions",
    "startSession": "start_session",
    "stopSession": "stop_session",
    "listNotebooks": "list_notebooks",
    "createNotebook": "create_notebook",
    "copyExample": "copy_example",
}

EnvironmentName = Literal["development", "acceptance", "production"]
TeamId = Annotated[str, PathParam(pattern=r"^team-[a-f0-9]{32}$")]
SessionId = Annotated[str, PathParam(pattern=r"^[a-f0-9]{32}$", description="Session id from listSessions.")]
ExampleId = Annotated[str, PathParam(pattern=r"^[a-z0-9][a-z0-9_.-]{0,80}\.py$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartSessionInput(Input):
    team: str = Field(pattern=r"^team-[a-f0-9]{32}$")
    environment: EnvironmentName = "development"
    database: str = Field(pattern=r"^db-[a-f0-9]{32}$")
    namespace: list[str] = Field(default_factory=list, max_length=16)
    table: str = Field(default="", max_length=256)


class CreateNotebookInput(Input):
    name: str = Field(min_length=1, max_length=64)


class Error(BaseModel):
    error: str
    code: str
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


class SharedObject(BaseModel):
    kind: str
    namespace: list[str]
    name: str


class SharedDatabase(Database):
    ownerTeamName: str | None
    recipientTeams: list[str]
    sharedObjects: list[SharedObject]


class EnabledEnvironments(BaseModel):
    team: str
    environments: list[EnvironmentName]


class ExampleItem(BaseModel):
    id: str
    title: str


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
    sharedDatabases: list[SharedDatabase]
    examples: list[ExampleItem]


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


class ExampleList(BaseModel):
    examples: list[ExampleItem]


class Session(BaseModel):
    id: str
    team: str
    teamName: str
    environment: EnvironmentName
    database: str
    databaseName: str
    filespace: str
    access: Literal["read", "write"]
    shared: bool
    url: str
    filesUrl: str


class SessionList(BaseModel):
    sessions: list[Session]


class StoppedSession(BaseModel):
    deleted: bool
    session: str


class Notebook(BaseModel):
    path: str
    url: str
    modified: float | None = None


class NotebookList(BaseModel):
    notebooks: list[Notebook]
    examples: list[ExampleItem]
    allFilesUrl: str


class CreatedNotebook(BaseModel):
    path: str
    url: str


ERRORS = {
    status: {"model": Error, "description": description}
    for status, description in {
        401: "No, invalid or expired sign-in",
        403: "Not allowed",
        404: "No such resource in your teams",
        409: "Not possible in the current state",
        422: "The request is not valid",
        429: "Too many sessions are running",
        500: "Unexpected error",
        502: "The platform refused or failed",
        503: "Temporarily unavailable",
    }.items()
}


def require_json_write(request: Request):
    """Browser cookie writes must send application/json (or an explicit custom header), blocking form CSRF."""
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return
    if request.headers.get("x-requested-with") == "fetch":
        return
    ctype = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
        raise NotebooksError(415, "Write requests must send application/json.", "unsupported_media_type")


def router(services, caller_dep):
    r = APIRouter(prefix="/api/v1", responses=ERRORS)
    Caller = Annotated[Any, Depends(caller_dep)]

    @r.get("/me", operation_id="whoami", response_model=Me)
    async def whoami(caller: Caller):
        return await services.whoami(caller)

    @r.get("/teams/{team}/environments", operation_id="listEnvironments", response_model=EnvironmentList)
    async def list_environments(team: TeamId, caller: Caller):
        return await services.environments(caller, team)

    @r.post(
        "/teams/{team}/environments/{environment}",
        operation_id="enableEnvironment",
        response_model=Environment,
    )
    async def enable_environment(team: TeamId, environment: EnvironmentName, caller: Caller):
        return await services.enable_environment(caller, team, environment)

    @r.delete(
        "/teams/{team}/environments/{environment}",
        operation_id="disableEnvironment",
        response_model=Environment,
    )
    async def disable_environment(team: TeamId, environment: EnvironmentName, caller: Caller):
        return await services.disable_environment(caller, team, environment)

    @r.get("/examples", operation_id="listExamples", response_model=ExampleList)
    async def list_examples(caller: Caller):
        return await services.list_examples(caller)

    @r.get("/sessions", operation_id="listSessions", response_model=SessionList)
    async def list_sessions(
        caller: Caller,
        team: Annotated[str | None, Query(pattern=r"^team-[a-f0-9]{32}$")] = None,
        environment: EnvironmentName | None = None,
    ):
        return await services.list_sessions(caller, team, environment)

    @r.post("/sessions", operation_id="startSession", status_code=201, response_model=Session)
    async def start_session(data: StartSessionInput, caller: Caller):
        return await services.start_session(
            caller,
            team=data.team,
            environment=data.environment,
            database=data.database,
            namespace=data.namespace,
            table=data.table,
        )

    @r.delete("/sessions/{session}", operation_id="stopSession", response_model=StoppedSession)
    async def stop_session(session: SessionId, caller: Caller):
        return await services.stop_session(caller, session)

    @r.get("/sessions/{session}/notebooks", operation_id="listNotebooks", response_model=NotebookList)
    async def list_notebooks(session: SessionId, caller: Caller):
        return await services.list_notebooks(caller, session)

    @r.post(
        "/sessions/{session}/notebooks",
        operation_id="createNotebook",
        status_code=201,
        response_model=CreatedNotebook,
    )
    async def create_notebook(session: SessionId, data: CreateNotebookInput, caller: Caller):
        return await services.create_notebook(caller, session, data.name)

    @r.post(
        "/sessions/{session}/examples/{example}",
        operation_id="copyExample",
        response_model=CreatedNotebook,
    )
    async def copy_example(session: SessionId, example: ExampleId, caller: Caller):
        return await services.copy_example(caller, session, example)

    return r
