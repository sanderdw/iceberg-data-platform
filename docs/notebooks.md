# Notebooks (marimo)

**Notebooks** is an [extension](extensions.md) that runs interactive [marimo](https://marimo.io/) Python notebooks against your team's Iceberg databases and received shares. It runs at http://localhost:3016 (or `https://notebooks.<domain>` on Kubernetes) and opens from **Apps** in the header.

A **notebook** is a marimo file in your team's shared folder. You open notebooks in a **session**: a running, isolated marimo instance for one database. Unlike scheduled extensions that run as a team service account, every session signs in as you: the Notebooks gateway asks the [Extension Bridge](develop/extension-bridge.md) (`POST /bridge/v1/teams/{team}/tokens`) for a short-lived Polaris catalog token scoped to your Keycloak identity, one team and one environment. Readers stay read-only in Polaris; writers can write only where their own role allows it.

## Install

Choose **Notebooks (marimo)** in the installer, or pass `ICEBERG_EXTENSIONS=notebooks`:

```bash
curl -fsSL https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.sh | \
  ICEBERG_EXTENSIONS=notebooks sh
```

```powershell
$env:ICEBERG_EXTENSIONS = 'notebooks'
irm https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.ps1 | iex
```

On Kubernetes, register `extensions.notebooks.host=notebooks` on the platform chart and install `oci://ghcr.io/sanderdw/charts/iceberg-notebooks` in the same namespace; see [Install on Kubernetes](install-kubernetes.md#add-extensions).

Then a team administrator enables the extension once per environment under **Settings** › **Environments** (Settings is in the header). Until then, starting a session there fails with `409 extension_not_enabled`.

## How sessions work

Each team and environment has one shared `/work` filespace that holds all its notebooks, across databases. Teammates see each other's saved files. It is not a collaborative editor, though, so coordinate when you edit the same file.

Each session runs for one database in its own isolated container (a dedicated Pod in `<namespace>-notebooks` on Kubernetes) started by `nb-launcher`, with a network of its own that reaches Polaris, RustFS, the gateway's token endpoint and the internet. On Docker that includes your local network: Docker networks don't block private address ranges. On Kubernetes the NetworkPolicy blocks the ranges in `networkPolicy.privateRanges`. The variables `catalog`, `table` and `df` are ready to use.

**Running sessions** lists your sessions in all your teams and environments, with **View** and **Stop**. Stopping a session keeps the notebooks it saved. You can run three sessions at once (`NOTEBOOKS_MAX_PER_USER` in `notebooks/.env`, chart value `notebooks.maxPerUser`); starting a fourth fails with `429` until you stop one. The same happens when all session slots of the installation are in use (`MAX_NOTEBOOKS`, 8; chart value `notebooks.maxConcurrent`).

A session belongs to you, not to the browser tab that started it. It keeps renewing its catalog token as long as you have a credential at the Notebooks gateway: your browser sign-in, or else a bearer token you sent to its API or MCP server within the last few minutes. Your browser sign-in lasts up to 90 days and ends after 30 days without use; you sign in again only when Keycloak refuses to renew it. Signing out stops your sessions, unless you still have such a bearer token. When a team administrator removes you from the team or lowers your role, your running sessions follow at their next token renewal, and disabling Notebooks for an environment stops the sessions running there.

Running sessions and sign-ins are kept in the gateway's memory, so restarting or upgrading the Notebooks gateway stops every session and signs everyone out. The notebooks in the team's volume stay. The next page you open signs you in again without asking, as long as your Keycloak sign-in in this browser lasts.

**Open only notebooks you trust.** A notebook page opens on the Notebooks address itself, so code in a notebook's output, such as a widget, runs with your Notebooks sign-in when you open it. A notebook a teammate saved in the team's folder can therefore use the Notebooks API as you: read and write files, and start sessions in your other teams and environments and run code in them with your access. Serving notebook pages from a hostname of their own, as JupyterHub does with subdomains, would close this; Notebooks doesn't do that. The user portal and the other extensions run on other addresses and are not affected.

Sessions have internet access. Packages you install with marimo's package installer (uv) go to `/tmp/packages` and disappear when the container stops. For permanent dependencies, add them to `extensions/notebooks/pyproject.toml` (`runner` group) and rebuild the runner image.

Storage credentials for a table last about an hour. PyIceberg tables, Polars and native DuckDB attachments renew them shortly before they expire, so long-running cells keep working.

A native DuckDB attachment keeps working beyond a single Polaris token's lifetime, too. DuckDB keeps the token it attached with, so `connect_duckdb` attaches it to a small proxy inside the session, on `127.0.0.1` only. The proxy forwards each catalog request with your current token and renews it shortly before it expires through the gateway's Bridge `user-tokens` endpoint. It works for as long as the session runs. Call `refresh_table_credentials` to query another table, or a table you just created.

Polars reads and writes Iceberg data files itself. Pass it the internal storage address: `pl.scan_iceberg(table, storage_options=polars_storage_options(table))`, and the same for `sink_iceberg`, with `polars_storage_options` from `notebook.connection`. Polars takes the credentials from the table and renews them itself.

Two writers can commit to the same table at the same time. Polaris then refuses one commit with `409`, and nothing of it lands. PyIceberg and Polars retry appends and overwrites. For other changes, such as table properties or column docs, use `commit_with_retry` from `notebook.connection`: it loads the table again and applies your change to it. DuckDB does not retry: run the statement again.

## Your notebooks

A bar sits on top of the open session. On the left it shows the database and environment, the notebook picker and **New**. On the right, **New tab ↗** opens the notebook in a tab of its own and **Stop** stops the session; saved notebooks stay.

The notebook picker lists:

- **Team notebooks:** every notebook in the team's folder, newest first. A new folder starts with `workspace.py`, which opens for your own databases, and `shared_workspace.py`, which opens for databases shared with your team.
- **Examples:** the notebooks below that your team has not opened yet. Picking one copies it into `examples/` in the team's folder, with the data files it reads, and opens the copy. From then on it is your team's own, so you find it under **Team notebooks** as `examples/<file>`, with your changes.
- **All files:** marimo's file browser, to rename, move, upload or delete files.

**New** asks for a name and creates the notebook from the starter notebook, which connects to the open database. It never replaces an existing file.

The platform administrator can hide the examples with `NOTEBOOK_EXAMPLES=false` in `notebooks/.env` (chart value `notebooks.examples`), for example on a platform without demo data. Copies a team already made stay in its folder.

## API and MCP server

The Notebooks extension exposes a REST API under `/api/v1` and a streamable HTTP MCP server at `http://localhost:3016/mcp` (client ID `iceberg-notebooks-mcp`), plus the `notebooks` agent skill. Agents can enable or disable environments, start, list and stop sessions (`start_session`, `list_sessions`, `stop_session`), list, create and copy notebooks through a session (`list_notebooks`, `create_notebook`, `copy_example`), and return the browser URL of a running session. The API's OpenAPI document is served at `/api/v1/openapi.json`, and the [OpenAPI contract](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/notebooks/contracts/notebooks-api/v1/openapi.yaml) describes each operation.

The API follows the [API conventions](develop/api-conventions.md):

- `GET /api/v1/me` returns your teams, roles and databases, and where Notebooks is enabled (MCP: `whoami`).
- A session is `{session}` in paths. `GET /api/v1/sessions` answers `{"sessions": [...]}`, and `DELETE /api/v1/sessions/{session}` answers `{"deleted": true, "session": "<id>"}`.
- The team's notebooks are reached through a session: `GET /api/v1/sessions/{session}/notebooks` answers `{"notebooks": [...], "examples": [...], "allFilesUrl": ...}`, `POST` on the same path creates one, and `POST /api/v1/sessions/{session}/examples/{example}` copies an example.
- Errors have the body `{"error", "code"}`. A session that is not yours or no longer runs is `404 unknown_session`. Starting a session answers `409 extension_not_enabled` where Notebooks is not enabled, and `429 busy` when you or the installation run the most sessions allowed.

## Examples

Each example runs from top to bottom.

| Notebook | Shows | Needs write access |
| --- | --- | --- |
| 01 · Neighborhood data with PyIceberg | Creating a synthetic energy table with PyIceberg | Yes |
| 02 · Visualize with DuckDB | Querying and charting that table | No |
| 03 · Native DuckDB on Iceberg | Attaching Polaris directly in DuckDB: snapshots, SQL | No |
| 04 · Write Iceberg v3 with DuckDB | Iceberg v3: variant, nanosecond timestamps, geometry, defaults, deletion vectors | Yes |
| 05 · Read Iceberg v3 with DuckDB | Reading those v3 features, row lineage and time travel | No |
| 06 · Write an AI-ready flights product | Publishing synthetic flight tables after quality checks, and their Apache Ossie semantic model in Polaris | Yes |
| 07 · Read an AI-ready flights product | Reading the semantic model from Polaris, checking the data against it, and answering questions with its joins and metrics; no local files | No |
| 08 · Load data with dlt | Loading paged API data into `raw_dlt_demo` with dlt, nested lists as child tables, merging on a key | Yes |
| 09 · Write an AI-ready grid forecast with Polars | Generating a synthetic MV load forecast and congestion outlook as lazy Polars queries, checking it with Polars SQL, writing it with Polars' Iceberg sink, and its semantic model in Polaris | Yes |
| 10 · Read an AI-ready grid forecast with Polars | Reading the semantic model from Polaris, scanning the tables lazily with Polars, and analysing congestion in an area of substations with the stored joins and metrics; no local files | No |
| 11 · How Apache Iceberg works | Creating a table from the Rick and Morty API with DuckDB, looking at its snapshots and files, deleting a row, and making that delete permanent: rewrite, expire snapshots, remove unused files with PyIceberg | Yes |
| 12 · Partition evolution with PyIceberg | Changing a table from unpartitioned to daily to hourly partitions without rewriting its files, seeing which file uses which partition spec, and what that means for a filtered query | Yes |

Run the write notebook before its reader.

To build it from source, see [Notebooks internals](develop/notebooks.md).
