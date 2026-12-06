"""REST API v1. Every operation has an MCP tool of the same capability (OPERATIONS), so agents
and scripts can do everything; the Notebooks page uses the same API with the browser session.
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
    "listNotebooks": "list_notebooks",
    "startNotebook": "start_notebook",
    "stopNotebook": "stop_notebook",
    "listNotebookFiles": "list_notebook_files",
    "createNotebookFile": "create_notebook_file",
    "copyExampleNotebook": "copy_example_notebook",
}

EnvironmentName = Literal["development", "acceptance", "production"]
TeamId = Annotated[str, PathParam(pattern=r"^team-[a-f0-9]{32}$")]
NotebookId = Annotated[str, PathParam(pattern=r"^[a-f0-9]{32}$")]
ExampleId = Annotated[str, PathParam(pattern=r"^[a-z0-9][a-z0-9_.-]{0,80}\.py$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartNotebookInput(Input):
    team: str = Field(pattern=r"^team-[a-f0-9]{32}$")
    environment: EnvironmentName = "development"
    database: str = Field(pattern=r"^db-[a-f0-9]{32}$")
    namespace: list[str] = Field(default_factory=list, max_length=16)
    table: str = Field(default="", max_length=256)


class CreateFileInput(Input):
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
    sharedWithTeam: str | None = None
    ownerTeamName: str | None = None
    recipientTeams: list[str] = Field(default_factory=list)
    sharedObjects: list[SharedObject] = Field(default_factory=list)


class EnabledEnvironments(BaseModel):
    team: str
    environments: list[str]


class ExampleItem(BaseModel):
    id: str
    title: str


class ExtensionInfo(BaseModel):
    id: str
    version: str
    bridgeContract: str


class PortalPage(BaseModel):
    id: str
    title: str
    url: str


class PlatformExtension(BaseModel):
    id: str
    origin: str
    title: str
    purpose: str | None = None


class PlatformInfo(BaseModel):
    userPortalUrl: str
    userPortalPages: list[PortalPage]
    extensions: list[PlatformExtension]


class WhoamiResponse(BaseModel):
    user: User
    memberships: list[Membership]
    databases: list[Database]
    sharedDatabases: list[SharedDatabase]
    enabledEnvironments: list[EnabledEnvironments]
    examples: list[ExampleItem]
    extension: ExtensionInfo
    platform: PlatformInfo


class EnvironmentDatabase(BaseModel):
    id: str
    name: str
    status: str


class EnvironmentEntry(BaseModel):
    environment: EnvironmentName
    enabled: bool
    enabledAt: str | None = None
    enabledBy: str | None = None
    databases: list[EnvironmentDatabase]


class EnvironmentList(BaseModel):
    team: str
    teamName: str
    environments: list[EnvironmentEntry]


class ExampleList(BaseModel):
    examples: list[ExampleItem]


class NotebookSession(BaseModel):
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


class NotebookList(BaseModel):
    notebooks: list[NotebookSession]


class StoppedNotebook(BaseModel):
    stopped: bool
    id: str


class NotebookFile(BaseModel):
    path: str
    url: str
    modified: float | None = None


class NotebookFileList(BaseModel):
    notebooks: list[NotebookFile]
    examples: list[ExampleItem]
    allFilesUrl: str


class CreatedNotebookFile(BaseModel):
    path: str
    url: str


ERRORS = {
    401: {"model": Error},
    403: {"model": Error},
    404: {"model": Error},
    409: {"model": Error},
    422: {"model": Error},
}


def require_json_write(request: Request):
    """Browser cookie writes must send application/json (or an explicit custom header), blocking form CSRF."""
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return
    if request.headers.get("x-requested-with") == "fetch":
        return
    ctype = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
        raise NotebooksError(415, "Write requests must send application/json.", "invalid_request")


def router(services, caller_dep):
    r = APIRouter(prefix="/api/v1", responses=ERRORS)
    Caller = Annotated[Any, Depends(caller_dep)]

    @r.get("/whoami", operation_id="whoami", response_model=WhoamiResponse)
    async def whoami(caller: Caller):
        return await services.whoami(caller)

    @r.get("/teams/{team}/environments", operation_id="listEnvironments", response_model=EnvironmentList)
    async def list_environments(team: TeamId, caller: Caller):
        return await services.environments(caller, team)

    @r.post(
        "/teams/{team}/environments/{environment}",
        operation_id="enableEnvironment",
        response_model=EnvironmentEntry,
    )
    async def enable_environment(team: TeamId, environment: EnvironmentName, caller: Caller):
        return await services.enable_environment(caller, team, environment)

    @r.delete(
        "/teams/{team}/environments/{environment}",
        operation_id="disableEnvironment",
        response_model=EnvironmentEntry,
    )
    async def disable_environment(team: TeamId, environment: EnvironmentName, caller: Caller):
        return await services.disable_environment(caller, team, environment)

    @r.get("/examples", operation_id="listExamples", response_model=ExampleList)
    async def list_examples(caller: Caller):
        return await services.list_examples(caller)

    @r.get("/notebooks", operation_id="listNotebooks", response_model=NotebookList)
    async def list_notebooks(
        caller: Caller,
        team: Annotated[str | None, Query(pattern=r"^team-[a-f0-9]{32}$")] = None,
        environment: EnvironmentName | None = None,
    ):
        return await services.list_notebooks(caller, team, environment)

    @r.post("/notebooks", operation_id="startNotebook", status_code=201, response_model=NotebookSession)
    async def start_notebook(data: StartNotebookInput, caller: Caller):
        return await services.start_notebook(
            caller,
            team=data.team,
            environment=data.environment,
            database=data.database,
            namespace=data.namespace,
            table=data.table,
        )

    @r.delete("/notebooks/{id}", operation_id="stopNotebook", response_model=StoppedNotebook)
    async def stop_notebook(id: NotebookId, caller: Caller):
        return await services.stop_notebook(caller, id)

    @r.get("/notebooks/{id}/files", operation_id="listNotebookFiles", response_model=NotebookFileList)
    async def list_notebook_files(id: NotebookId, caller: Caller):
        return await services.list_files(caller, id)

    @r.post(
        "/notebooks/{id}/files",
        operation_id="createNotebookFile",
        status_code=201,
        response_model=CreatedNotebookFile,
    )
    async def create_notebook_file(id: NotebookId, data: CreateFileInput, caller: Caller):
        return await services.create_file(caller, id, data.name)

    @r.post(
        "/notebooks/{id}/examples/{example}",
        operation_id="copyExampleNotebook",
        response_model=CreatedNotebookFile,
    )
    async def copy_example_notebook(id: NotebookId, example: ExampleId, caller: Caller):
        return await services.copy_example(caller, id, example)

    return r
