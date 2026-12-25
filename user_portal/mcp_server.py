"""User MCP tools: catalog reads and administrator-scoped database management."""

import asyncio
import re
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from server.mcp_auth import USER_MCP_CLIENT_ID, call, current_access, mcp_server, run_locked
from server.models import (
    DatabaseId,
    DatabaseInput,
    DatabaseRename,
    Environment,
    ServiceError,
    ShareInput,
    ShareObject,
    ShareUpdate,
    TeamId,
)
from server.validation import validation_message

from .directory import UserSession, validate_namespace
from .lineage import MAX_DEPTH, table_lineage
from .mcp_quality import QualityMCPServer
from .preview import run_preview
from .semantic.compiler import Dimension, FieldRef, Filter, MetricName, Order, QuerySpec, unit

READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
CREATE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
UPDATE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
# Replaces what was there: a repeat changes nothing further, but what the call leaves out is gone.
REPLACE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)
INSTRUCTIONS = """Iceberg Workspaces exposes the signed-in user's Apache Iceberg databases.
Start with list_databases: it returns the user's teams with their role per team and the
databases available through them, each with an opaque id (db-...), a display name, an
owning team and an environment (development, acceptance or production). Catalog browsing,
rename and delete tools take the database id, never its name; names repeat across environments. Namespaces are
lists of path parts such as ["analytics", "nested"]; tables and views are addressed by
database id, namespace list and name. Use list_namespaces to walk the tree, list_tables for
the tables and views in one namespace, describe_table and describe_view for schemas,
snapshots and view SQL, get_table_lineage for the tables and source system a table was made from
across producers (or, downstream, the tables made from it) in one call, and preview_rows for up to
100 rendered rows at the current or a given snapshot. list_semantic_models and describe_semantic_model return the Apache Ossie
semantic models stored next to the tables: datasets that map to tables, fields, relationships
and metrics with their SQL expressions, plus what each metric can be split by. describe_semantic_model
gives a summary by default (names, units, first sentences); narrow a large model with search or
dataset, and ask detail="full" for every description. Answer business questions with
query_semantic_model: name metrics (a dataset's own metric as DATASET.metric), dimensions
(DATASET.field, optional time grain) and filters; it
compiles the model's agreed SQL and reads with the user's own grants. Find the exact value to filter
on, such as a region's spelling, with list_dimension_values instead of guessing. State the metric
definition, filters and period with every answer, and use preview_rows only to look at raw rows.
For ad-hoc exploration beyond a semantic model, use query_sql (DuckDB SQL, read-only, scoped to one team and environment with the user's own grants, including received team shares). Prefer query_semantic_model for governed business metrics.
Writers and team administrators can run DDL/DML and CREATE/DROP VIEW with execute_sql; always ask the user before destructive SQL or writes in production. Saved SQL queries shared within a team and environment can be managed with list_saved_queries, get_saved_query, create_saved_query and delete_saved_query. All tools act with the user's own Polaris grants.
No tool uploads files or fetches URLs: SQL runs in an isolated worker that reaches only the catalog and
its storage. Databases are named in SQL by the name list_databases shows; a received share whose name
clashes with one of the team's own databases is named <name>_shared. To load data from elsewhere (a file, an API, another
database), use the Ingestion (dlt) extension's MCP server when it is installed (the Replication
(OLake) extension's to keep a database in step, with its updates and deletes), or write a uv
script with the platform's iceberg_connect.py: it writes with PyIceberg or a writable DuckDB
connection under the user's own grants (AGENTS.md, "Loading data from somewhere else"). Land
outside data as-is in a raw namespace and transform it from there.
Writers create a semantic model with publish_semantic_model: model is its name and definition the
Apache Ossie 0.3.0.dev0 document, with the model's name, datasets, relationships and metrics at its
root. Fields read table columns; keys, relationships and metrics name fields. To replace one, read it with describe_semantic_model first and pass its
entityVersion as expected_version; a newer version is refused. Ask the user before replacing a model
or calling delete_semantic_model, which needs confirm_name equal to model.
Only a current Administrator or Database + bucket administrator of a team may create,
rename or delete its databases. create_database takes the owning team id and environment;
rename_database and delete_database take the database id. Deletion immediately destroys
tables, views, stored files, the bucket and data shares, including in Production. It requires
confirm_name equal to the current display name and can be retried if cleanup stops partway.
Ask the user before a destructive call. list_databases also returns sharedDatabases: databases
of other teams shared with one of the user's teams. They are read-only, the catalog tools show
only their shared tables, views and semantic models, and they cannot be renamed or deleted.
Data shares give another team, an external party or both read access to selected tables,
views and semantic models of a database. list_shares shows a database's outgoing shares and
list_received_shares the shares received by the user's teams. Only a team administrator may
create_share, update_share, rotate_share_credential or delete_share, and list_share_teams
names the teams that can receive one. Views and semantic models share only their definition:
the recipient reads the underlying tables with the same credential, so select those tables
too. By default create_share and update_share add the tables that selected semantic models
read and report them in addedTables. objects in update_share replaces the whole selection: what
you leave out is no longer shared, so ask the user first. create_share of an external share and
rotate_share_credential return a client secret once: hand it only to the intended recipient
and never store it in notebooks, files or chat history. Rotation invalidates the old secret
and delete_share, which needs confirm_name equal to the share's name, ends all access immediately,
so ask the user first.
A share can also be listed (listed=true) when a data catalog extension is installed: its
names, schemas, descriptions and semantic models are published to that catalog, without data
or a credential, so others can find the data product and ask the owning team for access.
A listing grants nothing; contact tells catalog readers whom to ask. update_share can switch it."""

