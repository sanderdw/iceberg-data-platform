# User portal

The user portal runs at http://localhost:3002, or on Kubernetes at `https://users.<domain>`. Team members sign in with Keycloak, pick a team and environment, manage databases, browse catalogs, run SQL in the built-in SQL workbench and share data.

A [Kubernetes installation](install-kubernetes.md) is reachable from any phone or computer; for a class, see [run a class](run-a-class.md). For a short demo of a Compose installation, the [`quick-share` agent skill](agent-skills.md) opens the portals through Cloudflare quick tunnels. Sign-in needs HTTPS off `localhost`, so a plain port binding such as `compose.users.lan.yaml` is not enough on its own.

## Using the portal

The top menu has five sections. The bar under it names the page you are on and holds **Team** and **Environment** (Development, Acceptance or Production): every page shows that team in that environment. Your role is set per team, so you can write in one team and only read in another. The URL keeps your location, and lists refresh every 30 seconds.

- **Team overview:** the team's members and roles, its databases, and where each extension is enabled for the team per environment, with a link to that extension's **Settings**.
- **Databases:** team Administrators create, rename and delete the team's databases. Renaming keeps the catalog ID and connection settings. Deletion is immediate and removes all data and shares, so you must type the name to confirm it. If cleanup fails, use **Resume deletion**. Moving a database to another team is a platform-administrator action.
- **Catalog:** browse namespaces, tables and views. **Details →** shows a table's schema, snapshots, branches and tags, partitioning, sort order and properties, or a view's SQL and versions. **Semantic models** are listed with them, with a diagram of their datasets and relationships; see [semantic models](semantic-models.md). **Load preview** reads up to 100 rows from any snapshot with your own permissions. Each column shows its type; select a column heading to sort by it, and a long value to read it in full and copy it. Everything here is read-only.
  A table that a producer such as a dbt project, an ingestion or a replication wrote shows its description and a **Produced by** card: the last run, the source revision, the outcome of its tests, links to its upstream tables, the **Source system** it was loaded from, such as `rest_api · energy-readings`, and a link back to the producer. **Rows** is the table's row count now; **Data file records** also counts the rows that delete files removed, such as those a dbt rebuild replaced.
