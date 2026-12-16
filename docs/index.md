# Iceberg Data Platform

**An open lakehouse you actually own.** Apache Iceberg as the table format, with every other building block open source and replaceable. It runs on a laptop with one command, or on a Kubernetes cluster with Helm.

Getting started with Iceberg takes more than a table format. You need a catalog, object storage, identity, an engine and a place to work. Vendors make that part easy, and that is usually where lock-in starts. This platform shows the other route: Apache Polaris, Keycloak, RustFS, PostgreSQL and DuckDB, connected through open interfaces (Iceberg REST, S3, OIDC and MCP). You can replace one block without touching the others.

Teams create, own and share their databases. People, SQL queries, notebooks and AI agents all sign in through Keycloak and work with the same grants.

## Install

Install Docker with Compose v2 (Docker Desktop on macOS and Windows), then run:

```bash
# Linux / macOS
curl -fsSL https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.sh | sh
```

```powershell
# Windows PowerShell
irm https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.ps1 | iex
```

The installer creates `~/iceberg-data-platform`, generates `.env`, pulls the images and starts the platform. Continue with the [installation guide](install.md) and the [first steps](first-steps.md).

On a Kubernetes cluster, install the Helm chart instead: see [Install on Kubernetes](install-kubernetes.md).

## Use it as

- **A reference architecture.** See how catalog, storage, identity and engines fit together with team ownership, data sharing and AI agents on one identity. Every choice and boundary is documented, so you can reuse what fits your own platform.
- **A classroom.** Install it on Kubernetes and let the demo-company skill set up a fictional company for up to 48 participants, with one account each and a sign-in slip to hand out. See [run a class](run-a-class.md).
- **A personal lab.** Learn Iceberg hands-on: create tables in the SQL workbench or the [Notebooks extension](notebooks.md), follow a query from the catalog to the Parquet files, and try snapshots, branches and Iceberg v3 with no cloud account or trial clock.

[![Iceberg Data Platform](portal.png)](https://www.youtube.com/watch?v=T8D3tp1hWQk "Apache Iceberg Data Platform - An open source lakehouse you actually own")

More videos are in the [YouTube playlist](https://www.youtube.com/playlist?list=PLZGAfmMjv2lQ): an end-to-end demo from install to Conversational BI, Apache Iceberg explained from Parquet file to catalog, and short demos of semantic models and Conversational BI. The end-to-end demo and the explainer are also in Dutch.

## What it does

- **[Administration portal](admin-guide.md):** manage teams, users with a role per team, databases and data shares, and browse every Polaris catalog.
- **[User portal](user-portal.md):** sign in with Keycloak, pick a team and environment, and manage databases, browse catalogs, run SQL and share data. The core portal needs no Docker socket.
- **Catalog details:** table schemas, snapshots, branches and tags, partitioning, view SQL and a 100-row preview, plus [semantic models](semantic-models.md) with a diagram of their datasets and relationships, all with your own permissions.
- **[SQL workbench](user-portal.md#sql-workbench)** lets you [build a visual query](user-portal.md#build-a-visual-query) or write DuckDB SQL against your team's databases and received shares. Profile columns, find duplicate keys, compare runs, save queries for your team and export CSV or Parquet. The isolated `sql-worker` runs each query with your own Keycloak identity and Polaris grants.
- **[Data shares](data-shares.md):** share selected tables, views and semantic models with another team or with an external party, who gets a credential and a DuckDB script, or list them in a data catalog, metadata only.
- **[MCP servers](ai-agents.md):** AI agents such as Claude Code sign in through Keycloak to explore data and semantic models, run read or write SQL, manage databases and data shares, or administer the platform.
- **[Extensions](extensions.md):** add [Notebooks (marimo)](notebooks.md) with eleven example notebooks running as the signed-in user through scoped Bridge `user-tokens`, Conversational BI, dbt pipelines, Ingestion (dlt), Replication (OLake, beta), Maintenance (beta), Evaluations, Machine Learning, and OpenMetadata. Each is released on its own.

This is an **educational development platform**, not an audited production service. Read [the security model](security.md) before deploying it elsewhere.

The [presentation](https://sanderdw.github.io/iceberg-data-platform/presentation/) walks through Apache Iceberg, the platform and a demo from raw data to answers.

Questions? Start with the [FAQ](faq.md).