Namespace = Annotated[
    list[Annotated[str, Field(min_length=1, max_length=256)]],
    Field(max_length=100, description="Namespace path as a list of parts, for example ['analytics']."),
]
Name = Annotated[str, Field(min_length=1, max_length=256)]
ModelName = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,256}$", description="Semantic model name: letters, digits, - and _.")]
QUERY_ROWS = 200
Limit = Annotated[int, Field(ge=1, le=100, description="Rows to return, at most 100.")]
Snapshot = Annotated[
    str | None, Field(pattern=r"^[0-9]{1,19}$", description="Snapshot id from describe_table; current when omitted.")
]
DatabaseName = Annotated[str, Field(description="3 to 48 lowercase letters, digits, hyphens or underscores, starting with a letter.")]
Description = Annotated[str, Field(description="Up to 280 characters.")]
ShareId = Annotated[str, Field(pattern=r"^share-[a-f0-9]{32}$", description="Share id (share-...) from list_shares.")]
ShareObjects = Annotated[
    list[ShareObject],
    Field(min_length=1, max_length=50, description="Tables, views and semantic models to share; include at least one table."),
]
Recipient = Annotated[str, Field(description="Who receives the share, for your records; up to 120 characters.")]
Listed = Annotated[bool, Field(description="Publish the share's metadata to the data catalog; grants no access.")]
Contact = Annotated[str, Field(description="Whom catalog readers ask for access, such as a team mailbox; up to 200 characters.")]
Expiry = Annotated[datetime | None, Field(description="ISO 8601 time at which access ends; never when omitted.")]
ModelTables = Annotated[
    bool, Field(description="Also select the tables that selected semantic models read, as the portal does.")
]


def first_sentence(value, limit=160):
    """The first sentence of a description, at most `limit` characters, for summaries."""
    value = " ".join(str(value or "").split())
    end = re.search(r"(?<=[.!?])\s", value)
    value = value[:end.start()] if end else value
    return value if len(value) <= limit else value[:limit].rsplit(" ", 1)[0] + " …"


def model_digest(details, guide, detail="summary", search=None, dataset=None):
    """describe_semantic_model's model and queryable part, narrowed by `search` and `dataset`.

    A model with hundreds of fields and metrics is too large to read whole. The summary keeps what
    an agent needs to pick names for query_semantic_model; `detail="full"` keeps every description.
    """
    homes, needle, full = guide.get("metrics", {}), (search or "").casefold(), detail == "full"
    shown = {"fields": [0, 0], "metrics": [0, 0]}

    def keep(kind, item):
        shown[kind][1] += 1
        found = not needle or any(needle in str(t).casefold()
                                  for t in [item["name"], item.get("label", ""), item["description"], *item["synonyms"]])
        shown[kind][0] += found
        return found

    def sql(item):
        return next((e["expression"] for e in item["expressions"] if e.get("expression")), "")

    model = details["model"]
    if model is not None:
        datasets = []
        for d in model["datasets"]:
            if dataset and d["name"] != dataset:
                continue
            fields = [f for f in d["fields"] if keep("fields", f)]
            if not full:
                fields = [{"name": f["name"], **({"label": f["label"]} if f.get("label") else {}),
                           "datatype": f["datatype"], "dimension": f["dimension"],
                           "timeDimension": f["timeDimension"], "summary": first_sentence(f["description"], 120)}
                          for f in fields]
            datasets.append({k: v for k, v in d.items() if k != "metrics"} | {"fields": fields})
        # One list, named as query_semantic_model takes them: dataset-scoped metrics as DATASET.metric.
        every = [*model["metrics"], *({**m, "name": f"{d['name']}.{m['name']}"} for d in model["datasets"]
                                      for m in d["metrics"])]
        metrics = [m for m in every if (not dataset or homes.get(m["name"]) == dataset) and keep("metrics", m)]
        if not full:
            metrics = [{"name": m["name"], "dataset": homes.get(m["name"]), "unit": unit(m["description"]),
                        "expression": sql(m), "synonyms": m["synonyms"], "summary": first_sentence(m["description"])}
                       for m in metrics]
        model = {**model, "datasets": datasets, "metrics": metrics}
    dimensions = {home: found for home, found in guide.get("dimensions", {}).items() if not dataset or home == dataset}
    if not full:
        # A plain field name means: on the metric's own dataset, or one unambiguous join away.
        dimensions = {home: [f if f.get("ambiguous") or f.get("path") else f["field"] for f in found]
                      for home, found in dimensions.items()}
    result = {"model": model, "queryable": {**guide, "dimensions": dimensions}}
    if search or dataset:
        result["matched"] = {kind: {"shown": n, "of": total} for kind, (n, total) in shown.items()}
    return result


