"""MCP server: the Notebooks extension for AI agents, with the same capabilities and rules as the REST API.

Agents sign in through Keycloak with `iceberg-notebooks-mcp` (PKCE, loopback redirect). Every
session starts with a short-lived scoped personal Polaris token minted via Bridge `user-tokens`.
"""

from contextlib import asynccontextmanager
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
from .errors import NotebooksError

MAX_BODY = 512 * 1024
READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
DESTRUCTIVE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False
)

INSTRUCTIONS = """Notebooks (marimo) on the Iceberg Data Platform: Python notebooks for PyIceberg,
DuckDB, Polars, Iceberg v3, branches, dlt and visualizations.

A notebook is a marimo file in the team's shared folder. A session is a running, isolated marimo
instance in which you open notebooks for one database.

Start with whoami to see your teams, roles, owned and shared databases, and which environments have
Notebooks enabled. Sessions only start in environments a team administrator enabled
(enable_environment). Every session runs as the signed-in person using a short-lived personal
catalog token scoped to one team and environment (read-only for readers and shared databases,
read/write for writers and admins on owned databases).

Use start_session to start a session for a database, list_sessions to see your running sessions,
list_notebooks / create_notebook / copy_example to manage the team's notebooks through a session,
and stop_session to end it. For quick ad-hoc SQL queries, prefer the core user portal's SQL tools
instead of starting a session."""

Environment = Literal["development", "acceptance", "production"]
TeamId = Annotated[str, Field(pattern=r"^team-[a-f0-9]{32}$", description="Team id from whoami.")]
DatabaseId = Annotated[str, Field(pattern=r"^db-[a-f0-9]{32}$", description="Database id from whoami.")]
SessionId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$", description="Session id from list_sessions.")]
ExampleId = Annotated[
    str, Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,80}\.py$", description="Example id from list_examples.")
]


class Verifier:
    """Verifies MCP bearer tokens and remembers each owner's newest one for session token renewal."""

    def __init__(self, verifier, credentials):
        self.verifier = verifier
        self.credentials = credentials

    async def verify_token(self, token):
        try:
            caller = await self.verifier.verify(token)
        except NotebooksError:
            return None
        self.credentials.seen(caller)
        return AccessToken(
            token=token,
            client_id=caller.client,
            scopes=[],
            expires_at=int(caller.expires_at),
            subject=caller.subject,
            claims={"name": caller.name, "azp": caller.client},
        )


def current() -> Caller:
    access = get_access_token()
    if access is None:
        raise ToolError("Sign in through Keycloak to use these tools.")
    return Caller(
        access.token,
        access.subject,
        access.claims.get("name", ""),
        access.client_id,
        float(access.expires_at or 0),
    )


