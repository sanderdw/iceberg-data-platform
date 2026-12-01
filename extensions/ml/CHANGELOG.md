# Changelog

## 0.1.0

The first release: classification and regression on one table or view, for analysts who are new to machine
learning. Needs the platform 1.0.0 or later (Bridge contract `>=1.0,<2`).

- **The chat.** An agent interviews you one question at a time (target, row, prediction time, costs, current
  practice), profiles the table while it asks, explains the findings with smart citation chips (`[F-…]`) that
  open unified visual Bento evidence cards, proposes a plan and explains it. **Approve and train** and **Use
  anyway** are buttons only you can press. Cards for the profile, visual findings, the plan, concepts, the
  comparison of candidates, the cut-off slider, and interactive Chart.js end-result visualizations (forecast vs
  actuals with a 10%–90% prediction band, residuals and feature importance) via CopilotKit Open Generative UI
  using a locally served Chart.js bundle.
- **Profiles.** Findings computed by code, each with an id, a severity and its evidence: leakage, strong
  predictors, identifiers, free text, mostly empty and constant columns, rare targets, duplicates, repeated
  entities, time columns, columns known only afterwards, few rows, sampling, and an unusable target. A drafted
  plan leaves out what would leak or cannot help.
- **Training.** A baseline, a linear model and XGBoost with cross-validation and a random search; a split in
  time, by entity or stratified; preprocessing fitted on the training part only; the test part used once. The
  simplest candidate within one standard deviation of the best is chosen. Verdicts *usable*, *weak*, *not
  better than the baseline* and *suspicious*. Calibration, a cut-off from your costs, results per group and a
  learning curve.
- **Results in your lakehouse.** `ml.runs`, `ml.metrics`, `ml.findings`, `ml.feature_importance` and
  `ml.models`, and the semantic model `ml_results`. Model files are JSON, never pickle.
- **Scoring.** Predictions with their probability and the three strongest reasons per row, in a new table with
  Produced-by and lineage. A model that is not usable scores only when you accept its verdict, and then
  carries a quality warning.
- **Promotion.** A plan moves to acceptance and production and is trained there on that environment's data;
  the report compares the new model with the one it replaces.
- **REST API and MCP server** with 25 tools, and the `machine-learning` agent skill.
- **Runs** are isolated containers (Kubernetes Jobs on Kubernetes) without internet, as the team's service
  account. Helm chart `iceberg-ml`.

### Agent evaluation

The release run (`scripts.agent_eval --release`) on 2026-11-29: the 30 cases 3 times each, with Claude Sonnet 5.5
as the teacher and the judge. No conversation errored.

| Layer | Pass rate |
| --- | --- |
| Findings | 96.0% |
| Plan | 90.0% |
| Narration | 23.3% |
| Judge | 53.3% |

The judge caught 100% of the wrong paragraphs of the judge set and passed 89% of the right ones, so the run
counts. 5 of the 30 cases passed every layer in all three runs. Most narration failures are `terms_explained`
(46 of 90 conversations): a term used before its card or explanation. Most judge failures are `follows` (23),
a sentence that does not follow from the findings it cites. In the chat, an answer with a figure that no
cited finding holds is sent back once (46 times in this run) before the person sees it.
