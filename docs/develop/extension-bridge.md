# Extension Bridge

Larger capabilities, such as conversational BI, dbt pipelines, ingestion with dlt and the OpenMetadata data catalog, live in [extensions](../extensions.md). Each one has its own Compose project (and, except OpenMetadata, a Helm chart), dependencies, images, version, changelog and CI, and talks to the core only through the **Extension Bridge**. The core and an extension are released independently and work together as long as the core's contract version is in the extension's range. The contract is stable since 1.0.0, released with core 1.0.0; extensions declare `>=1.0,<2`.

```mermaid
flowchart LR
    subgraph Core[iceberg-platform]
        Bridge[Extension Bridge /bridge/v1]
        Keycloak
        Polaris[Apache Polaris]
        RustFS
        Users[User portal]
    end
    subgraph Extension[Extension, e.g. iceberg-conversationalbi]
        App[Gateway: UI, API and MCP]
        Worker[Query worker]
    end
    Person[User or AI agent] -->|Keycloak sign-in: ext-id and iceberg-id-mcp clients| App
    App -->|User context, automation principals, tokens| Bridge
    Worker -->|Short-lived Iceberg REST token| Polaris
    Worker -->|Vended credentials| RustFS
    Users -.->|Link| App
```

## The contract

The [Extension Bridge contract](https://github.com/sanderdw/iceberg-data-platform/blob/main/contracts/bridge/README.md) ships with every core release (currently 1.2.0). It gives an extension the signed-in user's teams and databases, automation principals (service accounts that act for one team in one environment, enabled only by that team's Administrators, with short-lived catalog tokens whose lifetime the platform sets via `POLARIS_TOKEN_LIFETIME`, one hour by default; each token reports it in `expiresIn`), and, since 1.1.0, scoped personal catalog tokens (capability `user-tokens`: `POST /bridge/v1/teams/{team}/tokens` with `environment`, `access` (`read` or `write`) and `purpose` in the body), which mint a short-lived Polaris token for the signed-in user restricted to that one team and environment, so interactive extensions like [Notebooks](../notebooks.md) act as the person without widening access across teams. Team shares the team received reach their read role. The token lasts `POLARIS_TOKEN_LIFETIME`, like an automation principal's. Until a team administrator enables the extension for that environment, the Bridge answers `409 extension_not_enabled`; `write` with the Reader role is `403 forbidden_role`. If an administrator removes or downgrades the user while a token is being minted, the Bridge undoes the scope it just bound and answers `409 conflict`. The Polaris client secret of each user and automation principal is derived from the platform's own Polaris secret (an HMAC of `POLARIS_CLIENT_SECRET`), so the Bridge and the user portal set the same secret and never end each other's tokens. A **listing extension** reads the data shares that team administrators list in a data catalog (capability `listings`): `GET /bridge/v1/listings` for a cheap summary to poll, and `GET /bridge/v1/listings/{listing}` for the metadata of the listed objects, with an `ETag`. It gets no token and no data. An extension a team enabled can ask which other extensions that team enabled, per environment (capability `team-extensions`), so one extension serves another only where a team administrator enabled both. Discovery also names every registered extension and lists the user portal's pages (capability `app-directory`), so each extension shows the same **Apps** menu as the user portal; copy the menu's script and stylesheet from [`v1/apps-menu/`](https://github.com/sanderdw/iceberg-data-platform/tree/main/contracts/bridge/v1/apps-menu) unchanged. Extensions sign in through their own Keycloak clients, whose tokens Polaris refuses. Any producer may describe a table with the [table-property conventions](https://github.com/sanderdw/iceberg-data-platform/blob/main/contracts/bridge/v1/table-properties.md), which the catalog shows as **Produced by**: its input tables (`lineage.inputs`) or, since 1.2.0, the source system it was loaded from (`lineage.source`), which the user portal's `get_table_lineage` follows across producers. The Bridge follows the [API conventions](api-conventions.md): camelCase fields, RFC 3339 UTC times, `null` for something absent, and an explicit `operationId` per operation. Every response that is not a success has the same body, `{"error", "code"}`, also for an unknown path, a wrong method and a failure the Bridge did not expect. Act on `code`, never on the text: the [list of codes](https://github.com/sanderdw/iceberg-data-platform/blob/main/contracts/bridge/README.md#errors) gives each one's status and meaning. See the [resource model](resource-model.md#automation-principals) for how automation principals are stored, and [COMPATIBILITY.md](https://github.com/sanderdw/iceberg-data-platform/blob/main/contracts/bridge/COMPATIBILITY.md) for versioning. Changes are listed in the [contract changelog](https://github.com/sanderdw/iceberg-data-platform/blob/main/contracts/bridge/CHANGELOG.md).

## Register an extension

```bash
uv run python -m scripts.setup --extension conversationalbi --origin http://localhost:3007 --handshake extensions/conversationalbi/.env.bridge
docker compose up -d --wait
docker compose -f compose.users.yaml up -d --wait users
```

Add `--listing` for an extension that publishes listings, such as OpenMetadata; it is added to `PLATFORM_LISTING_EXTENSIONS`, and the user portal then offers **Listed in the data catalog** on data shares. Recreating the platform services creates the extension's Keycloak clients and adds it to the **Apps** menu of the user portal and of every other extension. On the administration portal's Teams page, platform administrators see every automation principal and can revoke it. `--remove-extension <id>` unregisters an extension; its clients are disabled on the next start.

On Kubernetes, the platform chart's `extensions` value registers an extension: `--set extensions.<id>.host=<host>` writes its handshake to the Secret `iceberg-bridge-<id>`, which the extension's chart reads in the same namespace. Its isolated jobs run in a namespace of its own with the label `io.iceberg-platform.isolated` (see the [network contract](https://github.com/sanderdw/iceberg-data-platform/blob/main/contracts/bridge/v1/network.md#on-kubernetes)).

## Extensions in this repository

| Extension | Folder | Internals |
| --- | --- | --- |
| Notebooks (marimo) | [`extensions/notebooks`](https://github.com/sanderdw/iceberg-data-platform/tree/main/extensions/notebooks) | [Notebooks](notebooks.md) |
| Conversational BI | [`extensions/conversationalbi`](https://github.com/sanderdw/iceberg-data-platform/tree/main/extensions/conversationalbi) | [Conversational BI](conversational-bi.md) |
| dbt pipelines | [`extensions/dbt`](https://github.com/sanderdw/iceberg-data-platform/tree/main/extensions/dbt) | [dbt pipelines](dbt.md) |
| Ingestion (dlt) | [`extensions/ingestion`](https://github.com/sanderdw/iceberg-data-platform/tree/main/extensions/ingestion) | [Ingestion (dlt)](ingestion.md) |
| Replication (OLake) | [`extensions/replication`](https://github.com/sanderdw/iceberg-data-platform/tree/main/extensions/replication) | [Replication (OLake)](replication.md) |
| Maintenance | [`extensions/maintenance`](https://github.com/sanderdw/iceberg-data-platform/tree/main/extensions/maintenance) | [Maintenance](maintenance.md) |
| Evaluations | [`extensions/evaluations`](https://github.com/sanderdw/iceberg-data-platform/tree/main/extensions/evaluations) | [Evaluations](evaluations.md) |
| Machine Learning | [`extensions/ml`](https://github.com/sanderdw/iceberg-data-platform/tree/main/extensions/ml) | [Machine Learning](machine-learning.md) |
| OpenMetadata | [`extensions/openmetadata`](https://github.com/sanderdw/iceberg-data-platform/tree/main/extensions/openmetadata) | [OpenMetadata](openmetadata.md) |