def as_of(out, view):
    """When the table that a governed query counts was last committed, as ISO 8601."""
    committed = (out.get("snapshots", {}).get(view) or {}).get("committedAt")
    return datetime.fromtimestamp(committed / 1000, UTC).isoformat(timespec="seconds") if committed else None


def validated(model, path, **fields):
    try:
        return model(**fields)
    except ValidationError as exc:
        raise ToolError(validation_message(exc.errors(), path)) from None


def session_for(access):
    """A per-request session; the token is the session and is never stored by the gateway."""
    until = time.monotonic() + max(0.0, access.expires_at - time.time())
    return UserSession(
        "mcp:" + access.subject, access.claims["polaris"]["principal_name"], "", "", "",
        access.token, until, until, "",
        oidc_subject=access.subject, oidc_issuer=access.claims["iss"], all_teams=True,
    )


def create_mcp(directory, oidc, *, lock, previews, query_wait=15.0, sql_service=None):
    mcp = mcp_server(
        "iceberg-workspaces", oidc, USER_MCP_CLIENT_ID, title="Iceberg Workspaces",
        instructions=INSTRUCTIONS, server_class=QualityMCPServer,
    )

    @asynccontextmanager
    async def slot(kind):
        # Agents often ask several questions at once: wait briefly for a slot instead of failing.
        try:
            await asyncio.wait_for(previews.acquire(), query_wait)
        except TimeoutError:
            raise ToolError(f"{kind} slots are busy. Try again shortly.") from None
        try:
            yield
        finally:
            previews.release()

    async def query(fn, *args):
        # Directory reads share the gateway lock like every /api request.
        return await run_locked(lock, fn, *args)

    async def resolve(database=None, *, allow_deleting=False, shared=False):
        access = current_access()
        if not access.claims["polaris"]["principal_name"]:
            raise ToolError("Your Keycloak account is not linked to a platform user. Ask an administrator.")
        session = session_for(access)
        # Re-read the identity link, memberships and databases from Polaris on every call. A tool may use this
        # profile until it starts a worker; what it checks after that reads access again.
        profile = await query(directory.profile, session)
        if database is not None:
            available = profile["databases"] + (profile["deletingDatabases"] if allow_deleting else [])
            record = next((d for d in available if d["id"] == database), None)
            received = next((d for d in profile["sharedDatabases"] if d["id"] == database), None)
            if not record and received and not shared:
                raise ToolError("This database is shared with your team read-only. Only its owning team can change it.")
            if not record and received:
                # The recipient team selects the shared objects, as in the portal's Catalog.
                session.team, session.environment = received["sharedWithTeam"], received["environment"]
                return session, profile
            if not record:
                raise ToolError("This database is not available to you. Call list_databases first.")
            session.team, session.environment = record["team"], record["environment"]
        return session, profile

    async def still_readable(session, database, namespace, model, bindings):
        """Revocation while a governed query ran discards the result, as for previews.

        Reads access again, for the model and every table the query read, so it takes no profile.
        """
        profile = await query(directory.profile, session)
        await query(directory.load_semantic_model, session, database, namespace, model, profile)
        for b in bindings:
            await query(directory.details, session, database, b["namespace"], "table", b["table"], profile)

    def namespace_parts(namespace, *names):
        try:
            validate_namespace(namespace)
            validate_namespace(list(names))
        except ServiceError as exc:
            raise ToolError(str(exc)) from None
        return list(namespace)

    @mcp.tool(annotations=READ_ONLY)
    async def list_databases() -> dict[str, Any]:
        """The caller's teams with their role per team, the databases those teams own and read-only shared databases."""
        _, profile = await resolve()
        return {
            "user": profile["user"],
            "teams": [{"id": t["id"], "name": t["name"], "role": t["role"]} for t in profile["teams"]],
            "databases": [
                {k: d[k] for k in ("id", "name", "team", "environment", "description", "status")}
                for d in profile["databases"] + profile["deletingDatabases"]
            ],
            "sharedDatabases": [
                {**{k: d[k] for k in ("id", "name", "team", "ownerTeamName", "sharedWithTeam", "environment", "description")},
                 "shared": True, "readOnly": True}
                for d in profile["sharedDatabases"]
            ],
        }

    @mcp.tool(annotations=CREATE)
    async def create_database(
        team: TeamId, name: DatabaseName, environment: Environment = "development", description: Description = ""
    ) -> dict[str, Any]:
        """Create an Iceberg catalog and dedicated bucket for a team you administer."""
        data = validated(DatabaseInput, "/api/databases", team=team, name=name, environment=environment, description=description)
        session, _ = await resolve()
        session.team, session.environment = data.team, data.environment
        return await query(directory.create_database, session, data.name, data.description)

    @mcp.tool(annotations=UPDATE)
    async def rename_database(database: DatabaseId, name: DatabaseName) -> dict[str, Any]:
        """Rename a database of a team you administer; its id, bucket and grants stay the same."""
        data = validated(DatabaseRename, "/api/databases", name=name)
        session, _ = await resolve(database)
        return await query(directory.rename_database, session, database, data.name)

    @mcp.tool(annotations=DESTRUCTIVE)
    async def delete_database(database: DatabaseId, confirm_name: str) -> dict[str, Any]:
        """Permanently delete a database and its data; exact display name required, including on retry."""
        session, _ = await resolve(database, allow_deleting=True)
        return await query(directory.delete_database, session, database, confirm_name)

    @mcp.tool(annotations=READ_ONLY)
    async def list_namespaces(database: DatabaseId, namespace: Namespace = []) -> dict[str, Any]:  # noqa: B006
        """Child namespaces of a database or of one namespace; omit namespace for the top level."""
        parts = namespace_parts(namespace)
        session, profile = await resolve(database, shared=True)
        result = await query(directory.contents, session, database, parts, profile)
        return {"database": database, "namespace": parts, "namespaces": result["namespaces"]}

    @mcp.tool(annotations=READ_ONLY)
    async def list_tables(database: DatabaseId, namespace: Namespace) -> dict[str, Any]:
        """Tables and views in one namespace."""
        parts = namespace_parts(namespace)
        if not parts:
            raise ToolError("Select a namespace.")
        session, profile = await resolve(database, shared=True)
        result = await query(directory.contents, session, database, parts, profile)
        return {"database": database, "namespace": parts, "tables": result["tables"], "views": result["views"]}

    @mcp.tool(annotations=READ_ONLY)
    async def describe_table(database: DatabaseId, namespace: Namespace, table: Name) -> dict[str, Any]:
        """Description, schema, live row count, partitioning, sort order, branches and tags and the latest snapshots
        of a table, and its producer with its input tables or source system when the producer recorded them."""
        parts = namespace_parts(namespace, table)
        if not parts:
            raise ToolError("Select a namespace.")
        session, profile = await resolve(database, shared=True)
        details = await query(directory.details, session, database, parts, "table", table, profile)
        keep = (
            "name", "namespace", "uuid", "formatVersion", "location", "comment", "producer", "columns", "properties",
            "rowCount", "currentSnapshotId", "updatedAt", "refs", "partitionSpecs", "defaultSpecId",
            "sortOrders", "defaultSortOrderId",
        )
        return {
            **{k: details[k] for k in keep},
            "snapshotCount": len(details["snapshots"]),
            "snapshots": details["snapshots"][:10],
            "history": details["history"][:10],
        }

    @mcp.tool(annotations=READ_ONLY)
    async def describe_view(database: DatabaseId, namespace: Namespace, view: Name) -> dict[str, Any]:
        """Description, schema and the SQL of the latest versions of a view."""
        parts = namespace_parts(namespace, view)
        if not parts:
            raise ToolError("Select a namespace.")
        session, profile = await resolve(database, shared=True)
        details = await query(directory.details, session, database, parts, "view", view, profile)
        keep = ("name", "namespace", "uuid", "formatVersion", "location", "comment", "columns", "properties",
                "currentVersionId")
        return {**{k: details[k] for k in keep}, "versions": details["versions"][:5]}

    @mcp.tool(annotations=READ_ONLY)
    async def get_table_lineage(
        database: DatabaseId, namespace: Namespace, table: Name,
        direction: Annotated[Literal["upstream", "downstream", "both"], Field(description=(
            "upstream: the tables and source system it was made from; downstream: the tables made from it."))]
        = "upstream",
        depth: Annotated[int, Field(ge=1, le=MAX_DEPTH, description=f"Steps to follow, at most {MAX_DEPTH}.")] = 3,
    ) -> dict[str, Any]:
        """The lineage of a table across producers (Ingestion, Replication, dbt, Machine Learning): nodes with
        their catalog address, producer and source system, and edges from input to output.

        Read with your own permissions: an input you cannot read is a node with visible false and no details.
        Downstream searches the tables you can read in the same environment, within limits; truncated and
        notes say when the result is incomplete.
        """
        parts = namespace_parts(namespace, table)
        if not parts:
            raise ToolError("Select a namespace.")
        session, profile = await resolve(database, shared=True)
        environment = session.environment
        # The start database first: tables that read a table are most often next to it.
        candidates = sorted(
            (d for d in [*profile["databases"], *profile["sharedDatabases"]] if d["environment"] == environment),
            key=lambda d: d["id"] != database,
        )
        result = await table_lineage(
            {"database": database, "namespace": parts, "name": table}, direction, depth,
            read=lambda *address: query(directory.lineage_table, session, profile, *address),
            namespace_contents=lambda *where: query(directory.lineage_namespace, session, *where),
            databases=candidates,
        )
        if result is None:
            raise ToolError("This table is not available with your permissions.")
        return result

    @mcp.tool(annotations=READ_ONLY)
    async def list_semantic_models(database: DatabaseId, namespace: Namespace) -> dict[str, Any]:
        """Names of the semantic models in one namespace; empty when the feature is off or not granted."""
        parts = namespace_parts(namespace)
        if not parts:
            raise ToolError("Select a namespace.")
        session, profile = await resolve(database, shared=True)
        models = await query(directory.list_semantic_models, session, database, parts, profile)
        return {"database": database, "namespace": parts, "semanticModels": models}

    @mcp.tool(annotations=READ_ONLY)
    async def describe_semantic_model(
        database: DatabaseId, namespace: Namespace, model: Name,
        detail: Annotated[Literal["summary", "full"], Field(
            description="summary: names, types, units and first sentences; full: every description and expression."
        )] = "summary",
        search: Annotated[str | None, Field(min_length=1, max_length=100, description=(
            "Keep only the fields and metrics whose name, synonyms or description contain this text."))] = None,
        dataset: Annotated[str | None, Field(min_length=1, max_length=128, description=(
            "Keep only this dataset's fields and the metrics that count it."))] = None,
        include_definition: bool = False,
    ) -> dict[str, Any]:
        """Datasets (with their source tables and fields), relationships and metrics of a semantic model,
        and what query_semantic_model can split each metric by.

        The summary is enough to pick metric and dimension names; narrow a large model with search or
        dataset, and ask detail="full" for every description. include_definition also returns the
        document exactly as Polaris stores it.
        """
        parts = namespace_parts(namespace, model)
        if not parts:
            raise ToolError("Select a namespace.")
        session, profile = await resolve(database, shared=True)
        details = await query(directory.details, session, database, parts, "semantic-model", model, profile)
        keep = ("name", "namespace", "specVersion", "entityVersion") + (("definition",) if include_definition else ())
        guide = await query(directory.semantic_query_guide, session, profile, database, parts, model)
        return {**{k: details[k] for k in keep}, **model_digest(details, guide, detail, search, dataset)}

    @mcp.tool(annotations=READ_ONLY)
    async def preview_rows(
        database: DatabaseId, namespace: Namespace, table: Name, limit: Limit = 20, snapshot_id: Snapshot = None
    ) -> dict[str, Any]:
        """Up to 100 rows of a table rendered as text, with each column's type, at the current or a given snapshot."""
        parts = namespace_parts(namespace, table)
        if not parts:
            raise ToolError("Select a namespace.")
        async with slot("Preview"):
            session, profile = await resolve(database, shared=True)
            prepared = await query(directory.preview_request, session, database, parts, table, snapshot_id, limit,
                                   profile)
            # The sandboxed subprocess runs without the lock, like the portal preview.
            result = await call(run_preview, prepared)
            # Revocation while reading discards the result, as in the portal preview: this reads access again,
            # so it never gets the profile from before the read.
            await query(directory.details, session, database, parts, "table", table)
            return result

    @mcp.tool(annotations=READ_ONLY)
    async def query_semantic_model(
        database: DatabaseId, namespace: Namespace, model: Name,
        metrics: Annotated[list[MetricName], Field(min_length=1, max_length=5)],
        dimensions: Annotated[list[Dimension], Field(max_length=5)] = [],  # noqa: B006
        filters: Annotated[list[Filter], Field(max_length=10)] = [],  # noqa: B006
        order_by: Annotated[list[Order], Field(max_length=5)] = [],  # noqa: B006
        limit: Annotated[int, Field(ge=1, le=QUERY_ROWS)] = 100,
    ) -> dict[str, Any]:
        """Answer a business question with a semantic model's agreed metrics, split by dimensions
        (DATASET.field, optional time grain and via) and filtered, read with your own permissions."""
        parts = namespace_parts(namespace, model)
        if not parts:
            raise ToolError("Select a namespace.")
        try:
            spec = QuerySpec(metrics=metrics, dimensions=dimensions, filters=filters, order_by=order_by, limit=limit)
        except ValidationError as exc:
            raise ToolError(validation_message(exc.errors(), "query")) from None
        async with slot("Query"):
            session, profile = await resolve(database, shared=True)
            _, compiled, job = await query(directory.semantic_query_job, session, profile, database, parts, model,
                                           spec, QUERY_ROWS)
            out = await call(run_preview, job, "user_portal.semantic.worker", "Query")
            await still_readable(session, database, parts, model, compiled.bindings)
        return {
            "model": {"database": database, "namespace": parts, "name": model},
            "columns": compiled.columns, "rows": out["rows"], "rowCount": len(out["rows"]),
            "truncated": out["truncated"], "metrics": compiled.metrics, "joinPaths": compiled.join_paths,
            "sql": compiled.pretty, "params": compiled.params, "dataAsOf": as_of(out, compiled.metrics[0]["dataset"]),
        }

    @mcp.tool(annotations=READ_ONLY)
    async def list_dimension_values(
        database: DatabaseId, namespace: Namespace, model: Name, field: FieldRef,
        search: Annotated[str | None, Field(min_length=1, max_length=100, description=(
            "Keep only the values whose text contains this, ignoring case."))] = None,
        limit: Annotated[int, Field(ge=1, le=QUERY_ROWS)] = 50,
    ) -> dict[str, Any]:
        """Distinct values of one dimension (DATASET.field) with their row counts, optionally only those
        containing search, to find the exact value for a query_semantic_model filter."""
        parts = namespace_parts(namespace, model)
        if not parts:
            raise ToolError("Select a namespace.")
        async with slot("Query"):
            session, profile = await resolve(database, shared=True)
            compiled, job = await query(directory.semantic_values_job, session, profile, database, parts, model,
                                        field, search, limit)
            out = await call(run_preview, job, "user_portal.semantic.worker", "Query")
            await still_readable(session, database, parts, model, compiled.bindings)
        return {
            "model": {"database": database, "namespace": parts, "name": model}, "field": field,
            "values": [{"value": value, "rows": rows} for value, rows in out["rows"]],
            "truncated": out["truncated"], "dataAsOf": as_of(out, compiled.bindings[0]["view"]),
        }

    @mcp.tool(annotations=DESTRUCTIVE)
    async def publish_semantic_model(
        database: DatabaseId, namespace: Namespace, model: ModelName,
        definition: Annotated[dict[str, Any], Field(
            description="One Apache Ossie 0.3.0.dev0 document: the model's name, datasets, relationships "
                        "and metrics at its root.")],
        expected_version: Annotated[int | None, Field(description="entityVersion from describe_semantic_model; "
                                                                  "required to replace an existing model.")] = None,
    ) -> dict[str, Any]:
        """Create the semantic model named model in a namespace, or replace the version you read (Writer role).

        Replacing overwrites the stored definition; the earlier one is not kept.
        """
        parts = namespace_parts(namespace, model)
        if not parts:
            raise ToolError("Select a namespace.")
        session, _ = await resolve(database)
        return await query(directory.publish_semantic_model, session, database, parts, model, definition,
                           expected_version)

    @mcp.tool(annotations=DESTRUCTIVE)
    async def delete_semantic_model(
        database: DatabaseId, namespace: Namespace, model: ModelName, confirm_name: str
    ) -> dict[str, Any]:
        """Permanently delete a semantic model (Writer role); confirm_name must equal model, its name."""
        parts = namespace_parts(namespace, model)
        if not parts:
            raise ToolError("Select a namespace.")
        session, _ = await resolve(database)
        return await query(directory.delete_semantic_model, session, database, parts, model, confirm_name)

    async def owned_share(database, share):
        """A session for the share's owning database; the share must belong to it."""
        session, _ = await resolve(database)
        principal = await query(directory.share, session, share)
        if principal["properties"]["portal.database"] != database:
            raise ToolError("This share belongs to another database. Call list_shares first.")
        return session

    @mcp.tool(annotations=READ_ONLY)
    async def list_share_teams(database: DatabaseId) -> dict[str, Any]:
        """Teams that can receive a share of this database: every team other than its owner."""
        session, _ = await resolve(database)
        return {"database": database, "teams": await query(directory.share_teams, session)}

    @mcp.tool(annotations=READ_ONLY)
    async def list_shares(database: DatabaseId) -> dict[str, Any]:
        """Outgoing data shares of a database, with the objects each one grants; never secrets."""
        session, _ = await resolve(database)
        return await query(directory.outgoing_shares, session, database)

    @mcp.tool(annotations=READ_ONLY)
    async def list_received_shares() -> dict[str, Any]:
        """Data shares received by any of your teams, in every environment, with their objects."""
        session, _ = await resolve()
        return {"shares": await query(directory.received_shares, session)}

    @mcp.tool(annotations=CREATE)
    async def create_share(
        database: DatabaseId,
        name: Name,
        objects: ShareObjects,
        external: bool = True,
        recipient_team: TeamId | None = None,
        listed: Listed = False,
        contact: Contact = "",
        recipient: Recipient = "",
        description: Description = "",
        expires_at: Expiry = None,
        include_model_tables: ModelTables = True,
    ) -> dict[str, Any]:
        """Share selected objects of a database you administer with another team, externally, in the
        data catalog, or a combination. Set external=false for a share without an external credential.

        An external share returns its connection details and client secret once.
        """
        data = validated(
            ShareInput, "/api/shares", database=database, name=name, objects=[o.model_dump() for o in objects],
            external=external, recipientTeam=recipient_team, listed=listed, contact=contact, recipient=recipient,
            description=description, expiresAt=expires_at,
        )
        session, _ = await resolve(database)
        return await query(lambda: directory.create_share(session, data, include_model_tables=include_model_tables))

    @mcp.tool(annotations=REPLACE)
    async def update_share(
        database: DatabaseId,
        share: ShareId,
        objects: ShareObjects | None = None,
        recipient: Recipient | None = None,
        description: Description | None = None,
        listed: Listed | None = None,
        contact: Contact | None = None,
        expires_at: Expiry = None,
        remove_expiry: bool = False,
        include_model_tables: ModelTables = True,
    ) -> dict[str, Any]:
        """Change a share's objects, recipient, description, listing, contact or expiry; omitted fields stay
        as they are.

        objects replaces the whole selection: an object you leave out is no longer shared, and its
        recipients lose access to it at once.
        """
        if expires_at and remove_expiry:
            raise ToolError("Give expires_at or remove_expiry, not both.")
        fields = {"recipient": recipient, "description": description, "listed": listed, "contact": contact,
                  "expiresAt": expires_at}
        fields = {k: v for k, v in fields.items() if v is not None}
        if objects is not None:
            fields["objects"] = [o.model_dump() for o in objects]
        if remove_expiry:
            fields["expiresAt"] = None
        if not fields:
            raise ToolError("Nothing to change.")
        data = validated(ShareUpdate, "/api/shares", **fields)
        session = await owned_share(database, share)
        return await query(lambda: directory.update_share(session, share, data, include_model_tables=include_model_tables))

    @mcp.tool(annotations=DESTRUCTIVE)
    async def rotate_share_credential(database: DatabaseId, share: ShareId) -> dict[str, Any]:
        """Issue a new client secret for an external share; the old secret stops working at once."""
        session = await owned_share(database, share)
        return await query(directory.rotate_share, session, share)

    @mcp.tool(annotations=DESTRUCTIVE)
    async def delete_share(database: DatabaseId, share: ShareId, confirm_name: str) -> dict[str, Any]:
        """Delete a share: all access through it ends immediately. confirm_name must equal the share's name."""
        session = await owned_share(database, share)
        return await query(directory.delete_share, session, share, confirm_name)

    if sql_service is not None:
        async def resolve_sql_session(team: str, environment: str):
            session, profile = await resolve()
            session.name = profile["user"]["name"]
            session.team = team
            session.environment = environment
            session.all_teams = False
            return session

        @mcp.tool(annotations=READ_ONLY)
        async def query_sql(
            team: TeamId,
            environment: Environment,
            sql: Annotated[str, Field(min_length=1, max_length=200_000, description="Read-only DuckDB SQL query.")],
            default_database: str | None = None,
            limit: Annotated[int, Field(ge=1, le=10000)] = 200,
        ) -> dict[str, Any]:
            """Execute read-only DuckDB SQL against databases (and received shares) in one team and environment.

            Prefer query_semantic_model for governed business metrics; use query_sql for ad-hoc exploration.
            """
            session = await resolve_sql_session(team, environment)
            try:
                return await sql_service.run_query(
                    session,
                    sql=sql,
                    mode="read",
                    default_database=default_database,
                    limit=limit,
                    team=team,
                    environment=environment,
                )
            except ServiceError as exc:
                raise ToolError(str(exc)) from None

        @mcp.tool(annotations=DESTRUCTIVE)
        async def execute_sql(
            team: TeamId,
            environment: Environment,
            sql: Annotated[str, Field(min_length=1, max_length=200_000, description="DuckDB DDL/DML SQL script.")],
            default_database: str | None = None,
            limit: Annotated[int, Field(ge=1, le=10000)] = 200,
        ) -> dict[str, Any]:
            """Execute write DuckDB SQL (CREATE/DROP SCHEMA, TABLE, VIEW, INSERT, UPDATE, DELETE, MERGE).

            Requires the Writer or Administrator role in the team. Ask the user before mutating data or writing
            in production.
            """
            session = await resolve_sql_session(team, environment)
            try:
                return await sql_service.run_query(
                    session,
                    sql=sql,
                    mode="write",
                    default_database=default_database,
                    limit=limit,
                    team=team,
                    environment=environment,
                )
            except ServiceError as exc:
                raise ToolError(str(exc)) from None

        @mcp.tool(annotations=READ_ONLY)
        async def list_saved_queries(
            team: TeamId,
            environment: Environment,
            search: str = "",
        ) -> dict[str, Any]:
            """List saved SQL queries shared by a team in one environment."""
            session = await resolve_sql_session(team, environment)
            try:
                return await sql_service.list_saved_queries(
                    session, team=team, environment=environment, search=search
                )
            except ServiceError as exc:
                raise ToolError(str(exc)) from None

        @mcp.tool(annotations=READ_ONLY)
        async def get_saved_query(
            team: TeamId,
            environment: Environment,
            saved_query: Annotated[str, Field(pattern=r"^sq-[a-f0-9]{32}$")],
        ) -> dict[str, Any]:
            """Read a saved SQL query by its id."""
            session = await resolve_sql_session(team, environment)
            try:
                return await sql_service.get_saved_query(
                    session, saved_query, team=team, environment=environment
                )
            except ServiceError as exc:
                raise ToolError(str(exc)) from None

        @mcp.tool(annotations=CREATE)
        async def create_saved_query(
            team: TeamId,
            environment: Environment,
            name: Annotated[str, Field(min_length=1, max_length=80)],
            sql: Annotated[str, Field(min_length=1, max_length=200_000)],
            description: str = "",
            default_database: str | None = None,
        ) -> dict[str, Any]:
            """Save a team-shared SQL query in one environment (requires Writer or Administrator role)."""
            session = await resolve_sql_session(team, environment)
            try:
                return await sql_service.create_saved_query(
                    session,
                    name=name,
                    sql=sql,
                    description=description,
                    default_database=default_database,
                    team=team,
                    environment=environment,
                )
            except ServiceError as exc:
                raise ToolError(str(exc)) from None

        @mcp.tool(annotations=DESTRUCTIVE)
        async def delete_saved_query(
            team: TeamId,
            environment: Environment,
            saved_query: Annotated[str, Field(pattern=r"^sq-[a-f0-9]{32}$")],
            confirm_name: str,
        ) -> dict[str, Any]:
            """Delete a saved SQL query; confirm_name must match its exact name."""
            session = await resolve_sql_session(team, environment)
            try:
                return await sql_service.delete_saved_query(
                    session, saved_query, confirm_name=confirm_name, team=team, environment=environment
                )
            except ServiceError as exc:
                raise ToolError(str(exc)) from None

    mcp.enable_feedback(resolve)
    return mcp
