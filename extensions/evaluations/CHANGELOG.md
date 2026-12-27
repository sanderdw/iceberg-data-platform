# Changelog

## 0.1.4 - 2026-12-27

- Updated FastAPI to 0.168.5, the MCP SDK to 2.4.1, Pydantic AI and Pydantic Evals to 2.84.0 and PyArrow to 27.0.0.

## 0.1.3 - 2026-12-16

Tools, REST and the page use the platform's glossary, without aliases: update scripts and agent instructions.
Stored question sets, runs and reviews stay as they are.

- **A semantic model is `semantic_model`.** It is the user portal's concept, so Evaluations names it in full:
  `create_question_set(semantic_model)` and `update_question_set(semantic_model)` (were `model`), and
  `semanticModel` in REST (was `model`) on a question set, its create and update bodies, a review, and each
  of `get_agent_setup`'s `semanticModels`. The error code for a review of another semantic model is
  `other_semantic_model` (was `other_model`). An LLM stays `llm_model` / `llmModel`.
- **`get_agent_setup`** (was `list_agent_models`): the agent's semantic models and the LLMs a run may choose,
  which are two different things. REST: `GET /api/v1/teams/{team}/environments/{environment}/agent-setup`,
  operationId `getAgentSetup`, schema `AgentSetup` (were `…/agent-models`, `listAgentModels`, `AgentModels`).
- **Tools that start paid runs start with `run_`.** `run_llm_comparison` (was `compare_llm_models`) starts one
  run per LLM; `run_semantic_model_uplift` (was `measure_semantic_model`) starts the pair with and without the
  semantic model. REST: `POST /api/v1/question-sets/{questionSet}/llm-comparison` (`runLlmComparison`, body
  `LlmComparisonInput`) and `POST …/semantic-model-uplift` (`runSemanticModelUplift`, response `UpliftRuns`),
  were `…/compare-llm-models` and `…/measure-semantic-model`. The page's button is **Run semantic model
  uplift**. `compare_runs` keeps its name: it only reads.
- **`add_review_to_question_set`** (was `promote_review`): promote means only "to the next environment". REST:
  `POST /api/v1/reviews/{review}/add-to-question-set`, operationId `addReviewToQuestionSet`, schemas
  `AddReviewInput` and `AddedReview` (were `…/promote`, `promoteReview`, `PromoteInput`, `Promotion`). A
  review made a case has `status` `added` and `addedTo` (were `promoted` and `promotedTo`), also in
  `list_reviews(status)`; storage keeps `promoted`.
- **Images without pip or uv.** The image installs its packages at build time only. Base images are pinned by
  digest.

## 0.1.2 - 2026-12-08

The REST API and the MCP tools follow the platform's one set of conventions. Nothing of the old shapes
is kept: update scripts and agent instructions. It needs the Conversational BI release with the same
conventions in its evaluation API.

- **Serves its agent skill** at `/workspace/SKILL.md`, without sign-in, so `iceberg_connect.py init` and `update`
  put it in a workspace on people's computers, next to the platform's skills.
- **The platform sign-in recovers by itself.** When the platform refuses the extension's own token, for example
  after Keycloak's keys change, the extension signs in again once. If that fails too, it answers 503
  `bridge_unavailable`, never a 401 that would sign you out.
- **The Iceberg Data Platform Design System.** The pages follow the platform's design system
  (docs/develop/design-system.md): Doto for the page title, Space Grotesk for other text, pill buttons with a
  held-back tonal blue for the main action, and sentence case throughout, in both themes.
- **Signed in from the user portal.** Opened while you are signed in to Keycloak, for example from the
  user portal's Apps menu, the page signs you in without asking; **Sign in** shows only when Keycloak does
  not know you.
- **Sign-in stays on this site.** Browsers read `/\evil.example` as `//evil.example`, another site, so a
  sign-in link with a backslash in its return address now goes back to the start page instead.
