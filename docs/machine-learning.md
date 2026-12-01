# Machine Learning

Machine Learning takes you from a question, such as "which customers will cancel next month?", to a trained and evaluated model and its predictions in an Iceberg table. It is built for analysts who are new to machine learning: an agent interviews you, investigates one of your team's tables, proposes a plan, and after your approval trains three candidates in an isolated run. It then explains how your data looks to machine learning, why it chose the model, and how to read the results. It is an extension: install it next to the platform.

Release 1 handles two kinds of question:

| Problem | You predict | For example |
| --- | --- | --- |
| Classification | A category, usually yes or no | Will this customer cancel? Is this flight more than 15 minutes late? |
| Regression | A number | How many days until delivery? What price will this house sell for? |

Two rules hold everywhere. **The LLM never writes code**: it fills in a plan that the extension checks against a fixed list of steps. **The LLM never supplies a fact**: the extension's code computes every finding and figure, and the agent cites them. A sentence such as "`cancel_date` is only known after a customer has left, so it is left out [F-3a9c1d-4]" links to the finding with its evidence.

## Install

```bash
curl -fsSL https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.sh | \
  ICEBERG_EXTENSIONS=ml sh
```

The installer asks for the chat's LLM (a [Pydantic AI](https://ai.pydantic.dev/models/) model string such as `anthropic:claude-sonnet-5-5`, with its provider's key), or reuses the one Conversational BI has. It goes to `ml/llm.env` in the installation directory. Without an LLM the chat says what is missing; the API, the MCP server and the reports work.

Open http://localhost:3015 and sign in. A team administrator enables Machine Learning once per environment, under **Settings** › **Environments**, through an AI agent (`enable_environment`) or with `POST /api/v1/teams/{team}/environments/{environment}`. On Kubernetes, register it as `extensions.ml.host` and install its chart `iceberg-ml` ([add extensions](install-kubernetes.md#add-extensions)).

## Use it

1. **Say what you want to predict.** Start the chat with a sentence like "I want to predict churn from `crm.customers`". The agent lists your team's tables and profiles the one you mean. The profile starts at once and is ready while it asks.
2. **The interview.** One question at a time, each with why it matters: what you want to know in advance and what you will do with it, what one row is, at what moment the prediction is made, which mistake costs more (a false alarm or a miss), and how it is decided today. "I don't know" is a fine answer; the agent then says what it assumes.
3. **The profile.** The table's findings, most important first: columns that give the answer away (**leakage**), identifiers, mostly empty columns, a rare target, duplicate rows, rows of the same customer. Every finding has an id, its evidence and what it means. Columns that would leak the answer are left out of the plan.
4. **The plan.** The target, the columns in and out with the reason for each, how the data is split into a training and a test part, the metric that matches your costs, and the candidates. Ask the agent to change anything; it checks every version. **Approve and train** is a button: only you start the training, the agent cannot.
5. **The report.** Three chapters:
    - **The verdict**: *usable*, *weak*, *not better than the baseline* or *suspicious* (too good to be true, which usually means leakage), with why.
    - **Why this model**: a baseline that always guesses the most common answer or the average, a linear model and XGBoost, each tested with cross-validation. The rule picks the simplest candidate within one standard deviation of the best, so a simple model wins when it is about as good.
    - **How to read the results**: in counts of real rows from the test part, which no candidate saw while training. For yes/no models a slider moves the **cut-off** between yes and no and shows how many false alarms and misses each setting gives; the extension suggests one from your costs. Which columns matter most, how the model does per group, and whether more data would help.
6. **Score a table.** Predictions for every row of a table you name, in a new Iceberg table in your team's database: a `prediction`, its `probability` for a category, and `reason_1` to `reason_3` with how much each column pushed that prediction. The scored table shows **Produced by** Machine Learning with its lineage. A model whose verdict is not *usable* scores only after you read why and choose **Use anyway**; its predictions then carry a quality warning.
7. **Promote.** Promoting moves the plan to the next environment (acceptance, then production) and trains it there on that environment's data, in the databases of the same name. The report compares the new model with the one it replaces.

The agent explains every term the first time it uses one, and shows a short card for concepts such as *overfitting*, *precision and recall* or *a pattern is not a cause*.

## Results in your lakehouse

Every training run writes to namespace `ml` in the database of its source table:

