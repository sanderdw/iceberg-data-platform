# Changelog

## 0.0.4 - 2026-12-27

- **Faster catalog requests in runs.** The run's catalog proxy no longer waits about 40 ms on most requests.
- Updated FastAPI to 0.168.5 and the MCP SDK to 2.4.1.

## 0.0.3 - 2026-12-16

- **`set_secrets`** replaces `set_replication_secrets`, in the form of `set_schedule(replication, …)`. The REST
  operation is `setSecrets` (was `setReplicationSecrets`); its route, `PATCH /replications/{replication}/secrets`,
  stays. The old name is gone: update scripts and agent instructions.
- **Tables name their source system.** A run writes `iceberg-data-platform.lineage.source` on every table it
  publishes, beside the producer properties: compact JSON with the source type and the replication's name, such
  as `{"type":"postgres","name":"crm"}`. Never the source's address, database, user or a secret.
- **Run results carry the catalog address.** Each table in a run's `results` (`get_run`, `run_replication`) now
  has `database` (the database id) and `namespace` next to `table`, so an agent goes straight to the user
  portal's `describe_table` and `preview_rows`. The address is the one the run wrote to, so changing the
  replication's database or namespace leaves earlier runs' results as they were. Runs stored before this
  version have no address in their results.
- **Images without pip or uv.** The service and run images install their packages at build time only. Base
  images are pinned by digest.

## 0.0.2 - 2026-12-08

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
- **The page stays put while a run is in progress.** Polling updates only the status, last run, runs, source checks and
  log in place, so the password, tables and schedule forms, focus and the log's selection and scroll position stay; it
  pauses in a hidden tab. A run's new status is announced to screen readers, and a page you open moves focus to its heading.
- **Clearer forms and checks.** Errors appear beside the form that caused them with the field marked; a source check says
  Passed or Failed in words; Run now says why it is off next to it; advice about the source is a grey note and the delete
  card has no red border; buttons and presets are 44px high, and tables keep their column names on a phone.
- **Status in colour only on the words.** A status chip keeps a grey border and only its text takes the colour; a
  beta label is grey. See the [design system](https://sanderdw.github.io/iceberg-data-platform/develop/design-system/).
- **MCP client `iceberg-replication-mcp`.** The Keycloak client for agents is named after the server
  (`iceberg-replication`), as on the platform; `ext-replication-mcp` is disabled. Register the server again
  with the new client ID. The extension reads it from `BRIDGE_MCP_CLIENT_ID` and no longer derives it. The
  page shows the MCP address and client ID with a link to [AI
  agents](https://sanderdw.github.io/iceberg-data-platform/ai-agents/), which explains each agent, instead of
  a Claude Code command.
- **Account menu.** The header ends the same way as in the administration and user portals: **Read-only** when
  you have the read role in each of your teams, then Settings, Apps and your name. Your name opens your teams and
  roles, **Getting started** (this extension's documentation), the theme switch and **Sign out**. Settings says what
  turning it on and off does and who can change it, and looks the same in every extension.
- **Settings.** Team administrators enable and disable Replication per environment under **Settings** ›
  **Environments** (the header link), the page every extension shares, which also shows who enabled each one. Disabling was only possible
  through MCP or REST. A replication in an environment where Replication is off says so, with Enable for
  administrators; the start page's "Where replications can run" card is gone.
- **Bridge contract 1.0.** Needs the platform 1.0.0 or later (Bridge contract `>=1.0,<2`); it no longer
  starts against a 0.9 platform. A Bridge error keeps its status and code (a 503 or 500 was 502).
- **Apps menu.** Drawing the menu again no longer leaves the previous menu's listeners on the page.
- **Lists** are an object with one key, in REST as in MCP: `{"replications": [...]}`, `{"templates": [...]}`,
  `{"runs": [...]}` and `{"environments": [...]}` (REST returned bare arrays).
- **Runs.** Starting a run returns 202 with the run as `get_run` returns it. The tables a run wrote are
  in `results`, beside `summary` (was `summary.tables`); a list of runs leaves `results` out.
  `GET /runs/{run}` and `get_run` take `wait` (0 to 600 seconds). A run has `scheduled` (was
  `schedule`). Run logs take `limit` (was `tail`).
- **`incomplete`** is the status of a first copy that stopped at the time limit (was `partial`); the
  next run continues it. Runs that an earlier version stored keep `partial`.
- **Times** are RFC 3339 strings in UTC with milliseconds, such as `2026-11-24T09:15:02.123Z` (were
  seconds since 1970). A schedule's `nextRunAt` is `null` while it is not enabled, and a schedule has
  `createdAt`.
- **REST bodies are camelCase:** `expectedRevision` (was `expected_revision`) and `fullRefresh` (was
  `full_refresh`). The tools keep `expected_revision` and `full_refresh`.
- **Delete** is `DELETE /replications/{replication}?confirmName=<name>` (was `POST /replications/{replication}/delete`
  with a JSON body) and returns `{"deleted": true, "replication": "<id>"}` (was `id`). `dropSlotSql`
  and `warning` come with it as before.
- **Secrets** are set with `PATCH /replications/{replication}/secrets` (was `PUT`): the call merges.
- **Environments.** `enable_environment` and `disable_environment` return the environment as
  `list_environments` shows it: `{team, environment, enabled, enabledBy, databases}`. Disabling one that
  is not enabled is 409 `environment_not_enabled` (was 404). The service account's id is no longer
  returned.
- **`whoami`** returns only what this extension shows about you; `sharedDatabases` is gone.
- **Errors.** A database in the body that is not the team's in that environment is 422
  `invalid_database` (was `unknown_database`). An unknown path is 404 `not_found`, a wrong method 405
  `method_not_allowed` and an unexpected error 500 `internal_error`, all as `{"error", "code"}`.
- `update_replication` and `set_replication_secrets` are marked destructive, so an agent asks first: they can
  remove secrets and the saved position in the change log.
- The OpenAPI contract describes every response and the error body.

Apache Polaris 1.9:

- A sync sets its table properties again when a concurrent commit got there first (409), instead of
  reporting the table under `published.errors`.

## 0.0.1 - 2026-11-19

- First version of Replication (OLake) for the Iceberg Data Platform, a **beta**, on Extension Bridge contract 0.1.
- PostgreSQL sources: change data capture through a replication slot and publication, incremental
  on a cursor column, or full copies, per table. The first run copies the existing rows (or only
  follows new changes), then each run reads the changes since the last one.
- Updates and deletes are written as positional deletes (Iceberg v2, the default) or deletion
  vectors (Iceberg v3), which DuckDB, PyIceberg and Polars all read. Equality deletes are never used.
- Source checks: OLake's prerequisites (logical WAL, replication privilege, slot, publication) and
  the tables it can replicate, with the SQL the database owner runs once.
- Runs execute OLake v1.2.0 in an isolated container as the team's service account, with a
  short-lived write token and vended storage credentials, and stop before the token expires; a large
  first copy continues in the next run. Every table shows **Produced by olake** in the platform
  catalog, with the change log position it was read up to.
- Sources on private networks run only inside the networks a platform administrator allows
  (`REP_ALLOWED_SOURCE_NETWORKS`). The source address is resolved and checked before every run and
  pinned in the run container.
- A page, a REST API and an MCP server with the same capabilities; the `replication` agent skill.
