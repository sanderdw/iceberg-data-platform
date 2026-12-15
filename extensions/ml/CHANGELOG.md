# Changelog

## 0.0.2 - 2026-12-16

- **A table's row count leaves out deleted rows.** The profile, the model report and the sampling check took
  the row count from the snapshot summary, which still counts the rows a position delete removed: a table
  that dbt rebuilt three times showed three times its rows, and training said it read only a third of them.
  When the summary lacks a live count, the runner counts rows before deciding whether to sample.
  If PyIceberg cannot apply equality deletes, the run explains which files need rewriting.
- **Predictions keep their moment.** Scoring with a plan that is tested on its latest rows also writes the
  time column, next to the plan's keys, so each prediction can be joined back to its day.
  If a key or time column shares a name with an output field, scoring adds `source_` until the name is unique.
- **A profile is addressed as a profile.** `get_profile` takes `profile` instead of `run`, the same name
  `validate_plan` uses; both take the profile's id, as `profile_table` returns it. REST is
  `GET /profiles/{profile}`. A profile id that is no profile of your teams is 404 `unknown_profile` on
  `get_profile` and 422 `invalid_profile` on `validate_plan`, no longer `unknown_run`. In the page's
  conversation, `get_profile` and `show_profile` take `profile` too.
- **Catalogs attach with `URI`.** DuckDB 2.0 deprecates `ENDPOINT` on an Iceberg `ATTACH`, so the runner uses `URI`.
  `ENDPOINT` on an S3 secret is unchanged.
- **Images without pip, npm or uv.** The service, runtime and run images install their packages at build time
  only. Base images are pinned by digest.

## 0.0.1 - 2026-12-08

The first release: classification and regression on one table or view, for analysts who are new to machine
learning. Needs the platform 1.0.0 or later (Bridge contract `>=1.0,<2`).

- **A conversation stays yours.** Each person keeps their 500 most recent conversation ids, and nobody else
  can take one over by starting many conversations.
- **Serves its agent skill** at `/workspace/SKILL.md`, without sign-in, so `iceberg_connect.py init` and `update`
  put it in a workspace on people's computers, next to the platform's skills.
- **A launcher restart leaves a run running.** While a run goes on, a launcher that restarts or answers slowly
  doesn't end it as failed; a run that never reports back is stopped at its deadline. Stopping a run while the
  launcher is unreachable answers 503 `unavailable`.
- **The platform sign-in recovers by itself.** When the platform refuses the extension's own token, for example
  after Keycloak's keys change, the extension signs in again once. If that fails too, it answers 503
  `bridge_unavailable`, never a 401 that would sign you out.
- **Signed in from the user portal.** Opened while you are signed in to Keycloak, for example from the
  user portal's Apps menu, the page signs you in without asking; **Sign in** shows only when Keycloak does
  not know you.
- **Sign-in stays on this site.** Browsers read `/\evil.example` as `//evil.example`, another site, so a
  sign-in link with a backslash in its return address now goes back to the start page instead.
- **The chat.** An agent interviews you one question at a time (target, row, prediction time, costs, current
  practice), profiles the table while it asks, explains the findings with smart citation chips (`[F-…]`) that
  open unified visual Bento evidence cards (also for a profile or report the agent read without showing it), proposes a plan and explains it. **Approve and train** and **Use
  anyway** are buttons only you can press; Approve and train stays in the plan panel left of the conversation, which
  keeps its full height and width; there you follow the training step by step while it runs. A reload keeps the conversation: the chat
  reconnects to its thread and the runtime replays it. Findings are named by what they mean, never by their id. Cards for the profile, visual findings, the plan, concepts, the
  comparison of candidates, the cut-off slider, and interactive Chart.js end-result visualizations (forecast vs
  actuals with a 10%–90% prediction band, residuals and feature importance) via CopilotKit Open Generative UI
  using a locally served Chart.js bundle. Every chart says which view it shows to a screen reader and lists its
  numbers under **Show the data**. A cut-off that cannot be saved says why. On a phone, Your plans starts folded
  above the chat.
