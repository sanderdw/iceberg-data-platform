# Machine Learning

Machine Learning takes you from a question, such as "which customers will cancel next month?", to a trained and evaluated model and its predictions in an Iceberg table. It is built for analysts who are new to machine learning: an agent interviews you, investigates one of your team's tables, proposes a plan, and after your approval trains three candidates in an isolated run. It then explains how your data looks to machine learning, why it chose the model, and how to read the results. It is an extension: install it next to the platform.

It handles two kinds of question:

| Problem | You predict | For example |
| --- | --- | --- |
| Classification | A category, usually yes or no | Will this customer cancel? Is this flight more than 15 minutes late? |
| Regression | A number | How many days until delivery? What price will this house sell for? |

Two rules hold everywhere. **The LLM never writes the code that profiles, trains or scores**: it fills in a plan that the extension checks against a fixed list of steps. **The LLM never supplies a fact**: the extension's code computes every finding and figure, and the agent cites them. A sentence such as "`cancel_date` is only known after a customer has left, so it is left out [F-3a9c1d-4]" links to the finding with its evidence.

| | |
| --- | --- |
| Chat | `http://localhost:3015` (the chat, and **Models** with each model's report), listed under **Apps** in the user portal as **Machine Learning** |
| LLM | Google Gemini, Anthropic, OpenAI, Amazon Bedrock or OpenRouter, set with `LLM_MODEL` in `ml/llm.env` |
| API | `http://localhost:3015/api/v1` |
| MCP | `http://localhost:3015/mcp` (Keycloak sign-in through the `iceberg-ml-mcp` client) |

## Install

```bash
curl -fsSL https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.sh | \
  ICEBERG_EXTENSIONS=ml sh
```

The installer asks for the chat's LLM (a [Pydantic AI](https://ai.pydantic.dev/models/) model string such as `anthropic:claude-sonnet-5-5`, with its provider's key), or reuses the one Conversational BI has. It goes to `ml/llm.env` in the installation directory. Without an LLM the chat says what is missing; the API, the MCP server and the reports work.

Open http://localhost:3015 and sign in. A team administrator enables Machine Learning once per environment, under **Settings** › **Environments**, through an AI agent (`enable_environment`) or with `POST /api/v1/teams/{team}/environments/{environment}`. On Kubernetes, register it as `extensions.ml.host` and install its chart `iceberg-ml` ([add extensions](install-kubernetes.md#add-extensions)).

## Change the LLM

