# Decisions for the Machine Learning extension

The design is in the platform repository's `ml-extension-design.md`, from an interview with the owner.
This file records what the spikes found and the choices made while building, with the evidence.

## Spikes (2026-11-28, platform 1.0.0, Bridge contract 1.0.0)

The spikes ran against the running platform as the extension's own service account: the demo team
enabled Machine Learning in development, and tokens came from `POST /automation-principals/{id}/tokens`.
PyIceberg 0.12.0, DuckDB 2.0.1, scikit-learn 1.9.1, XGBoost 3.4.1, Python 3.14.

### 1. A model file that cannot run code when it is loaded

Release 1 offers three kinds of model, so each has a plain data format:

| Model | Stored as | Loaded with |
| --- | --- | --- |
| Gradient boosting (XGBoost) | XGBoost's own JSON, `Booster.save_raw("json")` | `Booster.load_model(bytearray(...))` |
| Logistic regression (binary and multiclass) | The extension's own JSON: coefficients, intercept, classes | numpy: `X @ coef.T + intercept`, then the logistic or softmax function |
| Linear regression (Ridge) | The extension's own JSON: coefficients and intercept | numpy: `X @ coef + intercept` |
| Baseline | The extension's own JSON: the most common class with the class shares, or the mean | Constant |

Every format round-tripped with a maximum difference of 0.0 against the fitted model's own
predictions, on 20,000 rows and 12 features, binary and three classes. XGBoost's per-row
contributions (`pred_contribs`) come from the JSON-loaded booster and sum to the margin, so "why
this prediction" needs no extra library. 300 trees of depth 6 are 1.7 MB of JSON; the 50 MB limit
is far away.

**Decision:** no pickle, joblib, skops or ONNX. skops would need a list of trusted types kept in step
with scikit-learn, and ONNX brings a converter and a runtime for three model kinds that numpy predicts
exactly. The fitted preprocessing (column roles, means, scales, category levels, date parts) is the
extension's own JSON too. Loading a model reads JSON only.

### 2. A model file as a binary column in Iceberg

A table with a `binary` column took single rows of 5, 20 and 50 MB of random bytes: appends took
0.5 s each and reading one row back with a filter on the model id 0.1–0.2 s, byte for byte the same.
Each append is one data file (52 MB for the 50 MB row). **Decision:** `ml.models` holds the file in a
binary column, one row per model, as designed. The runner caps a model file at 50 MB
(`ML_MAX_MODEL_MB`).

### 3. How fast a profile run is

The largest demo table, `ai_flights.flights`, is 12,000 rows and 22 columns (2 MB in Arrow). Importing
numpy, scikit-learn and XGBoost takes 1.3 s, reading the table 0.14 s, null and distinct counts of all
columns 0.01 s, and mutual information of 6 columns on 50,000 rows 0.3 s. A container of the Python
image starts in about 2 s. A profile of a table this size takes a few seconds, well within the
interview. Larger tables are profiled on a sample of at most 200,000 rows (`ML_PROFILE_ROWS`) after
counting all rows from the table's metadata, so a profile stays within about half a minute. The time
of the real runner image is checked again in step 3.

### 4, 5 and 6. Cited narration, the judge, and the signals for `covered` and `terms_explained`

These need an LLM. They are answered in the section "Agent and narration" below, with the numbers.

### 7. Reading a view for training

The demo database has no views. In a spike namespace, a view created with DuckDB (`CREATE VIEW` on an
attached Polaris catalog) is stored with a `duckdb` SQL representation, and DuckDB reads it:
`SELECT count(*)` returned the expected 666 rows. A view created through the REST API with only a
`spark` representation is refused by DuckDB with *"no SQL representation with dialect 'duckdb'"*.

**Decision:** tables are read with PyIceberg; views with DuckDB in the runner. A view without a
DuckDB representation is refused with the code `view_dialect` and a message that says which dialects
it has. DuckDB's own credential vending hands out the host-facing storage address, which a run cannot
reach, so the runner reads a view the way the platform's notebooks read a table: it attaches with
`ACCESS_DELEGATION_MODE 'none'`, finds the tables the view's SQL reads, loads each one with PyIceberg
for its vended credentials and installs a DuckDB S3 secret per table location on the internal storage
endpoint. A view on a view is followed up to 3 levels.

