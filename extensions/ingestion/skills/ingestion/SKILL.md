---
name: ingestion
description: Load data from REST APIs, PostgreSQL or MySQL/MariaDB tables, or CSV, JSONL and Parquet files into a team's Iceberg databases on the Iceberg Data Platform, with the Ingestion (dlt) extension's MCP tools. Use when a user asks to bring in, import, sync, copy or schedule data from an API, an operational database or a file, or to fix a failing ingestion run.
metadata:
  audience: user
---

# Ingestion (dlt) on the Iceberg Data Platform

The Ingestion extension's MCP server (`iceberg-ingestion`, at `http://localhost:3008/mcp`) runs
declarative ingestions that load into the team's Apache Iceberg databases. Every tool acts with
the signed-in user's team role; runs execute as the team's service account. People follow the
ingestions at `http://localhost:3008`; each ingestion's `url` opens it there.

## Connect

```bash
claude mcp add --transport http --client-id iceberg-ingestion-mcp iceberg-ingestion http://localhost:3008/mcp
claude mcp add --transport http --client-id iceberg-user-mcp iceberg-user http://localhost:3002/mcp
```

The user portal's server (`iceberg-user`) reads the loaded tables. On a Kubernetes installation the
addresses are `https://ingest.<domain>/mcp` and `https://users.<domain>/mcp` instead (the ingestions
page at `https://ingest.<domain>`); ask the user for the domain. Other agents use the same addresses
and client ids (`AGENTS.md` in the installation folder shows the recipes). If the Ingestion address
does not answer, the extension is not installed: stop and tell the user to run the installer again
with `ICEBERG_EXTENSIONS=ingestion`, or on Kubernetes to register it and install its chart
(`kubernetes-install` skill, or the documentation's "Add extensions").

## Workflow

1. `whoami`: the team, your role (reader, writer or admin), its databases per environment and
   `enabledEnvironments`. Nothing runs where Ingestion is not enabled; a team administrator enables
   it with `enable_environment` (ask the user first: runs act for the whole team).
2. Ask what to load, from where, how often, and whether rows change (merge on a key) or only grow
   (append) or are replaced each time (replace). Land outside data as-is in a raw namespace such as
   `raw_<system>`; shape it later with the dbt extension.
3. `list_templates`, pick the closest, and adapt `source` and `resources`. Never put a secret value
   in the definition: write `"$secret:<name>"`.
4. `validate_ingestion` until it is valid, then `create_ingestion` (team administrators). Read the
   `hint`.
5. Secrets: ask the user to enter them on the ingestion's page (`url`). Use `set_secrets`
   only with a value the user gave you for exactly that, and never repeat it back.
6. `preview_ingestion` before the first run (writers). It fetches the first page of each resource
   and returns the tables, columns, warnings and first rows a run would write, and writes nothing.
   Check that each table is what the user expects: one row per record, the fields as columns, no
   table of plain `value`s, no `warnings`. If not, `update_ingestion` and preview again. A column a
   run has written stays in the table, so fix the shape before the first run.
7. `run_ingestion` with `wait` (writers, up to 600 seconds). It returns the run: `status`, the
   totals in `summary` and the tables it wrote in `results`. While it is still
   `queued` or `running`, call `get_run` with `wait`. On `failed` (dlt reported an error) or `error`
   (the platform could not run it), read `error` and `get_run_logs`, fix the definition with
   `update_ingestion`, and run again. `full_refresh` loads everything again.
8. Read each table's `warnings` in `results`, then check it with the user portal tools: pass its
   `database`, `namespace` and `table` to `describe_table` and `preview_rows`. The table shows
   "Produced by dlt" in the catalog.
9. Offer a schedule (`set_schedule`, cron in UTC, at most every 5 minutes), then a dbt staging model
   on the raw tables (the `dbt-platform` skill) and a semantic model for the mart.

## Definitions

- `rest_api`: `client.base_url`, optional `auth` (`bearer` with `token`, `api_key` with `name`,
  `location` and `api_key`, `http_basic` with `username` and `password`), `paginator` (`json_link`,
  `header_link`, `offset`, `page_number`, `cursor`, `single_page`, `auto`), and `resources` with a
  `name` and an `endpoint`: `path` below `base_url`, `params`, `data_selector`, `lists_to_rows`,
  and `incremental` (`cursor_path`, `start_param`, `initial_value`). A param can be a date relative
  to the run's day in UTC: `{"type": "date", "days": -1}` is yesterday as `YYYY-MM-DD`.
- `sql_database`: `dialect` (`postgresql` or `mysql`), `host`, `port`, `database`, `username`,
  `password` (a secret), `tls` (`verify-full`, `require`, `disable`), `schema`, and `tables` with
  an optional `incremental.cursor` column. Ask for a read-only account. A cursor misses deleted
  rows: run with `full_refresh` now and then.
- `filesystem`: `url` of one file over HTTPS, or `s3://bucket/prefix/` with `file_glob` and `s3`
  (`endpoint_url` or `region`, `access_key_id`, `secret_access_key` as a secret, and `session_token`
  as a secret for temporary keys); `format` `csv`, `jsonl` or `parquet`; `table`; `incremental` (only
  files changed since the last run, S3 only). A pre-signed link (`X-Amz-Signature` and the like in
  its query) carries credentials: put it in a secret, `"url": "$secret:file_url"`. It expires, so
  it suits one run, not a schedule.
- Parallel lists: an API that answers with one list per field, such as Open-Meteo's
  `{"daily": {"time": [...], "temperature_2m_max": [...]}}`, needs `"lists_to_rows": true` with
  `data_selector` pointing at that object (`"daily"`): each index becomes a row, so `primaryKey`,
  merge and `incremental.cursor_path` (`time`) work. Without it dlt loads only the first list, or
  with `"data_selector": "$"` every list as its own child table. Recognize it in a sample answer:
  an object whose fields are lists of the same length. For a history that keeps growing, take the
  start from `incremental` (`start_param`, `initial_value`) and end at `{"type": "date", "days": -1}`,
  never a fixed end date; the `open-meteo-daily` template does this.
- `resources`: per resource name, `writeDisposition` (`append`, `replace`, `merge`), `primaryKey`
  (needed for merge) and `partition`.

## Results

- Lists come as an object with one key: `ingestions`, `runs`, `templates`, `environments`.
- Times are RFC 3339 strings in UTC. A schedule's `nextRunAt` is `null` while it is not enabled.
- A run started by a schedule has `scheduled: true` and `triggeredBy: "schedule"`. A preview is
  recorded as a run with `preview: true`.
- Each table in a run's `results` has `database` (id), `namespace`, `table`, `rows`, `columns`
  (name, dlt type) and `warnings`: `only_keys` (only keys and `_dlt_*` columns got values),
  `list_of_values` (rows of one plain `value`: parallel lists without `lists_to_rows`) and
  `empty_columns` (columns that got no value in this run, often left from an earlier definition).
- A refusal ends with its code in brackets, such as `[secrets_missing]`, `[run_in_progress]`,
  `[environment_not_enabled]`, `[invalid_database]` or `[revision_conflict]`.

## Rules

- Ingestions are configuration only; there is no way to run code.
- Sources on private or local addresses are refused unless the platform administrator allowed them.
- dlt adds `_dlt_load_id` and `_dlt_id` columns, and child tables `<table>__<field>` for nested lists.
- Changing an ingestion's host removes its secrets; changing its database or namespace starts it from
  scratch.
- Ask before running in acceptance or production, before setting secrets, before an
  `update_ingestion` that changes where the ingestion connects or loads, and before
  `delete_ingestion`, `delete_schedule` or `disable_environment`.
