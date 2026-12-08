# First steps

In this tutorial you take a fresh installation from its first sign-in to an answer about your own data. As the platform administrator you create a team and its first member. Then you work as that member: you create a database for the team, write an Iceberg table in the SQL workbench, find it in the catalog and ask an AI agent about it. It takes about fifteen minutes.

You need a running [Compose installation](install.md). On Kubernetes, use `https://admin.<domain>` and `https://users.<domain>` wherever this page says `http://localhost:3000` and `http://localhost:3002`, and read the one-time password from the platform Secret; see [addresses and sign-in](install-kubernetes.md#addresses-and-sign-in).

## 1. Sign in as the platform administrator

Open the administration portal at http://localhost:3000 and sign in as `platform-admin` with the temporary password. The installer printed it, and it is `PLATFORM_ADMIN_PASSWORD` in `.env` in the installation directory. Keycloak asks for a new password; entering the same one again keeps `.env` as a reference.

You see the portal's overview: no teams, no databases and no users yet.

## 2. Create a team and its first member

1. On **Teams**, create a team named `analytics`.
2. On **Users**, choose **Create Keycloak account**. Enter a username such as `alex`, a first and last name and an email address. Select the team `analytics` with the role **Administrator**.
3. Copy the temporary password. The portal shows it only once.

The Users page now lists `alex` as an Administrator of `analytics`. That is all the platform administrator does: from here the team creates its own databases and manages its data shares. Teammates who only analyze data get **Read & write** or **Read** instead.

## 3. Sign in as the team member

Sign out of the administration portal first. Otherwise Keycloak signs you in to the user portal as `platform-admin`, which has no access there; the portal then offers **Sign in with another account**.

Open the user portal at http://localhost:3002 and sign in as `alex` with the temporary password, then choose a new one. Check that **Team** is `analytics` and **Environment** is Development.

**Team overview** shows Alex as the team's only member. The team has no databases yet.

## 4. Create a database

1. Open **Databases** and choose **Create database**.
2. Name it `sandbox` and create it.

The database is created for the active team and environment: `analytics`, in Development. It is an Iceberg catalog with its own storage bucket, and every member of `analytics` gets access with their role in the team.

## 5. Create a table in the SQL workbench

1. Open **SQL**. The workbench opens with your team's databases and received shares attached through DuckDB.
2. The workbench starts in **Read-only** mode. Choose **Write** next to the row limit.
3. Run this query to create a namespace and write an Iceberg table into `sandbox`:

```sql
CREATE SCHEMA IF NOT EXISTS sandbox.synthetic;

DROP TABLE IF EXISTS sandbox.synthetic.neighborhood_electricity;

CREATE TABLE sandbox.synthetic.neighborhood_electricity AS
SELECT
    'substation-' || i AS substation,
    TIMESTAMP '2026-01-01 00:00:00' + INTERVAL (i) HOUR AS reading_at,
    round(120.0 + (i % 7) * 14.5, 1) AS load_kw
FROM range(1, 25) t(i);

SELECT * FROM sandbox.synthetic.neighborhood_electricity ORDER BY reading_at LIMIT 10;
```

The query ran in an isolated `sql-worker` container signed in as Alex. It could write because you chose **Write** and Alex's role in the team that owns `sandbox` includes writing. DuckDB can't replace an Iceberg table with `CREATE OR REPLACE TABLE`, so the query drops the table first; that also lets you run it again. Once you share a table, though, dropping and creating it again removes it from the share until you edit and save the share; see [data shares](data-shares.md). You can save the query to your team's shared library in RustFS with **Save**.

## 6. Find the table in the catalog

1. Open **Catalog** and select `sandbox`. Refresh the catalog if it doesn't list `synthetic` yet.
2. Open `synthetic` and choose **Details →** next to `neighborhood_electricity`.

You see the table's schema, its first snapshot and its properties. Choose **Load preview** to read up to 100 rows. Everything here runs with Alex's own permissions.

## 7. Ask an AI agent

Register the user portal's MCP server in Claude Code:

```bash
claude mcp add --transport http --client-id iceberg-user-mcp iceberg-user http://localhost:3002/mcp
```

Start Claude Code and ask: "Which tables are in my sandbox database, and what does neighborhood_electricity hold?"

On the first tool call, Claude Code opens Keycloak in your browser. Sign in as `alex`. The agent lists the database, describes the table and previews its rows, with the same permissions Alex has in the portal. [AI agents](ai-agents.md) shows the same setup for Codex, GitHub Copilot and other agents.

## What you did

- As the platform administrator you created a team and made one member its Administrator.
- As that member you created the team's database, wrote an Iceberg table in the SQL workbench, browsed it in the catalog and queried it through an agent. The SQL workbench, the catalog and the agent all used the same Keycloak identity and the same grants.

[Teams, environments and roles](teams-and-environments.md) explains why access works this way.

## Services

Every address, with its sign-in, is listed in the [services reference](reference/services.md).

## Next

- Add the [Notebooks (marimo) extension](notebooks.md) to explore PyIceberg, Polars, Iceberg v3, dlt and eleven worked examples (notebook **06** publishes a data product with its semantic model).
- [Connect your own tools](connect.md), such as Python, the DuckDB CLI or DBeaver.
- [Build a semantic model](build-a-semantic-model.md), so agents answer from agreed metrics.
- [Run a class](run-a-class.md) on a Kubernetes installation.
- Add more [extensions](extensions.md): Conversational BI, dbt pipelines, Ingestion (dlt), Replication (OLake, beta), Maintenance (beta), Evaluations, Machine Learning and OpenMetadata.
- Stuck on something? Check the [FAQ](faq.md).