| Table | One row per |
| --- | --- |
| `ml.runs` | training run: plan version, source table and snapshot, verdict, who approved |
| `ml.metrics` | metric per run, candidate and data part (cross-validation, training, test) |
| `ml.findings` | finding per run |
| `ml.feature_importance` | table column per model |
| `ml.models` | model, with its model file, plan, threshold and verdict |

Next to them the run publishes the semantic model `ml_results`, so you ask [Conversational BI](conversational-bi.md) "how did the test score of the churn model develop?" like any other question. Model files are JSON, never pickle, so no file can run code when it is read.

## Connect an AI agent

```bash
claude mcp add --transport http --client-id ext-ml-mcp --callback-port 3010 iceberg-ml http://localhost:3015/mcp
```

The `machine-learning` skill tells the agent how to interview, plan and explain. Its tools:

| Tool | What it does |
| --- | --- |
| `whoami` | Your teams, roles and databases, and where Machine Learning is enabled |
| `list_environments`, `enable_environment`, `disable_environment` | Where Machine Learning is enabled for a team (team administrators enable and disable) |
| `list_tables` | The tables and views of a team database |
| `get_glossary` | What every finding code means, and the concept cards |
| `profile_table`, `get_profile` | Start a profile, with or without a target, and read its findings and drafted plan |
| `validate_plan`, `create_plan`, `update_plan`, `list_plans`, `get_plan` | Check, save and read plans; every change is a new version |
| `delete_plan` | Deletes a plan with its versions. Needs `confirm_name` |
| `train_plan` | Trains a plan version and returns the run; with `wait`, up to 600 seconds |
| `list_runs`, `get_run`, `get_run_logs`, `cancel_run` | Profile, training, scoring and delete runs |
| `list_models`, `get_model` | Models with their verdict; one model's full report |
| `set_threshold` | The cut-off of a yes/no model |
| `score_table` | Predictions for a table into a new table. `accept_verdict` is needed for a model that is not usable |
| `promote_plan` | Moves a plan to the next environment and trains it there |
| `delete_model` | Removes a model file from `ml.models`; its history stays. Needs `confirm_name` |

Readers view profiles, plans, runs and reports. Writers profile tables, write plans, train, score and promote to acceptance. Team administrators enable environments, work in production and delete models. Runs always act as the team's service account for that environment.

### What the tools and the API return

Every tool returns what its REST operation under `/api/v1` returns; the [OpenAPI contract](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/ml/contracts/ml-api/v1/openapi.yaml) describes each one.

- A list is an object with one key: `{"plans": [...]}`, `{"runs": [...]}`, `{"models": [...]}`, `{"tables": [...]}`, `{"environments": [...]}`.
- Times are RFC 3339 strings in UTC, or `null`.
- A run's `kind` is `profile`, `train`, `score` or `delete`, and its `status` `queued`, `running`, `success`, `failed` (the run reported an error, such as a missing column), `error` (the platform could not run it) or `cancelled`.
- A finding is `{"id", "code", "severity", "column", "evidence"}`; `get_glossary` explains each code.
- An error is `{"error": "<text>", "code": "<code>"}`, sometimes with `detail`; a tool reports it as `<text> [<code>]`. REST bodies and query parameters are camelCase; tool parameters are snake_case.

## Privacy

The LLM sees the profile and at most five example values per column (`ML_LLM_EXAMPLES`), masked, and never rows. Identifiers, e-mail addresses and free text get no examples. The training runs have no internet access: they read your table and write their results with the team's service account, nothing else.

## Limits

- This release trains classification and regression on one table or view. Forecasting of time series is planned next, then clustering and anomaly detection. There is no text or image learning and no joining of tables: build the table you need with [dbt](dbt.md) first.
- Views are read with DuckDB, so only views in the DuckDB SQL dialect work.
- A training run reads at most `ML_MAX_ROWS` (2,000,000) rows and samples above that; a profile looks closely at `ML_PROFILE_ROWS` (200,000) rows. The hyperparameter search takes at most `ML_SEARCH_MINUTES` (10) minutes.
- Models are retrained by hand or by promoting; there is no schedule yet.
- The logs of each team's newest `ML_RUN_RETENTION` (200) runs are kept. Older runs keep their report and model, but `get_run_logs` returns no lines for them.
- A model finds patterns that predict, not their causes.
