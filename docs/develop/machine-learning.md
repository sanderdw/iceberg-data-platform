# Machine Learning internals

How the [Machine Learning](../machine-learning.md) extension is built. Its source is in [`extensions/ml`](https://github.com/sanderdw/iceberg-data-platform/tree/main/extensions/ml): its own Compose project (`iceberg-ml`), dependencies, images, version and releases. It uses the platform only through the [Extension Bridge](extension-bridge.md) v1 (contract 1.0 or later), Iceberg REST and S3.

| | |
| --- | --- |
| Training | [scikit-learn](https://scikit-learn.org/) (BSD-3-Clause) and [XGBoost](https://xgboost.ai/) (Apache-2.0) in the runner image |
| Data | [PyIceberg](https://py.iceberg.apache.org/) for tables, [DuckDB](https://duckdb.org/) for views |
| Agent | [Pydantic AI](https://ai.pydantic.dev/) agent spec (`ml/agent/teacher.yaml`) over AG-UI, with [CopilotKit](https://www.copilotkit.ai/) in the chat |
| API | [OpenAPI contract](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/ml/contracts/ml-api/v1/openapi.yaml) |
| Agent skill | [`skills/ml/SKILL.md`](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/ml/skills/ml/SKILL.md) |
| Decisions | [`DECISIONS.md`](https://github.com/sanderdw/iceberg-data-platform/blob/main/extensions/ml/DECISIONS.md): the spikes, the agent evaluation's numbers and the choices made while building |

## Architecture

```mermaid
flowchart LR
    Person["Person (chat)"] --> Runtime["ml-runtime<br/>CopilotKit runtime"]
    Runtime -- "AG-UI, runtime key" --> Gateway
    Agent["AI agent (MCP)"] --> Gateway
    subgraph Gateway["ml-gateway (port 3015)"]
        Teacher["Teacher agent<br/>Teaching capability"]
        Services["Services<br/>REST, MCP"]
        Store["SQLite<br/>plans, runs, models"]
    end
    Teacher --> Services
    Services -- "start a run" --> Launcher["ml-launcher<br/>Docker socket or Kubernetes Jobs"]
    Launcher --> Run["Runner container<br/>no internet"]
    Services -- "tokens, me, glossary" --> Bridge["Extension Bridge"]
    Run -- "PyIceberg, DuckDB" --> Polaris["Polaris + RustFS<br/>source and ml.* tables"]
```

- **Runs.** A profile, training, scoring or delete run is a container of the runner image (a Kubernetes Job on Kubernetes), started by the launcher: the only component with the Docker socket. The gateway stages its job in `/work` and fetches a catalog token from the Bridge for the team's automation principal in that environment: `read` for a profile, `write` otherwise. The run gets that token as its one environment variable (`ML_TOKEN`) and scrubs it from everything it writes. It is on an internal network that reaches only the catalog and storage; on Kubernetes it also reaches the launcher's job endpoints, which hand it `/work` and take back its output (`runner/remote.py`).
- **A profile** (`runner/profile.py`) reads the table, or a sample above `ML_PROFILE_ROWS`, and turns rules into findings: an id (`F-<run>-<n>`), a code from `runner/findings.py`, a severity, a column and the evidence. With a target it adds leakage (a single column predicts it too well), strong predictors, the time column and a drafted plan. Identifiers and free text keep no statistics or examples.
- **A training run** (`runner/train.py`) checks the plan again, splits the data (in time when the plan names a time column, by entity when rows of the same entity repeat, otherwise stratified at random), fits the fixed preprocessing on the training part only, and tries the baseline, a linear model and XGBoost with cross-validation and a random search. The rule chooses the simplest candidate within one standard deviation of the best; the test part is scored once, for the chosen model. It then says how sure the figures are (`runner/evaluate.py`): the test rows are redrawn 200 times, as single rows for a random split, as runs of neighbouring rows for a time split and as whole groups for a group split, which gives the 95% range of the test score and of the model's lead over the baseline. When the plan names `currentPractice`, the model is compared with that column on the same test rows, the same way. The verdict rules follow in this order: not shown to beat the baseline, suspicious, not shown to beat current practice, weak (skill below 0.15, or for ROC AUC below 0.4, an AUC of 0.7), usable. It then writes the `ml.*` tables, publishes the semantic model `ml_results`, and stores the model as JSON (`runner/models.py`).
- **Readings** (`runner/readings.py`). Every finding carries a `reading`: fixed sentences per code with the evidence filled in, which say what was found, which way it points and what follows. The code that computed the numbers writes the conclusion, so the teacher rephrases one instead of drawing one. A test says every reading word for word passes the narration check. `clear` in `TABLE_SUMMARY` and `TEST_RESULTS` lists only the checks that ran and found nothing.
- **Scoring** (`runner/score.py`) reads the model file from `ml.models`, scores the table in pieces of 100,000 rows into one transaction, adds the three strongest reasons per row, compares the table with what the model learned from, and sets the Produced-by, lineage and quality properties.
- **The teacher** is a Pydantic AI agent spec. Its instructions tell it to say each finding's reading in its own words and to add no direction, comparison or consequence to it. The `Teaching` capability adds the tools, the per-run context (the person's teams and databases) and, after every answer, the narration checks in `ml/agent/checks.py`: every figure appears in a cited finding, an answer of the person or the plan (`grounded`); a paragraph with a figure from the data cites a finding (`cited`); the high findings are mentioned (`covered`); and terms are explained the first time (`terms_explained`). A failed check sends the answer back once with what failed. Frontend tools (`ask_person`, `show_profile`, `show_finding`, `show_plan`, `show_concept`, `show_comparison`, `show_threshold`) render cards from ids; the cards load their numbers from the API. Approving a plan and accepting a verdict are buttons; the agent has no tool for either.
- **Charts** (`web/src/openGenUI.ts`). With CopilotKit's Open Generative UI the teacher draws charts of a model or a scoring run: it writes HTML and Chart.js code that runs in a sandboxed frame (`allow-scripts`), and the code loads its numbers through the sandbox functions `getModelReport`, `getScoreRun` and `getTheme`. Chart.js is served by the gateway, and the Content Security Policy blocks every other origin. This is the only code the LLM writes.

### API and MCP conventions

The REST API, the MCP server and the teacher share one service layer (`ml/services.py`). They follow the same conventions as the other extensions: projections for every response, RFC 3339 times, camelCase in REST and snake_case in tools, one plural key per list, `{"error", "code", "detail"}` for every error. `tests/test_api.py` compares each tool with its REST operation and the contract; regenerate it with `uv run python -m scripts.api_contract`.

## The agent evaluation

Whether the teacher makes good plans and explains them faithfully is measured by a suite, run before a release with a real LLM. It is not part of CI. `evals/traps.py` builds tables with a known truth: a leaking column, an identifier, a rare target, repeated customers, a weak signal, a target that cannot be predicted, and a column with what is done today that a model can or cannot beat. `scripts.trap_tables` writes them to the database `ml-eval`. `evals/cases.yaml` holds 34 cases in the pydantic-evals format: what the person says, what a scripted person answers, and what must happen (a briefing, a plan, a question back, a refusal or a warning).

| Layer | Checked by | Passes when |
| --- | --- | --- |
| Findings | Code, also in CI (`tests/test_profile.py`, `tests/test_train.py`) | The profile and training rules find each trap |
| Plan | Code | The saved plan leaves out what it must and keeps the target, split and metric the case expects |
| Narration | Code (`ml/agent/checks.py`) | The final answer passes `grounded`, `cited`, `covered` and `terms_explained` |
| Judge | An LLM, narrowly | No claim contradicts the cited findings and their readings, nothing is presented as a cause, and the answer says what the person should know |

The judge itself is checked first on `evals/judge_set.yaml`, answers with a known fault: a release run counts only when it catches at least 90% of them.

```bash
cd extensions/ml
uv run python -m scripts.trap_tables                  # once, and after a change to evals/traps.py
uv run python -m scripts.agent_eval                   # every case once
uv run python -m scripts.agent_eval --release         # every case 3 times: the numbers in CHANGELOG.md
uv run python -m scripts.agent_eval --without-findings  # the plan layer without the findings in context
uv run python -m scripts.agent_eval --personas        # LLM-played people, transcripts only
```

It needs `LLM_MODEL` and its key in `llm.env` (`JUDGE_MODEL` names another judge), the running platform with the demo accounts, and writes reports to `eval-reports/`.

## Install from source

From the platform directory, with the platform running:

```bash
uv run python -m scripts.setup --extension ml --origin http://localhost:3015 --handshake extensions/ml/.env.bridge
docker compose up -d --wait                                  # registers the Machine Learning Keycloak clients
docker compose -f compose.users.yaml up -d --wait users      # the user portal links to Machine Learning
cd extensions/ml
uv run python -m scripts.setup                               # writes .env, and llm.env when you give an LLM
docker compose --profile images build                        # the runner image
docker compose up -d --build --wait
```

## Development

```bash
uv sync --all-groups
uv run pytest && uv run ruff check .
(cd web && npm ci && npx tsc --noEmit && npx vitest run)
uv run python -m scripts.api_contract    # after an API change; review contracts/ml-api/v1/openapi.yaml
```

`scripts/e2e_smoke.py` checks a live installation through MCP: a profile, a plan, training, the `ml.*` tables and semantic model, scoring with reasons and lineage, and promotion to acceptance. It creates its own databases and removes them again. `scripts/ml-browser.mjs` checks the chat in a browser. Run both as CI does (`.github/workflows/ml-ci.yml`), with the scripted teacher instead of an LLM: `LLM_MODEL=test:teacher` and `ML_ALLOW_TEST_MODEL=1`.
