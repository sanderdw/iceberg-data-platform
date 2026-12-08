# Working with the Iceberg Data Platform

<!-- installation -->
This folder holds an installed Iceberg Data Platform: Apache Iceberg tables in Apache Polaris, sign-in through Keycloak, a user portal and an administration portal.
<!-- /installation -->
<!-- workspace -->
This folder is a workspace for the Iceberg Data Platform at {{PORTAL}}: Apache Iceberg tables in Apache Polaris, sign-in through Keycloak and a user portal. `iceberg_connect.py init` set it up. `uv run iceberg_connect.py update` brings its skills, this file and the agents' MCP settings in line with the platform again, for example after an extension was added.
<!-- /workspace -->

This file tells coding agents (and new people) how to read and write data as a user, how to use the platform's MCP servers and how to describe tables with a semantic model.

Everything you do runs **as a signed-in person**, with that person's team roles: Reader reads, Writer also creates and changes tables, views and semantic models, Admin also manages the team's databases and shares. There is no shared service account.

## Words used here

| Term | Meaning |
|---|---|
| team | Group of people with one role each; owns databases |
| database | One Iceberg catalog (Polaris warehouse) with its own bucket. Its id `db-…` is what every tool takes; display names repeat across environments |
| environment | development, acceptance or production |
| namespace | Folder of tables inside a database, written as a list of parts: `["sales"]`, `["sales", "eu"]` |
| semantic model | Apache Ossie 0.3.0.dev0 document stored in a namespace: what the tables mean, their joins and agreed metrics |

## Ground rules for agents

- **Address databases by id** (`db-…`), never by display name. `list_databases` (MCP) or the portal's **Catalog** shows the ids.
- **Never print, log or store tokens or passwords.** Let `iceberg_connect.py` handle sign-in. Only the person can sign in: when a tool says you are not signed in, ask them to run `uv run iceberg_connect.py login` and approve the code in their browser.
- **Ask before destructive or shared changes:** deleting or renaming databases, replacing tables or semantic models, creating or changing data shares. Deleting a database destroys its tables, files and shares at once, also in production.
- **Read first, write second.** Look at the schema (`describe_table`) and a few rows (`preview_rows`) before writing.
- **Prefer development.** Try new loads and models in a development database before production.
- Use `uv` for Python: `uv run` runs a script with its inline dependencies.

## 1. Read and write data with `iceberg_connect.py`

`iceberg_connect.py` connects your own Python, DuckDB CLI or DBeaver to the platform as yourself.
<!-- installation -->
The copy in this folder points at a local installation; the user portal serves a copy with this installation's addresses filled in (**Catalog › Connect from your computer**).
<!-- /installation -->
<!-- workspace -->
The copy in this folder points at {{PORTAL}}.
<!-- /workspace -->

```bash
uv run iceberg_connect.py login                  # once: approve the code in a browser (the person does this)
uv run iceberg_connect.py shell db-…             # DuckDB CLI with the database attached as `lakehouse`, read-only
uv run iceberg_connect.py shell db-… --write     # the same, writable with your own permissions
uv run iceberg_connect.py duckdb db-…            # SQL that attaches it, for DBeaver bootstrap queries
uv run iceberg_connect.py logout                 # revoke the sign-in
```

The sign-in is stored in `~/.config/iceberg-platform` with owner-only permissions and lasts until logout or expiry. DuckDB keeps the token it started with for one hour; connect again after that.

From Python, next to `iceberg_connect.py` (run with `uv run --with pyiceberg[pyarrow] --with duckdb your_script.py`, or give the script inline dependencies):

```python
from iceberg_connect import catalog, duckdb_connection

# DuckDB: SQL over the database, attached as `lakehouse`. Nested namespaces are one dotted schema name.
con = duckdb_connection("db-…")                       # write=True to write
con.sql('SELECT count(*) FROM lakehouse."sales"."orders"').show()

# PyIceberg: tables, schemas, snapshots and appends. It renews its token by itself.
cat = catalog("db-…")
cat.create_namespace_if_not_exists("sales")
table = cat.load_table(("sales", "orders"))
table.append(arrow_table)                             # a pyarrow.Table matching the table schema
```

### Loading data from somewhere else

The MCP tools cannot upload files or fetch URLs, and dbt runs (dbt extension) have no internet. With the Ingestion (dlt) extension installed, a team administrator can set up a scheduled load from a REST API, a PostgreSQL or MySQL table, or CSV, JSONL or Parquet files through its MCP server (see the table below). To keep an operational PostgreSQL database in step, with its updates and deletes, use the Replication (OLake) extension instead. Otherwise, to copy data in from another database, files or a web API, write a small `uv` script that reads the source in batches and appends each batch with PyIceberg (or `INSERT INTO` through a writable DuckDB connection):