- **SQL** lets you [build a visual query](#build-a-visual-query) or write DuckDB SQL against your team's databases and received shares. [Explore the result](#explore-a-query-result), save the query for your team or export CSV or Parquet.
- **Data shares:** see [data shares](data-shares.md).

## SQL workbench

The **SQL** page runs DuckDB 2.0.1 in a separate, unprivileged `sql-worker` container with no platform secrets and no host filesystem access. Every query runs with your own Keycloak identity and Polaris grants:

- **Databases by name:** your team's databases in the active environment are attached as DuckDB Iceberg catalogs under their own names, so you can join across databases and shares in a single query. A received share is attached only when the query names it, or when it is the default database. A received share whose name clashes with one of your team's databases is named `<name>_shared` in SQL (then `<name>_shared_2`, and so on); the catalog tree shows the name to use. The names `memory`, `system`, `temp` and `main` belong to DuckDB, so new databases can't use them.
- **Read-only and Write:** the workbench starts in **Read-only** mode, which runs `SELECT`, `WITH`, `SHOW`, `DESCRIBE`, `SUMMARIZE`, `PIVOT` and `EXPLAIN` of a read. `EXPLAIN` of a write counts as a write, since `EXPLAIN ANALYZE` runs it. Writers and Administrators choose **Write** to create schemas, Iceberg tables and views, and to insert, update, delete and drop; Polaris keeps readers read-only. In Production, Write mode asks you to confirm first. DuckDB can't replace an Iceberg table with `CREATE OR REPLACE TABLE`: drop it, then create it. A table created again is a new table, so it drops out of every [data share](data-shares.md) until a team Administrator edits and saves the share. `CREATE OR REPLACE VIEW` replaces a view in place, also with unchanged SQL, so the view stays shared. When Polaris refuses a view statement, the error shows Polaris's own message. `ATTACH`, `INSTALL`, `LOAD`, `COPY`, `SET`, `PRAGMA` and `CREATE` or `DROP SECRET` are refused.
- **Your current access:** each query runs with a personal Polaris token for you, scoped to the active team and environment. When an administrator changes your role or memberships, the next query uses the new access.
- **Saved queries** are shared with your team in the active environment. Writers and administrators can save SQL or visual queries. RustFS stores them together in `saved-queries/<team>/<environment>.json` in the platform's `portal-sql-state` bucket. Deleting the team deletes its queries.
- **History and results:** recent runs and their results are held in the user portal's memory, for paging and for export as CSV or Parquet. A query returns up to 1,000 rows unless you choose more, at most 10,000, and at most 8 MB; a larger result is cut and marked truncated. Parquet exports keep each column's type; types Parquet can't hold exactly, such as `HUGEINT`, are exported as text. The platform administrator sets these limits; see [SQL workbench limits](configuration.md#sql-workbench-limits).
- **Isolation:** `sql-worker` has no access to local files and can reach only Polaris and RustFS over the network, so a query can't reach the internet or other services. On Compose it sits on an internal Docker network, `iceberg-platform_sql`, with Polaris, RustFS and the user portal that calls it; on Kubernetes a NetworkPolicy allows only Polaris, RustFS and DNS. It runs with a per-query timeout and caps on rows, result size and memory, on a read-only root filesystem. The user portal container itself holds no Docker socket.
- **AI agents:** the user portal's [MCP server](mcp.md) exposes the same engine via separate read (`query_sql`) and write (`execute_sql`) tools, plus saved-query management (`list_saved_queries`, `get_saved_query`, `create_saved_query`, `delete_saved_query`). Governed business questions still belong on `query_semantic_model`.

For interactive Python notebooks with PyIceberg, Polars, dlt and eleven worked examples, add the [Notebooks (marimo) extension](notebooks.md).

### Build a visual query

Select **Visual query** on the SQL toolbar, or **Build query** on a catalog table or view. The builder opens a new worksheet. Each run uses your existing access and the read-only SQL worker.

1. Choose detail columns under **Data**. Optionally add one left or inner **Join** on matching keys. Multiple matches repeat the source row, so preview the join before adding totals. **Add step → Calculated column** adds one arithmetic, percentage or date calculation. Division by zero returns NULL.
2. **Filter** restricts input rows. Enter a value or choose **Load values** on a text field to query up to 25 distinct values from its source column. This lookup runs separately and ignores other filters. All conditions must match.
3. **Summarize** adds counts, distinct counts, sums, averages, minima or maxima. **Group by** accepts several columns. For example, count rows, group by `feeder` and `read_at`, then **Filter groups** to keep row counts greater than one. This finds repeated keys across the source before applying the final row limit. To find exact repeats, group by every field.
4. Choose the sort order and row limit, then **Run**. Select **Remove limit** next to the row count to omit the SQL `LIMIT` clause. The grid still respects the portal's row and byte caps. Use **Undo** to restore the previous limit or **Add limit** to set a new one.
5. Use the eye beside a step to preview up to ten rows through that step. **View rows** on a summary runs a detail query using the selected group keys and original filters, subject to the worker limits. **Back to results** restores the last full run. Each request reads the current data, which can change between runs.

Right-click a cell or use **Filter cell**. **Filter loaded rows** changes the local grid. **Add to query** adds a condition to the worksheet, which takes effect on the next run. A measure becomes a group filter (`HAVING`). Other columns become row filters (`WHERE`).

**SQL** shows the generated query. **Edit a copy** opens an independent SQL worksheet. **Save** shares the steps and SQL with your team in this environment. Unsaved visual worksheets and their SQL copies stay in memory until you close or reload the page. A saved visual query rechecks its columns when opened. If a column is missing, the workbench opens a separate copy of the saved SQL for review without running it.

### Explore a query result

The grid works on the **loaded rows**, including rows outside the visible part of the grid. Check the truncation indicator before drawing conclusions about the whole table. The worker can shorten very long strings and binary values for display. Grouping and comparisons use the returned values.

- **Arrange columns.** Drag a heading to move it. Drag its right edge to resize it, or double-click the edge to restore automatic width. With the edge focused, use the left and right arrow keys to resize or Enter to restore automatic width. Open **Columns** to move, resize, hide or pin a field. Click a heading to sort. Shift-click another to add a tie-breaker. **Reset view** restores the original result. Changing the grid leaves the SQL unchanged.
- **Filter a cell.** Right-click a value, press Shift+F10 on it, or select it and choose **Filter cell**. Keep the value, exclude it, test for NULL or enter a condition. Filters combine with AND. Remove individual conditions above the grid. **Record** shows the entire row, including hidden fields.
- **Profile a column.** Select the chart beside its heading or use **Profile** to browse every field. Choose a value, range or NULL count to open matching rows. For example, profile `feeder` and select `load_kw` as the measure to compare mean and peak loads. With filters active, choose between the filtered subset and all loaded rows.
- **Find duplicates.** Open **Duplicates** to check entire rows, including hidden fields. Choose **Clear** and select a key such as `feeder` and `read_at` to check just those columns. Three matches count as one repeated group, three rows in groups and two extra rows. NULLs group together unless you skip them. **View rows** shows the matching records and which fields differ. **Back to groups** restores the previous filters.
- **Compare runs.** Run another query in the same worksheet or use **Pin run** to retain a baseline across worksheets. **Compare runs** needs matching column names, order and types. Select a key to see changed values. If a key repeats, the comparison reports differing groups without guessing which records correspond.
- **Reuse a view.** The original CSV and Parquet links always export the loaded result. After rearranging, sorting or filtering, **View CSV** exports the current view. For supported single reads, **Preview SQL** can open a separate draft that preserves explicit limits. Running the draft applies its operations before the portal row cap, so its counts can differ.

### Expert mode

Turn on **Expert mode** in the workbench header to see catalog snapshots, branches, tags and time travel. The portal remembers this display preference for your user in this browser. It never grants write access.

Open **Storage** or choose **Locate in Parquet export** in a record to inspect the generated download. Select a column chunk to see compressed and uncompressed bytes, codec, value bounds and NULL count. Try a temporary layout sorted by a column with a target of 2,048 rows per group. The download stays unchanged. **Compare runs** can also compare the two export sizes. These measurements describe fresh exports of cached results. They cannot establish which Iceberg files the original query scanned. If the cache expires, run the query again to inspect a new export.

### Review a source edit

For a table your team owns, use **Preview 100 rows** in the SQL catalog. Select **Write**, open a **Record**, then choose **Draft edit**. Change one value or set it to NULL and review the proposed `UPDATE`. The draft checks for exactly one row matching all original values. Review the destination, predicates and any concurrent changes before running it. The draft cannot verify the original snapshot or guarantee concurrency control.

The preview keeps every digit of a decimal value. If a previous result may have rounded a decimal, the editor blocks the draft. Run the preview again to fetch the exact values.

Opening a draft never submits it. Production writes still require confirmation. Arbitrary query results, views and received shares have no edit action. A draft containing literal result values stays out of automatic worksheet storage. Saving it explicitly shares the SQL with the team.

## Header and API

The right end of the header is the same in the administration portal, this portal and every extension:

- **Read-only**, when you have the read role in the active team: you can browse its data and change nothing.
- **Settings**, in an extension: where it is enabled for each of your teams' environments.
- **Apps** lists the registered [extensions](extensions.md), such as Notebooks, Pipelines and Conversational BI, each with a line on what it is for. Each opens in a new tab. In an extension, Apps also lists this portal's pages, in the order of the top menu.
- **Your username** opens the account menu: your team and role, **Getting started**, the light or dark theme and **Sign out**. Here, Getting started shows three ways to work with your data: the portal, [your own tools](connect.md) and an [AI agent](ai-agents.md), with the commands for this installation filled in for a database of the active team, and the MCP server's address and client ID. In an extension it opens that extension's documentation. The theme you choose applies to the portals and every extension.

The API is documented at `/docs` on the portal (http://localhost:3002/docs with Compose), and **Try it out** works with your session and permissions. This API serves the portal's own pages and changes with them; for a script or an AI agent, use the [MCP server](mcp.md) or an extension's API.