- **Status in colour only on the words.** A status chip keeps a grey border and only its text takes the colour. See the [design system](https://sanderdw.github.io/iceberg-data-platform/develop/design-system/).
- **Live updates keep your place.** While a run is going, the list of runs and the run's page update in place:
  what you picked for a comparison, an open answer and focus stay, and a status that changes is read out. One
  timer runs per page, and it pauses while the tab is hidden.
- **Keyboard and screen readers.** Every field has a visible label (the LLM, the cases, the import, the schedule
  and where a reviewed question goes), the view switch is a row of toggle buttons, messages and errors are read
  out, Dismiss says why it failed, and deleting a question set asks for its name in a dialog instead of a browser
  prompt. Buttons are at least 44px high.
- **MCP client `iceberg-evaluations-mcp`.** The Keycloak client for agents is named after the server
  (`iceberg-evaluations`), as on the platform; `ext-evaluations-mcp` is disabled. Register the server again
  with the new client ID. The extension reads it from `BRIDGE_MCP_CLIENT_ID` and no longer derives it. The
  page shows the MCP address and client ID with a link to [AI
  agents](https://sanderdw.github.io/iceberg-data-platform/ai-agents/), which explains each agent, instead of
  a Claude Code command.
- **Bridge contract 1.0.** Needs the platform 1.0.0 or later (Bridge contract `>=1.0,<2`); it no longer
  starts against a 0.9 platform. A Bridge error keeps its status and code (a 503 or 500 was 502).
- **Account menu.** The header ends the same way as in the administration and user portals: **Read-only** when
  you have the read role in each of your teams, then Settings, Apps and your name. Your name opens your teams and
  roles, **Getting started** (this extension's documentation), the theme switch and **Sign out**. Settings says what
  turning it on and off does and who can change it, and looks the same in every extension.
- **Settings.** Evaluations is now enabled and disabled on the page too: **Settings** › **Environments** in
  the header shows each of your teams' environments, with Enable and Disable for team administrators and a
  link to live evaluation where it is on. It is the same page every extension has. The home page links there
  instead of listing every team environment, and the new-question-set form and the live page say when the
  environment is not enabled, with Enable for team administrators.
- **Apps menu.** Drawing the menu again no longer leaves the previous menu's listeners on the page.
- **Tools renamed:** `save_question_set` is now `create_question_set` and `update_question_set`;
  `compare_models` is `compare_llm_models`; `set_schedule` is `create_schedule` and `update_schedule`,
  with the new `list_schedules`; `get_live` and `set_live` are `get_live_evaluation` and
  `update_live_evaluation`; `review_conversation` is `update_review` (with `status` `dismissed` or
  `open`, was `action`); `promote_to_case` is `promote_review`. 26 tools, were 23.
- **A question set is `question_set` in every tool** (was `id`), and a schedule is `schedule` (was
  `schedule_id`). Paths use `{questionSet}`.
- **REST paths and methods.** `POST /question-sets` only creates, and returns 201;
  `PATCH /question-sets/{questionSet}` changes one. `POST …/compare-llm-models` (was
  `compare-models`). `POST /question-sets/{questionSet}/schedules` creates a schedule (201, no
  `schedule_id` parameter); `PATCH /schedules/{schedule}` changes one and `DELETE /schedules/{schedule}`
  deletes it (was under the question set); `GET /question-sets/{questionSet}/schedules` lists them.
  `PATCH …/live` (was `PUT`) and `PATCH /reviews/{review}` (was `POST`). The operations that start runs
  return 202.
- **REST bodies and responses are camelCase:** `llmModel`, `llmModels`, `targetDatabase`,
  `questionsSql`, `samplePct`, `questionSet`, and in responses `createdAt`, `createdBy`, `updatedAt`,
  `updatedBy`, `triggeredBy`, `startedAt`, `finishedAt`, `nextRunAt`, `lastRun`, `toolCalls`,
  `inputTokens`, `outputTokens`, `durationMs`, `traceId`, `askedAt`, `reviewedBy`, `reviewedAt`,
  `promotedTo`, `lastChecked`, `lastSummary`. The tools keep snake_case parameters.
- **Changes merge.** `update_question_set`, `update_schedule` and `update_live_evaluation` change what
  you give and keep the rest. `set_live` used to put a setting you left out back to its default.
- **Runs.** A finished run has status `success` (was `done`). `triggeredBy` is the person's name, or
  `schedule`; `agent` names the MCP client when an agent started it; `scheduled` and `schedule` say
  whether and which schedule did. Where the results went is `summary.published` (was `published` on the
  run), and the LLMs that answered are `summary.llmModels` (was `summary.models`). A case result's LLM is
  `llmModel` (was `model`). `list_runs` takes `limit` (20 by default, at most 200; was always 50).
- **Comparing runs:** the counts are `change.noAnswer` (was `no_answer`); a case's `change` is still
  `no_answer`.
- **Times** are RFC 3339 strings in UTC with milliseconds, such as `2026-11-24T09:15:02.123Z` (were
  seconds since 1970). A schedule's `nextRunAt` is `null` while it is not enabled.
- **Empty is `null`:** `targetDatabase`, `llmModel`, `error`, `pair`, `traceId`, `note`, `reviewedBy`
  and `promotedTo` are `null` when there is none (were empty texts).
- **Delete.** `delete_question_set` needs `confirm_name`, the question set's exact name
  (`DELETE /question-sets/{questionSet}?confirmName=<name>`), and returns
  `{"deleted": true, "questionSet": "<id>"}`. A run that is still going refuses it with 409
  `run_in_progress` (was `run_active`). Deleting a schedule returns `{"deleted": true, "schedule": "<id>"}`.
- **Schedules and live checks run at most every 5 minutes;** a tighter cron is 422 `invalid_cron`.
- **Environments.** `list_environments` returns `{"environments": [...]}` in REST too (was a bare
  array), each with the team's databases. `enable_environment` and `disable_environment` return the
  environment as `list_environments` shows it: `{team, environment, enabled, enabledBy, databases}`.
  Disabling one that is not enabled is 409 `environment_not_enabled` (was 404). The service account's id
  is no longer returned.
- **`whoami`** returns only what this extension shows about you; `sharedDatabases` is gone.
- **`list_agent_models`** returns `semanticModels` (was `models`).
- **Live evaluation** no longer shows where it stopped reading (`watermark`). `list_reviews` takes
  `limit` (100 by default, at most 500).
- **Errors.** An unknown path is 404 `not_found`, a wrong method 405 `method_not_allowed` and an
  unexpected error 500 `internal_error`, all as `{"error", "code"}`. A run, schedule or review of
  another team is 404 `unknown_run`, `unknown_schedule` or `unknown_review`. Creating a question set in
  a team you are not in is 403 `not_a_member`. Renaming a question set to a name that is taken is 409
  `name_taken` (was an unexpected error).
- `run_evaluation`, `compare_llm_models` and `measure_semantic_model` are marked as reaching outside the
  platform (an LLM provider). `update_live_evaluation` is marked destructive, so an agent asks first:
  switching it off deletes the conversations Conversational BI kept.
- Disabling Evaluations for an environment checks that you administer the team before it ends live
  evaluation there.
- **Conversational BI's evaluation API:** this extension sends `llmModel` and an RFC 3339 `since`, and
  reads `semanticModels`, `llmModel`, `toolCalls`, `inputTokens`, `outputTokens` and `traceId`. It never
  receives who asked a question.
- The OpenAPI contract describes every response and the error body.
- **Apache Ossie 0.3.0.dev0.** The `evaluation_results` semantic model is stored as an [Ossie 0.3.0.dev0](https://github.com/apache/ossie/blob/main/core-spec/spec.md)
  document, with its source `evaluations.case_results`, and is replaced on the next run.

## 0.1.1 - 2026-11-18

- Updated dependencies, including FastAPI 0.162.4, croniter 7.0.0 and uv 0.13.8.

## 0.1.0 - 2026-11-09

- **Question sets with known answers** for Conversational BI, as pydantic-evals YAML with a version
  history, written in the page or through MCP, or imported from the semantic-model skill's
  `<name>.questions.sql`. A case expects a governed query, a refusal, a question back or a polite no.
- **Scored runs:** result_matches, right_metrics, grounded, refused, clarified and declined in
  code, and an optional LLM judge. Runs on demand, on a schedule, or once per LLM to compare models;
  any two runs compared case by case.
- **What the semantic model adds:** one run with it and one where the same LLM has only the table schemas,
  compared on the same checks. Needs `BI_EVAL_SCHEMA_ONLY=true` in Conversational BI.
- **A health gate:** a run where more than 5% of the questions got no answer (rate limits, an outage) is
  not reliable: no pass rate, no comparison, nothing in the result tables.
- **Results in the team's lakehouse:** `evaluations.runs`, `evaluations.case_results` and
  `evaluations.live_scores`, with the semantic model `evaluation_results`.
- **Live evaluation:** a sample of real conversations scored on a schedule, for teams that opt in;
  failures go to a review queue and become regression cases.
- OpenTelemetry: a span per run and per question, with Conversational BI's agent run nested under
  it, and every score as a `gen_ai.evaluation.result` event.
- Needs the platform with Bridge contract 0.1.3 and Conversational BI with the evaluation API.
