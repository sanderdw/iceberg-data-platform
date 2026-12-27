# Changelog

## 0.2.2 - 2026-12-27

- Updated dlt to 1.34.0. It uses `meteorjson`, a fork of `orjson` with the fixes for PYSEC-2026-4403 through
  PYSEC-2026-4406, instead of the `simplejson` fallback. A decimal that does not fit its type now fails the run instead of
  loading another number, and a new table's `binary` column with a precision has a variable length.
- Updated FastAPI to 0.168.5, the MCP SDK to 2.4.1 and PyArrow to 27.0.0.

## 0.2.1 - 2026-12-16

- Updated dlt to 1.33.0. The runner uses dlt’s `simplejson` fallback while the published versions of
  `orjson` are affected by PYSEC-2026-4403 through PYSEC-2026-4406.
- **An ingestion, not a pipeline.** "Pipeline" is the dbt app's word for a project's graph, so this extension's
  aggregate is now an **ingestion**, everywhere and without aliases. MCP tools: `list_ingestions`,
  `get_ingestion`, `validate_ingestion`, `create_ingestion`, `update_ingestion`, `delete_ingestion`,
  `run_ingestion` and `set_secrets` (was `set_pipeline_secrets`); every `pipeline` parameter is `ingestion`,
  also on `set_schedule`, `delete_schedule` and `list_runs`. REST: `/api/v1/ingestions…` with `{ingestion}`,
  operationIds `listIngestions` … `setSecrets`, the fields `ingestion` (a run's, a delete's) and `ingestions`
  (the list), and the error codes `unknown_ingestion` and `invalid_ingestion`. The page says ingestions and
  opens one at `#/ingestions/<id>`. Stored ingestions, secrets, runs and schedules stay as they are: update
  scripts and agent instructions, nothing else.
- **Parallel lists become rows.** `"lists_to_rows": true` on a REST endpoint turns an object of parallel lists,
  such as Open-Meteo's `{"daily": {"time": [...], "temperature_2m_max": [...]}}` with `"data_selector": "daily"`,
  into one row per index. `primaryKey`, the write disposition and `incremental.cursor_path` work on those rows.
  Lists of different lengths fail the run with a message that names them.
- **Dates relative to the run.** A REST parameter can be `{"type": "date", "days": -1}`: yesterday, as
  `YYYY-MM-DD`, in UTC on the day the run starts. With an incremental `start_param`, a history keeps growing
  instead of ending at a fixed date. Each marker now takes only its own keys: `resolve` `resource` and `field`,
  `incremental` `cursor_path`, `initial_value` and `end_value`. New template: **Open-Meteo daily weather
  history for a town**.
- **Preview before the first run.** `preview_ingestion` (`POST /api/v1/ingestions/{ingestion}/preview`, and
  **Preview** on the ingestion's page) fetches the first page of each resource with the ingestion's secrets
  and returns per table its address, columns, warnings and up to `limit` rows (10 by default, at most 100),
  through the same code as a run. It writes no tables, keeps no incremental state, gets a read-only catalog
  token and stops after a minute. It is recorded as a run with `preview: true` (writers).
- **Run results say what was written.** Each table in `results` (`get_run`, `run_ingestion`) has its catalog
  address, `database`, `namespace` and `table`, for the user portal's `describe_table` and `preview_rows`;
  `rows`; its `columns` with dlt's types; and `warnings`: `only_keys` (only keys and dlt's columns received
  values), `list_of_values` (rows of one plain value, as parallel lists give) and `empty_columns` (columns
  that got no value in this run). `name` is now `table`. Runs have `preview`.
- **The source system on every table.** Runs set `iceberg-data-platform.lineage.source` to the source type and
  the ingestion's name, such as `{"type":"rest_api","name":"Amsterdam weather history"}`, never its address
  or a secret.
- **Images without pip or uv.** The service and run images install their packages at build time only. Base
  images are pinned by digest.

## 0.2.0 - 2026-12-08

The REST API and the MCP tools follow the platform's one set of conventions. Nothing of the old shapes
is kept: update scripts and agent instructions.

- **Serves its agent skill** at `/workspace/SKILL.md`, without sign-in, so `iceberg_connect.py init` and `update`
  put it in a workspace on people's computers, next to the platform's skills.
- **A launcher restart leaves a run running.** While a run goes on, a launcher that restarts or answers slowly
  doesn't end it as failed; a run that never reports back is stopped at its deadline. Stopping a run while the
  launcher is unreachable answers 503 `unavailable`.
- **The platform sign-in recovers by itself.** When the platform refuses the extension's own token, for example
  after Keycloak's keys change, the extension signs in again once. If that fails too, it answers 503
  `bridge_unavailable`, never a 401 that would sign you out.
- **The Iceberg Data Platform Design System.** The pages follow the platform's design system
  (docs/develop/design-system.md): Doto for the page title, Space Grotesk for other text, pill buttons with a
  held-back tonal blue for the main action, and sentence case throughout, in both themes.
