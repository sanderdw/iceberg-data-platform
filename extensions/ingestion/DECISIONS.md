# Decisions for Ingestion (dlt) (spike, 2026-10-12)

The spike ran dlt 1.31.0 with PyIceberg 0.12.0 against Apache Polaris and RustFS of platform 0.8.0.
Its choices hold for Bridge contract 0.1. Only the runner image and this extension depend on them.

## Why dlt

Apache SeaTunnel, dlt and Apache NiFi were compared. dlt (Apache-2.0, the open-source
`dlt[pyiceberg]`; the paid dltHub tier is not used) is a Python library, so it fits the platform's
Python, uv and PyIceberg stack. Its REST, SQL and file sources are declarative, so pipelines can be
configuration rather than code. Batch only. Change data capture is the Replication extension's
(OLake, `extensions/replication/DECISIONS.md`), which runs in short runs with the same tokens.

The earlier proposal in the platform (`docs/proposals/ingestion-extension.md`, in git history up to
commit 96c75f7) used DuckDB and dlt only as readers, with the extension's own writer and a forwarder
per endpoint. This extension uses dlt's own Iceberg destination instead, which keeps the code small.

## dlt's Iceberg destination on Polaris: what it needs

dlt's `filesystem` destination with `table_format="iceberg"` loads through PyIceberg and the REST
catalog given in `iceberg_catalog.iceberg_catalog_config`, which it passes to `load_catalog`
unchanged. Out of the box it does not fit Polaris with vended credentials:

- **dlt writes its own tables as plain files under `bucket_url`.** `_dlt_loads`, `_dlt_version`
  and `_dlt_pipeline_state`, and its init markers, go through fsspec, not the catalog. That needs
  storage keys for the bucket, which the Bridge never hands out (vended credentials are per table).
- **dlt derives each table's location from `bucket_url`.** Polaris only accepts locations under the
  database's `default-base-location`.

What works, verified against Polaris:

