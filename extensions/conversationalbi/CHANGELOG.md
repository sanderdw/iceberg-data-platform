# Changelog

## 0.2.2 - 2026-12-27

- Updated FastAPI to 0.168.5, the MCP SDK to 2.4.1, Pydantic AI to 2.84.0 and the AG-UI client to 1.0.8.

## 0.2.1 - 2026-12-16

- **Images without pip, npm or uv.** The gateway and runtime images install their packages at build time only.
  Base images are pinned by digest.

## 0.2.0 - 2026-12-08

The REST API and the MCP tools follow the platform's one set of conventions. Nothing of the old shapes
is kept: update scripts and agent instructions.

- **A conversation stays yours.** Each person keeps their 500 most recent conversation ids; starting many
  conversations no longer pushes out someone else's, which could let another person take it over.
- **The platform sign-in recovers by itself.** When the platform refuses the extension's own token, for example
  after Keycloak's keys change, the extension signs in again once. If that fails too, it answers 503
  `bridge_unavailable`, never a 401 that would sign you out.
- **Signed in from the user portal.** Opened while you are signed in to Keycloak, for example from the
  user portal's Apps menu, the page signs you in without asking; **Sign in** shows only when Keycloak does
  not know you.
- **The chat keeps its room.** The selected model opens in the column left of the chat, with its guide; the
  guide is no longer a third column, and the model's details no longer fill the page heading once the
  conversation starts. **New conversation** (was **Clear**) is at the top of that column.
- **The Iceberg Data Platform Design System.** The chat follows the platform's design system
  (docs/develop/design-system.md): Space Grotesk and sentence case throughout, pill buttons with blue for what you
  can do, your questions as ink bubbles on the right, the owner's questions as chips, notes in grey and errors in a
  red tint. Dates read "5 Jan 2026".
- **Charts and exports.** Charts use the design system's six colours in a fixed order (blue, orange, magenta,
  green, violet, teal) in both themes, and draw again when you switch the theme. One series is blue; from two
  series a chart has a legend. More than six series of a metric that adds up are grouped as Other, in grey. Each
  chart is a card with its unit and source, and **Show the data** opens the table behind it. A CSV keeps negative
  numbers as numbers (they were exported as text). A table the model cannot read is a grey note, not a red error. A card
  names its model as written (grid_capacity, not Grid_capacity), a KPI's decimal point no longer reads as a comma,
  and a query chip reads "By month, per month" without a space before the comma.
- **Light without a flash.** A page opens in the saved theme; a light page no longer shows dark first. Buttons
  in the chat's cards and the guide's questions are 44px high, for touch.
- **A reload keeps the conversation.** The chat reconnects to its thread, and the runtime replays every run of
  it, not only the last 100.
- **MCP client `iceberg-conversationalbi-mcp`.** The Keycloak client for agents is named after the server
  (`iceberg-conversationalbi`), as on the platform; `ext-conversationalbi-mcp` is disabled. Register the
  server again with the new client ID. The extension reads it from `BRIDGE_MCP_CLIENT_ID` and no longer
  derives it.
- **Bridge contract 1.0.** Needs the platform 1.0.0 or later (Bridge contract `>=1.0,<2`); it no longer
  starts against a 0.9 platform. A Bridge error keeps its status and code (a 503 or 500 was 502).
