# Notebooks internals

How the [Notebooks (marimo)](../notebooks.md) extension is built. Its source is in [`extensions/notebooks`](https://github.com/sanderdw/iceberg-data-platform/tree/main/extensions/notebooks): its own Compose project (`iceberg-notebooks`), dependencies, images, version and releases. It uses the platform only through the [Extension Bridge](extension-bridge.md) v1 (contract 1.1 or later, capability `user-tokens`), Iceberg REST and S3.

| | |
| --- | --- |
| Engine | [marimo](https://marimo.io/) 0.26 with PyIceberg, DuckDB 2.0.1, Polars and dlt, in the runner image |
| API | [OpenAPI contract](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/notebooks/contracts/notebooks-api/v1/openapi.yaml) |
| Agent skill | [`skills/notebooks/SKILL.md`](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/notebooks/skills/notebooks/SKILL.md) |
| Decisions | [`DECISIONS.md`](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/notebooks/DECISIONS.md) |

## Architecture

A **notebook** is a marimo file in the team's shared folder; a **session** is the running, isolated marimo instance in which a person opens notebooks for one database. Storage and runtime names predate this split and keep it: the volumes `iceberg-notebooks-work-*`, the containers `iceberg-notebooks-marimo-<id>`, the `notebook.*` runtime package, and the settings `MAX_NOTEBOOKS`, `NOTEBOOKS_MAX_PER_USER` and `NOTEBOOK_*`.

- **`nb-gateway`** (port 3016) serves the page, the REST API, the MCP server and the proxy to each running session (`/workspaces/{session}/`). It signs people in with `offline_access` (see [Keycloak](keycloak.md#deployment-boundaries)) and holds no Docker socket.
- **`nb-launcher`** is the only container with the Docker socket, on an internal network that only the gateway reaches, behind `LAUNCHER_TOKEN`. For each session it creates a network that connects only the gateway (as `workspace-gateway`), Polaris and RustFS, mounts the team's volume `iceberg-notebooks-work-*` at `/work`, and starts the runner image. On Kubernetes, `LAUNCHER_BACKEND=kubernetes` starts a Pod instead; see [Kubernetes backends](kubernetes.md#backends).
- **Tokens.** The session container gets no catalog token in its environment, only a gateway token and the address of `/internal/sessions/{session}/token`. The gateway accepts that request only from the container's own address and mints the token from the Bridge (`POST /bridge/v1/teams/{team}/tokens`) with the owner's credentials. The runner's helpers in `runner/notebook/` (`connection.py`, `duckdb_connection.py`, `catalog_proxy.py`) renew it before it expires.
- **State.** Running sessions are kept in the gateway's memory, and the gateway reconciles them with the launcher every minute (`/sessions` on the launcher). Notebooks live on the team volumes, never in the gateway.

## Install from source

From the platform directory, with the platform running:

```bash
uv run python -m scripts.setup --extension notebooks --origin http://localhost:3016 --handshake extensions/notebooks/.env.bridge
docker compose up -d --wait                                  # registers the Notebooks Keycloak clients
docker compose -f compose.users.yaml up -d --wait users      # the Apps menu lists Notebooks
cd extensions/notebooks
uv run python -m scripts.setup                               # writes .env for this extension
docker compose --profile images build
docker compose up -d --wait
```

Then a team administrator enables Notebooks for an environment under **Settings** › **Environments**.

## Development

```bash
uv sync
uv run pytest && uv run ruff check .
uv run marimo check runner/notebook/template.py runner/notebook/examples/*.py
uv run python -m scripts.api_contract    # after an API change; review contracts/notebooks-api/v1/openapi.yaml
uv run python -m scripts.marimo_assets   # after a marimo update; the marimo files a browser may cache
```

For new examples, see [contributing](contributing.md#pull-requests). `.github/workflows/notebooks-ci.yml` also builds the runner image and starts it offline.
