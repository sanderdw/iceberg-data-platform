# Changelog

## 1.0.3 - 2026-12-27

The portals, the SQL workbench and four extensions answer faster, most of all on installations with many data shares, databases or runs. Keycloak and the other dependencies are up to date.

- **Faster user portal with many data shares.** Every signed-in request read the grants of every share on the platform. It now reads only the shares your teams can receive. With 154 shares, opening a workspace went from about 420 to 50 ms. A share between other teams that can't be read no longer fails your request.
- **No more wrong sign-outs.** The check that every signed-in user still has access could sign you out when another process revoked a data share at the same moment. It no longer reads shares, and requests no longer wait while it runs.
- **SQL workbench.**
    - The catalog tree checks your access once per refresh instead of once per namespace.
    - Parquet exports and [Expert mode](user-portal.md#expert-mode)'s storage view of 10,000 rows take about 0.1 seconds instead of 2. The files are the same.
    - Each query loses up to half a second of waiting on its catalog connection.
- **Previews and governed queries** start and end about 0.1 seconds sooner.
- **Administration portal.** Searching and filtering users and databases stays smooth with hundreds of rows. The Infrastructure page samples all containers at once, so its data refreshes every 15 seconds as intended.
- **Containers start sooner.** The platform images include compiled Python code. Health checks use about a third of the CPU they did. Each image is about 12 MB larger.
- **dbt.** The pipeline page no longer gets slower with every run.
- **Maintenance.** The policy list reads the service accounts once, and run lists leave out each table's results. A single run still has them.
- **dbt, Replication and Notebooks** no longer wait about 40 ms on most catalog requests in a run or session.
- **Updated dependencies.** The platform ships Keycloak 26.8.4, which fixes vulnerabilities in sign-in and authorization. The portals and extensions use FastAPI 0.168.5, MCP SDK 2.4.1 and Authlib 1.10.0. Extension updates include dlt 1.34.0 and Pydantic AI 2.84.0. Machine Learning is unchanged.
- **JSON processing in Ingestion and Notebooks.** dlt now uses `meteorjson`, a fork of `orjson` with the fixes for PYSEC-2026-4403 through PYSEC-2026-4406, instead of the `simplejson` fallback.

## 1.0.2 - 2026-12-16

The [SQL workbench](user-portal.md#sql-workbench) now lets you build a query visually, inspect the records behind a summary and check the quality of your results.

- **Visual queries.** Start from a table or view. Choose columns, join a second source, calculate a field, filter rows, group by multiple keys and filter the resulting groups. Preview up to ten rows through each step. **Remove limit** drops the SQL `LIMIT` clause in one click. The portal still caps result size.
- **Saved steps and generated SQL.** Save the steps and SQL together for your team. Reopen the visual query or edit an independent SQL copy. If the source loses a required column, the workbench opens a copy of the saved SQL for review.
- **Result grid.** Resize, reorder, hide and pin columns. Sort by multiple fields, filter from a cell and export the current view as CSV. In a visual worksheet you can also turn a cell value into a condition for the next run.
- **Data quality.** Profile any column, find duplicates across full rows or selected keys, and compare two runs. These tools operate on loaded rows. Use a grouped visual query to check keys across the source.
- **Expert mode.** Inspect snapshots, branches and tags. Explore the row groups, compression and column statistics of a Parquet export, and compare its size with a temporary sorted copy.
- **Review edits.** Writers can draft an `UPDATE` from the catalog preview of a team-owned table. Review the statement and its single-match check before running it.

## 1.0.1 - 2026-12-16

You can now collect feedback from MCP agents, preview ingestions and trace a table back to its source. Tools, pages and documentation use the same [glossary](https://github.com/sanderdw/iceberg-data-platform/blob/main/GLOSSARY.md).

- **MCP feedback from agents.** Enable [local MCP diagnostics](mcp-quality.md) on the user portal to let agents describe their goal with `intent` and call `send_feedback` to report missing information, confusing inputs or workarounds, even when a tool succeeds. Operators can review feedback alongside retries, slow calls and repeated searches in a local report. Collection is off by default. Enable it with `MCP_QUALITY=true` in Compose or `users.mcpQuality=true` in Helm.
- **Ingestion terminology.** Ingestion's definitions are called ingestions, the same way Replication's are replications. "Pipeline" means only the dbt app's graph of a project.
    - The tools are `list_ingestions`, `get_ingestion`, `validate_ingestion`, `create_ingestion`, `update_ingestion`, `delete_ingestion`, `run_ingestion` and `set_secrets(ingestion)`, and REST is `/api/v1/ingestions`.
- **APIs that answer with lists.** Some APIs, such as Open-Meteo's weather, return one list per variable. `"lists_to_rows": true` turns those lists into one row per day, so they load as one table instead of a table per list. A date marker such as `{"type": "date", "days": -1}` lets a history keep growing. The `open-meteo-daily` template shows both.
- **Preview an ingestion before it writes.** `preview_ingestion` and the **Preview** button show the tables, columns and first rows a run would write, without writing them.
- **Run results show what was written.** Each table in a run's results now has its catalog address, its columns, and warnings for definitions that load the wrong shape:
    - a table with only key columns;
    - a column of separate values from an API that answers with lists (use `lists_to_rows`);
    - a column that received no values.
- **Lineage across the platform.**
    - Ingestion and Replication record the source system on the tables they write (`lineage.source`).
    - The user portal's new `get_table_lineage` follows a table's lineage across producers, from the source system through dbt to Machine Learning's predictions, with your own permissions.
    - The catalog shows the source system under **Produced by**.
    - Extension Bridge contract 1.2.0 adds `Producer.sourceSystem` and the live `rowCount`.
- **Row counts leave out deleted rows.** The catalog, `describe_table` and Machine Learning used the snapshot's record total, which still counts rows that a dbt rebuild deleted. They now show the rows the table has.
- **Machine Learning predictions keep their date.** A model tested on its latest rows writes its time column with each prediction, so predictions can be joined back to their day.
- **Renamed tools.**
    - User portal:
        - `run_sql_read`, `run_sql_write` and `save_query` are `query_sql`, `execute_sql` and `create_saved_query`;
        - `publish_semantic_model` takes `expected_version`.
    - dbt:
        - `get_lineage` is `get_node_lineage`, at `/projects/{project}/nodes/{node}/lineage`;
        - `merge_to_main` takes `expected_revision`.
    - Maintenance: `list_databases` is `list_policies`, at `GET /policies`.
    - Machine Learning: `get_profile` takes `profile`.
    - Replication: `set_replication_secrets` is `set_secrets`.
    - Notebooks: a running marimo instance is a **session**, and a notebook is a file.
        - The session tools are `list_sessions`, `start_session` and `stop_session`, at `/api/v1/sessions`.
        - The file tools are `list_notebooks`, `create_notebook` and `copy_example`.
    - Evaluations:
        - a semantic model is `semantic_model`;
        - `list_agent_models` is `get_agent_setup`;
        - `promote_review` is `add_review_to_question_set`;
        - the runs that cost LLM calls are `run_llm_comparison` and `run_semantic_model_uplift`;
        - a review that became a case has the status `added`.
- **API conventions** now say: words come from the glossary, another server's concept keeps its full name, a tool's verb says whether it starts a run, and `expected_revision` and `expected_version` guard against overwriting a change. See [API conventions](develop/api-conventions.md).
- **Smaller images without pip, npm or uv.** The platform's and the extensions' images install their packages at build time only. Notebook sessions keep uv: installing packages from marimo works as before. Base images are pinned by digest, and the user portal's image is about a fifth smaller.
- **Catalogs attach with `URI`.** DuckDB 2.0 deprecates the `ENDPOINT` option on an Iceberg `ATTACH` and warns about it. `iceberg_connect.py`, the Shares page's snippet, notebooks and Machine Learning now use `URI`. Scripts of your own with `ENDPOINT` keep working, with the warning. `ENDPOINT` on an S3 secret is unchanged.
- **Installation help.** [Resolve a port conflict](faq.md#what-if-a-port-is-already-allocated) without resetting your data, or [remove a local installation](install.md#remove-the-platform) including notebook volumes and downloaded images.
- **Updated dependencies.** The portals and extensions use Python 3.14.11 and FastAPI 0.168.1. The platform ships Keycloak 26.8.3 and pgAdmin 9.20. Extension updates include dlt 1.33.0, dbt OSS 2.0.15, OLake 1.2.7, marimo 0.26.1, scikit-learn 1.10.0 and Pydantic AI 2.81.0.
- **JSON processing in Ingestion and Notebooks.** Both extensions use dlt’s `simplejson` fallback while the advisories PYSEC-2026-4403 through PYSEC-2026-4406 remain unresolved.

## 1.0.0 - 2026-12-08

The first stable release: the Extension Bridge contract is 1.0, and the portals, the extensions and their APIs follow one set of conventions and one design system.

- **Set up your computer for coding agents with one command.** `uv run https://users.<domain>/iceberg_connect.py init iceberg` makes a folder with `iceberg_connect.py`, an `AGENTS.md` with your platform's addresses, the agent skills for users, and the MCP servers of the user portal and every installed extension, registered for Claude Code, Codex, GitHub Copilot, OpenCode and Google Antigravity. `uv run iceberg_connect.py update` brings the folder in line with the platform again and keeps files you changed. **Getting started** in the user portal shows the command. The user portal lists the workspace at `/workspace.json`, and each extension serves its own skill at `/workspace/SKILL.md`. See [Set up a workspace](ai-agents.md#set-up-a-workspace).
    - Every agent skill declares `metadata.audience`: `user` for skills that work as a signed-in person, `operator` for `quick-share`, `demo-company` and `kubernetes-install`, which need the installation itself. Workspaces get only the skills for users.
- **SQL workbench in the user portal.** Run DuckDB SQL on your team's databases and received shares under **SQL**, save queries for your team and export results as CSV or Parquet. It starts in **Read-only** mode; Writers choose **Write** to create and change tables and views. AI agents get the same with `run_sql_read`, `run_sql_write` and the saved-query tools. See [SQL workbench](user-portal.md#sql-workbench).
    - Queries run in the `sql-worker` container, on an internal network shared only with Polaris, RustFS and the user portal that calls it: no internet and no other services. `CREATE SECRET` and `DROP SECRET` are refused, and `EXPLAIN` of a write counts as a write.
    - Databases are attached by name. A received share whose name clashes with one of your team's databases is `<name>_shared`, and a share is attached only when the query names it. New databases can't be named `memory`, `system`, `temp` or `main`.
    - A result holds up to 10,000 rows and 8 MB; a larger one is cut and marked truncated. A row limit or timeout above the maximum is lowered to it. The limits are [settings](configuration.md#sql-workbench-limits). Parquet exports keep the column types.
    - Saved queries are stored per team and environment in RustFS and are deleted with the team.
    - A change to your role or memberships applies from the next query.
    - DuckDB can't replace an Iceberg table with `CREATE OR REPLACE TABLE`: drop it, then create it. A table or view created again drops out of its data shares until a team Administrator edits and saves the share. `CREATE OR REPLACE VIEW` also works with unchanged SQL, and a view statement Polaris refuses shows Polaris's own message.
- **Notebooks is an extension.** The marimo notebooks moved out of the user portal into the [Notebooks extension](notebooks.md), at http://localhost:3016 or `https://notebooks.<domain>`. Each notebook still signs in as you, with a Polaris token scoped to one team and environment. Your notebooks keep running while you are signed in, also after you close the tab; **Active sessions** lists them. You run at most three at once (`NOTEBOOKS_MAX_PER_USER`). Restarting the Notebooks gateway stops running notebooks; your files stay. The picker lists your team's own notebooks, newest first; an example is copied into `examples/` when you pick it, and `NOTEBOOK_EXAMPLES=false` hides the examples. Its API has `GET /api/v1/me`, `{notebook}` in paths, and answers a stop with `{"deleted": true, "notebook": "<id>"}`.
- **Machine Learning**, a new extension: from a question such as "which customers will cancel next month?" to a trained model and its predictions in an Iceberg table, for analysts who are new to machine learning. An agent interviews you, investigates one of your team's tables, proposes a plan and, after your approval, trains three candidates in an isolated run, for classification or regression. The extension's code computes every finding; the LLM only cites them. The installer adds it (`ICEBERG_EXTENSIONS=ml`), and on Kubernetes it has its own chart. See [Machine Learning](machine-learning.md).
- **Replication (OLake)**, a new extension (beta), now in the installer (`ICEBERG_EXTENSIONS=replication`): keeps operational PostgreSQL databases in step with a team's Iceberg databases. Each run reads the inserts, updates and deletes since the last one, from the write-ahead log or a cursor column, and writes them as the team's service account. Private sources are reachable only inside `REP_ALLOWED_SOURCE_NETWORKS`. See [Replication](replication.md).
- **Extension Bridge contract 1.0**, the first stable contract. Times are RFC 3339 strings, path parameters are named after their resource, every operation has an `operationId`, deletes answer `{"deleted": true, ...}`, every error has `{error, code}` with one status per code, and the contract is YAML. Discovery names every extension and the user portal's pages for the shared Apps menu, and the contract holds the account menu and the Settings page every extension uses. Extensions declare `bridge-contract = ">=1.0,<2"`. See [Extension Bridge](develop/extension-bridge.md).
- **Extension Bridge 1.1.0** adds personal catalog tokens for interactive extensions: `POST /bridge/v1/teams/{team}/tokens`, which lasts `POLARIS_TOKEN_LIFETIME` like other catalog tokens. Before a team administrator enables the extension, it answers `409 extension_not_enabled`. The user portal and the Bridge now set the same Polaris secret for a user, so they no longer end each other's tokens, and a token minted while an administrator removes the user is undone. See [Extension Bridge](develop/extension-bridge.md).
- **One set of API and MCP conventions.** The REST APIs and MCP tools of the portals and every extension share casing, lists, deletes with confirmation, error codes, the run contract, schedules and tool annotations. In the administration MCP, `revoke_share` and `revoke_automation_principal` are `delete_share` and `delete_automation_principal`; in the user portal's MCP a semantic model is `model` and its document `definition`. See [API conventions](develop/api-conventions.md).
- **The Iceberg Data Platform Design System** in both portals, every extension and the documentation: Doto page titles, Space Grotesk, a held-back tonal blue for the main action, colour on the value only, and status colours that read in both themes. Live pages update in place and keep your input, focus and scroll position, and every control works with a keyboard and a screen reader. See [design system](develop/design-system.md).
- **One header everywhere.** The portals and the extensions end their header the same way: the **Read-only** pill when you can change nothing there, **Settings** in an extension, **Apps** with the portal's pages and every installed extension, and your name, which opens your teams and roles, **Getting started**, the theme and **Sign out**. Both portals have a compact layout; the administration portal opens on Teams.
- **Read-only administration portal for team administrators.** A team administrator signs in to the administration portal and sees everything, with every change refused. Only platform administrators look up Keycloak accounts.
- **Semantic models follow [Apache Ossie 0.3.0.dev0](https://github.com/apache/ossie/blob/main/core-spec/spec.md)**: one model per document, datasets with their own metrics (`DATASET.metric`), `AGG(DATASET.metric)` in model metrics, keys and relationships that name fields, and `namespace.table` sources. The portal, the extensions, the notebooks and the semantic-model skill follow it. See [semantic models](semantic-models.md).
- **One Keycloak client per MCP server**, named after it: `iceberg-user-mcp`, `iceberg-admin-mcp` and `iceberg-<extension>-mcp`. Each server accepts only its own client's tokens, and Keycloak accepts any loopback callback port. Hosted agents such as Claude on the web sign in through `MCP_REDIRECT_URIS`. [AI agents](ai-agents.md) covers Claude Code, Codex, GitHub Copilot, OpenCode, Google Antigravity and Claude on the web.
- **Stay signed in to extensions.** Extensions sign in with Keycloak's `offline_access`, as Snowflake OAuth does with refresh tokens: you stay signed in for up to 90 days, unless you leave an extension unused for 30 days. Access tokens renew without asking you. `OFFLINE_SESSION_DAYS` (1 to 90) shortens it for extensions, MCP agents and tools on your computer. Signing out of an extension ends its sign-in at Keycloak, and no longer depends on the user portal's sign-out. See [signing in](extensions.md#signing-in).
- **Clear sign-in errors and account switching.** When Keycloak signs in an account a portal refuses, such as a reader opening the administration portal or an account without a platform user, the portal says which account and why, in its own design, with **Sign in with another account**. That signs you out of Keycloak and returns to the portal, so the next sign-in asks for an account instead of reusing the remembered one. An expired sign-in offers to start again. Signing out of a portal or an extension no longer stops at Keycloak's "Do you want to log out?" page.
- **One account-link check everywhere.** The administration portal, the user portal and the Bridge accept a Keycloak account only while it is linked to its platform user: the same subject and issuer, and no setup or revocation in progress. A team administrator whose link isn't active can't open the administration portal.
- Fixed: renaming a team kept its description only when you sent it again; `PATCH /api/teams/{id}` and `update_team` now change only what you send. `describe_table` and `describe_view` return the description and the producing pipeline, and `get_overview` returns an error while the data provider is unavailable, instead of an empty platform.
- Updated dependencies, including PostgreSQL 19, Apache Polaris 1.9.1, Keycloak 26.8.2, RustFS 1.0.7, DuckDB 2.0.1, FastAPI 0.165, Pydantic AI 2.78, marimo 0.26, OpenMetadata 2.1.1 for the local demo and uv 0.13.13.
- The [presentation](https://sanderdw.github.io/iceberg-data-platform/presentation/) shows the SQL workbench, example notebook 09 in the Notebooks extension and setting up a coding agent with one command, with new screenshots and the current component versions.
- Extensions: Conversational BI 0.2.0, dbt 0.2.0, Ingestion (dlt) 0.2.0, Replication (OLake) 0.0.2, Maintenance 0.2.0, Evaluations 0.1.2, Machine Learning 0.0.1, Notebooks 0.1.0 and OpenMetadata 0.1.5.

## 0.9.12 - 2026-11-18

- **Maintenance**, a new extension (beta): table health per database (snapshots, small files with a size histogram, delete files, manifests) and a policy per database that expires old snapshots, compacts small files and applies their deletes, removes dangling delete files, merges manifests and removes orphan files, on a schedule or on demand. Branch and tag heads, each ref's own retention and the table properties `history.expire.*` always win; expired snapshots' files go with orphan cleanup in a later run; dry runs change nothing. Health checks and dry runs use a read-only token. Its runner is a Go binary on Apache iceberg-go. The installer adds it (`ICEBERG_EXTENSIONS=maintenance`), and on Kubernetes it has its own chart. See [Maintenance](maintenance.md).
- The user portal links Maintenance by name.
- Updated dependencies, including FastAPI 0.162.4, boto3 1.44, sqlglot 30.33 and uv 0.13.8.
- Extensions: Conversational BI 0.1.6, dbt 0.1.4, Ingestion (dlt) 0.1.4, Maintenance 0.0.1, OpenMetadata 0.1.4 and Evaluations 0.1.1.

## 0.9.11 - 2026-11-09

- **Evaluations**, a new extension: question sets with known answers for Conversational BI, scored runs, comparisons between runs and LLMs, a measurement of what a semantic model adds, schedules, and a live check of real conversations for teams that opt in. The right answer is a governed query, computed again at every run; most checks are code. Results land as Iceberg tables with a semantic model in the team's own database. See [Evaluations](evaluations.md).
- The Extension Bridge contract is now 0.1.3, with the `team-extensions` capability: one extension serves another for a team only where a team administrator enabled both.
- **Send logs and traces to OpenTelemetry.** Set `OTEL_EXPORTER_OTLP_ENDPOINT` (`otel.endpoint` on Kubernetes) and the portals, the Bridge, the monitor, Polaris and the extensions send their logs and traces to your Collector, Grafana, Elastic, Logfire or any other OTLP backend. One trace follows a request from the portal into Polaris. The Bridge's audit records arrive as events with their fields as attributes. Off by default. See [Send logs and traces to OpenTelemetry](observability.md).
- Updated dependencies, including dlt 1.32 in notebooks.
- Extensions: Conversational BI 0.1.5, dbt 0.1.3, Ingestion (dlt) 0.1.3, OpenMetadata 0.1.3 and Evaluations 0.1.0.

## 0.9.10 - 2026-10-27

- **Example notebook: how Apache Iceberg works.** Notebook 11 builds a table from the Rick and Morty API with DuckDB, shows its snapshots and files, deletes a row and then removes it for good. See [notebooks](notebooks.md).
- **Documentation by purpose:** tutorials, how-to guides, reference and concepts. New are [Run a class](run-a-class.md), [Build a semantic model](build-a-semantic-model.md), [Teams, environments and roles](teams-and-environments.md), [Roles and permissions](reference/roles.md), [Services](reference/services.md) and [Why the MCP tools work this way](mcp-design.md).
- **pgAdmin is optional.** It only shows the Polaris metadata database, so the installer asks whether to add it, or takes `ICEBERG_EXTENSIONS=pgadmin`. See [pgAdmin](admin-guide.md#pgadmin).
- **DuckDB 2.0** in notebooks, table previews, Conversational BI and dbt.
- certifi 2026.10.23 removes the distrusted eMudhra emSign roots from the Python HTTP clients. Keycloak 26.8.1 and RustFS 1.0.4.
- Extensions: Conversational BI 0.1.4, dbt 0.1.2, Ingestion (dlt) 0.1.2 and OpenMetadata 0.1.2.

## 0.9.9 - 2026-10-17

- **Install on Kubernetes.** Run the platform and its extensions on your own Kubernetes cluster with one `helm install` and your domain. Every portal gets its own HTTPS address. You can use your cloud provider's PostgreSQL and the official Apache Polaris chart. The `kubernetes-install` agent skill guides you through it. The Docker installation stays as it is. See [Install on Kubernetes](install-kubernetes.md).
- **Safer by default.** Fixes from two security reviews, in the platform, Conversational BI, dbt and Ingestion:
  - Semantic models can no longer be used to sneak SQL into a query.
  - Keycloak locks an account for a while after 10 wrong passwords.
  - Teams can no longer reach another team's storage.
  - When a database moves to another team, the old team's extensions lose access to it.
  - Ingestion run logs hide secrets better.

  What is still open is listed in the [security review](security-review.md).
- **Notebooks keep running through a short outage.** When Polaris or Keycloak restarts you stay signed in, and notebooks stop only after 90 seconds without them.
- **OpenRouter in Conversational BI.** Set `LLM_MODEL=openrouter:<vendor>/<model>` and `OPENROUTER_API_KEY` to reach any model OpenRouter offers.
- **See who used the Bridge.** Its logs show every automation account created or revoked and every token issued.
- Fixed: filters that combine conditions with `AND` or `OR` on calculated fields give the right answer, MCP accepts semantic models up to 1 MB, and the guides name the correct session cookie and OpenMetadata bot permissions.

## 0.9.2 - 2026-10-14

- **Install OpenMetadata with one command.** The OpenMetadata extension has its own installer: it adds the extension to your installation, registers it, asks for your OpenMetadata address and bot token, and starts it. With `--demo` it also starts a local OpenMetadata to try it out. See [OpenMetadata](openmetadata.md#install).
- **Gemini 4 Argon in Conversational BI.** Set `LLM_MODEL=google:gemini-4-argon`. Long answers from Google models are no longer cut off.

## 0.9.1 - 2026-10-13

- **List a data product in your data catalog.** A data share can now also be **Listed in the data catalog**: its tables, views, columns, descriptions and semantic models are published without data or a credential, so others can find it and ask you for access. Team administrators switch a listing on or off at any time, with a contact for access requests. See [data shares](data-shares.md#what-a-listing-publishes).
- **OpenMetadata**, a new extension, publishes listed shares to [OpenMetadata](https://open-metadata.org/) 2.0: tables and views with their columns, semantic model metrics with their dimensions, lineage, and a data product per share. Semantic models also become glossary terms, and field labels tags. See [OpenMetadata](openmetadata.md).
- **An AI-ready grid forecast with Polars.** Example notebooks 09 and 10 write and read a synthetic medium-voltage load forecast and congestion outlook: Polars generates it lazily, checks it with SQL and writes it with its own Iceberg sink, and the semantic model's metrics run unchanged in Polars and in governed queries. Use `polars_storage_options()` to read or write Iceberg tables with Polars in your own notebooks.
- **Flights example fields say what they mean.** Notebook 06 gives every field of the flights semantic model a description, and a label for the ontology concept it holds, with synonyms and examples where they help. The catalog, AI agents and data catalogs show them.
- The Extension Bridge contract is now 0.1.1, with the `listings` capability. Existing extensions keep working.
- The [presentation](https://sanderdw.github.io/iceberg-data-platform/presentation/) covers all four extensions, data catalog listings with OpenMetadata, and the current component versions.

## 0.9.0 - 2026-10-13

- **dbt pipelines**, the second extension: your AI agent builds, tests and schedules dbt models for your team. Writers work on a branch and build it in development; team administrators merge to `main`, which acceptance and production build. See [dbt pipelines](dbt.md).
- **Follow and edit pipelines in the dbt viewer**: every model's status and tests per environment and branch, live builds, lineage, row previews, file editing and schedules. From your terminal, `iceberg_dbt.py build`, `test` and `show` run on the platform and stream the log back.
- **Ingestion (dlt)**, the third extension: load REST APIs, PostgreSQL, MySQL or MariaDB tables, and CSV, JSONL or Parquet files into your team's databases, on demand or on a schedule. Team administrators set up pipelines and their secrets, which are encrypted and write-only; writers start runs. See [Ingestion (dlt)](ingestion.md).
- **Load data with dlt in a notebook.** Example 08 loads paged API data with your own identity and merges on a key, so a rerun adds no duplicates. Use `dlt_destination()` for your own dlt pipelines.
- **See where a table comes from**: the catalog links a table built by dbt or loaded by Ingestion to its pipeline under **Produced by**. Two more agent skills, `dbt-platform` and `ingestion`, come with the installer.
- **Documentation site** at https://sanderdw.github.io/iceberg-data-platform/, from installation to extensions. The presentation is at [/presentation/](https://sanderdw.github.io/iceberg-data-platform/presentation/).
- Smaller images (the notebook image goes from 3.3 to 2.1 GB) and updated dependencies. Notebooks get Polars 2; see the [Polars 2 upgrade guide](https://docs.pola.rs/releases/upgrade/2/) for your own notebooks.

## 0.8.0

Not released; its changes are part of 0.9.0.

## 0.7.0 - 2026-10-04

- **Extensions.** Separately released extensions add capabilities through the Extension Bridge. Team administrators enable them per team and environment; they never receive secrets or storage keys. See [extensions](extensions.md).
- **Conversational BI**, the first extension: chat with your semantic models, including shared ones, and get charts with the SQL and metric definitions behind them. The installer can add it, with OpenAI, Anthropic, Google Gemini or Amazon Bedrock. See [installation](conversational-bi.md#install).
- **Any AI agent answers from your semantic models.** The MCP tool `query_semantic_model` builds the SQL from the model's agreed metrics and joins, and reads with your own permissions. See [MCP tools](mcp.md).
- **Build semantic models with your coding agent.** The `semantic-model` skill interviews you about the questions the model must answer, tests each one against the real data and publishes after your approval. See [agent skills](agent-skills.md).
- **Where a table comes from:** the catalog shows a table's description and, for tables a pipeline produces, the last run, test outcome and upstream tables.

## 0.6.0 - 2026-09-30

- **Polaris 1.8.0 adds semantic models to the Catalog.** Explore datasets, fields, metrics and relationships alongside your tables, and use the models with AI agents. `describe_semantic_model` can also return the stored definition.
- A semantic model's **Diagram** tab draws its datasets as tables and its relationships as lines between the join columns. Hover a dataset to follow its relationships, or select it to open the table.
- **Data shares can include semantic models.** Selecting a model also selects the tables it reads, and recipients read exactly the shared models, never list or change them. When a share leaves out a table that a shared model reads, the portal and the API name it. Add `includeModelTables=true` to the API call to add those tables instead.
- **AI agents can manage data shares.** New MCP tools list outgoing and received shares, and let team administrators create, edit and revoke shares and replace their secrets. Sharing a semantic model through MCP adds the tables it reads.
- The flight-data notebooks use semantic models stored in the platform: notebook 06 publishes the flights model, and notebook 07 reads it without local model files.
- Notebooks get 2 GB of memory by default (`NOTEBOOK_MEMORY`).
- Fixed: a second write to a table could fail when connecting with DuckDB from your own computer. Download the updated `iceberg_connect.py` helper from the portal.

## 0.5.3 - 2026-09-24

- **Participants get going from a single slip.** The `demo-company` skill now also writes printable sign-in slips, one per participant. Each slip holds the user portal address with a QR code, the username and the one-time password.
- **quick-share now uses two addresses instead of three, and your own tools work through them.**
  - The user portal address also carries the Iceberg catalog and S3 storage, so DuckDB, PyIceberg and DBeaver work on participants' laptops.
  - The administration address carries sign-in.
  - A gateway keeps the Polaris management API, the RustFS console and the Keycloak administration console off the internet.
- `uv run iceberg_connect.py shell db-…` opens the DuckDB CLI with the database attached, on macOS, Linux and Windows. The old `duckdb -init <(…)` only worked in bash.
- The helper checks the catalog before DuckDB starts. It names an address it can't reach and tells the user to download it again from the portal.
- Getting started shows install commands for macOS, Linux and Windows. It also warns when the catalog address only works on the platform's own machine.
- The administration portal points existing databases at the current `S3_ENDPOINT` when it starts. A database created before the platform got a public address now works from outside, so `S3_ENDPOINT` no longer has to be set before databases are created.
- Updated dependencies, including marimo 0.25.0 and uv 0.12.18. Notebooks still ignore a `.env` file in the team workspace, so one member's `.env` never sets variables for the whole team.

## 0.5.2 - 2026-09-24

- New agent skill `quick-share` opens the portals to participants anywhere for a class or demo. Free Cloudflare quick tunnels give public HTTPS addresses with trusted certificates, so nobody imports a certificate. It replaces the `lan-access` skill. See [agent skills](agent-skills.md).
- The installer ends with what to do next.
- Fixed: deleting a database could remove the storage bucket of another database when a catalog admin had changed the catalog's bucket property. The portal now only deletes a bucket that its tags assign to that database, and otherwise stops with nothing deleted.

## 0.5.1 - 2026-09-23

- **Connect from your machine:** use PyIceberg, DuckDB, the DuckDB CLI or DBeaver with your own account instead of a notebook. **Catalog › Connect from your computer** shows the snippets for each database; the `iceberg_connect.py` helper signs you in through the browser.
- **Getting started** pages in both portals show the three ways in: the portal, your own tools or scripts, and an AI agent through MCP.
- MCP works with Codex, GitHub Copilot, Cursor, Gemini CLI and other MCP clients, not only Claude Code.
- **Try it out** works for writes in the administration API documentation at `/docs`.
- The installation folder includes two agent skills: `lan-access` opens the portals to other devices on your network over HTTPS, and `demo-company` sets up a demo company with teams, databases and accounts for a class. See [agent skills](agent-skills.md).
- Fixed: the platform administrator of an existing installation could not sign in to the administration MCP server.
- Fixed: status messages in the administration portal stayed visible on other pages.

## 0.5.0 - 2026-09-22

- Share data with another team, not only with external parties. Recipients use their own accounts and see received shares as read-only databases in Catalog and Notebooks.
- MCP servers for AI agents such as Claude Code. Users browse, describe and preview their data with their own permissions; platform administrators manage teams, databases, users and shares.
- Team administrators create, rename and delete their databases on a new **Databases** page in the user portal.
- Try the workspace API with your own session at `http://localhost:3002/docs`.
- New flight-data example notebooks for reading and writing Iceberg tables with DuckDB.
- Fixed: several open notebooks could exhaust the runtime's thread limit and stop a kernel.
- Upgrade from 0.4.1: no data migration is needed. Update the images and restart; users sign in again.

## 0.4.1 - 2026-09-21

- Notebooks export to HTML and Jupyter; PDF, thumbnail and screenshot exports are removed.
- Clearer validation and error messages for share names, account emails, names and share expiry. Shares can expire at the end of today.

## 0.4.0 - 2026-09-20

- Data shares: a team administrator shares selected tables and views with an external party, with its own credentials, an optional expiry, a new secret on demand and revocation. The recipient can read only the shared objects.
- Platform administrators see and revoke every data share on a new **Data shares** page.
- The user portal has one top menu for **Catalog**, **Notebooks** and **Data shares**.
- Both portals keep your place in the URL across reloads and Back/Forward, and lists refresh on their own.
- Sessions stay signed in for up to eight hours; notebooks get renewed tokens automatically.
- Breaking: a database with data shares can't move to another team until its shares are revoked.
- Upgrade: sharing outside this machine needs your own TLS proxy in front of Polaris and RustFS; see `SECURITY.md`.

## 0.3.1 - 2026-09-19

- Open notebooks are listed with their CPU and memory on the **Infrastructure** page.

## 0.3.0 - 2026-09-19

- Sign in to both portals, Polaris and notebooks with Keycloak. Administrators create, link, reset and revoke accounts from the portal.
- A user can have a different role in each team, managed in one **Edit access** dialog.
- Example notebooks for Iceberg v3 tables with DuckDB; table previews support v3 types such as `variant` and `geometry`.
- Install a specific version, or test a branch preview, with a one-command installer.
- Breaking: no upgrade from a password-based 0.2 installation; start from a fresh installation. The users API takes `memberships: [{team, role}]` instead of a single role.

## 0.2.1 - 2026-09-16

- One-command installers for Linux, macOS and Windows. Rerunning one keeps your credentials and data.

## 0.2.0 - 2026-09-15

Initial public release:

- Administration portal for teams, users with a role per team, and databases that can be moved and deleted, plus a catalog explorer.
- User portal with team selection, catalog browsing and persistent marimo notebooks, shared per team and environment.
- Development, Acceptance and Production environments per team.
- Container images for AMD64 and ARM64 and a Docker-only installation bundle.
