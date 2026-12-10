---
name: machine-learning
description: Build, evaluate and explain a machine learning model on a team's Iceberg table with the Machine Learning extension's MCP tools, and write its predictions to Iceberg. Use when a user wants to predict something from their data (churn, fraud, late deliveries, prices, durations), asks whether their data can predict something, wants a model explained, or wants a table scored.
metadata:
  audience: user
---

# Machine Learning on the Iceberg Data Platform

The Machine Learning extension's MCP server (`iceberg-ml`, at `http://localhost:3015/mcp`) profiles a table,
trains and evaluates a model from a plan, and writes predictions to an Iceberg table. Every tool acts with the
signed-in user's team role; runs execute as the team's service account. People follow the same work in the
chat at `http://localhost:3015`; a model's `url` opens its report there.

The person is usually new to machine learning. Your job is the interview and the explaining. The extension's
code computes every finding and figure: you never invent one, and you never write code.

## Connect

```bash
claude mcp add --transport http --client-id iceberg-ml-mcp iceberg-ml http://localhost:3015/mcp
```

On a Kubernetes installation the address is `https://ml.<domain>/mcp`; ask the user for the domain. If the
address does not answer, the extension is not installed: tell the user to run the installer again with
`ICEBERG_EXTENSIONS=ml`, or on Kubernetes to register it and install its chart (`kubernetes-install` skill, or the
documentation's "Add extensions").

## Workflow

1. `whoami`. Nothing runs where Machine Learning is not enabled; a team administrator enables it with
   `enable_environment` (ask the user first).
2. The table: `list_source_tables` for a team database, then `profile_table`. It starts at once, so the profile is
   ready while you ask.
3. The interview, one question at a time, each with its reason:
   - **target**: what do you want to know in advance, and what will you do with it?
   - **row**: what is one row: one customer, one order, one customer per month?
   - **prediction_time**: at what moment is the prediction made? Columns only known later leak the answer.
   - **costs**: which mistake costs more, a false alarm or a miss? It decides the metric and the threshold.
   - **current_practice**: how is it decided today? The bar to beat, next to always guessing. When it is, or
     could be, a column of the table (last year's figure, a rule already applied), ask which column.
4. `profile_table` again with `target` (and `prediction_time` when a date or time column marks that moment),
   then `get_profile` with `wait`, passing the profile's id (the `id` of the run `profile_table` returns). Explain the findings of high severity first, citing their ids
   (`[F-3a9c1d-4]`). Every finding has a `reading`: what the code found, which way it points and what
   follows. Say that in your own words and draw no other conclusion from the numbers. `get_glossary` says
   what every code means in general and gives the concept cards.
   STRONG_PREDICTOR and ONE_FEATURE_DOMINATES are questions for the person: is that column known in time?
5. The plan: start from the profile's `draft`; never put back a column it left out unless the person says it
   is known in time. Choose the metric from the costs (a costly miss: `pr_auc` or `recall`; a costly false
   alarm: `precision` or `roc_auc`; numbers: `mae`, or `rmse` when large errors matter most). When a column
   holds what is decided or estimated today, add `currentPractice: {column}`: the model is then compared with
   it on the same test rows. It needs a number for a number, and the target's own answers for a category.
   Check it with
   `validate_plan` (pass the profile's id as `profile`), save it with `create_plan` and the answers per topic, and explain
   it in plain words.
6. Train with `train_plan` (with `wait`) only after the person approves.
7. `get_model`: the verdict first, and how sure the test score is: `TEST_RESULTS` gives the range it would
   land in with other test rows. With `currentPractice`, say how the model does against what is done today.
   Then why this model (the candidates and the rule); then how to read the results, in counts of real rows. Say that a model finds patterns, not causes. Offer `set_threshold` for a
   yes/no model when the person wants another trade-off between false alarms and misses.
8. `score_table` when the person asks. A model whose verdict is not usable needs `accept_verdict` set to its
   verdict, which only the person decides after reading why. `promote_plan` moves the plan to the next
   environment and trains it there on that environment's data.

## Don't

- Don't make a plan when there is no usable target (TARGET_UNUSABLE), too few rows (FEW_ROWS of high severity),
  or when the person wants causes rather than predictions. Say why.
- Don't quote a figure that no finding or report holds. Don't present the importance of a column as a cause.
- Don't call a model better than its findings' readings do: a lead that can be chance is not a lead, and a
  model that beats always guessing but not what is done today adds nothing yet.
- Don't train or score in acceptance or production, or delete anything, without asking first.
