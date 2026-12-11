# Frequently asked questions

Short answers, each with a link to the page that has the details.

## About the platform

### Can I run it in production?

No. This is an educational local development platform. It has not had an independent security audit, only the latest release receives fixes, each portal runs as one replica, and with Compose the monitoring collector and the extension launchers mount the Docker socket. The [Kubernetes chart](install-kubernetes.md) replaces that socket with narrow namespace rights and adds HTTPS, but the rest still applies. Reuse the architecture and the choices behind it, not the installation itself. See the [security model](security.md) and [deploying beyond localhost](security.md#deploying-beyond-localhost).

## Install and run

### What do I need?

Docker with Compose v2 (Docker Desktop on macOS and Windows) and at least 4 GiB of Docker memory, on AMD64 or ARM64. You don't need Python, Node.js or a source checkout. See [installation](install.md). On a Kubernetes cluster you need Helm, an ingress controller and cert-manager instead; see [Install on Kubernetes](install-kubernetes.md).

### Where is the first password?

The installer prints it at the end. It is also `PLATFORM_ADMIN_PASSWORD` in `.env` in the installation directory. On Kubernetes, read it from the Secret `iceberg-platform`; see [addresses and sign-in](install-kubernetes.md#addresses-and-sign-in). Sign in to the administration portal as `platform-admin` and choose a new password. See [first steps](first-steps.md).

### How should I get started?

Install only the core platform and follow the [first steps](first-steps.md). You can add extensions later.

### How do I update?

Run the installer again. It keeps `.env` and the data volumes. Save your notebook work and read the release notes first. See [update or restart](install.md#update-or-restart). On Kubernetes, run `helm upgrade`; see [update](install-kubernetes.md#update).

### How do I start completely fresh?

Stop every Compose project with `docker compose down --volumes`, then remove any team notebook volumes (`iceberg-notebooks-work-*`, if the Notebooks extension is installed), which `down` never removes. This deletes all data and can't be undone. See [stop and preserve data](install.md#stop-and-preserve-data). On Kubernetes, `helm uninstall` keeps the data; delete the namespaces to remove it (see [uninstall](install-kubernetes.md#uninstall)).

### The installation stops with "port is already allocated".

Another program already uses one of the platform's ports. The message names the port. To see which program has it:

- Linux: `sudo ss -ltnp 'sport = :3000'`
- macOS: `lsof -nP -iTCP:3000 -sTCP:LISTEN`
- Windows PowerShell: `Get-Process -Id (Get-NetTCPConnection -LocalPort 3000 -State Listen).OwningProcess`
- Another container: `docker ps --filter publish=3000`

Stop that program, or give the platform another port in `.env` in the installation directory:

| Port | Used by | Variable in `.env` |
|---|---|---|
| 3000 | Administration portal | `PORT` |
| 3002 | User portal | `USER_PORT` |
| 8080 | Keycloak | `KEYCLOAK_PORT` |
| 5050 | pgAdmin (optional) | `PGADMIN_PORT` |
| 3005 | Extension Bridge | `BRIDGE_PORT` (add the line; it is commented out) |

The ports 8181 (Polaris), 9000 and 9001 (RustFS) are fixed. For `PORT`, `USER_PORT` and `KEYCLOAK_PORT`, also change the port in every address in `.env` that uses it, because sign-in only works when they match: for example, with `PORT=3100`, set `PORTAL_ORIGIN=http://localhost:3100`. For `KEYCLOAK_PORT`, that is `KEYCLOAK_ORIGIN`, `OIDC_ISSUER` and `OIDC_INTERNAL_ISSUER`.

Then run the installer again; it keeps `.env`. Keycloak stores the portal addresses only the first time it starts. So on a new installation, run `docker compose down --volumes` in the installation directory before you run the installer again. This deletes all data, so on an installation that already holds data, update the addresses in Keycloak instead (see [Keycloak configuration](develop/keycloak.md#configuration)).

### Can people in my class use one installation from their own laptops?

Yes, on a [Kubernetes installation](install-kubernetes.md): it has stable public HTTPS addresses and no Docker socket. See [run a class](run-a-class.md). The [`quick-share` skill](agent-skills.md) can open a Compose installation through [Cloudflare quick tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/), but that puts your own machine on the internet at a public address without access control, and quick tunnels have [serious limitations](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/#limitations). Keep it for a short demo. [Why Kubernetes and not a laptop](run-a-class.md#why-kubernetes-and-not-a-laptop) explains the risks.

## Accounts and access

### I'm a team Administrator. Why can't I change anything in the administration portal?

Team Administrators have read-only access there: you can look at every page and change nothing. Changing the platform needs the Keycloak role `iceberg-admin/platform-admin`, which no team role grants, including the Administrator role. Manage your own team's databases and data shares in the [user portal](user-portal.md). See the [administration guide](admin-guide.md#read-only-access-for-team-administrators).

### Keycloak signs me in as the wrong account.

Keycloak remembers who signed in last in this browser, for example `platform-admin` from the administration portal. When a portal refuses that account, it names the account and why. Choose **Sign in with another account**: it signs you out of Keycloak in this browser and lets you choose an account. In an extension, use **Sign out** first. See [signing in](extensions.md#signing-in).

### What can Read, Read & write and Administrator do?

A role applies to every database of that team. Read can read data, Read & write can also write tables and semantic models, and Administrator also manages the team's databases and data shares. See [roles and permissions](reference/roles.md).

### A user forgot their password.

A platform administrator uses **Reset password** on the Users page, which issues a new temporary password. That works only for accounts the portal created. Reset a linked account in the Keycloak console (on Kubernetes through a port-forward; see [addresses and sign-in](install-kubernetes.md#addresses-and-sign-in)). See the [administration guide](admin-guide.md#teams-databases-and-users).

### How do tools get access to the table files, and why not request signing?

Polaris vends short-lived storage credentials, limited to one table's location and read-only for readers, and the tool reads the files directly. Remote request signing would check every request at the catalog, but most clients can't use it and Polaris doesn't offer it. See [storage credentials](security.md#storage-credentials).

## Notebooks and your own tools

### A package I installed is gone.

Packages you install with marimo's package installer go to `/tmp/packages` and disappear when the notebook container stops. Add permanent dependencies to the notebook image. See [notebooks](notebooks.md).

### Can two people edit the same notebook?

Teammates share the saved files, but it isn't a collaborative editor. Agree who edits a file. See [notebooks](notebooks.md).

### My DuckDB session stopped working.

DuckDB keeps the token it started with. From your computer, that token lasts one hour: run the `iceberg_connect.py` command again. In a notebook, `connect_duckdb` renews the token and the storage credentials itself for as long as the notebook runs. See [connect from your computer](connect.md) and [notebooks](notebooks.md).

### `iceberg_connect.py` only works on the platform's machine.

With Compose, Keycloak, Polaris and RustFS listen on `127.0.0.1`. (A Kubernetes installation has public addresses; download the helper from its user portal.) Start the [`quick-share` skill](agent-skills.md), then download the helper again from the user portal (**Catalog › Connect from your computer**), so it has the public addresses. See [connect from your computer](connect.md).

### Why are dates and times in UTC?

Sessions run in UTC, so a date cast from a timestamp is the same on every computer. `SET TimeZone = '…'` changes it for one session. See [connect from your computer](connect.md).

## Semantic models and AI agents

### What is a semantic model, and when do I need one?

A semantic model says what the tables in a namespace mean: datasets, fields, relationships and agreed metrics. Polaris stores it next to the tables. Governed queries such as `query_semantic_model` and [Conversational BI](conversational-bi.md) need one, so an agent answers from the agreed metrics instead of writing its own SQL. See [semantic models](semantic-models.md).

### Which AI agents work?

Any MCP client that supports streamable HTTP and OAuth with a public client ID. [AI agents](ai-agents.md) shows Claude Code, Codex, GitHub Copilot in VS Code and the CLI, OpenCode, Google Antigravity and Claude on the web, on `localhost` and over `https`.

### My agent says "Dynamic Client Registration rejected" or "Trusted Hosts".

The agent tried to register itself with Keycloak, and the platform has no dynamic client registration. Give the agent the server's client ID from the [AI agents](ai-agents.md#mcp-servers) table instead, such as `iceberg-user-mcp`, without a secret. An agent that signs in through its vendor's website, such as Google Antigravity, also needs its callback in `MCP_REDIRECT_URIS`; see [troubleshooting](ai-agents.md#troubleshooting).

### Does my data go to an LLM?

The core platform sends nothing to an LLM (or anything else). A coding agent you connect sees what its tools return. Conversational BI sends the conversation, the compiled SQL and at most 20 rows of each result (`BI_LLM_ROWS`) to the LLM provider you configure. To keep data on your own hardware, point `OPENAI_BASE_URL` at a local OpenAI-compatible server. See [what goes to the LLM](conversational-bi.md#what-goes-to-the-llm). Machine Learning sends the conversation and a table's profile, with at most five example values per column (`ML_LLM_EXAMPLES`) and never rows; see its [privacy](machine-learning.md#privacy).

## Extensions

### How do I add an extension later?

Run the installer again and answer yes, or name the extensions in `ICEBERG_EXTENSIONS`. On Kubernetes, register it in the platform chart and install its chart; see [add extensions](install-kubernetes.md#add-extensions). It keeps the extensions you already added, with their data. The installer doesn't add OpenMetadata; it has [its own installer](openmetadata.md#install). See [extensions](extensions.md#install).

### Should I use Ingestion or Replication for a database?

Use [Ingestion (dlt)](ingestion.md) to load a table once or now and then; it sees no deletes. Use [Replication (OLake)](replication.md) to keep an operational database in step, with its updates and deletes, every few minutes. Replication needs logical replication on the source (`wal_level = logical`, a replication slot and a publication).

### Why OLake and not Filament?

Both were tested on the same PostgreSQL tables and Polaris catalog in November 2026. Filament (0.52) keeps PostgreSQL's column types more faithfully than OLake and got every row right whenever a run finished. But it rewrites the whole table on every run with changes: one update of 500,000 rows did not finish in 37 minutes (OLake: 41 seconds), and the stuck run could not be cancelled and blocked every later run. Its change data capture also needs a long-running server with PostgreSQL and NATS, while the launcher needs a command that ends, as OLake is. See the extension's [decisions](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/replication/DECISIONS.md#filament).

### Replication shows rows that were deleted in the source.

A deleted row stays in the table with `_op_type = 'd'`: filter on `_op_type <> 'd'`. If DuckDB still shows a deleted row after that, its table is partitioned and the source table lacks `REPLICA IDENTITY FULL`; the replication's page shows the SQL. See [prepare the source](replication.md#prepare-the-source).

### Replication refuses my database.

Operational databases usually have a private address, which runs reach only inside the networks you list in `REP_ALLOWED_SOURCE_NETWORKS` in `replication/.env` (`runs.allowedSourceNetworks` on Kubernetes). Loopback and link-local addresses are always refused; for a demo against a database on your own computer, set `REP_ALLOW_PRIVATE_SOURCES=true` and use `host.docker.internal`. See [install](replication.md#install).

### Ingestion refuses my local database.

Sources on loopback, private or link-local addresses are refused. For a demo against a database on your own computer, set `ING_ALLOW_PRIVATE_SOURCES=true` in `ingestion/.env` and restart the extension. The run then reaches your computer as `host.docker.internal`. On Kubernetes, install the chart with `runs.allowPrivateSources=true` to reach sources in your own network. See [isolation and limits](ingestion.md#isolation-and-limits).

### Does the dbt extension use Git?

Yes, as its version control on the extension side. Each dbt project is a Git repository the extension keeps itself, so you need no GitHub or other Git server, and no Git on your own computer. Every save is a commit on a branch, team administrators merge to `main`, and every run records the revision it built. `clone`, `pull` and `push` in `iceberg_dbt.py` go through the extension. See [how it works](dbt.md#how-it-works).