- **The Iceberg Data Platform Design System.** The app follows the platform's design system
  (docs/develop/design-system.md). Charts use its six series colours in a fixed order (blue first, then orange)
  in both themes, with straight lines and bars at most 48px wide; a red bar marks only an error. The model's big
  number is in Doto, with a full stop that cannot be read as a comma. The threshold slider is a grey track,
  blue up to the cut-off. The finding cards under **Every finding** sit apart. A light page opens light,
  without a flash of dark.
- **Profiles.** Findings computed by code, each with an id, a severity and its evidence: leakage, strong
  predictors, identifiers, free text, mostly empty and constant columns, rare targets, duplicates, repeated
  entities, time columns, columns known only afterwards, few rows, sampling, and an unusable target. A drafted
  plan leaves out what would leak or cannot help. A plan whose metric cannot judge the target, such as recall for a choice between three
  answers, is refused when it is checked, saved or trained, with the metrics that fit.
- **Findings say what they mean.** Every finding has a `reading`: what the code found in your table, which way
  it points and what follows, written by code from the evidence. The agent rephrases it and may not add a
  direction, a comparison or a consequence. The finding cards, the API, the MCP tools and `ml.findings` show it.
- **Training.** A baseline, a linear model and XGBoost with cross-validation and a random search; a split in
  time, by entity or stratified; preprocessing fitted on the training part only; the test part used once. The
  simplest candidate within one standard deviation of the best is chosen. Calibration, a cut-off from your
  costs, results per group and a learning curve.
- **An honest verdict.** *Usable*, *weak*, *not better than guessing*, *not better than what you do today* or
  *suspicious*. The report gives the range the test score would land in with other test rows, and a lead over
  always guessing that can be chance does not count. A plan can name the column that holds today's estimate or
  decision (`currentPractice`), and the model is compared with it on the same test rows. With ROC AUC, a model
  is usable from an AUC of 0.7. A check is listed as clear only when it ran.
- **Results in your lakehouse.** `ml.runs` (with the range of the test score), `ml.metrics`, `ml.findings`,
  `ml.feature_importance` and `ml.models`, and the semantic model `ml_results`. Model files are JSON, never
  pickle.
- **Scoring.** Predictions with their probability and the three strongest reasons per row, in a new table with
  Produced-by and lineage. A model that is not usable scores only when you accept its verdict, and then
  carries a quality warning.
- **Promotion.** A plan moves to acceptance and production and is trained there on that environment's data;
  the report compares the new model with the one it replaces.
- **REST API and MCP server** with 25 tools (Keycloak client `iceberg-ml-mcp`), and the `machine-learning` agent
  skill.
- **Runs** are isolated containers (Kubernetes Jobs on Kubernetes) without internet, as the team's service
  account. Helm chart `iceberg-ml`.

### Agent evaluation

34 cases on 18 trap tables (`evals/cases.yaml`). The last full run (`scripts.agent_eval --release`, 2026-11-29)
measured the first 30 cases 3 times each, with Claude Sonnet 5.5 as the agent and the judge, before findings
had readings, ranges and the comparison with what you do today. No conversation errored.

| Layer | Pass rate |
| --- | --- |
| Findings | 96.0% |
| Plan | 90.0% |
| Narration | 23.3% |
| Judge | 53.3% |

The judge caught 100% of the wrong paragraphs of the judge set and passed 89% of the right ones, so the run
counts. 5 of the 30 cases passed every layer in all three runs. Most narration failures were `terms_explained`
(46 of 90 conversations): a term used before its card or explanation. Most judge failures were `follows` (23),
a sentence that does not follow from the findings it cites. In the chat, an answer with a figure that no
cited finding holds is sent back once (46 times in this run) before the person sees it.

The four cases about what you do today ran once on 2026-12-01 with Gemini 4 Neon as the agent and no judge: all
four passed the findings, plan and narration layers, without a retry.