- Land outside data as-is in a raw namespace (such as `cbs_raw`) and transform it from there, with dbt or SQL. With dbt, keep the loader in the project under `scripts/` so the whole chain is code.

- Create the namespace and table with an explicit schema first (`create_table_if_not_exists`), with lower-case column names.
- Clean while copying: trim `char(n)` padding, convert time zones to UTC (`timestamptz`), map sentinel values when the owner agrees.
- Read in batches of about 100,000 to 250,000 rows with a server-side cursor; every append is one Iceberg snapshot.
- Appends are not idempotent: running the same copy twice duplicates rows. Use `table.overwrite(data)` for a full reload, or filter on a timestamp for incremental loads.
- pyarrow's `pa.Table.from_pylist(rows)` takes its columns from the first row: when rows have different keys (JSON from an API), pass the union of keys or an explicit schema.
- Keep source credentials in environment variables, never in the script or the table.
- Verify afterwards: compare row counts and spot-check rows with `describe_table` and `preview_rows`.

## 2. Use the MCP servers

Both portals serve a Model Context Protocol endpoint at `/mcp`, and so does each installed extension. On the first tool call the agent opens Keycloak in the browser and the person signs in with their own account.

| Server | Address | For | Main tools |
|---|---|---|---|
| `iceberg-user` | `http://localhost:3002/mcp` | everyone | `list_databases`, `list_namespaces`, `list_tables`, `describe_table`, `describe_view`, `preview_rows` (up to 100 rows), `list_semantic_models`, `describe_semantic_model`, `query_semantic_model`, `list_dimension_values`, `run_sql_read`, `list_saved_queries`, `get_saved_query`, `list_shares`, `list_received_shares`, `list_share_teams`; writers also `run_sql_write`, `save_query`, `delete_saved_query`, `publish_semantic_model`, `delete_semantic_model`; team admins also `create_database`, `rename_database`, `delete_database`, `create_share`, `update_share`, `rotate_share_credential`, `delete_share` |
| `iceberg-admin` | `http://localhost:3000/mcp` | platform administrators | teams, users, databases and shares across the platform (`get_overview`, `create_team`, `create_user`, `create_database`, …) |
| `iceberg-notebooks` | `http://localhost:3016/mcp` | with the Notebooks (marimo) extension installed (client id `iceberg-notebooks-mcp`) | interactive Python notebooks running as the signed-in user via scoped Bridge `user-tokens`: `list_examples`, `list_notebooks`, `start_notebook`, `stop_notebook`, `list_notebook_files`, `create_notebook_file`, `copy_example_notebook`; team admins also `enable_environment`, `disable_environment` |
| `iceberg-conversationalbi` | `http://localhost:3007/mcp` | with Conversational BI installed (client id `iceberg-conversationalbi-mcp`) | governed questions over semantic models: `list_semantic_models`, `describe_semantic_model`, `query_semantic_model`, `get_result`; team admins also `enable_environment` |
| `iceberg-dbt` | `http://localhost:3004/mcp` | with the dbt extension installed (client id `iceberg-dbt-mcp`) | dbt pipelines of the person's teams: `create_project`, `create_branch`, `write_files`, `compile_project`, `run_project`, `get_pipeline_graph`, `create_schedule`, …; follow the `dbt-platform` skill. People who prefer a terminal use `iceberg_dbt.py` from the dbt viewer: dbt's commands, run on the platform |
| `iceberg-ingestion` | `http://localhost:3008/mcp` | with the Ingestion (dlt) extension installed (client id `iceberg-ingestion-mcp`) | declarative dlt pipelines that load REST APIs, SQL tables and files into the person's team databases: `list_templates`, `validate_pipeline`, `create_pipeline`, `set_pipeline_secrets` (write-only), `run_pipeline`, `get_run`, `set_schedule`, …; team admins create pipelines and set secrets, writers run them |
| `iceberg-replication` | `http://localhost:3014/mcp` | with the Replication (OLake) extension (beta) installed (client id `iceberg-replication-mcp`) | keeps operational PostgreSQL databases in step with the person's team databases through change data capture: `list_templates`, `create_replication`, `set_replication_secrets` (write-only), `check_source`, `update_replication` (tables), `run_replication`, `get_run`, `set_schedule`, …; follow the `replication` skill. Current rows are `_op_type <> 'd'` |
| `iceberg-maintenance` | `http://localhost:3013/mcp` | with the Maintenance extension (beta) installed (client id `iceberg-maintenance-mcp`) | table health and Iceberg maintenance per database: `list_table_health` (`attention=true` for tables with small files, old snapshots or delete files), `get_table_health`, `get_policy`, `update_policy`, `set_schedule`, `inspect_database` (`inspect` or `dry-run`), `run_maintenance` (maintains; destructive), `get_run`, `get_run_logs`, `cancel_run`, …; team admins enable environments and set policies and schedules |
| `iceberg-evaluations` | `http://localhost:3012/mcp` | with the Evaluations extension installed (client id `iceberg-evaluations-mcp`) | question sets with known answers for Conversational BI, scored runs and comparisons: `list_agent_models`, `create_question_set`, `update_question_set`, `import_questions`, `run_evaluation`, `get_run`, `compare_runs`, `compare_llm_models`, `update_live_evaluation`, `list_reviews`, `promote_review`, …; writers edit and run in development, team admins schedule and switch on live evaluation |
| `iceberg-ml` | `http://localhost:3015/mcp` | with the Machine Learning extension installed (client id `iceberg-ml-mcp`) | a model from a question on a team's table: `list_source_tables`, `profile_table`, `get_profile`, `create_plan`, `validate_plan`, `update_plan`, `train_plan`, `get_run`, `list_models`, `get_model`, `set_threshold`, `score_table`, `promote_plan`, …; follow the `machine-learning` skill: it trains only after the person approves the plan and cites the extension's findings for every figure; team admins enable environments |

