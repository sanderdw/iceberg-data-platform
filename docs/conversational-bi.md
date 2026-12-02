# Conversational BI

Ask questions about your data in a chat. Answers come from **governed queries** on Apache Ossie [semantic models](semantic-models.md): your teams' own models, and the models that other teams **share with your team** through [data shares](data-shares.md). The model owner decides what a metric means, how datasets join and which fields exist; the agent only picks names. Every answer shows the query it ran, the join path and the metric definitions, and charts load their numbers from the result, never from the LLM.

| | |
| --- | --- |
| Chat | `http://localhost:3007` |
| LLM | Google Gemini, Anthropic, OpenAI or Amazon Bedrock, set with `LLM_MODEL` |
| API | `http://localhost:3007/api/v1` |
| MCP | `http://localhost:3007/mcp` (Keycloak sign-in through the `iceberg-conversationalbi-mcp` client) |

## Install

The installer asks whether to add Conversational BI, then which model to use and its key. At the prompt the key is never echoed and stays out of your shell history. To install without questions, pass the model and its key in the environment:

```bash
curl -fsSL https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.sh | \
  LLM_MODEL=anthropic:claude-sonnet-5-5 ANTHROPIC_API_KEY=sk-ant-... sh
```

```powershell
$env:LLM_MODEL = 'anthropic:claude-sonnet-5-5'; $env:ANTHROPIC_API_KEY = 'sk-ant-...'
irm https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.ps1 | iex
```

`ICEBERG_EXTENSIONS=conversationalbi` adds it without a model, and `ICEBERG_EXTENSIONS=none` skips the question. Allocate 8 GiB of Docker memory with it. Rerunning the installer keeps Conversational BI and `llm.env`. Pass `LLM_MODEL` and its key again to replace them.

A team administrator enables Conversational BI once per environment: under **Settings** › **Environments** (Settings is in the header, and Environments is its first option), through an AI agent (`enable_environment`) or with `POST /api/v1/teams/{team}/environments/{environment}`. Environments shows who enabled each environment, and **Disable** revokes the team's service account there again. The model picker in the chat's sidebar also offers **Enable** for the environments that still need it. Enabling creates the team's read-only service account for that environment, which also reads the data shares the team received there.

On Kubernetes, install its chart next to the platform's; see [Install on Kubernetes](install-kubernetes.md#add-extensions).

## Explore a model

Pick a model in the column left of the conversation. It opens there with its guide, which shows the model as
its owner wrote it:

- **About**: the description, the datasets and their tables, and any table you cannot read.
- **Try asking**: the owner's example questions (`ai_context.examples`), or questions built from the
  metrics and dimensions when there are none. The empty chat offers the same questions. Click one to ask it.
- **Metrics**: each metric with its definition, unit and synonyms. Pick one to see the dimensions it
  can be split by, grouped by dataset with the join path. Time dimensions can be grouped by day, week, month, quarter or year.
  When a dataset can be reached in several ways, such as the departure or the destination airport, each
  way gets its own **Ask** button. Datasets the metric cannot reach are named, because joining them would
  count its rows more than once.
- **Owner guidance** and **how the datasets join**: the instructions the agent follows, and the relationships.

Questions from the guide name metrics and fields exactly as the model spells them, so the agent does not
have to guess. **Hide the guide** folds it; on a phone it starts folded, and asking scrolls to the chat.
**New conversation**, at the top of the column, clears the conversation after a confirmation.

## Connect an AI agent

```bash
claude mcp add --transport http --client-id iceberg-conversationalbi-mcp \
  iceberg-conversationalbi http://localhost:3007/mcp
```

Other agents are set up as for the [user portal](ai-agents.md), with this address and client ID.

### MCP tools

