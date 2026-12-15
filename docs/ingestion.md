# Ingestion (dlt)

Get data in: declarative ingestions that load REST APIs, PostgreSQL and MySQL/MariaDB tables, and CSV, JSONL or Parquet files into a team's Apache Iceberg databases with [dlt](https://dlthub.com/docs), on demand or on a schedule. People use the Ingestion page; AI agents and scripts use the same capabilities through MCP and a REST API.

| Use | When |
| --- | --- |
| **Ingestion (dlt)** | REST APIs; CSV, JSONL or Parquet files; a one-time or occasional load of a database table |
| [Replication (OLake)](replication.md) | Keeping an operational database in step: updates and deletes as they happen, large tables, runs every few minutes |

| | |
| --- | --- |
| Sources | `rest_api`, `sql_database` (PostgreSQL, MySQL, MariaDB), `filesystem` (HTTPS, S3) |
| Page | `http://localhost:3008` (ingestions, secrets, runs, logs, schedules), listed under **Apps** in the user portal as **Ingestion** |
| API | `http://localhost:3008/api/v1` |
| MCP | `http://localhost:3008/mcp` (Keycloak sign-in through the `iceberg-ingestion-mcp` client) |

## Install

The installer asks whether to add Ingestion. To install without questions:

```bash
curl -fsSL https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.sh | ICEBERG_EXTENSIONS=ingestion sh
```

```powershell
$env:ICEBERG_EXTENSIONS = 'ingestion'
irm https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.ps1 | iex
```

A team administrator enables Ingestion once per environment: under **Settings** › **Environments** (Settings is in the header, and Environments is its first option), through an AI agent (`enable_environment`) or with `POST /api/v1/teams/{team}/environments/{environment}`. Environments shows who enabled each environment, and **Disable** revokes the team's service account there again. Team administrators also create ingestions and enter their secrets, such as an API key or a database password. Secrets are write-only: no page, API or MCP response returns them. Writers start runs; a schedule starts them too.

`ingestion/.env` in the installation directory holds `ING_SECRET_KEY`, which decrypts the ingestions' secrets. Rerunning the installer keeps it, with the extension, its ingestions and their runs. On Kubernetes it is in the Secret `iceberg-ingestion`; back it up, because the stored secrets can't be read without it.

On Kubernetes, install its chart next to the platform's; see [Install on Kubernetes](install-kubernetes.md#add-extensions).

## Connect an AI agent

```bash
claude mcp add --transport http --client-id iceberg-ingestion-mcp iceberg-ingestion http://localhost:3008/mcp
```

