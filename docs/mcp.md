# Core MCP tools

The user portal serves a [Model Context Protocol](https://modelcontextprotocol.io) endpoint at
`/mcp`, so an AI agent works with your databases, semantic models and data shares as you. This page
describes every tool of that core endpoint; [why the MCP tools work this way](mcp-design.md) explains the choices behind them. To register the
endpoint in a coding agent, see [AI agents](ai-agents.md).
Platform administrators have a separate endpoint on the administration portal, described in the
[administration guide](admin-guide.md#connect-an-mcp-client).

Each [extension](extensions.md) can provide its own MCP server with its own tools, described on its
page: [Notebooks (marimo)](notebooks.md#api-and-mcp-server) at `http://localhost:3016/mcp` (client
`iceberg-notebooks-mcp`), [Conversational BI](conversational-bi.md#mcp-tools) at `http://localhost:3007/mcp` (client
`iceberg-conversationalbi-mcp`), [dbt pipelines](dbt.md#mcp-tools) at `http://localhost:3004/mcp` (client
`iceberg-dbt-mcp`), [Ingestion (dlt)](ingestion.md#mcp-tools) at `http://localhost:3008/mcp` (client
`iceberg-ingestion-mcp`), [Replication (OLake)](replication.md#mcp-tools) at `http://localhost:3014/mcp` (client
`iceberg-replication-mcp`), [Maintenance](maintenance.md#connect-an-ai-agent) at `http://localhost:3013/mcp` (client
`iceberg-maintenance-mcp`), [Evaluations](evaluations.md#connect-an-ai-agent) at `http://localhost:3012/mcp`
(client `iceberg-evaluations-mcp`) and [Machine Learning](machine-learning.md#connect-an-ai-agent) at
`http://localhost:3015/mcp` (client `iceberg-ml-mcp`). They exist only when the extension is installed. On Kubernetes each is `/mcp`
on its own HTTPS host; see [addresses and sign-in](install-kubernetes.md#addresses-and-sign-in).

## How every tool works

- **As you.** The agent signs in through Keycloak with the public `iceberg-user-mcp` client. Each call
  carries your token. The portal re-reads your teams and roles from Polaris on every call, and
  Polaris applies your grants. A tool can never see or do more than you can in the portal.
- **By id.** Databases are addressed by their opaque id (`db-…`), never by name, because names repeat
  across environments. Namespaces are lists of parts, such as `["analytics", "nested"]`.
- **Governed questions first, separate SQL tools.** When a semantic model exists for a business
  question, prefer `query_semantic_model` so metrics stay governed. For ad-hoc analysis or table/view
  creation, read-only SQL (`query_sql`) and write SQL (`execute_sql`) are separate tools running
  in the isolated `sql-worker` container with your own Polaris grants.
- **Errors are answers.** A refused call returns a tool error with a reason the agent can act on, such
  as the metrics that do exist or the `entityVersion` it must read first.

With [local MCP diagnostics](mcp-quality.md) enabled, each user portal tool accepts an optional `intent`.
Use `send_feedback` on the user portal to report missing information or a confusing input to its
operators. Keep these descriptions generic and omit sensitive data.

## Tool reference

### Catalog

| Tool | What it does |
| --- | --- |
| `list_databases` | Your teams with your role in each, the databases they own, and `sharedDatabases`: databases of other teams shared with yours, read-only. Start here. |
| `list_namespaces` | Child namespaces of a database or of one namespace. |
| `list_tables` | Tables and views in one namespace. |
| `describe_table` | Schema with column comments, `rowCount`, partitioning, sort order, branches and tags, and the latest snapshots. `producer` names what last wrote the table, with its input tables or the source system it was loaded from (`sourceSystem`), when the producer recorded them. |
| `describe_view` | Schema and the SQL of the latest view versions. |
| `get_table_lineage` | The lineage of a table across producers, such as a REST API → bronze → silver → gold → predictions, in one call. See [table lineage](#table-lineage). |
| `preview_rows` | Up to 100 rows rendered as text, with each column's type, at the current or a given snapshot. Uses a [query slot](mcp-design.md#query-slots). |

`rowCount` is how many rows the table has now: the current snapshot's `total-records` minus its
`total-position-deletes`, which a dbt rebuild writes over the rows it replaced. It is `null` when the
snapshot has equality deletes, whose rows only a read of the table can count, and `0` for a table
without a snapshot. The snapshots keep their raw summary.

### Table lineage

`get_table_lineage(database, namespace, table, direction="upstream", depth=3)` follows the
[table properties](https://github.com/sanderdw/iceberg-data-platform/blob/main/contracts/bridge/v1/table-properties.md)
that producers write: the input tables that dbt and Machine Learning record (`lineage.inputs`), and the
source system that Ingestion and Replication record (`lineage.source`).

| Parameter | Meaning |
| --- | --- |
| `direction` | `upstream` (the default): what the table was made from. `downstream`: the tables made from it. `both`. |
| `depth` | Steps to follow, 1 to 10, 3 by default. A value outside the range is refused. |

It returns:

```json
{
  "table": {"database": "db-…", "namespace": ["gold"], "name": "daily_gas_weather"},
  "direction": "upstream", "depth": 3,
  "nodes": [
    {"id": "db-….gold.daily_gas_weather", "kind": "table", "database": "db-…", "databaseName": "home",
     "namespace": ["gold"], "name": "daily_gas_weather", "visible": true, "depth": 0,
     "producer": {"name": "dbt", "node": "model.energy.daily_gas_weather", "runId": "…", "runAt": "2026-12-01T05:00:00.000Z"},
     "sourceSystem": null, "inputsTruncated": false},
    {"id": "db-….raw.weather", "kind": "table", "database": "db-…", "databaseName": null,
     "namespace": ["raw"], "name": "weather", "visible": false, "depth": 2,
     "producer": null, "sourceSystem": null, "inputsTruncated": false},
    {"id": "source-system:rest_api:energy-readings", "kind": "source-system",
     "type": "rest_api", "name": "energy-readings", "depth": 3}
  ],
  "edges": [{"from": "db-….silver.daily_energy_weather", "to": "db-….gold.daily_gas_weather"}],
  "truncated": false, "notes": [], "searched": null
}
```

- **Nodes** are tables and source systems. `depth` is the number of steps from the table you asked
  about, which is `0`. A table that names a source system also has `sourceSystem`, and a
  `source-system` node starts its chain.
- **Edges** run from an input to what was made from it, in both directions.
- **Your permissions.** Every table is read as you. An input you cannot read, in a database of
  another team or outside a share you received, is a node with `visible: false` and no producer,
  source system or database name.
- **Downstream** searches the databases you can read in the same environment as the table: your
  teams' databases and the tables of shares you received. `searched` says how many databases and
  tables it read, and `complete` whether that was all of them.
- **Limits.** Upstream reads at most 200 tables; downstream reads at most 500 tables in 200
  namespaces. When a limit or `depth` cut the graph short, or a producer recorded only the first 50
  inputs of a table, `truncated` is `true` and `notes` says what was left out. See
  [why lineage works this way](mcp-design.md#lineage-comes-from-the-tables-themselves).

### Semantic models

| Tool | What it does |
| --- | --- |
| `list_semantic_models` | Names of the [Apache Ossie](https://github.com/apache/ossie) models stored in one namespace. |
| `describe_semantic_model` | The model: datasets, fields, relationships, metrics (a dataset's own metrics named `DATASET.metric`) and AI instructions, and `queryable`: the dataset each metric counts, what it can be split by, and `problems`. It returns a summary by default. `search` and `dataset` narrow it, `detail="full"` returns every description and expression, and `include_definition` adds the stored document. |
| `query_semantic_model` | Answers a question with up to 5 metrics (a dataset's own as `DATASET.metric`), 5 dimensions (`DATASET.field`, optionally with a `day`, `week`, `month`, `quarter` or `year` grain and the relationships to follow with `via`), 10 filters and 200 rows. It returns the rows, the metric definitions with their unit, the compiled SQL and parameters, and `dataAsOf`. Uses a query slot. |
| `list_dimension_values` | Distinct values of one dimension with their row counts. `search` keeps only values that contain it, ignoring case. Use it to find the exact value to filter on. Uses a query slot. |
| `publish_semantic_model` | Creates a model or replaces one (Writer role). `model` is its name and `definition` the [Apache Ossie 0.3.0.dev0](https://github.com/apache/ossie/blob/main/core-spec/spec.md) document, with the model at its root. Replacing it needs the `entityVersion` you read, as `expected_version`, and overwrites the stored model. It returns the warnings from validation. |
| `delete_semantic_model` | Deletes the model named `model` (Writer role). `confirm_name` must equal that name. |

### SQL workbench

| Tool | What it does |
| --- | --- |
| `query_sql` | Run a read-only DuckDB SQL query (`SELECT`, `WITH`, `SHOW`, `DESCRIBE`, `SUMMARIZE`, `PIVOT`, or `EXPLAIN` of a read) against a team and environment's attached databases and received shares, with your own permissions. Databases are named as `list_databases` shows them; a received share whose name clashes with one of the team's databases is `<name>_shared`. |
| `execute_sql` | Run a DDL/DML DuckDB SQL statement (`CREATE SCHEMA`, `CREATE TABLE`, `INSERT`, `UPDATE`, `DELETE`, `CREATE VIEW`, `DROP`) in a team and environment where you hold write access. |
| `list_saved_queries` | List saved `.sql` queries in a team and environment (stored in RustFS). |
| `get_saved_query` | Read the SQL text of a saved query. |
| `create_saved_query` | Save a new named `.sql` query for a team and environment (Writer role). |
| `delete_saved_query` | Delete a saved `.sql` query (Writer role). |

### Databases

| Tool | What it does |
| --- | --- |
| `create_database` | Creates a catalog and its own bucket for a team you administer, in an environment. |
| `rename_database` | Changes a database's display name. Its id stays the same. |
| `delete_database` | Destroys the tables, views, files, bucket and shares of a database. `confirm_name` must equal its current name. |

### Data shares

| Tool | What it does |
| --- | --- |
| `list_share_teams` | Teams that can receive a share of a database. |
| `list_shares` / `list_received_shares` | Outgoing shares of a database, and the shares your teams received. |
| `create_share` / `update_share` | Share tables, views and semantic models with a team, an external party, the data catalog (`listed`, with a `contact`) or a combination. A listing publishes metadata only and needs a data catalog extension. By default, selecting a semantic model also selects the tables it reads (`addedTables`). In `update_share`, `objects` replaces the whole selection: what you leave out is no longer shared. |
| `rotate_share_credential` | Returns a new client secret for an external share, once. The old one stops working. |
| `delete_share` | Revokes all access immediately. `confirm_name` must equal the share's name. |

Only team administrators create, change and delete databases and shares. The tools say so when you
are not one.