- **Apps menu.** Each menu has its own element id, so the page no longer has a fixed `apps-menu` id.
- **Account menu.** The header ends the same way as in the administration and user portals: Settings, Apps and
  your name. Your name opens your teams and roles, **Getting started** (this extension's documentation), the theme
  switch and **Sign out**. Settings says what
  turning it on and off does and who can change it, and looks the same in every extension.
- **Settings.** A **Settings** link in the header opens the page every extension shares. Its first option,
  **Environments**, shows per team whether Conversational BI is on in each environment, by whom, with which
  databases, and Enable and Disable for team administrators, each behind a confirmation. The model
  picker's Enable asks the same confirmation; other members get a link to Settings.
- **Semantic models have the user portal's names.** The tools are `list_semantic_models`,
  `describe_semantic_model` and `query_semantic_model` (were `list_models`, `describe_model` and
  `query`). REST is `GET /semantic-models` and `GET /semantic-models/describe` (were `/models` and
  `/models/describe`); `POST /queries` keeps its path and body. The chat agent's own tools keep their
  names.
- **The list** is `{"semanticModels": [...], "notEnabled": [...]}` (was `models`). An entry names its
  model once, in `model` (`database`, `namespace`, `name`): the separate `name`, `namespace` and
  `database` are gone.
- **A model is `model`**, beside `database` and `namespace`: `describe_semantic_model(database,
  namespace, model)` and `?model=` in REST (was `name`). `get_result` takes `result` (was
  `result_id`). In what the tools return, `model` is that reference too: a description has the
  database's name in `databaseName` (was `database`), and the results of `query_semantic_model` and
  `get_result` have the model's own name in `modelName` (was `model`).
- A semantic model that does not exist is 404 `unknown_model` (was `model_not_readable`, which is now
  only the 403 for a model the team's service account may not read).
- **Environments.** `list_environments` and `GET /teams/{team}/environments` return
  `{"environments": [...]}` (REST returned a bare array). `enable_environment` and
  `disable_environment` return the environment as that list shows it: `{team, environment, enabled,
  enabledBy, databases, sharedDatabases}`, with databases as `{id, name}` (were names). Disabling one
  that is not enabled is 409 `environment_not_enabled` (was 404). The service account's id is no
  longer returned.
- **`whoami`** returns only what this extension shows about you, and now `enabledEnvironments`.
  `sharedDatabases` lists `{id, name, team, ownerTeamName, environment, recipientTeams}`, without what
  each share holds.
- **Times** are RFC 3339 strings in UTC with milliseconds, such as `2026-11-24T09:15:02.123Z`:
  `dataAsOf` (was to the second) and `committedAt` of a result's `snapshots` (was milliseconds since
  1970).
- **Errors.** An unknown path is 404 `not_found`, a wrong method 405 `method_not_allowed` and an
  unexpected error 500 `internal_error`, all as `{"error", "code"}`.
- The OpenAPI contract describes `whoami`, the environments, the list of semantic models, every
  operation of the evaluation API and the error body.
- **Evaluation API** (`/api/v1/evaluation/*`, for the Evaluations extension; both are updated together):
    - An LLM is `llmModel` everywhere: in the request of `ask` (was `model`) and `ask-schema-only` (was
      `llm`), and in the answer (was `model`). `model` is always a semantic model. A field the
      operation does not know is refused with 422 `invalid_request`.
    - `models` returns `semanticModels` (was `models`).
    - `conversations` returns `id, at, team, environment, model, question, answer, toolCalls, queries,
      llmModel, inputTokens, outputTokens, traceId` (were the stored column names). `at` is an RFC 3339
      string, and `since` takes the same string (were seconds since 1970).
    - A conversation no longer holds who asked: the person's id is neither returned nor recorded.
    - An LLM that is not allowed is 422 `unknown_llm_model` (was `unknown_model_choice`), and a
      switched-off control arm is 409 `schema_only_disabled` (was 403).
- Conversations are kept for live evaluation only while a team administrator has it switched on in
  Evaluations (`POST /api/v1/evaluation/recording`); switching it off, or disabling Evaluations for the
  environment, deletes them.
- **Apache Ossie 0.3.0.dev0.** Semantic models are read as [Ossie 0.3.0.dev0](https://github.com/apache/ossie/blob/main/core-spec/spec.md)
  documents, one model at the root; a model in the earlier shape, with a `semantic_model` list, is not read.
  A dataset's `source` is `namespace.table` in the model's database, as Polaris resolves it.
  Metrics, keys and relationships name fields, which compile to their expressions over the table: a join on a
  computed field works, and a metric that reads a column that is not a field is refused. A dataset's own
  metrics are asked for as `DATASET.metric`; a model's metric can build on one with `AGG(DATASET.metric)`, and
  a dataset's metric reads its table's columns as `source.column`. A relationship may end on a unique key.
  Expressions come from a `DUCKDB` dialect, then the portable `sql`, then `ANSI_SQL`, and names compare without
  regard to case. More of Ossie's portable functions are allowed, such as `year`, `left`, `replace` and
  `IS DISTINCT FROM`.

## 0.1.6 - 2026-11-18

- Updated dependencies, including FastAPI 0.162.4, sqlglot 30.33, Vite 8.3.8 and uv 0.13.8.

## 0.1.5 - 2026-11-09

- **Evaluation API** for the Evaluations extension: `/api/v1/evaluation/{models,ask,query,conversations}`
  answer another extension's service account (`BI_AGENT_CALLERS`, default `evaluations`) for a team,
  only where a team administrator enabled both extensions (Bridge capability `team-extensions`,
  platform contract 0.1.3). The agent answers in text with its tool calls, queries and token usage.
  `BI_EVAL_MODELS` lists other LLMs an evaluation may compare.
- **Control arm for evaluations**, off by default (`BI_EVAL_SCHEMA_ONLY`): `/api/v1/evaluation/ask-schema-only` lets the
  same LLM answer with only the table schemas, writing SQL that an allowlist checks. The chat never does this.
- **Conversation record for live evaluation**, only for teams that enabled Evaluations: the question,
  answer, tool calls and token usage of each chat turn, kept `BI_CONVERSATION_RETENTION_DAYS` (30) on
  a new volume (`cbi-state`; on Kubernetes the PVC `cbi-state`, `conversationStorage`).
- **OpenTelemetry.** With `OTEL_EXPORTER_OTLP_ENDPOINT` in `.env` (`otel.endpoint` on Kubernetes) the gateway sends its logs and traces over OTLP/HTTP, as the platform does. Every question is an agent run with its LLM calls (model, tokens, messages) and tool calls, so Logfire and other AI views show what the agent did. Off by default. See [Send logs and traces to OpenTelemetry](https://sanderdw.github.io/iceberg-data-platform/observability/).
- `graphql-scalars` 2.0.1, `@hono/node-server` 2.1.6 and `undici` 6.29.1 in the chat runtime close known security advisories.
- Updated dependencies, including CopilotKit 1.84 and Pydantic AI 2.66.

## 0.1.4 - 2026-10-27

- **Model guide.** **Guide** next to the conversation shows the selected model as its owner wrote
  it: the description and tables, each metric with its definition, unit and synonyms, the dimensions a
  metric can be split by with their join paths, the owner's guidance and the relationships. Picking a
  metric explains which datasets it cannot be split by and why. On narrow screens the guide covers the
  chat.
- **Starter questions.** The empty chat and the guide offer the model owner's example questions
  (`ai_context.examples`), or questions built from the model's metrics and dimensions. They name
  fields as the model spells them, and one click asks them.
- `describe_model` (REST and MCP) also returns the model's example questions, which fields are dates
  or timestamps, and the synonyms of each field and metric.
- DuckDB 2.0, the same version as the platform.
- certifi 2026.10.23 removes the distrusted eMudhra emSign roots from the Python HTTP clients.
- Updated dependencies.

## 0.1.3 - 2026-10-17

- **Runs on Kubernetes.** The chart `deploy/helm/iceberg-conversationalbi` installs Conversational BI
  next to the platform's chart, with the LLM settings in a Secret and the runtime limited to the
  gateway by a NetworkPolicy, as the internal chat network does on Docker.
- **Clear** next to the conversation replaces the header's New chat. After a confirmation it stops a
  running answer and starts over with nothing of the conversation sent to the LLM again, and keeps
  the selected model.
- On a phone the chat fills the visible screen, and the keyboard shrinks it, so the question field
  stays directly above the keyboard instead of ending up between the messages. Picking a model
  scrolls to the chat.
- **OpenRouter as a model provider.** Set `LLM_MODEL=openrouter:<vendor>/<model>`, such as
  `openrouter:anthropic/claude-sonnet-5.5`, and `OPENROUTER_API_KEY`. Setup offers it in its menu, and
  the installers pass the key on.
- KaTeX 0.18.11 in the web app, which fixes a prototype-pollution advisory (GHSA-238p-pmpm-9mq7) in
  the math rendering of chat answers.
- The web app is built and the chat runtime runs on Node.js 26.
- A semantic model's declared field type becomes a cast only when it is a known type, so a shared model
  can no longer add SQL to a governed query through it.
- Filters on derived fields that combine conditions with `AND` or `OR` keep their meaning: the field's
  expression is parenthesised wherever a query uses it.

## 0.1.2 - 2026-10-14

- Pydantic AI 2.56.0, which adds Gemini 4 Argon: set `LLM_MODEL=google:gemini-4-argon`. It also
  lifts the Google timeout to 20 minutes, so long answers are not cut off.

## 0.1.1 - 2026-10-13

- Updated dependencies, including FastAPI 0.143.0, Pydantic AI 2.55.0, the MCP SDK 2.3.0,
  CopilotKit 1.79.0, Python 3.14.8 and uv 0.13.0.
- A smaller gateway image, 0.9 instead of 1.3 GB: uv's download cache no longer ships inside it.
- The README and the skill register the MCP server as `iceberg-conversationalbi`, the name the
  platform's installer and `AGENTS.md` use.

## 0.1.0 - 2026-10-04

- First version of Conversational BI for the Iceberg Data Platform, on Extension Bridge contract 0.1.
- Chat with CopilotKit v2 generative UI: query cards, Chart.js charts, tables and KPIs that load
  their numbers from the query result by id. Each result recommends its chart (line, bars,
  horizontal or stacked bars, KPI or table) from its columns, and shows when its data was last
  committed. Answers are short and in the language of the question.
- A Pydantic AI agent defined in YAML (`analyst.yaml`), served over AG-UI. Choose OpenAI,
  Anthropic, Google Gemini (the default) or Amazon Bedrock with `LLM_MODEL`. Setup asks for the
  model and its key, or takes them from the environment, and stores them in `llm.env`, which only
  the gateway reads. A model that cannot start leaves the chat explaining what is missing, while
  the API and MCP server keep working.
- Governed queries compiled from Apache Ossie semantic models: metrics by dimensions, time grains
  and typed filters, fan-out-safe joins and `via` for ambiguous paths. It reads Ossie's dimension
  markers and datatypes, so derived date and timestamp fields take a time grain, and passes the
  synonyms of the model, its fields and metrics to the agent.
- Your teams' models and models shared with your teams (Bridge capability `shared-data`).
- Read-only: queries run in disposable DuckDB processes with one read token of the team's
  automation principal.
- REST API and MCP server with the same capabilities.