The `ingestion` [agent skill](agent-skills.md) in the installation folder guides an agent from a template to a first load. Register the [user portal's MCP server](ai-agents.md) too, to read the loaded tables.

### MCP tools

What each role may do is in [roles and permissions](reference/roles.md#extensions).

| Tool | What it does |
| --- | --- |
| `whoami` | Your teams with your role in each, their databases per environment, where Ingestion is enabled, and this extension. |
| `list_environments` | Where Ingestion is enabled for a team, and the databases of each environment. |
| `enable_environment` / `disable_environment` | Enables Ingestion for a team environment, where runs act as the team's service account, or disables it (team administrators). Disabling stops its ingestions. Both return the environment as `list_environments` shows it. |
| `list_templates` | A complete [ingestion](#ingestions) definition per source type to adapt, with the secrets each needs. |
| `list_ingestions` | Ingestions of your teams with their schedule and last run, optionally of one team or environment. |
| `get_ingestion` | An ingestion's definition, which secrets are set or missing (never their values), its schedule and recent runs. |
| `validate_ingestion` | Checks a definition without saving it: allowed keys, addresses, the secrets it needs and resource hints. |
| `create_ingestion` / `update_ingestion` | Creates or changes an ingestion (team administrators). An update changes only what you give; `expected_revision` refuses it when someone else changed the ingestion since you read it. A new host removes its secrets; a new database or namespace loads from scratch. |
| `delete_ingestion` | Deletes an ingestion with its runs, schedule and secrets (team administrators). The tables it loaded stay. `confirm_name` must equal its name. |
| `set_secrets` | Sets, replaces or removes an ingestion's secrets (team administrators). Write-only: no tool returns them. |
| `preview_ingestion` | Shows what a run would write, without writing it (writers): fetches the first page of each resource with the ingestion's secrets, for at most a minute, and returns per table its address, columns, warnings and up to `limit` rows (10 by default, at most 100). It writes no tables and keeps no incremental state; the preview is recorded as a run. It works on a saved ingestion, so create it first: creating writes nothing. See [Preview before the first run](#preview-before-the-first-run). |
| `run_ingestion` | Runs an ingestion now (writers) and returns the run. `full_refresh` loads everything again; `wait` blocks up to 600 seconds for it to finish. |
| `list_runs` / `get_run` / `get_run_logs` | An ingestion's runs, newest first (`limit`, 20 by default, at most 200); one run's status, totals, error and the tables it wrote in `results`, with `wait` to block until it finishes; the last `limit` lines of its log (500 by default, at most 5000), with secrets masked. |
| `cancel_run` | Stops a queued or running run (writers). |
| `set_schedule` / `delete_schedule` | Runs an ingestion on a five-field cron schedule in UTC, at most every 5 minutes, or removes it (team administrators). |

### What the tools and the API return

Every tool returns what its REST operation under `/api/v1` returns; the [OpenAPI contract](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/ingestion/contracts/ingestion-api/v1/openapi.yaml) describes each one.

- A list is an object with one key: `{"ingestions": [...]}`, `{"runs": [...]}`, `{"templates": [...]}`, `{"environments": [...]}`.
- Times are RFC 3339 strings in UTC, such as `2026-11-24T09:15:02.123Z`, or `null`.
- A run's `status` is `queued`, `running`, `success`, `failed` (dlt reported an error), `error` (the platform could not run it: no start, time limit, out of memory or restart) or `cancelled`. `scheduled` tells whether a schedule started it; `triggeredBy` is then `schedule`. `preview` tells whether it was a preview, which wrote nothing. `summary` holds its totals and `results` the tables it wrote; a list of runs leaves `results` out.
- Each table in `results` has its catalog address, `database` (the database id), `namespace` and `table`, which the user portal's `describe_table` and `preview_rows` take; `rows` written in this run; its `columns` with dlt's data type; and `warnings`, each with a `code`, a `message` and the `columns` concerned:

  | Code | What it means |
  | --- | --- |
  | `only_keys` | Only key columns (the primary key or the incremental cursor) and dlt's own columns received values. The values went elsewhere, usually to child tables, or `data_selector` picked a list of keys. |
  | `list_of_values` | Each row is one plain value from a list, in a column named `value`: what parallel lists give without `lists_to_rows`. |
  | `empty_columns` | These columns received no values in this run: left from an earlier definition, or fields the source did not send. |

- `preview_ingestion` returns `{"run", "status", "tables", "error"}`; each table has the address, `columns` and `warnings` of a run's results, `rowsFetched` and up to `limit` `rows`.
- A schedule's `nextRunAt` is `null` while it is not enabled.
- A delete returns `{"deleted": true, "ingestion": "<id>"}`. In REST the name to confirm is a query parameter: `DELETE /api/v1/ingestions/{ingestion}?confirmName=<name>`.
- An error is `{"error": "<text>", "code": "<code>"}`, sometimes with `detail`; a tool reports it as `<text> [<code>]`. REST request bodies and query parameters are camelCase (`fullRefresh`, `expectedRevision`, `confirmName`); tool parameters are snake_case.

## Ingestions

An ingestion belongs to one team and environment, and loads into one of the team's databases there, into one namespace (dlt's dataset, such as `raw_crm`). Ingestions are configuration, never code.

| Source type | What it reads |
| --- | --- |
| `rest_api` | dlt's declarative REST source: `base_url`, sign-in (bearer, API key, basic), a paginator, endpoints with `data_selector`, parameters (with dates relative to the run's day), nested endpoints and an incremental parameter, and `lists_to_rows` for answers made of parallel lists |
| `sql_database` | Tables of a PostgreSQL (pg8000) or MySQL/MariaDB (PyMySQL) database: host, port, database, user, a secret password, TLS (`verify-full`, `require` or `disable`), optionally an incremental cursor column per table. For a one-time or occasional load: a cursor misses deleted rows. To keep a database in step, use [Replication](replication.md) |
| `filesystem` | One CSV, JSONL or Parquet file over HTTPS, or files matching a pattern in S3-compatible storage (access key, secret key and, for temporary keys, a session token), optionally only those changed since the last run |

Per resource (endpoint, table, file or statistics table), `writeDisposition` is `append`, `replace` or `merge` (upsert on `primaryKey`), and `partition` lists identity partition columns. Replace and merge keep the table and its identity, so data shares and descriptions stay.

dlt adds the columns `_dlt_load_id` and `_dlt_id` to each table, and child tables named `<table>__<field>` for nested lists. Its own bookkeeping tables stay with the run, never in your namespace. The catalog shows every loaded table as **Produced by dlt**, with a link back to the ingestion, and the next run continues from the last cursor.

Secrets (API keys, tokens, passwords) never go in a definition. Refer to them as `"$secret:<name>"` and set them on the ingestion's page, with `PATCH /api/v1/ingestions/{ingestion}/secrets`, or with the MCP tool `set_secrets`. They are encrypted, write-only and masked in run logs. Changing where an ingestion connects removes its secrets.

A pre-signed link, such as an S3 URL with `X-Amz-Signature` in it, carries credentials in its query. Keep it in a secret: `"url": "$secret:file_url"`, then set `file_url` to the link, which gets the same checks as a URL in the definition. A pre-signed link expires, often within minutes, and nothing on the platform can renew it, so set a fresh one before each run. For scheduled loads, ask for S3 access instead and use an `s3://` location with keys.

Templates to start from: CBS StatLine open data (REST, paginated OData), Open-Meteo's daily weather history for a town (REST, parallel lists), a PostgreSQL table incremental on `updated_at`, MySQL or MariaDB tables, and airport codes as CSV over HTTPS.

The catalog records the source system on every table an ingestion writes, as the table property `iceberg-data-platform.lineage.source`: `{"type":"rest_api","name":"<ingestion name>"}`. It names the source type and the ingestion, never a URL, host or secret.

### Preview before the first run

`preview_ingestion`, or **Preview** on the ingestion's page, fetches the first page of each resource (a database table's first chunk, a file listing's first page) with the ingestion's secrets and shows the tables, columns and first rows a run would write. It runs the same code as a run, from the same incremental state, so what it shows is what the next run writes, page for page. It stops after a minute, writes no table, keeps no incremental state and gets only a read token for the catalog. It is recorded as a run, marked as a preview, with its log.

Preview a new ingestion before its first run, and again after each change to `data_selector`, `lists_to_rows` or the resources: a table that is not what you expect is easy to change before it exists, and a column a run has written stays in the table. Look at the `warnings` too; run results carry the same ones.

### APIs that answer with parallel lists

Some APIs return one list per field instead of one object per row. Open-Meteo, for example, answers a request for daily weather with:

```json
{"latitude": 52.37, "longitude": 4.89, "daily_units": {"time": "iso8601", "temperature_2m_max": "°C"},
 "daily": {"time": ["2026-12-01", "2026-12-02"], "temperature_2m_max": [6.5, 7.1], "precipitation_sum": [0.4, 0.0]}}
```

dlt cannot tell that these lists belong together. Without help, it loads only the first list it finds (the dates), or, with `"data_selector": "$"`, every list as a child table of plain values, to be joined back on `_dlt_parent_id` and `_dlt_list_idx`. Set `"lists_to_rows": true` on the endpoint and point `data_selector` at the object of lists: each index becomes one row, `{"time": "2026-12-01", "temperature_2m_max": 6.5, "precipitation_sum": 0.4}`. Other fields of that object are repeated on every row. Lists of different lengths fail the run with a message that names them. The rows then behave like any rows: `primaryKey`, the write disposition and `incremental.cursor_path` work on their fields.

A parameter can be a date relative to the day the run starts, in UTC: `{"type": "date", "days": -1}` is yesterday as `YYYY-MM-DD`, `{"type": "date", "days": 0}` today. With an incremental `start_param`, the start comes from the last value loaded, so a history grows with each run instead of ending at a fixed date.

Two ingestions for one town, both in `raw_weather`: the daily history since 2025, which grows by a day on each run, and the 16-day forecast, replaced on each run. Open-Meteo is free for non-commercial use, without a key.

```json
{
  "name": "Amsterdam weather history",
  "namespace": "raw_weather",
  "sourceType": "rest_api",
  "source": {
    "client": {"base_url": "https://historical-forecast-api.open-meteo.com/v1/"},
    "resources": [{"name": "daily_weather", "endpoint": {
      "path": "forecast", "paginator": "single_page",
      "data_selector": "daily", "lists_to_rows": true,
      "params": {"latitude": 52.37, "longitude": 4.89, "timezone": "Europe/Amsterdam",
                 "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,wind_speed_10m_max",
                 "end_date": {"type": "date", "days": -1}},
      "incremental": {"cursor_path": "time", "start_param": "start_date", "initial_value": "2025-01-01"}
    }}]
  },
  "resources": {"daily_weather": {"writeDisposition": "merge", "primaryKey": ["time"]}}
}
```

```json
{
  "name": "Amsterdam weather forecast",
  "namespace": "raw_weather",
  "sourceType": "rest_api",
  "source": {
    "client": {"base_url": "https://api.open-meteo.com/v1/"},
    "resources": [{"name": "daily_forecast", "endpoint": {
      "path": "forecast", "paginator": "single_page",
      "data_selector": "daily", "lists_to_rows": true,
      "params": {"latitude": 52.37, "longitude": 4.89, "timezone": "Europe/Amsterdam", "forecast_days": 16,
                 "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,wind_speed_10m_max"}
    }}]
  },
  "resources": {"daily_forecast": {"writeDisposition": "replace", "primaryKey": ["time"]}}
}
```

Each loads one table, `daily_weather` and `daily_forecast`, with a row per day. The history's first run asks for `start_date=2025-01-01` and `end_date` yesterday; each later run asks from the last day it loaded up to yesterday, and merge on `time` keeps one row per day. The history ends at yesterday, so it holds whole days that have passed; a fixed `end_date` would stop it growing, and an `end_date` in the future is refused. The forecast is a separate ingestion that replaces its rows. Schedule both daily, for example at `0 6 * * *`. Create each, preview it, then run it.

What each team role may do is listed in [roles and permissions](reference/roles.md#extensions).

## Isolation and limits

- Each run is its own container from the pinned runner image (on Kubernetes a Job in `<namespace>-ingestion-runs`), with a read-only file system, that writes as the team's service account. It reaches the catalog, storage and the internet, but not the platform's other services.
- Sources on loopback, private or link-local addresses (including cloud metadata) are refused when an ingestion is saved, and again for every address a run resolves, redirects included. For a demo against a database on your own computer, set `ING_ALLOW_PRIVATE_SOURCES=true` in `ingestion/.env` and restart the extension with `docker compose -f ingestion/compose.yaml up -d --wait`; the run then reaches your computer as `host.docker.internal`. On Kubernetes, install the chart with `runs.allowPrivateSources=true` instead; a source in your own network then keeps its own address.
- A run ends 15 minutes before its catalog token expires: 45 minutes with the platform's default `POLARIS_TOKEN_LIFETIME` of one hour. Raise that in `.env`, for example to 7200, for longer loads (on Kubernetes `polaris.tokenLifetime`); see [configuration](configuration.md).
- A file source on an https or http URL downloads at most 4 GiB. Raise `ING_MAX_DOWNLOAD_GB` in `ingestion/.env` and restart the extension for larger files; on Kubernetes set `runs.maxDownloadGB` and keep `runs.workSize` (8Gi) larger, because the file lands on the run's work volume. Files on S3 are read in place and have no limit.
- A run has 2 GB of memory (`RUN_MEMORY` in `ingestion/.env`, `runs.memory` on Kubernetes). Append and replace load in pieces, so that is enough for files of any size. Merge holds all the rows a run read for a table in memory, uncompressed, so a large merge needs several times the file's size; load a large table with replace first. Every 30 seconds the run log shows the dlt step that is running and the memory the run uses against its limit. A run that runs out of memory ends with status `error` and says so; raise the limit and start it again.
- At most 4 runs at once, 2 per team, and one per ingestion. A schedule skips its time while the ingestion is still running.

Ingestion is batch only, with the four declarative sources. Custom Python code and dlt's verified sources are not included; for change data capture, use [Replication (OLake)](replication.md).

How it is built: [Ingestion internals](develop/ingestion.md).