- **Signed in from the user portal.** Opened while you are signed in to Keycloak, for example from the
  user portal's Apps menu, the page signs you in without asking; **Sign in** shows only when Keycloak does
  not know you.
- **Sign-in stays on this site.** Browsers read `/\evil.example` as `//evil.example`, another site, so a
  sign-in link with a backslash in its return address now goes back to the start page instead.
- **Status in colour only on the words.** A status chip keeps a grey border and only its text takes the colour. See the [design system](https://sanderdw.github.io/iceberg-data-platform/develop/design-system/).
- **Live updates keep your input.** While a run is going, only its status, the run button, the runs table and the
  log update: a secret or cron expression you are typing stays, focus stays, a log you scrolled up stays where you
  are reading, and a status that changes is read out. Polling pauses while the tab is hidden.
- **Keyboard and screen readers.** Tab in the source editor indents until you press Esc; then Tab moves on.
  Messages and errors, including the result of Check, are read out, help text is easier to read, and every button
  is at least 44px high.
- **MCP client `iceberg-ingestion-mcp`.** The Keycloak client for agents is named after the server
  (`iceberg-ingestion`), as on the platform; `ext-ingestion-mcp` is disabled. Register the server again with
  the new client ID. The extension reads it from `BRIDGE_MCP_CLIENT_ID` and no longer derives it. The page
  shows the MCP address and client ID with a link to [AI
  agents](https://sanderdw.github.io/iceberg-data-platform/ai-agents/), which explains each agent, instead of
  a Claude Code command.
- **Account menu.** The header ends the same way as in the administration and user portals: **Read-only** when
  you have the read role in each of your teams, then Settings, Apps and your name. Your name opens your teams and
  roles, **Getting started** (this extension's documentation), the theme switch and **Sign out**. Settings says what
  turning it on and off does and who can change it, and looks the same in every extension.
- **Settings.** Team administrators enable and disable Ingestion per environment under **Settings** ›
  **Environments** (the header link), the page every extension shares, which also shows who enabled each one. Disabling was only possible
  through MCP or REST. A pipeline in an environment where Ingestion is off says so, with Enable for
  administrators; the start page's "Where pipelines can run" card is gone.
- **Bridge contract 1.0.** Needs the platform 1.0.0 or later (Bridge contract `>=1.0,<2`); it no longer
  starts against a 0.9 platform. A Bridge error keeps its status and code (a 503 or 500 was 502).
- **File downloads.** `ING_MAX_DOWNLOAD_GB` (`runs.maxDownloadGB` on Kubernetes) sets the largest file an
  https or http file source downloads: 4 GiB by default (was a fixed 2 GiB). On Kubernetes a run's work
  volume (`runs.workSize`) is 8Gi (was 4Gi), so such a file fits.
- **Out of memory.** A run killed for memory ends with status `error` and "The run ran out of memory",
  naming `RUN_MEMORY`. It said "dlt reported an error. Read the run log.", while the log had no error.
- **Large loads.** Append and replace load into Iceberg in pieces of 128 MB, all in one snapshot and
  one commit, instead of holding the whole load in memory: a 373 MB Parquet file took 7.3 GB, now
  1.2 GB. Merge still holds its rows in memory.
- **Pre-signed links.** A file source's `url` can be a secret (`"$secret:file_url"`), so a pre-signed
  link's credentials are no longer stored in the definition for everyone to read. The link gets the
  same checks when the secret is set.
- **Temporary S3 keys.** `s3.session_token` (a secret) goes with `access_key_id` and
  `secret_access_key`.
- **Run logs** show what a run is doing: the download of a file source with its size, when each dlt step
  (extract, normalize, load) starts and ends with its counts, and every 30 seconds the step that is running
  and the memory the run uses against its limit. The log is written line by line, so a run that is killed
  keeps everything it wrote; it had only its first line until dlt finished.
- **Apps menu.** Drawing the menu again no longer leaves the previous menu's listeners on the page.
- **Lists** are an object with one key, in REST as in MCP: `{"pipelines": [...]}`, `{"templates": [...]}`,
  `{"runs": [...]}` and `{"environments": [...]}` (REST returned bare arrays).
- **Runs.** Starting a run returns 202 with the run as `get_run` returns it. The tables a run wrote are
  in `results`, beside `summary` (was `summary.tables`); a list of runs leaves `results` out.
  `GET /runs/{run}` and `get_run` take `wait` (0 to 600 seconds). A run has `scheduled` (was
  `schedule`). Run logs take `limit` (was `tail`).
- **Times** are RFC 3339 strings in UTC with milliseconds, such as `2026-11-24T09:15:02.123Z` (were
  seconds since 1970). A schedule's `nextRunAt` is `null` while it is not enabled, and a schedule has
  `createdAt`.
- **REST bodies are camelCase:** `expectedRevision` (was `expected_revision`) and `fullRefresh` (was
  `full_refresh`). The tools keep `expected_revision` and `full_refresh`.
- **Delete** is `DELETE /pipelines/{pipeline}?confirmName=<name>` (was `POST /pipelines/{pipeline}/delete`
  with a JSON body) and returns `{"deleted": true, "pipeline": "<id>"}` (was `id`).
- **Secrets** are set with `PATCH /pipelines/{pipeline}/secrets` (was `PUT`): the call merges.
- **Environments.** `enable_environment` and `disable_environment` return the environment as
  `list_environments` shows it: `{team, environment, enabled, enabledBy, databases}`. Disabling one that
  is not enabled is 409 `environment_not_enabled` (was 404). The service account's id is no longer
  returned.
- **`whoami`** returns only what this extension shows about you; `sharedDatabases` is gone.
- **Errors.** A database in the body that is not the team's in that environment is 422
  `invalid_database` (was `unknown_database`). An unknown path is 404 `not_found`, a wrong method 405
  `method_not_allowed` and an unexpected error 500 `internal_error`, all as `{"error", "code"}`.
- `update_pipeline` and `set_pipeline_secrets` are marked destructive, so an agent asks first: they can
  remove secrets and the load state.
- The OpenAPI contract describes every response and the error body.

Apache Polaris 1.9:

- **Long loads keep their storage access.** A run renews a table's storage credentials shortly before
  they expire, through Polaris's credentials endpoint.
- A run sets its table properties again when a concurrent commit got there first (409), instead of
  reporting the table under `published.errors`.

## 0.1.4 - 2026-11-18

- Updated dependencies, including FastAPI 0.162.4, croniter 7.0.0 and uv 0.13.8.

## 0.1.3 - 2026-11-09

- **OpenTelemetry.** With `OTEL_EXPORTER_OTLP_ENDPOINT` in `.env` (`otel.endpoint` on Kubernetes) the gateway sends its logs and traces over OTLP/HTTP, as the platform does. Off by default. See [Send logs and traces to OpenTelemetry](https://sanderdw.github.io/iceberg-data-platform/observability/).
- dlt 1.32 and updated dependencies.

## 0.1.2 - 2026-10-27

- certifi 2026.10.23 removes the distrusted eMudhra emSign roots from the Python HTTP clients.
- Updated dependencies.

## 0.1.1 - 2026-10-17

- **Runs on Kubernetes.** The chart `deploy/helm/iceberg-ingestion` installs Ingestion next to the
  platform's chart. Each run is a Kubernetes Job in a namespace of its own that reaches public sources
  only (`runs.allowPrivateSources` for sources in your own network); the runner fetches its job and
  returns its state through the launcher (`LAUNCHER_BACKEND=kubernetes`). The Compose installation is unchanged.
- Secrets are masked in run logs and errors also when URL-encoded or escaped, Basic credentials are
  masked, and the query string of a failed request's URL is hidden, since an API key can travel there
  under any name.

## 0.1.0 - 2026-10-13

- First version of Ingestion (dlt) for the Iceberg Data Platform, on Extension Bridge contract 0.1.
- Declarative dlt 1.31 pipelines, never code: REST APIs (dlt's `rest_api` source with bearer, API
  key or basic sign-in, paginators and incremental parameters), PostgreSQL (pg8000) and MySQL or
  MariaDB (PyMySQL) tables with an optional incremental cursor, and CSV, JSONL or Parquet files over
  HTTPS or from S3-compatible storage.
- Loads with dlt's Iceberg destination through Polaris as the team's automation principal, with a
  short-lived write token and vended storage credentials. Each resource appends, replaces or merges
  (upsert on a primary key), with optional partition columns. Replace and merge keep the table and
  its identity, so data shares and descriptions stay. dlt's own bookkeeping stays with the run,
  never in the team's namespace; the extension keeps dlt's state between runs, so incremental
  cursors carry over. `full_refresh` loads everything again.
- Every loaded table shows **Produced by dlt** in the platform catalog: run, time, cursor, node and
  quality from the row count, with a link back to the pipeline.
- Runs in isolated containers started by a launcher, the only component with the Docker socket:
  read-only, no capabilities, memory, CPU and process limits, a private network holding only the
  platform's catalog and storage, and a separate network to reach the source. Sources on loopback,
  private or link-local addresses are refused when saved and again for every address a run
  resolves, unless `ING_ALLOW_PRIVATE_SOURCES=true` (laptop demos). A run ends 15 minutes before its
  token expires (`POLARIS_TOKEN_LIFETIME`).
- Source secrets are encrypted with AES-GCM, write-only through the page, the REST API and MCP,
  passed to a run only in its environment and masked in logs. Changing where a pipeline connects
  removes its secrets.
- Team administrators create, change and delete pipelines, set secrets and schedules and enable
  environments; writers run and stop pipelines; readers view. Cron schedules in UTC never overlap a
  running pipeline.
- Templates: CBS StatLine open data (OData, paginated JSON), a PostgreSQL table incremental on
  `updated_at`, MySQL or MariaDB tables, and airport codes as CSV over HTTPS.
- REST API and MCP server with the same capabilities, and a pipelines page.