## Agent and narration (2026-11-28)

All numbers come from the agent evaluation (`scripts/agent_eval.py`) on the 30 cases of `evals/cases.yaml`,
with `openrouter:anthropic/claude-sonnet-5.5` as the teacher's LLM and as the judge, against the running
platform. Reports are in `eval-reports/` (not in Git).

### 4. Cited narration

The LLM keeps to paragraphs with citations: in the first full run every final answer cited findings, and
the code checks failed 26 answers out of about 120 (22 of 30 conversations had a retry). Nearly all were not
invented figures but figures the agent had no finding to cite: the row count, the class shares, a column's
AUC, a plan's test share. **Decision:** every profile now has three findings that only describe, of severity
`info`: `TABLE_SUMMARY` (rows, columns, their names, rows profiled), `TARGET_SUMMARY` (the classes with counts
and shares, or the spread) and `RELATIONS` (each column's AUC or R² alone). The check also accepts the
numbers of the saved plan (the test share and 1 minus it, the costs), the person's own answers, dates, and
the figures in the fixed meaning of a cited code ("AUC from 0.5, no better than guessing"); `cited` applies
only to paragraphs with a figure from the data. With these, the second run had 18 retries in 30
conversations: about one false retry in every two conversations, all resolved by the one retry. A retry
costs one more LLM call of the same size.

### 5. The judge

Claude Sonnet 5.5 at temperature 0 caught 100% of the wrong paragraphs in `evals/judge_set.yaml` and passed
89% of the right ones, in both runs: reliable by the 90% rule. A first version judged whole answers and
rejected right paragraphs for facts about the plan; it now gets one paragraph, the findings it cites with
their severity and the fixed meaning of each code, and is told that the plan, the person's answers,
rounding and advice are outside its task. It costs about 130,000–200,000 tokens per run of 30 cases (3–4% of
the run; the teacher takes the rest, 4.6–4.9 million).

What the judge rejects most is an absence: "no column leaks", "no overfitting", cited to a finding that
holds something else. That is a fact the code knew but did not state. **Decision:** `TABLE_SUMMARY` lists
under `clear` the codes the profile checked for and did not find, and `TEST_RESULTS` the codes the training
run checked for and did not find, so "no column leaks [F-…]" cites a finding that says so.

### 6. `covered` and `terms_explained`

`covered` works on the tool signal: the agent called `show_finding` or cited every high finding before its
plan in every conversation that made one. `terms_explained` does not: the agent called `show_concept` in 28
of 30 conversations (110 cards in all) but often for another term than the one it used first, or after it,
and it explained most terms in the sentence itself ("cross-validation (several rounds of learning on one
part and checking on another)"). On the card alone, 23 of 30 conversations failed. **Decision:** the check
reads the text too. A term counts as explained when its card was shown by that turn, or when the sentence
that first uses it explains it: a parenthesis, ", which", ":", a dash, or "means", "is when", "is a" right
after the term. Only the first use counts. The instructions ask for both: the card, and a short
explanation in the sentence.

### The release run

After these changes the 12 cases that had failed in the second full run were run again: narration 66.7% (8.3% for these
cases before), judge 58.3%, findings 100%, plan 91.7%. The judge's rejections were now mostly real mistakes,
such as claiming that all three candidates fell within the tolerance when one did not. A first attempt at the
full release run stopped on the LLM provider's spending limit; the evaluation now records such a conversation as
an error, leaves it out of the pass rates and calls the run not reliable when more than 5% fail.

The release run on 2026-11-29 (every case 3 times, no errors): findings 96.0%, plan 90.0%, narration 23.3%,
judge 53.3%; the judge set 100% of the wrong paragraphs caught and 89% of the right ones passed. Narration fails
mostly on `terms_explained` (46 of 90 conversations) and the judge mostly on `follows` (23). The runs
`--without-findings` and `--personas` are still to do.

## Choices while building

- **Profile rules from real data.** On `ai_flights.flights`, `scheduled_arrival` was flagged as known
  after the prediction time; columns whose name says they were planned (`scheduled`, `planned`, `due`,
  `expected`, `estimated`, `deadline`, `booked`, `target` as a word of the name) are exempt from
  `KNOWN_AFTER_PREDICTION_TIME`. A delay at departure predicted the arrival delay strongly but
  below the leakage limit, so the new `STRONG_PREDICTOR` (AUC ≥ 0.9 or R² ≥ 0.85) asks the person whether
  that column is known in time. `route_id` repeated in a few rows looked like an entity; `REPEATED_ENTITY`
  needs at least 5% of the rows repeated (`ENTITY_SHARE`). The column the person names as the moment of
  prediction is the `TIME_COLUMN` when it spans at least a day, even though a column found by itself needs 30
  days and 10 values: the demo flights span less than 30 days. Leakage is AUC ≥ 0.98 or R² ≥ 0.97.
- **Operations not in the design.** `list_source_tables` (the tables and views of a team database, from Polaris),
  `get_glossary` (the meaning of every code and the concept cards, for outside agents), `delete_plan`
  (tests and the agent evaluation clean up after themselves) and the run kind `delete`, which removes a
  model's row from `ml.models` as the team's service account.
- **Approval is a button.** In the chat, Approve and train and Use anyway are buttons; the chat agent has
  no tool for training or for accepting a verdict, so it cannot approve for the person. Through MCP the
  calling agent asks the person, as the skill says, and `train_plan` records the caller as the approver.
- **The chat runs two of the four checks.** `grounded` and `cited` run on every answer, with one retry.
  `covered` and `terms_explained` need the whole conversation and run in the agent evaluation only.
- **The installer and `LLM_MODEL`.** Setting `LLM_MODEL` alone used to add Conversational BI. With Machine
  Learning it is also the chat's LLM, so it implies Conversational BI only when `ICEBERG_EXTENSIONS` is
  not set.

## An honest verdict (2026-12-01)

A review asked what a person who is new to machine learning would misread without anyone noticing. Three
answers were built. None of them needs an LLM, so they are tested in `tests/test_verdict.py`; the agent evaluation
has not been run again, so their effect on the narration and judge pass rates is not measured yet.

- **Readings.** The release run failed `follows` in 23 of 90 conversations, mostly real mistakes such as saying
  that all three candidates were within the tolerance when one was not. The cause is that a finding held numbers
  and the LLM drew the conclusion. Now `runner/readings.py` writes the conclusion from fixed sentences per code,
  and `MODEL_CHOSEN` lists the candidates `within` and `outside` the tolerance. The teacher's instructions and the
  judge's question changed from "does it follow from the evidence" to "does it say the reading and nothing
  more". The narration check accepts the figures of a cited finding's reading.
- **`clear` lists only checks that ran.** A model that was not better than the baseline was listed as "not weak"
  and "no overfitting", and a run without a learning curve as "more rows would not help". The verdict codes are
  now clear only for a usable model, and each other check only when it could have found something.
- **Ranges by redrawing the test rows.** 200 redraws, the 95% range, a fixed seed. Rows of a time split are
  drawn as runs of n^(1/3) neighbours and rows of a group split as whole groups, because drawing them one by one
  makes every figure look surer than it is. A model is better than the baseline only when the low end of its
  lead is above 0. On `weak_signal` (800 test rows, AUC 0.54) the range is 0.50 to 0.58.
- **Usable with ROC AUC starts at 0.7.** Skill 0.15 on ROC AUC is an AUC of 0.575, because guessing already
  scores 0.5. Below 0.7 an AUC is commonly read as poor discrimination (Hosmer and Lemeshow), so the bar for ROC
  AUC is a skill of 0.4. `repeated_entity` (AUC 0.64) and `time_order` (0.62) came out weak; their signal was
  made stronger, because those traps are about the split, not about a weak model.
- **Current practice is a column.** The interview asked how it is decided today, and nothing used the answer.
  A plan names the column (`currentPractice`); the code never guesses it. A number is compared by the plan's
  metric. A yes or no is compared by the cost of its mistakes at the model's cut-off, with the plan's costs,
  because today's column is a decision and not a probability. The comparison needs a value in at least half of
  the test rows and in 30 of them; with fewer the run fails before it trains.
- **Not changed.** The rule that chooses a candidate still uses the spread of the best one's fold scores, not
  the difference per fold. The cut-off slider still reads the test part.