<!-- installation -->
On a Kubernetes installation the addresses are HTTPS hosts instead: `https://users.<domain>/mcp`, `https://admin.<domain>/mcp`, and `https://<host>.<domain>/mcp` for each extension (`notebooks`, `dbt`, `ingest`, `replicate`, `maintain`, `cbi`, `eval`, `ml` by default). Ask the person for the domain, or read it from `kubectl get ingress -A`.

Register a server in your agent (replace `iceberg-user` and the address for another server; extensions use their own client id from the table):

- **Claude Code:** `claude mcp add --transport http --client-id iceberg-user-mcp iceberg-user http://localhost:3002/mcp`
- **Codex:** in `~/.codex/config.toml` add `[mcp_servers.iceberg-user]` with `url` and `scopes = ["openid", "profile", "offline_access"]`, and `[mcp_servers.iceberg-user.oauth]` with `client_id = "iceberg-user-mcp"`; then `codex mcp login iceberg-user`
- **GitHub Copilot in VS Code:** `.vscode/mcp.json`: `{"servers": {"iceberg-user": {"type": "http", "url": "http://localhost:3002/mcp", "oauth": {"clientId": "iceberg-user-mcp"}}}}`
- **GitHub Copilot CLI and other agents:** see the table in step 1 of `.agents/skills/semantic-model/SKILL.md`.
<!-- /installation -->
<!-- workspace -->
`iceberg_connect.py init` registered the servers in the table for the agents it set up: Claude Code (`.mcp.json`), Codex (`.codex/config.toml`), GitHub Copilot in VS Code (`.vscode/mcp.json`), the GitHub Copilot CLI (`.github/mcp.json`), OpenCode (`opencode.json`) and Google Antigravity (`.agents/mcp_config.json`). The person signs in on the first tool call; Codex needs `codex mcp login <server>` first and OpenCode `opencode mcp auth <server>`. Claude Code asks once to approve the servers in `.mcp.json`.
<!-- /workspace -->

Notes:
- All MCP tools run with the person's own grants. For governed business questions where a semantic model exists, always prefer `query_semantic_model`; for ad-hoc exploration or creating tables/views, use `run_sql_read` and `run_sql_write` (running in the isolated `sql-worker`), or `iceberg_connect.py` for local bulk loads.
- `publish_semantic_model` stores a model (Writer role): `model` is its name and `definition` the Ossie 0.3.0.dev0 document, with the model at its root. To replace one, pass the `entityVersion` that `describe_semantic_model` returned as `entity_version`. Build and check models with the semantic-model skill below first.
- Keycloak accepts the sign-in callback on any `localhost` port, so agents need no fixed port.
- An MCP server that "failed to connect" with `ENOTFOUND` usually points at an address that no longer exists, such as an ended quick-share tunnel. Register it again with the current address.

## 3. Semantic models

