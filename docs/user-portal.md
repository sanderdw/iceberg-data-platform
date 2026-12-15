# User portal

The user portal runs at http://localhost:3002, or on Kubernetes at `https://users.<domain>`. Team members sign in with Keycloak, pick a team and environment, manage databases, browse catalogs, run SQL in the built-in SQL workbench and share data.

A [Kubernetes installation](install-kubernetes.md) is reachable from any phone or computer; for a class, see [run a class](run-a-class.md). For a short demo of a Compose installation, the [`quick-share` agent skill](agent-skills.md) opens the portals through Cloudflare quick tunnels. Sign-in needs HTTPS off `localhost`, so a plain port binding such as `compose.users.lan.yaml` is not enough on its own.

## Using the portal

The top menu has five sections. The bar under it names the page you are on and holds **Team** and **Environment** (Development, Acceptance or Production): every page shows that team in that environment. Your role is set per team, so you can write in one team and only read in another. The URL keeps your location, and lists refresh every 30 seconds.

- **Team overview:** the team's members and roles, its databases, and where each extension is enabled for the team per environment, with a link to that extension's **Settings**.
- **Databases:** team Administrators create, rename and delete the team's databases. Renaming keeps the catalog ID and connection settings. Deletion is immediate and removes all data and shares, so you must type the name to confirm it. If cleanup fails, use **Resume deletion**. Moving a database to another team is a platform-administrator action.
- **Catalog:** browse namespaces, tables and views. **Details →** shows a table's schema, snapshots, branches and tags, partitioning, sort order and properties, or a view's SQL and versions. **Semantic models** are listed with them, with a diagram of their datasets and relationships; see [semantic models](semantic-models.md). **Load preview** reads up to 100 rows from any snapshot with your own permissions. Each column shows its type; select a column heading to sort by it, and a long value to read it in full and copy it. Everything here is read-only.
  A table that a producer such as a dbt project, an ingestion or a replication wrote shows its description and a **Produced by** card: the last run, the source revision, the outcome of its tests, links to its upstream tables, the **Source system** it was loaded from, such as `rest_api · energy-readings`, and a link back to the producer. **Rows** is the table's row count now; **Data file records** also counts the rows that delete files removed, such as those a dbt rebuild replaced.
- **SQL:** run DuckDB SQL directly against your team's databases and received shares, inspect results, save queries for your team and export CSV or Parquet. See [SQL workbench](#sql-workbench) below.
- **Data shares:** see [data shares](data-shares.md).

## SQL workbench

The **SQL** page runs DuckDB 2.0.1 in a separate, unprivileged `sql-worker` container with no platform secrets and no host filesystem access. Every query runs with your own Keycloak identity and Polaris grants:

- **Databases by name:** your team's databases in the active environment are attached as DuckDB Iceberg catalogs under their own names, so you can join across databases and shares in a single query. A received share is attached only when the query names it, or when it is the default database. A received share whose name clashes with one of your team's databases is named `<name>_shared` in SQL (then `<name>_shared_2`, and so on); the catalog tree shows the name to use. The names `memory`, `system`, `temp` and `main` belong to DuckDB, so new databases can't use them.
- **Read-only and Write:** the workbench starts in **Read-only** mode, which runs `SELECT`, `WITH`, `SHOW`, `DESCRIBE`, `SUMMARIZE`, `PIVOT` and `EXPLAIN` of a read. `EXPLAIN` of a write counts as a write, since `EXPLAIN ANALYZE` runs it. Writers and Administrators choose **Write** to create schemas, Iceberg tables and views, and to insert, update, delete and drop; Polaris keeps readers read-only. In Production, Write mode asks you to confirm first. DuckDB can't replace an Iceberg table with `CREATE OR REPLACE TABLE`: drop it, then create it. A table created again is a new table, so it drops out of every [data share](data-shares.md) until a team Administrator edits and saves the share. `CREATE OR REPLACE VIEW` replaces a view in place, also with unchanged SQL, so the view stays shared. When Polaris refuses a view statement, the error shows Polaris's own message. `ATTACH`, `INSTALL`, `LOAD`, `COPY`, `SET`, `PRAGMA` and `CREATE` or `DROP SECRET` are refused.
- **Your current access:** each query runs with a personal Polaris token for you, scoped to the active team and environment. When an administrator changes your role or memberships, the next query uses the new access.
- **Saved queries:** save named `.sql` queries per team and environment, shared with your teammates. They are stored in RustFS as one JSON object per team and environment, `saved-queries/<team>/<environment>.json` in the platform's bucket `portal-sql-state`, and are deleted with the team.
- **History and results:** recent runs and their results are held in the user portal's memory, for paging and for export as CSV or Parquet. A query returns up to 1,000 rows unless you choose more, at most 10,000, and at most 8 MB; a larger result is cut and marked truncated. Parquet exports keep each column's type; types Parquet can't hold exactly, such as `HUGEINT`, are exported as text. The platform administrator sets these limits; see [SQL workbench limits](configuration.md#sql-workbench-limits).
- **Isolation:** `sql-worker` has no access to local files and can reach only Polaris and RustFS over the network, so a query can't reach the internet or other services. On Compose it sits on an internal Docker network, `iceberg-platform_sql`, with Polaris, RustFS and the user portal that calls it; on Kubernetes a NetworkPolicy allows only Polaris, RustFS and DNS. It runs with a per-query timeout and caps on rows, result size and memory, on a read-only root filesystem. The user portal container itself holds no Docker socket.
- **AI agents:** the user portal's [MCP server](mcp.md) exposes the same engine via separate read (`query_sql`) and write (`execute_sql`) tools, plus saved-query management (`list_saved_queries`, `get_saved_query`, `create_saved_query`, `delete_saved_query`). Governed business questions still belong on `query_semantic_model`.

For interactive Python notebooks with PyIceberg, Polars, dlt and eleven worked examples, add the [Notebooks (marimo) extension](notebooks.md).

## Header and API

The right end of the header is the same in the administration portal, this portal and every extension:

- **Read-only**, when you have the read role in the active team: you can browse its data and change nothing.
- **Settings**, in an extension: where it is enabled for each of your teams' environments.
- **Apps** lists the registered [extensions](extensions.md), such as Notebooks, Pipelines and Conversational BI, each with a line on what it is for. Each opens in a new tab. In an extension, Apps also lists this portal's pages, in the order of the top menu.
- **Your username** opens the account menu: your team and role, **Getting started**, the light or dark theme and **Sign out**. Here, Getting started shows three ways to work with your data: the portal, [your own tools](connect.md) and an [AI agent](ai-agents.md), with the commands for this installation filled in for a database of the active team, and the MCP server's address and client ID. In an extension it opens that extension's documentation. The theme you choose applies to the portals and every extension.

The API is documented at `/docs` on the portal (http://localhost:3002/docs with Compose), and **Try it out** works with your session and permissions. This API serves the portal's own pages and changes with them; for a script or an AI agent, use the [MCP server](mcp.md) or an extension's API.
