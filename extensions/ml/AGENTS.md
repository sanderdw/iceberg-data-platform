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
- The chat UI is `web/` (React, CopilotKit v2) and follows the Nothing design system, as Conversational BI.
- Trap tables are `evals/traps.py`: when a profile or training rule changes, its trap tests
  (`tests/test_profile.py`, `tests/test_train.py`) say whether the truth still holds. The agent evaluation is
  `scripts/agent_eval.py` (see `docs/develop/machine-learning.md`); nothing in the gateway exists only for it.
- `scripts/e2e_smoke.py` checks a live installation through MCP; `scripts/ml-browser.mjs` checks the chat in a
  browser with the scripted teacher. Keep `deploy/helm/iceberg-ml/Chart.yaml` at the extension's version.