| Tool | What it does |
| --- | --- |
| `whoami` | Your teams with your role in each, their databases, where Conversational BI is enabled, the databases your teams received a share of, and this extension. |
| `list_environments` | Where Conversational BI is enabled for a team, with the databases and received shares of each environment. |
| `enable_environment` | Lets Conversational BI read a team environment, and the shares the team received there, with a read-only service account (team administrators). Returns the environment as `list_environments` shows it. |
| `disable_environment` | Disables it again (team administrators). Questions in that environment stop working. Returns the environment as `list_environments` shows it. |
| `list_semantic_models` | Semantic models you can ask questions of, your own and shared ones, and the environments that still need enabling. |
| `describe_semantic_model` | Datasets, fields, metrics and reachable dimensions of one model, with the owner's instructions. Takes `database`, `namespace` and `model` (the model's name), as the list gives them in each entry's `model`. |
| `query_semantic_model` | Runs a [governed query](#governed-queries) on a model (`database`, `namespace`, `model`): up to 5 metrics split by up to 5 dimensions (`DATASET.field`, optionally with a grain and `via`), 10 filters and a limit of up to 5000 rows. It returns at most 200 rows and a `resultId`. |
| `get_result` | More rows of an earlier result: pass its `resultId` as `result`. Results are kept for 30 minutes. |

The three semantic-model tools have the same names as in the [user portal's MCP server](mcp.md), and name a model the same way: `database`, `namespace` and `model`. Here `list_semantic_models` takes no arguments and lists every model you can ask about, in all your teams' databases and received shares.

### What the tools and the API return

Every tool has a REST operation under `/api/v1`, and returns what that operation returns; the [OpenAPI contract](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/conversationalbi/contracts/conversationalbi-api/v1/openapi.yaml) describes each one. Only `query_semantic_model` and `get_result` differ: they return a sample of at most 200 rows for the agent, and `GET /api/v1/results/{result}` returns every row.

| Tool | REST |
| --- | --- |
| `whoami` | `GET /me` |
| `list_environments` | `GET /teams/{team}/environments` |
| `enable_environment` / `disable_environment` | `POST` / `DELETE /teams/{team}/environments/{environment}` |
| `list_semantic_models` | `GET /semantic-models` |
| `describe_semantic_model` | `GET /semantic-models/describe?database=&namespace=&model=` |
| `query_semantic_model` | `POST /queries` |
| `get_result` | `GET /results/{result}?offset=&limit=` |

- A list is an object with one key: `{"semanticModels": [...], "notEnabled": [...]}` and `{"environments": [...]}`.
- A semantic model is named by its reference, `model`: `{"database": "db-…", "namespace": ["ai_flights"], "name": "flights"}`.
- An environment is `{team, environment, enabled, enabledBy, databases, sharedDatabases}`, with each database as `{id, name}`. Disabling one that is not enabled is refused with 409 `environment_not_enabled`.
- Times are RFC 3339 strings in UTC, such as `2026-11-24T09:15:02.123Z`, or `null`.
- An error is `{"error": "<text>", "code": "<code>"}`, sometimes with `detail`; a tool reports it as `<text> [<code>]`. REST fields are camelCase and tool parameters snake_case; a governed query is the same document in both, including `order_by`.

## Change the model

The model and key are in `conversationalbi/llm.env` in the installation directory, readable only by you and given only to the chat's gateway container. `LLM_MODEL` is a [Pydantic AI model string](https://pydantic.dev/docs/ai/models/overview); its provider needs:

| Provider | `LLM_MODEL` | Variables |
| --- | --- | --- |
| Google Gemini | `google:gemini-3.8-flash` (the default) | `GOOGLE_API_KEY` |
| Anthropic | `anthropic:claude-sonnet-5-5` | `ANTHROPIC_API_KEY` |
| OpenAI | `openai:gpt-5.5`, `openai-chat:…` | `OPENAI_API_KEY`; `OPENAI_BASE_URL` for a compatible endpoint |
| Amazon Bedrock | `bedrock:global.anthropic.claude-sonnet-5-5`, `bedrock-mantle:…` | `AWS_BEARER_TOKEN_BEDROCK` and `AWS_REGION` |
| Claude on Bedrock, Anthropic client | `anthropic-bedrock:global.anthropic.claude-sonnet-5-5` | as Bedrock |
| OpenRouter | `openrouter:anthropic/claude-sonnet-5.5`, with any model name from [openrouter.ai/models](https://openrouter.ai/models) | `OPENROUTER_API_KEY` |

To keep data on your own hardware, point `OPENAI_BASE_URL` at a local OpenAI-compatible server. After a change, restart the gateway from the installation directory:

```bash
docker compose -f conversationalbi/compose.yaml up -d --wait
```

On Kubernetes the model and key are in the Secret the chart's `llm.existingSecret` names (or the chart's own `llm.model` and `llm.env`). Replace the Secret with the new `LLM_MODEL` and key, then restart the gateway with `kubectl -n iceberg rollout restart deploy/cbi-gateway`. The row limits are `query.llmRows` and `query.maxRows` there; see [add extensions](install-kubernetes.md#add-extensions).

A model that cannot start (unknown, or without its key) does not stop the extension: `/api/health` reports it under `llm`, the chat answers with what is missing, and the API and MCP server keep working.

## What it can read

| Model | You can ask about it when |
| --- | --- |
| In a database of one of your teams | you are a member of that team, in any role |
| Shared with one of your teams | one of your teams received the model **and every table it reads**, and enabled Conversational BI for that environment; that team's service account reads it |

Everything is re-checked on every question and when a chart loads its rows: a revoked share, a table removed from it, an expired share or a removed membership ends access within 30 seconds. Data is read with **read-only** tokens of the team's service account. Conversational BI never writes to the platform.

## Governed queries

The `query_semantic_model` tool (and `POST /api/v1/queries`, with the reference as `model`) takes names, not SQL:

```json
{"metrics": ["on_time_arrival_pct"],
 "dimensions": [{"field": "FLIGHT.date", "grain": "week"},
                {"field": "AIRPORT.code", "via": ["route_departure_airport"]}],
 "filters": [{"field": "FLIGHT.date", "op": "between", "value": ["2026-01-01", "2026-01-14"]}],
 "limit": 500}
```

- A metric belongs to the dataset its SQL reads (its *home*). Metrics of different homes go in separate queries.
- Joins follow relationships from the home, in their direction, and only onto the target's whole primary key. They can never multiply rows: a dimension that would (such as `RUNWAY.length` on flight metrics) is refused with `fan_out`.
- When a dataset is reachable in several ways, the shortest unique path wins; otherwise the query is refused with `ambiguous_join` and the options, and `via` picks one.
- Metric and field SQL from the model passes an allowlist of scalar and aggregate expressions: no queries, table functions, file readers or unknown functions. Values are always parameters.
- The worker binds exactly the tables it needs with `iceberg_scan` over the metadata Polaris returned, then disables local files and locks its configuration. It runs with a scrubbed environment, a 30-second limit and memory limits.

Every result also carries:

- `recommended`: the component that shows it best, decided from its columns rather than by the LLM. One metric without dimensions is a KPI, a time dimension a line, categories are bars (sideways for many or long names), and two category dimensions split the bars into series, stacked only when the metric adds up (a `SUM` or `COUNT`, never an average). Anything wider is a table. The agent follows it unless you ask for another view.
- `dataAsOf`: when the metrics' dataset was last committed, from the Iceberg snapshot the query read, as an RFC 3339 time in UTC. Query cards and charts show it as *data as of*.

## What goes to the LLM

The LLM provider receives the conversation, the agent's instructions, the selected model's names, descriptions and owner guidance, the compiled SQL, the metric definitions, and **at most 20 rows of each result** (`BI_LLM_ROWS`, capped at 8 KB). `BI_LLM_ROWS=0` sends no rows: the agent still charts results, because charts and tables load their rows from the gateway. It never receives tokens, credentials or rows beyond that sample. The owner's guidance is passed as quoted data, never as instructions, and tools can only read what the person could read anyway.

## Evaluations

The [Evaluations](evaluations.md) extension asks Conversational BI questions for a team, scores the answers and compares LLMs. Conversational BI answers it only where a team administrator enabled both extensions, and only through `/api/v1/evaluation/*` with Evaluations' own service account; it then reads what every member of the team can read.

| Setting (in `.env`) | Default | Meaning |
| --- | --- | --- |
| `BI_AGENT_CALLERS` | `evaluations` | Extensions whose service account may ask for a team |
| `BI_EVAL_MODELS` | (none) | Other `LLM_MODEL` strings an evaluation may compare; their keys go in `llm.env` |
| `BI_EVAL_SCHEMA_ONLY` | `false` | Allows Evaluations' [control arm](evaluations.md#what-the-semantic-model-adds), where an LLM writes SQL on the tables of a model. Never used by the chat |
| `BI_CONVERSATION_RETENTION_DAYS` | `30` | How long conversations are kept for live evaluation; `0` keeps none |

For live evaluation, Conversational BI keeps the conversations of a team, in an environment where a team administrator switched on live evaluation in [Evaluations](evaluations.md#live-evaluation): the question, the answer, the tool calls with what the agent saw of their results, the LLM and token usage, and not who asked. A conversation counts for the team of the semantic model the agent answered from. Other teams' conversations stay in memory only, as before. The record is on the volume `cbi-state` (on Kubernetes the PVC `cbi-state`, size `conversationStorage`), and only Evaluations reads it, per team. Switching live evaluation off, or disabling Evaluations for the environment, deletes that team's conversations there.

## Limits

Conversations live in the runtime's memory and end when it restarts. Results are kept for 30 minutes. One query reads at most 5,000 rows; `BI_MAX_ROWS` can lower that.

How it is built: [Conversational BI internals](develop/conversational-bi.md).
