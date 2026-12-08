# Extensions

The core platform stays small: catalog, storage, identity, portals and the built-in SQL workbench, with no Docker socket. Larger capabilities live in **extensions**. Each one has its own version and releases, and works with your data only through the platform's sign-in, catalog and storage, with the same grants as you.

| Extension | What it adds |
| --- | --- |
| [Notebooks (marimo)](notebooks.md) | Interactive Python notebooks with PyIceberg, DuckDB, Polars, dlt and eleven worked examples. Each session runs in an isolated container (a Pod on [Kubernetes](install-kubernetes.md)) and signs in **as you** via short-lived scoped Bridge `user-tokens`. Shared `/work` filespace per team and environment, plus an API and MCP server |
| [Conversational BI](conversational-bi.md) | Ask questions about your own and shared semantic models in a chat. Answers come from governed queries compiled from the model, shown as generative UI: query cards, charts, tables and KPIs. Also an API and MCP server |
| [dbt pipelines](dbt.md) | AI agents build, test and schedule dbt v2 pipelines on your team's tables through an API and MCP server. Each run is an isolated container (a Kubernetes Job on [Kubernetes](install-kubernetes.md)) that writes as the team's service account. A viewer shows each pipeline per environment, and writers edit a model there on a branch. Tables it builds show where they come from under **Produced by** |
| [Ingestion (dlt)](ingestion.md) | Load REST APIs, PostgreSQL and MySQL or MariaDB tables, and CSV, JSONL or Parquet files into your team's databases with declarative [dlt](https://dlthub.com/docs) pipelines, on demand or on a schedule. Through a page, an API and an MCP server. Each run is an isolated container (a Kubernetes Job on Kubernetes) that writes as the team's service account. Tables it loads show **Produced by dlt** |
| [Replication (OLake)](replication.md) (beta) | Keep operational PostgreSQL databases in step with your team's databases: [OLake](https://github.com/datazip-inc/olake-go) reads inserts, updates and deletes from the write-ahead log (change data capture) every few minutes and writes them as positional deletes that every engine reads. Source checks, a page, an API and an MCP server. Each run is an isolated container (a Kubernetes Job on Kubernetes) that writes as the team's service account. Tables show **Produced by olake** |
| [Maintenance](maintenance.md) (beta) | Keeps your tables in shape: expires old snapshots, compacts small files and applies their deletes, removes dangling delete files, merges manifests and removes orphan files, by a policy per database, on a schedule or on demand. Table health page, API and MCP server. Each run is an isolated container (a Kubernetes Job on Kubernetes) that acts as the team's service account |
| [Evaluations](evaluations.md) | Question sets with known answers for Conversational BI: scored runs on demand or on a schedule, comparisons between runs and LLMs, and a live check of real conversations for teams that opt in. Results are Iceberg tables with a semantic model in the team's own database. Needs Conversational BI |
| [Machine Learning](machine-learning.md) | From a question to a trained, evaluated model and its predictions, for analysts new to machine learning. An agent interviews you, profiles one of your team's tables, proposes a plan and, after your approval, trains a baseline, a linear model and XGBoost in an isolated run (a Kubernetes Job on Kubernetes). It explains the findings, the choice and the results, citing the extension's own figures. Predictions, metrics and models are Iceberg tables with a semantic model. Also an API and MCP server |
| [OpenMetadata](openmetadata.md) | Publishes the data shares that team administrators list to [OpenMetadata](https://open-metadata.org/): tables, views, columns and descriptions, semantic model metrics with their dimensions, glossary terms and field labels, lineage, and a data product per share with whom to ask for access. Metadata only, never data |

The tables Ingestion and Replication write are ordinary Iceberg tables, so a dbt project declares them as sources.

**Ingestion or Replication?** Use [Ingestion (dlt)](ingestion.md) for REST APIs, files and one-time or occasional loads of a database table. Use [Replication (OLake)](replication.md) to keep an operational database in step, with its updates and deletes, every few minutes.

## Install

The installer adds extensions. In a terminal it asks for each one. To install without questions, name them in `ICEBERG_EXTENSIONS`:

```bash
curl -fsSL https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.sh | \
  ICEBERG_EXTENSIONS=conversationalbi,dbt,ingestion,replication,maintenance,evaluations,ml,notebooks sh
```

```powershell
$env:ICEBERG_EXTENSIONS = 'conversationalbi,dbt,ingestion,replication,maintenance,evaluations,ml,notebooks'
irm https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.ps1 | iex
```

`ICEBERG_EXTENSIONS=none` skips the questions. Add `pgadmin` to the list for [pgAdmin](admin-guide.md#pgadmin), which shows the Polaris metadata database. Rerunning the installer keeps the extensions you added, with their data. Each extension page describes its own options. The installer doesn't add OpenMetadata: it needs your OpenMetadata server and a bot token, so it has [its own installer](openmetadata.md#install).

On Kubernetes, extensions have their own Helm charts; see [Install on Kubernetes](install-kubernetes.md#add-extensions). OpenMetadata has no chart yet and runs with Compose only.

## Service accounts and personal tokens

An extension must be enabled by a team administrator once per environment before it can touch that environment's data: under **Settings** › **Environments** (Settings is in the header), with an AI agent (`enable_environment`, `disable_environment`) or with `POST` and `DELETE /api/v1/teams/{team}/environments/{environment}`. The user portal's **Team overview** shows where each extension is enabled for the team, with a link to its Settings. Every extension has the same header: **Settings**, **Apps** and your username, which holds the light or dark theme and **Sign out**.

- **Service accounts (automation principals):** scheduled and background extensions (dbt, Ingestion, Replication, Maintenance, Conversational BI, Evaluations, Machine Learning) act through a per-environment service account. It can write to the team's databases in that environment and reads the data shares the team received there. Platform administrators see every service account on the administration portal's Teams page and can revoke it; see the [administration guide](admin-guide.md#extension-service-accounts).
- **Scoped personal tokens (`user-tokens`):** interactive extensions such as [Notebooks](notebooks.md) can instead request a short-lived Polaris token from the Bridge on behalf of the signed-in user, scoped strictly to that one team and environment. Polaris then enforces that person's own read or write role directly, still behind the team administrator's enable switch. The [security model](security.md) has the details.

## Signing in

Each extension has its own sign-in, through Keycloak. When you already signed in to Keycloak in this browser, an extension opens signed in. You stay signed in for up to 90 days, as long as you use the extension at least once every 30 days; the platform administrator can shorten the 90 days with `OFFLINE_SESSION_DAYS` (see [configuration](configuration.md)). The extension renews its short access tokens without asking you, and you sign in again only when Keycloak no longer renews them, for example after an administrator disabled your account. While Keycloak is briefly unavailable, you stay signed in and the extension asks you to try again shortly.

Each extension keeps its sign-ins in its own memory, so it runs as one replica, and restarting or upgrading an extension signs everyone out of it, also within the 90 days. The next page you open signs you in again without asking, as long as your Keycloak sign-in in this browser lasts; otherwise you sign in again. The refresh tokens of the lost sign-ins are not revoked: they stay in Keycloak as offline sessions until 30 days without use end them. An administrator can remove them sooner under the user's **Sessions** in Keycloak. A restart of Notebooks also stops the running notebooks; see [Notebooks](notebooks.md#how-sessions-work).

**Sign out** in an extension signs you out of that extension and ends your Keycloak sign-in in this browser. It does not sign you out of other extensions, and signing out of the user portal does not sign you out of extensions. Because Keycloak no longer knows you, the next sign-in anywhere asks which account to use: sign out first to switch accounts.

How extensions connect to the core is described in the [Extension Bridge](develop/extension-bridge.md).