A semantic model makes tables answerable: it states the grain, the joins, the agreed metrics with their SQL and the rules an AI must follow. For a business question, read the models of the namespace first (`list_semantic_models`, `describe_semantic_model`, which summarises by default: narrow a large model with `search` or `dataset`, and pass `detail="full"` for every description). Look up the exact value to filter on with `list_dimension_values`, such as `Utrecht (PV)`. Then **answer with `query_semantic_model`**: name the metrics, the dimensions to split by (a time dimension can take a `day`, `week`, `month`, `quarter` or `year` grain; `via` picks the relationship when a dataset can be reached in several ways) and filters, for example:

```json
{"database": "db-…", "namespace": ["sales"], "model": "orders", "metrics": ["revenue"],
 "dimensions": [{"field": "PURCHASE.order_date", "grain": "day"}],
 "filters": [{"field": "PURCHASE.status", "op": "!=", "value": "cancelled"},
             {"field": "PURCHASE.order_date", "op": ">=", "value": "2026-09-24"}]}
```

It compiles the model's own SQL and joins, reads with the person's permissions and returns the rows with the metric definitions and the SQL it ran. Write your own SQL only when no model covers the question, and never redefine a metric the model has. All dates are UTC.

To create or improve one, use the skill in `.agents/skills/semantic-model`. It interviews the person about the questions the model must answer, profiles the data, drafts the model, checks every question and metric against the real tables, and publishes to Polaris only after approval. Its helper works on its own too:

```bash
SM="uv run .agents/skills/semantic-model/scripts/semantic_model.py"
$SM profile db-… sales orders customers                  # column statistics to prepare the interview
$SM draft   db-… sales orders customers --name orders > semantic-models/sales/orders.json
$SM check   db-… sales semantic-models/sales/orders.json --questions semantic-models/sales/orders.questions.sql
$SM publish db-… sales semantic-models/sales/orders.json --name orders --questions semantic-models/sales/orders.questions.sql
$SM show    db-… sales orders                             # the stored model, to edit and publish again
```

The portal shows models under **Catalog** (with a **Diagram** of the joins), data shares can include them, and Conversational BI answers from them.

## 4. Skills in this folder

| Skill in `.agents/skills` | Use it to |
|---|---|
| `semantic-model` | create or improve a semantic model, with an interview and quality checks |
| `notebooks` | launch marimo notebooks, copy worked examples or create team notebooks (needs the Notebooks extension and its MCP server) |
| `dbt-platform` | build, test and schedule dbt pipelines on your tables (needs the dbt extension and its MCP server) |
| `ingestion` | load data from an API, a database or files into your tables (needs the Ingestion extension and its MCP server) |
| `replication` | keep an operational PostgreSQL database in step with your tables through change data capture, and fix a failing replication run (needs the Replication extension and its MCP server) |
| `maintenance` | find tables that need maintenance and expire snapshots, compact files and remove orphan files, once or on a schedule (needs the Maintenance extension and its MCP server) |
| `agent-evaluations` | check how well the agent answers your team's questions, compare LLMs and review real conversations (needs the Evaluations extension and its MCP server) |
| `machine-learning` | find out whether a table can predict something, then plan, train, explain and score a model with an interview first (needs the Machine Learning extension and its MCP server) |
| `demo-company` | fill the platform with a fictional company and accounts for a class (needs the admin MCP server) |
| `quick-share` | make the portals of a Compose installation reachable from anywhere for a temporary session, and undo that |
| `kubernetes-install` | install, upgrade or remove the platform on a Kubernetes cluster with its Helm charts |

Claude Code reads skills from `.claude/skills`; the pointers there lead to `.agents/skills`. See [agent skills](https://sanderdw.github.io/iceberg-data-platform/agent-skills/) in the documentation.

## 5. When something fails

| Message | Cause and fix |
|---|---|
| "You are not signed in" / "sign-in has expired" | The person runs `uv run iceberg_connect.py login` |
| "Could not reach …" | The platform is stopped, or `iceberg_connect.py` points at an old address: download it again from the portal |
| 403 / "Your role may not do this" | The person lacks the Writer (or Admin) role in the database's team |
| "Query slots are busy" / "Preview slots are busy" | Every query slot stayed taken for 15 seconds: ask fewer questions at once and retry, or an administrator raises `USER_QUERY_SLOTS` in `.env` (`users.queries.slots` on Kubernetes) |
| 406 on semantic models | Semantic models are switched off; an administrator sets `POLARIS_SEMANTIC_MODELS=true` in `.env` (`polaris.semanticModels=true` on Kubernetes) |
| DuckDB write fails with "Metadata-log exists but none of the entries were valid" | Clock skew; `iceberg_connect.py` already turns the lookup off, so connect through it and keep the host clock in sync |
