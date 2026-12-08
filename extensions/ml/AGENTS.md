# Working on the Machine Learning extension

- This folder is an independent project: its own `pyproject.toml`, `uv.lock`, tests, images and version. Run
  everything from `extensions/ml`: `uv sync --all-groups`, `uv run pytest`, `uv run ruff check .`, and in `web/`
  `npm ci`, `npx tsc --noEmit`, `npx vitest run`.
- Never import from the platform's `server` or `user_portal` packages, nor from another extension. Talk to the
  platform only through the Extension Bridge (`ml/bridge_client.py`), Iceberg REST (`ml/catalog.py` for listing,
  the runner for data) and S3.
- Every capability is a service method in `ml/services.py`, exposed as a REST operation (`ml/api.py`, listed in
  `OPERATIONS`) and an MCP tool (`ml/mcp_server.py`). `tests/test_api.py` fails when they diverge or when
  `contracts/ml-api/v1/openapi.yaml` is stale: regenerate it with `uv run python -m scripts.api_contract`.
- A tool returns what its REST operation returns. Build every response with a projection in `Services`
  (`public_me`, `public_environment`, `public_run`, `public_model`, `plan_for_view`, `profile_view`), never from a
  stored row or a Bridge response as it is, and pass every time through `timestamp()`. Declare each key in the
  response model in `ml/api.py`.
- REST is camelCase, tool names and parameters snake_case, a list is an object with one plural key, and a
  resource is named by its noun (`plan`, `run`, `model`, `team`), never `id`. Errors are `MlError` with a stable
  code.
- **The LLM never writes code.** It fills in a plan; `ml/plan.py` checks it against an allowlist, and the gateway
  checks it again before every training run. A new plan option goes through `plan.check` and is built in
  `runner/`, never passed on unchecked.
- **The LLM never supplies a fact.** Findings are computed in `runner/` (codes in `runner/findings.py`, their
  meaning in `ml/glossary.py`; `tests/test_glossary.py` keeps both lists the same). The agent cites them as
  `[F-…]`; the Teaching capability checks every answer (`ml/agent/checks.py`). Generative components take ids and
  load their numbers from the API.
- **The LLM never draws a conclusion from numbers either.** Every finding carries a `reading`
  (`runner/readings.py`): what was found, which way it points and what follows. A new finding code needs a
  reading, with every figure taken from its evidence; `tests/test_verdict.py` and `tests/test_profile.py` check
  that saying it word for word passes the narration check. `clear` lists a check only when it ran.
- A figure from the test part comes with its range (`evaluate.resamples`), and a lead counts only when its
  whole range is above 0. A new comparison is made on redraws too, never on the point values alone.
- The LLM sees statistics and at most `ML_LLM_EXAMPLES` example values per column, never rows, and no values of
  identifiers, e-mail addresses or free text (`runner/profile.py`, `ml/agent/capability.py`).
- **Model files never run code.** They are JSON (`runner/models.py`, DECISIONS.md spike 1). No pickle, joblib or
  `eval`, anywhere.
- The test part is used once. Preprocessing is fitted on the training part only (`runner/features.py`,
  `runner/train.py`); `tests/test_train.py` checks it.
- Runs execute as the team's automation principal: `read` tokens for profiles, `write` for training, scoring and
  deleting. The launcher is the only component with the Docker socket; runs reach only catalog and storage, on an
  internal network without internet.
- The chat agent is `ml/agent/teacher.yaml` with the `Teaching` capability. Keep dynamic context in the
  capability's instructions, never in the YAML. The person approves a plan and accepts a verdict with buttons
  only; the chat agent has no tool for either.
- The chat UI is `web/` (React, CopilotKit v2) and follows the Iceberg Data Platform Design System
  (`docs/develop/design-system.md`), as Conversational BI. `web/src/design-system.css` is an unchanged copy of
  `contracts/design-system/v1/design-system.css` and `main.tsx` imports it first; `styles.css` and `ml.css` keep only
  what is specific to Machine Learning. Charts take the palette from the tokens through `web/src/theme.ts`.
- Charts are the one exception to "no code from the LLM": with Open Generative UI (`web/src/openGenUI.ts`) the
  teacher writes HTML and Chart.js code that runs in a sandboxed frame and loads its numbers only through the
  sandbox functions (`getModelReport`, `getScoreRun`, `getTheme`), in the design system's chart palette, which
  `openGenUI.ts` and `ml/agent/capability.py` give the agent. Keep it that way: no data in the prompt for a
  chart, Chart.js served locally, and no other origin in the Content Security Policy (`ml/app.py`).
- Trap tables are `evals/traps.py`: when a profile or training rule changes, its trap tests
  (`tests/test_profile.py`, `tests/test_train.py`) say whether the truth still holds. The agent evaluation is
  `scripts/agent_eval.py` (see `docs/develop/machine-learning.md`); nothing in the gateway exists only for it.
- `scripts/e2e_smoke.py` checks a live installation through MCP; `scripts/ml-browser.mjs` checks the chat in a
  browser with the scripted teacher. Keep `deploy/helm/iceberg-ml/Chart.yaml` at the extension's version.