| Setting | Effect |
| --- | --- |
| `bucket_url = file:///work/dlt` (the run's disk) | dlt's own tables and markers stay in the run, never in the team's namespace, and no storage keys are needed |
| `dlt.common.libs.pyiceberg.create_table` wrapped to pass `table_location=None` | Polaris places a new table under the database's base location |
| `RESTORE_FROM_DESTINATION=false` | dlt does not look for its state in the destination; it uses its pipelines folder |
| The extension stores `state.json` and `schemas/` of the pipelines folder after each successful run, and stages them into the next | Incremental cursors carry over (6 → 9 in the spike); a failed run keeps the previous state |
| `py-io-impl` that overrides `s3.endpoint` | Polaris vends the browser-facing storage address; the run uses the internal one (as the platform's notebooks do) |
| dlt's Iceberg load job replaced for `append` and `replace` (`runner/iceberg_load.py`) | dlt reads all of a table's load into one Arrow table before it writes: a 373 MB Parquet file took 7.3 GB. The runner reads it in pieces of 128 MB and writes each piece's data files before reading the next, all in one snapshot and one commit: 1.2 GB for the same file, and a failed run still changes nothing. pyiceberg's own streaming writes don't help: they hand every file to `Executor.map`, which reads the whole stream first |

`replace` is PyIceberg's `overwrite` and `merge` (strategy `upsert`) is PyIceberg's `upsert`, so
the table keeps its UUID; data shares and table properties survive. dlt's `refresh` modes and
`drop_sources` are not offered: they drop tables, and Polaris refuses a purge unless
`DROP_WITH_PURGE_ENABLED`. `full_refresh` instead runs without state and with `replace`.

Known limits, from dlt and PyIceberg:

- `merge` upserts in batches of 1,000 rows, one commit each: fine for increments, slow for large
  first loads. It also holds the whole load in memory, uncompressed. Load large tables with `replace`
  first.
- Upsert needs unique keys in each batch and does not evolve the schema of nested types.
- dlt adds `_dlt_load_id` and `_dlt_id` to every table, and child tables `<table>__<field>` for
  nested lists, joined on `_dlt_parent_id`.

## Tokens and run time

A run gets one `write` token of the team's automation principal as an environment variable; the
catalog configuration uses it directly. Vended storage credentials last as long as the token
(`POLARIS_TOKEN_LIFETIME`, one hour by default), so, as in the dbt extension, a run ends 15 minutes
before the token expires. A custom PyIceberg `AuthManager` that renews the token is not needed for
runs that short.

Vended storage credentials can still expire during a run: Polaris may serve them from its credential
cache with less than their full lifetime left, and dlt keeps a table loaded for its whole load
(merges commit every 1,000 rows on the same table). PyIceberg 0.12 does not renew a FileIO's
credentials, so the runner's `InternalS3FileIO` (`runner/iceberg_io.py`) does. Shortly before
`s3.session-token-expires-at-ms`, it asks Polaris's credentials endpoint
(`GET .../tables/{table}/credentials`, listed in `/v1/config` since Polaris 1.9), or loads the table
again where the catalog lacks it. dlt builds its catalog itself, so the FileIO is bound to its table
where PyIceberg's REST catalog builds tables. Credentials without a stated expiry are not renewed.

## Conflicting commits (Polaris 1.8 and later)

Polaris answers a commit that lost a race with a concurrent one with 409, PyIceberg's
`CommitFailedException`; such a commit did not land.

- dlt's appends, overwrites and upserts add snapshots. PyIceberg 0.12 retries those itself, with
  exponential backoff and jitter (`commit.retry.*` table properties, 4 retries by default), so the
  runner does not wrap them.
- The run's property commit (`runner/publish.py`) is metadata-only, which PyIceberg does not retry.
  The runner loads the table again and sets the same properties, up to 5 tries.
- dlt's schema evolution before a merge (`update_schema`) is metadata-only too, and dlt does not retry
  it. A conflict there fails the run; the next run applies it.

## Isolation and the network

Runs use a launcher forked from the dbt extension's: the only container with the Docker socket, fixed image,
flags and mounts, one container per run (read-only, no capabilities, user 10001, memory, CPU and
process limits). Each run gets two networks:

- an internal one with the catalog and storage under their contract aliases, found by role label;
- its own egress network to reach the source.

The platform's other services (`bridge`, `keycloak`, `postgres`) are on neither, so a run cannot
resolve them. Sources are checked twice:

- **When saved:** loopback, private, link-local and local host names are refused, and so are names
  that resolve to such addresses.
- **In the run:** a guard on `getaddrinfo` refuses every such address the run resolves, also for
  redirects and next-page links. Only the catalog and storage aliases are allowed.

`ING_ALLOW_PRIVATE_SOURCES=true` lifts this for laptop demos, and the launcher then adds
`host.docker.internal`.

## Pipelines are configuration

v1 accepts only the declarative `rest_api`, `sql_database` and `filesystem` sources, with an
allowlist of keys per type. A REST path must stay below `base_url` (dlt would follow an absolute URL
past the address checks). Database connections take host, port, database, user, a secret password
and a TLS mode, never a URL or driver options, so `local_infile`, `init_command`, unix sockets and
certificate file paths cannot be set. PostgreSQL goes through pg8000 and MySQL/MariaDB through
PyMySQL: no copyleft drivers.

Custom Python pipelines and dlt's verified sources are later work. They need a per-run container
built from reviewed code.

## Secrets

Secret values never appear in a definition: it refers to them as `$secret:<name>`. They are
encrypted with AES-GCM under `ING_SECRET_KEY` (setup generates it), with the secret's name as
associated data. They can be set through the page, the REST API and MCP, but never read back. A
secret reaches a run only as an environment variable and is masked in the run's log twice: by the
runner and by the gateway. Secrets belong to where a pipeline connects: changing the host removes
them, so a changed definition cannot send an old secret elsewhere.

## An ingestion, not a pipeline (1.0.1, December 2026)

The dbt app calls the graph of a dbt project its **Pipeline**, so the word stays there. This
extension's aggregate is an **ingestion**, the way Replication's is a replication (see the platform's
`GLOSSARY.md`). Tools, REST paths, fields, error codes and pages say ingestion, with no aliases for
the old names. Storage keeps the old name: the SQLite tables and columns (`pipelines`,
`runs.pipeline`, `schedules.pipeline`, `dlt_state.pipeline`) and the `pl-` ids stay, and
`ingestion/store.py` translates them, so an installation keeps its data without a migration. dlt's
own pipeline, which a run builds from the ingestion's id, keeps dlt's word. The sections above were
written before this rename and say pipeline for an ingestion.

## Parallel lists: `lists_to_rows` (1.0.1, December 2026)

Some APIs answer with one list per field (Open-Meteo: `{"daily": {"time": [...], "temperature_2m_max":
[...]}}`). dlt has no declarative way to turn that into rows: its data selector finds the first list,
and `"$"` makes every list a child table of plain values, to be joined back on `_dlt_parent_id` and
`_dlt_list_idx`. dlt's own answer is a `processing_steps` map, which is code.

The option is `lists_to_rows: true` on an endpoint, next to `data_selector`, because it says how to read
what the selector picks, in dlt's snake_case vocabulary and as a plain description of what happens.
Alternatives were `zip_lists` (says how, not what), `orient`/`data_layout: "columns"` (pandas words,
and an enum for one choice) and a resource-level key (`processing_steps` is resource-level in dlt, but
the option is about the response, like `data_selector`). The runner takes it out before
`rest_api_source` checks the configuration, and inserts a yield map before the resource's incremental
step: the cursor, the primary key and a preview's page limit see rows, one page at a time. Lists of
different lengths fail the run, naming each list and its length; other fields are repeated on each
row.

Date markers in params (`{"type": "date", "days": -1}`, `YYYY-MM-DD` of the run's day in UTC) follow
dlt's own marker objects (`resolve`, `incremental`) and are replaced before dlt sees them. With
`incremental.start_param` they make a history that grows instead of one that ends at a fixed date.

## A preview is a run (1.0.1, December 2026)

`preview_ingestion` fetches the first page of each resource and shows what a run would write, without
writing it. It is a run with `preview` in its job, not a separate code path: the same container,
source builder, hints, dlt state and normalizer as a run, stopped after normalize, so what it shows is
what the next run writes. dlt's `add_limit(1, max_time)` limits each resource to its first page (or
chunk, or file listing) and a minute, and the container stops after three. It gets a `read` catalog
token, so the catalog itself refuses a write, and the gateway keeps no state from it.

That follows dbt's `preview_model`, which "writes no tables; the preview is recorded as a run": it
starts a container with the team's secrets and reaches the source, so it has a run's record, log, slot
and one-run-per-ingestion lock, and people can see that it happened. Its tool is therefore not
read-only (it records a run) and is open-world (it reaches the source), like `run_ingestion`, and needs
the writer role. It works on a saved ingestion, not on an unsaved definition: the secrets belong to a
saved ingestion and are never sent with a definition, and creating one writes nothing.

## What a run wrote (1.0.1, December 2026)

Each table of a run's results carries its catalog address (database id, namespace, table), its
columns and warnings, read from dlt's normalized load package between normalize and load
(`runner/tables.py`). A run now calls dlt's `extract`, `normalize` and `load` itself instead of
`pipeline.run`, which does the same steps, to look in between. The package's Parquet files hold
every column of dlt's schema, so a column left from an earlier definition shows up all null, and the
files' null counts say which columns received values without reading them. Three warnings:
`only_keys`, `list_of_values` (what parallel lists give without `lists_to_rows`) and `empty_columns`.
Reading the Iceberg tables after the load would also catch columns dlt's schema forgot after a full
refresh, but costs a scan per table; the package is already on the run's disk.

Every table also gets `iceberg-data-platform.lineage.source`, `{"type": <source type>, "name":
<ingestion name>}` in compact JSON, as Replication writes it: the source system without its address.
