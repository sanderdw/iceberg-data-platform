# Ingestion internals

How the [Ingestion (dlt)](../ingestion.md) extension is built. Its source is in [`extensions/ingestion`](https://github.com/sanderdw/iceberg-data-platform/tree/main/extensions/ingestion): its own Compose project (`iceberg-ingestion`), dependencies, images, version and releases. It uses the platform only through the [Extension Bridge](extension-bridge.md) v1, Iceberg REST and S3, so the platform and this extension upgrade independently.

| | |
| --- | --- |
| Engine | dlt 1.31 (Apache-2.0) with its Iceberg destination, PyIceberg, Polaris REST catalog |
| API | [OpenAPI contract](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/ingestion/contracts/ingestion-api/v1/openapi.yaml) |
| Agent skill | [`skills/ingestion/SKILL.md`](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/ingestion/skills/ingestion/SKILL.md) |

## Architecture

```mermaid
flowchart LR
    Person[Person] -->|session| GW
    Agent[AI agent] -->|MCP| GW
    subgraph Ext[Compose project iceberg-ingestion]
        GW[ing-gateway<br/>page, API, MCP, scheduler<br/>SQLite: ingestions, encrypted secrets, runs, dlt state]
        L[ing-launcher<br/>only Docker socket,<br/>or Jobs on Kubernetes]
        R[run container<br/>dlt + PyIceberg<br/>read-only, no capabilities]
    end
    subgraph Core[Platform core]
        Bridge[Extension Bridge v1]
        Polaris[Polaris catalog]
        S3[RustFS storage]
    end
    Source[(API, database or files)]
    GW -->|user context, automation principal, write token| Bridge
    GW -->|job, token, secrets| L
    L -->|starts| R
    R -->|internal network: catalog and storage only| Polaris
    R --> S3
    R -->|own egress network, address guard| Source
```

1. A team administrator enables Ingestion for a team environment. The Bridge creates the team's
   automation principal for it.
2. A team administrator creates an ingestion: a source definition, the database and namespace to load
   into, and per resource how to write. Secrets are set apart and never shown again.
3. A writer, or the schedule, starts a run. The gateway asks the Bridge for a short-lived `write`
   token of the team's principal and hands the job, the token, the secrets and dlt's state from the
   previous run to the launcher.
4. The run extracts and normalizes with dlt, then reads dlt's normalized load package (Parquet files
   per table) for what it is about to write: per table its columns and types, and warnings for the
   shapes of a wrong definition (`runner/tables.py`). It writes with dlt's Iceberg destination through
   Polaris (vended credentials), and marks every table it loaded with the platform's
   [table-property conventions](https://github.com/sanderdw/iceberg-data-platform/blob/main/contracts/bridge/v1/table-properties.md),
   `lineage.source` included: the source type and the ingestion's name, never an address. The catalog
   shows **Produced by dlt**, with a link back to the ingestion.
5. The gateway keeps the run's result, its log (secrets masked) and dlt's new state, so the next
   run continues from the last cursor.

A preview is a run with `preview` in its job: the same runner, from the same dlt state, with
`add_limit(1, max_time)` on each resource. It stops after normalize, returns the first rows of each
table's Parquet files in `result.json`, and keeps no state. It gets a `read` token and a three-minute
time limit, and the gateway answers the preview call when it finishes.

### Results and warnings

Each table of a run's results carries its catalog address (database id, namespace, table), the rows
dlt normalized for it, its columns with dlt's data types, and warnings. The warnings come from the
normalized Parquet files before the load: they hold every column the table has in dlt's schema, those
from earlier runs included, and a column that got no value is all null there. Their column statistics
(null count per row group) tell which columns received values, without reading the data; a file
without statistics is read column by column.

- `only_keys`: only key columns (primary key, merge key or incremental cursor in dlt's schema) and
  `_dlt_*` columns received values.
- `list_of_values`: the only data column with values is `value`, dlt's column for a list of plain
  values: what parallel lists give without `lists_to_rows`.
- `empty_columns`: columns of the table that received no values in this run.

After a full refresh dlt's schema starts over, so a column only the Iceberg table still has is not
reported.

### Parallel lists and relative dates

`lists_to_rows` and date markers are this platform's options, not dlt's. `runner/sources.py` takes
them out of the endpoint before it hands the configuration to `rest_api_source`: a date marker
(`{"type": "date", "days": -1}`) becomes `YYYY-MM-DD` of the run's day in UTC, and `lists_to_rows`
becomes a yield map inserted before the resource's incremental step, so the cursor, the primary key
and a preview's page limit see rows, one page at a time.

See [DECISIONS.md](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/ingestion/DECISIONS.md) for how dlt is used with Polaris and why.

## Isolation

- Each run is its own container from the pinned runner image: read-only, no capabilities, user
  10001, `RUN_MEMORY` (2 GB) and `RUN_CPUS` (2), with dlt's working files on the run's own disk.
- It has a private network with only the platform's catalog and storage, and its own network to
  reach the source. It cannot resolve the platform's other services.
- On Kubernetes (`LAUNCHER_BACKEND=kubernetes`, set by the chart) a run is a Job in the namespace
  `<platform namespace>-ingestion-runs`, with the same limits. A NetworkPolicy takes the place of
  both networks: the catalog, storage, the launcher's job endpoints and public addresses only. The
  runner fetches its job and returns `out/` through the launcher with a one-run ticket
  (`runner/remote.py`); see [Kubernetes](kubernetes.md).
- Sources on loopback, private or link-local addresses (including cloud metadata) are refused when a
  ingestion is saved, and again for every address a run resolves, redirects included. For a demo on a
  laptop, `ING_ALLOW_PRIVATE_SOURCES=true` allows them; a database on the same machine is then
  `host.docker.internal`.
- A run ends 15 minutes before its catalog token expires: 45 minutes with the platform's default
  `POLARIS_TOKEN_LIFETIME` of one hour. Raise that, for example to 7200, for longer loads.
- At most `ING_MAX_CONCURRENT_RUNS` (4) runs at once, `ING_MAX_RUNS_PER_TEAM` (2) per team, and one
  per ingestion. A schedule skips its time while the ingestion is still running.

## Install from source

From the platform directory, register the extension and restart the platform services, then set up
and start the extension:

```bash
uv run python -m scripts.setup --extension ingestion --origin http://localhost:3008 --handshake extensions/ingestion/.env.bridge
docker compose up -d --wait
docker compose -f compose.users.yaml up -d --wait users

cd extensions/ingestion
uv run python -m scripts.setup        # writes .env: launcher token, secret key, port, platform network
docker compose --profile images build
docker compose up -d --wait
```

Open `http://localhost:3008`, sign in, and as a team administrator enable an environment. The user
portal links to the page as **Ingestion (dlt)**. Options are listed in [.env.example](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/ingestion/.env.example).
Keep `.env`: `ING_SECRET_KEY` decrypts the ingestions' secrets.

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
uv run python -m scripts.api_contract     # after API changes
uv run python -m scripts.release          # versions, files and secrets
docker build -f runner/Dockerfile -t iceberg-ingestion-runner:dev .
uv run python -m scripts.e2e_smoke        # against a running platform; see its docstring
```

### API and MCP conventions

The REST API and the MCP server share one service layer (`ingestion/services.py`), and a tool returns what its REST operation returns.

- Every response is built by a projection (`public`, `public_run`, `public_schedule`, `public_me`, `public_environment`). No stored row and no Bridge response is passed on as it is.
- Stored times are seconds since 1970; `timestamp()` turns them into RFC 3339 strings in UTC with milliseconds.
- REST bodies, query parameters and responses are camelCase; tool names and tool parameters are snake_case.
- A list is an object with one plural key. A `limit` or `wait` outside its range is refused with 422 `invalid_request`.
- A run is started with `POST /ingestions/{ingestion}/runs` (202, the run with `results`), listed without `results`, and read with `GET /runs/{run}?wait=`.
- `POST /ingestions/{ingestion}/preview` (200) starts a preview, waits for it and returns `{"run", "status", "tables", "error"}`. Like dbt's `preview_model` it is recorded as a run, so its tool is not read-only; it reaches the source, so it is open-world.
- Every error, including an unknown path, a wrong method and an unexpected exception, is `{"error", "code", "detail"}`.
- `ingestion/api.py` declares a response model for every operation. Add each new key there: a key the model does not declare is left out of the REST response, and `tests/test_api.py` compares each tool's result with the REST body.