def create_mcp(settings, services, verifier, credentials):
    mcp = MCPServer(
        "iceberg-notebooks",
        title="Notebooks (marimo)",
        instructions=INSTRUCTIONS,
        token_verifier=Verifier(verifier, credentials),
        auth=AuthSettings(
            issuer_url=settings.issuer,
            resource_server_url=settings.origin + "/mcp",
            validate_token_resource=False,
        ),
        log_level="WARNING",
    )

    async def call(fn, *args, **kwargs):
        try:
            return await fn(current(), *args, **kwargs)
        except NotebooksError as exc:
            detail = f" Detail: {exc.detail}" if exc.detail else ""
            raise ToolError(f"{exc} [{exc.code}]{detail}") from None

    @mcp.tool(annotations=READ)
    async def whoami() -> dict[str, Any]:
        """Your teams, roles, owned and shared databases, enabled environments, and available examples."""
        return await call(services.whoami)

    @mcp.tool(annotations=READ)
    async def list_environments(team: TeamId) -> dict[str, Any]:
        """Where Notebooks is enabled for a team, and the databases of each environment."""
        return await call(services.environments, team)

    @mcp.tool(annotations=WRITE)
    async def enable_environment(team: TeamId, environment: Environment) -> dict[str, Any]:
        """Enable Notebooks for a team environment (team administrators). Ask the user first."""
        return await call(services.enable_environment, team, environment)

    @mcp.tool(annotations=DESTRUCTIVE)
    async def disable_environment(team: TeamId, environment: Environment) -> dict[str, Any]:
        """Disable Notebooks for a team environment (team administrators) and stop running sessions there."""
        return await call(services.disable_environment, team, environment)

    @mcp.tool(annotations=READ)
    async def list_examples() -> dict[str, Any]:
        """Example notebooks shipped with the Notebooks extension."""
        return await call(services.list_examples)

    @mcp.tool(annotations=READ)
    async def list_sessions(team: TeamId | None = None, environment: Environment | None = None) -> dict[str, Any]:
        """Your running sessions, optionally filtered by team or environment."""
        return await call(services.list_sessions, team, environment)

    @mcp.tool(annotations=WRITE)
    async def start_session(
        team: TeamId,
        database: DatabaseId,
        environment: Environment = "development",
        namespace: list[str] | None = None,
        table: str = "",
    ) -> dict[str, Any]:
        """Start an isolated marimo session for a database using your scoped personal catalog token.

        It keeps running while you have a Notebooks browser sign-in or a valid token from this client;
        at most a few run per person. Starting the same database again returns the running session."""
        return await call(
            services.start_session,
            team=team,
            environment=environment,
            database=database,
            namespace=namespace,
            table=table,
        )

    @mcp.tool(annotations=DESTRUCTIVE)
    async def stop_session(session: SessionId) -> dict[str, Any]:
        """Stop one of your running sessions. The team's notebooks stay in the shared folder."""
        return await call(services.stop_session, session)

    @mcp.tool(annotations=READ)
    async def list_notebooks(session: SessionId) -> dict[str, Any]:
        """List the notebooks (marimo files) in the team's shared folder, through one of your sessions."""
        return await call(services.list_notebooks, session)

    @mcp.tool(annotations=WRITE)
    async def create_notebook(
        session: SessionId, name: Annotated[str, Field(min_length=1, max_length=64)]
    ) -> dict[str, Any]:
        """Create a new notebook from the starter template in the team's shared folder, through a session."""
        return await call(services.create_notebook, session, name)

    @mcp.tool(annotations=WRITE)
    async def copy_example(session: SessionId, example: ExampleId) -> dict[str, Any]:
        """Copy one of the platform example notebooks and its data files into the team's examples folder."""
        return await call(services.copy_example, session, example)

    return mcp


class Endpoint:
    """ASGI endpoint for /mcp that forwards to the transport of the running lifespan, with a body cap."""

    def __init__(self):
        self.app = None

    async def __call__(self, scope, receive, send):
        if self.app is None:
            await JSONResponse(
                {"error": "The MCP transport is not running.", "code": "unavailable"}, status_code=503
            )(scope, receive, send)
            return
        body, more = bytearray(), True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                break
            body.extend(message.get("body", b""))
            more = message.get("more_body", False)
            if len(body) > MAX_BODY:
                await JSONResponse({"error": "Request is too large.", "code": "too_large"}, status_code=413)(
                    scope, receive, send
                )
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
    metadata = {
        "resource": settings.origin + "/mcp",
        "authorization_servers": [settings.issuer],
        "bearer_methods_supported": ["header"],
        "scopes_supported": ["openid", "profile"],
        "resource_name": "Notebooks (marimo)",
    }

    @app.get("/.well-known/oauth-protected-resource", include_in_schema=False)
    @app.get("/.well-known/oauth-protected-resource/mcp", include_in_schema=False)
    def resource_metadata():
        return metadata

    @asynccontextmanager
    async def running():
        endpoint.app = mcp.streamable_http_app(
            streamable_http_path="/mcp",
            stateless_http=True,
            json_response=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            endpoint.app = None

    return running