The chat's LLM is in `ml/llm.env` in the installation directory, readable only by you and given only to the gateway container: `LLM_MODEL` with its provider's key, the same model strings and keys as [Conversational BI's](conversational-bi.md#change-the-model). After a change, start the gateway again from the installation directory:

```bash
docker compose -f ml/compose.yaml up -d --wait
```

Compose recreates the gateway with the new values; plans, models and runs stay. The health check (`/api/health`) reports `llm: ready` once the chat has its LLM, or what is wrong: `not_configured`, `missing_credentials` (no key for that provider), `unknown_model`, `missing_package` or `misconfigured`.

On Kubernetes, change `llm.model` and `llm.env` with `helm upgrade`, which restarts the gateway. With `llm.existingSecret`, replace the Secret, then restart it with `kubectl -n iceberg rollout restart deploy/ml`.

## Use it

1. **Say what you want to predict.** Start the chat with a sentence like "I want to predict churn from `crm.customers`". The agent lists your team's tables and profiles the one you mean. The profile starts at once and is ready while it asks.
2. **The interview.** One question at a time, each with why it matters: what you want to know in advance and what you will do with it, what one row is, at what moment the prediction is made, which mistake costs more (a false alarm or a miss), and how it is decided today. When what you do today is a column of the table, such as last year's figure or a flag from a rule you already apply, say so: the model is then [compared with it](#compared-with-what-you-do-today). "I don't know" is a fine answer; the agent then says what it assumes.
3. **The profile.** The table's findings, most important first: columns that give the answer away (**leakage**), identifiers, mostly empty columns, a rare target, duplicate rows, rows of the same customer. Every finding has an id, its evidence and [a sentence that says what it means for your table](#what-a-finding-says). Columns that would leak the answer are left out of the plan.
4. **The plan.** The target, the columns in and out with the reason for each, how the data is split into a training and a test part, the metric that matches your costs, the candidates, and the column with what you do today when you named one. Ask the agent to change anything; it checks every version. **Approve and train** is a button in the plan panel, left of the conversation: only you start the training, the agent cannot. The panel then follows the training step by step, with **Steps**, **Log** and **Cancel training**.
5. **The report.** Three chapters:
    - **[The verdict](#the-verdict)**: *usable*, *weak*, *not better than guessing*, *not better than what you do today* or *suspicious* (too good to be true, which usually means leakage), with why and with [how sure the score is](#how-sure-a-figure-is).
    - **Why this model**: a baseline that always guesses the most common answer or the average, a linear model and XGBoost, each tested with cross-validation. The rule picks the simplest candidate within one standard deviation of the best, so a simple model wins when it is about as good.
    - **How to read the results**: in counts of real rows from the test part, which no candidate saw while training. For yes/no models a slider moves the **cut-off** between yes and no and shows how many false alarms and misses each setting gives; the extension suggests one from your costs. Which columns matter most, how the model does per group, and whether more data would help.

    The agent also draws a chart of the results, such as predicted against actual values, with the numbers it loads from the report.
6. **Score a table.** Predictions for every row of a table you name, in a new Iceberg table in your team's database: a `prediction`, its `probability` for a category, and `reason_1` to `reason_3` with how much each column pushed that prediction. The plan's key columns and, for a plan tested on its latest rows, its time column come along, so every prediction can be joined back to its row. If a key or time column has the same name as a prediction field, scoring adds `source_` until its name is unique. For example, the original `scored_at` becomes `source_scored_at` and `scored_at` records when scoring ran. The scored table shows **Produced by** Machine Learning with its lineage. A model whose verdict is not *usable* scores only after you read why and choose **Use anyway**; its predictions then carry a quality warning.
7. **Promote.** Promoting moves the plan to the next environment (acceptance, then production) and trains it there on that environment's data, in the databases of the same name. The report compares the new model with the one it replaces.

The agent explains every term the first time it uses one, and shows a short card for concepts such as *overfitting*, *precision and recall* or *a pattern is not a cause*.

## Read the report

You do not need to know machine learning to read a report. Three things answer the question "can I use this model?": the verdict, how sure the figures are, and how the model does against what you do today.

### The verdict

Every model is compared with **always guessing**: giving every row the most common answer, or the average. A model that cannot beat that has learned nothing.

| Verdict | It means | What you do |
| --- | --- | --- |
| **Usable** | The model beats always guessing by more than chance explains, and beats what you do today when you named that | Score a table |
| **Weak** | The model beats guessing, but by little | Look for columns that tell more about the target, or add rows |
| **Not better than guessing** | The model scores no better than guessing, or its lead is so small that it can be chance | Do not use it. Your columns do not predict the target, or not yet |
| **Not better than what you do today** | The model beats guessing, but not your current way of deciding | Keep your current way. Add columns that it does not use |
| **Suspicious** | The score is close to perfect, and real data is rarely that predictable | Check the columns the model relies on most: one of them gives the answer away |

Only a *usable* model scores a table without a second look. With any other verdict you read why first and then choose **Use anyway**.

### How sure a figure is

A model is tested on rows it never saw while it learned. Those test rows are one handful out of many possible ones: another handful gives a slightly different score. So the report shows a range next to the test score, such as "0.46, likely 0.36 to 0.54". With other rows of the same kind, the score would land in that range about 95 times in 100.

Read the range like this:

- **A difference smaller than the range can be chance.** A model counts as better than guessing only when its lead stays above zero over the whole range. "A little better on these rows" is not enough, and the verdict then says *not better than guessing*.
- **A wide range means too few test rows.** More rows narrow it.

The extension finds the range by drawing the test rows again 200 times and scoring the model each time. It draws them the way your rows belong together: runs of neighbouring rows when the split is in time, and all rows of one customer together when the split is by customer.

### Compared with what you do today

Beating a blind guess is easy. The fair question is whether the model beats the way you decide today. When that is a column of your table, name it in the interview:

| What you do today | For example | How the model is compared |
| --- | --- | --- |
| An estimate of a number | Last year's sales, a planner's estimate | By the same measure of error, on the same test rows |
| A yes or no | A flag from a rule, a colleague's call | By what the mistakes cost, with the costs you gave |
| One of several categories | The segment someone assigned | By the share of rows that is right |

For a yes or no, the report counts real rows on both sides: "what you do today flags 182 rows, 36 rightly and 146 wrongly, and misses 62; the model flags 108 rows, 46 rightly and 62 wrongly, and misses 52". With a false alarm costing 1 and a miss 3, that is 0.55 per row today and 0.36 with the model.

The column needs the same kind of answer as the target: a number for a number, and the target's own categories for a category. When what you do today is not in the table, the report says that it compared with always guessing only. Add the column with [dbt](dbt.md) to make the comparison fair.

### What a finding says

A finding is a fact the extension's code computed, with its evidence. Every finding also says in one or two sentences what it found in your table, which way it points and what follows, such as:

> `cancel_date` alone predicts the target almost perfectly (AUC 1, where 1 is perfect). A column that good is usually filled in after the outcome is known, or computed from it: the model would look excellent in testing and fail in use, because it would not have the column in time. It is left out, unless you know it is available at the moment of prediction.

The code writes that sentence, not the LLM. The agent tells it to you in its own words and in your language, and the citation under a paragraph opens the original. When the two disagree, the finding is right.

## Results in your lakehouse

Every training run writes to namespace `ml` in the database of its source table:

| Table | One row per |
| --- | --- |
| `ml.runs` | training run: plan version, source table and snapshot, the test score with its range, verdict, who approved |
| `ml.metrics` | metric per run, candidate and data part (cross-validation, training, test) |
| `ml.findings` | finding per run, with its evidence and what it says in words |
| `ml.feature_importance` | table column per model |
| `ml.models` | model, with its model file, plan, threshold and verdict |

Next to them the run publishes the semantic model `ml_results`, so you ask [Conversational BI](conversational-bi.md) "how did the test score of the churn model develop?" like any other question. Model files are JSON, never pickle, so no file can run code when it is read.

## Connect an AI agent

```bash
claude mcp add --transport http --client-id iceberg-ml-mcp iceberg-ml http://localhost:3015/mcp
```

The `machine-learning` [agent skill](agent-skills.md) tells the agent how to interview, plan and explain. Its tools:

| Tool | What it does |
| --- | --- |
| `whoami` | Your teams, roles and databases, and where Machine Learning is enabled |
| `list_environments`, `enable_environment`, `disable_environment` | Where Machine Learning is enabled for a team (team administrators enable and disable) |
| `list_source_tables` | The tables and views of a team database |
| `get_glossary` | What every finding code means, and the concept cards |
| `profile_table`, `get_profile` | Start a profile, with or without a target, and read its findings and drafted plan. `get_profile` and `validate_plan` take the profile's id as `profile`: the `id` of the run `profile_table` returns |
| `validate_plan`, `create_plan`, `update_plan`, `list_plans`, `get_plan` | Check, save and read plans; every change is a new version |
| `delete_plan` | Deletes a plan with its versions. Needs `confirm_name` |
| `train_plan` | Trains a plan version and returns the run; with `wait`, up to 600 seconds |
| `list_runs`, `get_run`, `get_run_logs`, `cancel_run` | Profile, training, scoring and delete runs |
| `list_models`, `get_model` | Models with their verdict; one model's full report |
| `set_threshold` | The cut-off of a yes/no model |
| `score_table` | Predictions for a table into a new table. `accept_verdict` is needed for a model that is not usable |
| `promote_plan` | Moves a plan to the next environment and trains it there |
| `delete_model` | Removes a model file from `ml.models`; its history stays. Needs `confirm_name` |

What each role may do is in [roles and permissions](reference/roles.md#extensions). Runs always act as the team's service account for that environment.

### What the tools and the API return

Every tool returns what its REST operation under `/api/v1` returns; the [OpenAPI contract](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/ml/contracts/ml-api/v1/openapi.yaml) describes each one.

- A list is an object with one key: `{"plans": [...]}`, `{"runs": [...]}`, `{"models": [...]}`, `{"tables": [...]}`, `{"environments": [...]}`.
- Times are RFC 3339 strings in UTC, or `null`.
- A run's `kind` is `profile`, `train`, `score` or `delete`, and its `status` `queued`, `running`, `success`, `failed` (the run reported an error, such as a missing column), `error` (the platform could not run it) or `cancelled`.
- A finding is `{"id", "code", "stage", "severity", "column", "evidence", "suggestion", "reading"}`. `reading` says what the code found and what follows: rephrase it, and draw no other conclusion from the numbers. `get_glossary` explains each code in general.
- A plan names what is done today as `"currentPractice": {"column": "<column>"}`. A model's report then holds `currentPractice`, and `test` holds the score's `interval` and its `lead` over always guessing.
- An error is `{"error": "<text>", "code": "<code>"}`, sometimes with `detail`; a tool reports it as `<text> [<code>]`. REST bodies and query parameters are camelCase; tool parameters are snake_case.

## Privacy

The LLM sees the profile and at most five example values per column (`ML_LLM_EXAMPLES`), masked, and never rows. Identifiers, e-mail addresses and free text get no examples. The training runs have no internet access: they read your table and write their results with the team's service account, nothing else.

## Limits

- Machine Learning trains classification and regression on one table or view. Forecasting of time series is planned next, then clustering and anomaly detection. There is no text or image learning and no joining of tables: build the table you need with [dbt](dbt.md) first.
- Views are read with DuckDB, so only views in the DuckDB SQL dialect work.
- A training run reads at most `ML_MAX_ROWS` (2,000,000) rows and samples above that; a profile looks closely at `ML_PROFILE_ROWS` (200,000) rows. The hyperparameter search takes at most `ML_SEARCH_MINUTES` (10) minutes.
- Models are retrained by hand or by promoting; there is no schedule yet.
- A model is compared with what you do today only when that is one column of the table.
- The logs of each team's newest `ML_RUN_RETENTION` (200) runs are kept. Older runs keep their report and model, but `get_run_logs` returns no lines for them.
- A model finds patterns that predict, not their causes.

How it is built: [Machine Learning internals](develop/machine-learning.md).
