"""A training run: from an approved plan to a model, its evaluation, its findings and its tables.

1. Read the source (a sample above the row limit, finding SAMPLED) and profile it again with the
   plan's target, so the run's findings describe exactly the data it trained on.
2. Split once: by time (the latest rows are the test part), by group (no entity on both sides) or at
   random (classes keep their shares). The test part is used once, at the end.
3. Fit the fixed preprocessing on the training part only.
4. Cross-validate every candidate on the training part: the baseline, a linear model with a small
   grid of strengths, XGBoost with a random search within the plan's time budget.
5. Choose by rule (evaluate.choose), refit every candidate on the whole training part, and score each
   once on the test part. The verdict, calibration, segments, learning curve and threshold follow.
6. Say how sure the figures are: the test rows are redrawn 200 times (evaluate.resamples) for the range
   of the test score and of the model's lead over the baseline. When the plan names what is done today
   (`currentPractice`), the model is compared with that column on the same test rows, the same way.
"""

import json
import time

import numpy as np
import pyarrow as pa

from runner import evaluate, lakehouse, models
from runner.columns import as_float
from runner.columns import kind as kind_of
from runner.features import Preprocessing
from runner.findings import Findings
from runner.profile import labels, profile
from runner.source import SourceError, read

FOLDS = 5
SEARCH_ROWS = 100_000
LINEAR_STRENGTHS = {"classification": (0.01, 0.1, 1.0, 10.0), "regression": (100.0, 10.0, 1.0, 0.1)}
FIRST_TRIAL = {"n_estimators": 200, "max_depth": 4, "learning_rate": 0.1, "subsample": 0.9, "colsample_bytree": 0.9,
               "min_child_weight": 1, "reg_lambda": 1.0}
SPACE = {"n_estimators": (100, 200, 400, 800), "max_depth": (2, 3, 4, 5, 6, 8),
         "learning_rate": (0.03, 0.05, 0.1, 0.2), "subsample": (0.6, 0.8, 1.0), "colsample_bytree": (0.6, 0.8, 1.0),
         "min_child_weight": (1, 3, 10), "reg_lambda": (0.5, 1.0, 5.0)}
DEFAULT_METRIC = {"binary": "roc_auc", "imbalanced": "pr_auc", "multiclass": "log_loss", "regression": "mae"}
ONE_FEATURE = 0.6
OVERFIT_SKILL = 0.25
MAX_INSPECTION_POINTS = 400
SEED = 0


class TrainError(SourceError):
    pass


# The target

def target(table, plan):
    """(y, classes, positive, keep): y as class codes or floats, the rows that have a target."""
    column = table.column(plan["target"])
    rule = plan.get("targetRule")
    if plan["problem"] == "regression":
        y = as_float(column)
        keep = ~np.isnan(y)
        return y[keep], [], None, keep
    if rule:
        values = as_float(column)
        keep = ~np.isnan(values)
        text = np.where(values > rule["above"], "true", "false").astype(object)
    else:
        text = labels(column)
        keep = text != np.array(None)
    text = text[keep].astype(str)
    classes = sorted(set(text))
    if len(classes) < 2:
        raise TrainError("The target has one value only in these rows, so there is nothing to predict.",
                         "target_unusable")
    positive = None
    if len(classes) == 2:
        positive = str(plan.get("positiveClass") or ("true" if "true" in classes else classes[1]))
        if positive not in classes:
            raise TrainError(f"The positive class {positive!r} does not occur in the target.", "invalid_plan")
        classes = [c for c in classes if c != positive] + [positive]
    index = {c: i for i, c in enumerate(classes)}
    return np.array([index[v] for v in text], dtype=int), classes, positive, keep


# The split

def split(table, y, plan, problem, rng):
    n = table.num_rows
    spec = plan["split"]
    share = float(spec.get("test", 0.2))
    order = np.arange(n)
    if spec["kind"] == "time":
        moments = as_float(table.column(spec["column"]))
        moments = np.where(np.isnan(moments), -np.inf, moments)
        order = np.argsort(moments, kind="stable")
        cut = round(n * (1 - share))
        train, test = order[:cut], order[cut:]
        info = {"kind": "time", "column": spec["column"], "testFrom": str(table.column(spec["column"])[
            int(test[0])].as_py()) if test.size else None}
        return np.sort(train), np.sort(test), info, order[:cut], order[cut:]
    if spec["kind"] == "group":
        groups = np.array([str(v) for v in table.column(spec["column"]).to_pylist()], dtype=object)
        unique = rng.permutation(np.unique(groups))
        chosen = set(unique[: max(1, round(len(unique) * share))])
        mask = np.array([g in chosen for g in groups])
        return np.flatnonzero(~mask), np.flatnonzero(mask), {"kind": "group", "column": spec["column"],
                                                             "groups": len(unique), "testGroups": len(chosen)}, \
            None, None
    from sklearn.model_selection import train_test_split

    stratify = y if problem == "classification" and np.bincount(y).min() >= 2 else None
    train, test = train_test_split(np.arange(n), test_size=share, random_state=SEED, stratify=stratify)
    return np.sort(train), np.sort(test), {"kind": "random", "stratified": stratify is not None}, None, None


def folds_for(kind, y, groups, problem, n):
    from sklearn.model_selection import GroupKFold, KFold, StratifiedKFold, TimeSeriesSplit

    if kind == "time":
        return list(TimeSeriesSplit(n_splits=FOLDS).split(np.zeros(n)))
    if kind == "group":
        return list(GroupKFold(n_splits=min(FOLDS, len(np.unique(groups)))).split(np.zeros(n), y, groups))
    if problem == "classification" and np.bincount(y).min() >= FOLDS:
        return list(StratifiedKFold(FOLDS, shuffle=True, random_state=SEED).split(np.zeros(n), y))
    return list(KFold(FOLDS, shuffle=True, random_state=SEED).split(np.zeros(n)))


# Cross-validation and search

def cross_validate(candidate, params, X, y, folds, problem, classes, metric, kind):
    values, oof = [], np.full((len(y), len(classes)) if problem == "classification" else len(y), np.nan)
    for train, valid in folds:
        if problem == "classification" and len(np.unique(y[train])) < len(classes):
            continue  # a fold without every class says nothing about the others
        fitted = models.fit(candidate, X[train], y[train], problem, classes, params, SEED)
        predicted = models.predict(candidate, fitted, X[valid], problem, classes)
        oof[valid] = predicted
        value = evaluate.score(metric, y[valid], predicted)
        if value is not None:
            values.append(value)
    if not values:
        return {"mean": None, "std": None, "folds": [], "oof": oof}
    return {"mean": float(np.mean(values)), "std": float(np.std(values)), "folds": values, "oof": oof}


def search(X, y, folds, problem, classes, metric, kind, budget_seconds, max_trials, rng, log):
    """CV of every candidate. The linear model tries a few strengths; XGBoost a random search in the budget."""
    results, started = {}, time.monotonic()
    results["baseline"] = {**cross_validate("baseline", {}, X, y, folds, problem, classes, metric, kind), "params": {},
                           "trials": 1}
    best = None
    for strength in LINEAR_STRENGTHS[problem]:
        found = cross_validate("linear", {"strength": strength}, X, y, folds, problem, classes, metric, kind)
        if found["mean"] is not None and (best is None or evaluate.better(metric, found["mean"], best["mean"])):
            best = {**found, "params": {"strength": strength}}
    results["linear"] = {**(best or {"mean": None, "std": None, "folds": [], "oof": None, "params": {}}),
                         "trials": len(LINEAR_STRENGTHS[problem])}
    log(f"Linear model: {metric} {results['linear']['mean']}")
    best, trials, stopped = None, 0, False
    while trials < max_trials:
        if trials and time.monotonic() - started > budget_seconds:
            stopped = True
            break
        params = FIRST_TRIAL if trials == 0 else {k: (v[rng.integers(len(v))]) for k, v in SPACE.items()}
        params = {k: (v.item() if hasattr(v, "item") else v) for k, v in params.items()}
        found = cross_validate("xgboost", params, X, y, folds, problem, classes, metric, kind)
        trials += 1
        if found["mean"] is not None and (best is None or evaluate.better(metric, found["mean"], best["mean"])):
            best = {**found, "params": params}
    results["xgboost"] = {**(best or {"mean": None, "std": None, "folds": [], "oof": None, "params": {}}),
                          "trials": trials, "stoppedByBudget": stopped}
    log(f"XGBoost: {trials} trials, best {metric} {results['xgboost']['mean']}")
    return results


def metric_for(plan, kind, classes, y):
    if plan.get("metric"):
        return plan["metric"], "plan"
    if kind == "binary":
        minority = np.bincount(y).min() / len(y)
        return (DEFAULT_METRIC["imbalanced"], "imbalance") if minority < 0.2 else (DEFAULT_METRIC["binary"], "default")
    return DEFAULT_METRIC[kind], "default"


# What is done today: a column of the table that holds today's answer, to compare the model with.

MIN_PRACTICE_ROWS = 30
MIN_PRACTICE_SHARE = 0.5


def practice_values(table, plan, problem, classes):
    """Today's answer per row from the plan's currentPractice column: numbers (regression) or class codes
    (classification); NaN or -1 where the column is empty."""
    name = plan["currentPractice"]["column"]
    column = table.column(name)
    if problem == "regression":
        if kind_of(column.type) not in ("number", "integer"):
            raise TrainError(f"{name} is not a number, so it cannot be compared with a predicted number. Current "
                             f"practice needs a column that holds today's estimate of {plan['target']}.",
                             "invalid_plan")
        return as_float(column)
    text = labels(column)
    known = {c: i for i, c in enumerate(classes)}
    if set(classes) == {"false", "true"}:
        known.update({"0": known["false"], "1": known["true"]})
    unknown = sorted({str(v) for v in text if v is not None} - set(known))
    if unknown:
        raise TrainError(f"{name} holds {', '.join(unknown[:3])}, which the target {plan['target']} never is "
                         f"({', '.join(classes[:5])}). Current practice needs a column with the same answers as the "
                         "target.", "invalid_plan")
    return np.array([known[str(v)] if v is not None else -1 for v in text], dtype=float)


def practice_rows(values, problem, plan):
    """The test rows that have an answer of today; too few is an error, before any model is trained."""
    have = ~np.isnan(values) if problem == "regression" else values >= 0
    if have.sum() < max(MIN_PRACTICE_ROWS, MIN_PRACTICE_SHARE * len(values)):
        raise TrainError(f"Only {int(have.sum())} of the {len(values)} test rows have a value in "
                         f"{plan['currentPractice']['column']}: too few to compare the model with what is done "
                         "today. Fill the column, or take currentPractice out of the plan.", "invalid_plan")
    return have


def cost_per_row(y, flagged, costs):
    return float((costs["falsePositive"] * (flagged & (y == 0)).sum() +
                  costs["falseNegative"] * (~flagged & (y == 1)).sum()) / max(len(y), 1))


def counts(y, flagged):
    return {"flagged": int(flagged.sum()), "correct": int((flagged & (y == 1)).sum()),
            "wrong": int((flagged & (y == 0)).sum()), "missed": int((~flagged & (y == 1)).sum()), "rows": len(y)}


def compare_practice(plan, kind, metric, y_test, predicted, values, have, threshold, split_kind, test_order,
                     test_groups):
    """The chosen model next to what is done today, on the test rows that have both.

    A number is compared by the plan's metric. A yes/no answer is compared by what the mistakes cost per row, with
    the plan's costs (1 and 1 without them) and the model at its suggested cut-off: today's column is a decision,
    not a probability, so the decisions are compared. More than two classes are compared by the share right.
    """
    y, today = y_test[have], values[have]
    order = groups = None
    if split_kind == "time" and test_order is not None:
        rank = np.empty(len(y_test))
        rank[test_order] = np.arange(len(y_test))
        order = np.argsort(rank[have], kind="stable")
    if split_kind == "group" and test_groups is not None:
        groups = test_groups[have]
    found = {"column": plan["currentPractice"]["column"], "rows": int(have.sum()), "testRows": len(y_test)}
    if kind == "regression":
        mine = predicted[have]
        measure, higher = metric, evaluate.HIGHER[metric]

        def score_of(name, index):
            return evaluate.score(metric, y[index], (mine if name == "model" else today)[index])
    elif kind == "binary":
        costs = plan.get("costs") or {"falsePositive": 1, "falseNegative": 1}
        mine, theirs = predicted[have][:, 1] >= threshold, today == 1
        measure, higher = "cost", False
        found.update(costs=costs, threshold=threshold, counts={"model": counts(y, mine), "practice": counts(y, theirs)})

        def score_of(name, index):
            return cost_per_row(y[index], (mine if name == "model" else theirs)[index], costs)
    else:
        mine = predicted[have].argmax(axis=1)
        measure, higher = "accuracy", True

        def score_of(name, index):
            return float(((mine if name == "model" else today)[index] == y[index]).mean())
    everything = np.arange(len(y))
    model, practice = score_of("model", everything), score_of("practice", everything)
    redrawn = evaluate.redraw(score_of, ("model", "practice"),
                              evaluate.resamples(len(y), split_kind, SEED, order, groups))
    gap = evaluate.lead(higher, model, practice, redrawn["model"], redrawn["practice"])
    shown = gap["low"] > 0 if gap["low"] is not None else gap["value"] > 0
    return {**found, "measure": measure, "higherIsBetter": higher, "model": model, "practice": practice, "gap": gap,
            "shown": bool(shown), "level": evaluate.LEVEL}


def practice_evidence(found):
    evidence = {"measure": found["measure"], "higherIsBetter": found["higherIsBetter"], "model": found["model"],
                "currentPractice": found["practice"], "rows": found["rows"], "testRows": found["testRows"],
                "gap": found["gap"], "level": found["level"]}
    if found.get("counts"):
        evidence.update(costs=found["costs"], threshold=found["threshold"], modelCounts=found["counts"]["model"],
                        practiceCounts=found["counts"]["practice"])
    return evidence


def train(job, token, catalogs, log):
    plan, limits = job["plan"]["document"], job["limits"]
    findings = Findings(job["runId"])
    started = time.time()
    rng = np.random.default_rng(SEED)
    problem = plan["problem"]
    log(f"Reading {'.'.join(job['source']['namespace'])}.{job['source']['table']}")
    columns = list(dict.fromkeys([plan["target"], *plan["features"]["include"], *(plan.get("keys") or []),
                                  *([plan["split"]["column"]] if plan["split"].get("column") else []),
                                  *([plan["predictionTime"]] if plan.get("predictionTime") else []),
                                  *([plan["currentPractice"]["column"]] if plan.get("currentPractice") else [])]))
    source = read(catalogs(job["source"]["database"]), job, token, limits["maxRows"])
    missing = [c for c in columns if c not in source.data.column_names]
    if missing:
        raise TrainError(f"The table has no column {', '.join(missing)} any more. Profile it again and update the "
                         "plan.", "column_missing")
    if source.sampled:
        findings.add("SAMPLED", evidence={"rows": source.rows, "rowsUsed": source.data.num_rows,
                                          "limit": limits["maxRows"]}, suggestion={"action": "none"})
    log(f"Read {source.data.num_rows:,} of {source.rows:,} rows")
    profiled = profile(source, findings, target=plan["target"], prediction_time=plan.get("predictionTime"),
                       examples=0, max_columns=limits["maxColumns"])
    table = source.data
    y, classes, positive, keep = target(table, plan)
    table = table.filter(pa.array(keep))
    kind = evaluate.task(problem, classes)
    metric, reason = metric_for(plan, kind, classes, y)
    if metric not in evaluate.METRICS[kind]:
        question = {"binary": "a yes/no question", "multiclass": f"a choice between {len(classes)} answers",
                    "regression": "a number"}[kind]
        raise TrainError(f"{metric} cannot judge {question}, which is what {plan['target']} is. Change the plan's "
                         f"metric to one of {', '.join(evaluate.METRICS[kind])}.", "invalid_plan")
    features = [c for c in plan["features"]["include"] if c != plan["target"]]
    if not features:
        raise TrainError("The plan uses no columns to predict from.", "invalid_plan")
    if table.num_rows < 2 * FOLDS + 10:
        raise TrainError(f"Only {table.num_rows} rows have a target: too few to train and test a model.",
                         "too_few_rows")
    train_rows, test_rows, split_info, time_order, test_time_order = split(table, y, plan, problem, rng)
    if not test_rows.size or not train_rows.size:
        raise TrainError("The split left no rows on one side. Choose another split.", "invalid_plan")
    # How the test rows depend on each other, for the redraws: their order in time, or the group of each.
    test_order = test_groups = None
    if test_time_order is not None:
        position = {row: i for i, row in enumerate(test_rows)}
        test_order = np.array([position[row] for row in test_time_order])
    if split_info["kind"] == "group":
        test_groups = np.array([str(v) for v in table.column(plan["split"]["column"]).take(
            pa.array(test_rows)).to_pylist()], dtype=object)
    today = have_today = None
    if plan.get("currentPractice"):
        today = practice_values(table, plan, problem, classes)[test_rows]
        have_today = practice_rows(today, problem, plan)
    split_code = {"time": "TIME_SPLIT_CHOSEN", "group": "GROUP_SPLIT_CHOSEN", "random": "RANDOM_SPLIT_CHOSEN"}
    findings.add(split_code[split_info["kind"]], column=split_info.get("column"), evidence={
        **split_info, "trainRows": int(train_rows.size), "testRows": int(test_rows.size),
        "trainShare": float(train_rows.size / table.num_rows), "testShare": float(test_rows.size / table.num_rows)})
    findings.add("METRIC_CHOSEN", evidence={"metric": metric, "reason": reason, "higherIsBetter":
                                            evaluate.HIGHER[metric], **({"costs": plan["costs"]} if plan.get("costs")
                                                                        else {})})
    excluded = plan["features"].get("exclude") or []
    if excluded:
        findings.add("COLUMN_LEFT_OUT", evidence={"columns": [{"column": e["column"], "because": e.get("finding") or
                                                               e.get("code") or e.get("reason"),
                                                               "code": e.get("code"), "reason": e.get("reason")}
                                                              for e in excluded]})
    train_table, test_table = table.take(pa.array(train_rows)), table.take(pa.array(test_rows))
    preprocessing = Preprocessing.fit(train_table, features)
    X_train, X_test = preprocessing.transform(train_table), preprocessing.transform(test_table)
    y_train, y_test = y[train_rows], y[test_rows]
    log(f"Training part {X_train.shape[0]:,} rows, test part {X_test.shape[0]:,} rows, {X_train.shape[1]} inputs")

    # Cross-validation on (a sample of) the training part.
    search_index = np.arange(len(y_train))
    if len(search_index) > SEARCH_ROWS:
        search_index = np.sort(rng.choice(search_index, SEARCH_ROWS, replace=False))
    if split_info["kind"] == "time":
        position = {row: i for i, row in enumerate(train_rows)}
        ordered = np.array([position[row] for row in time_order])
        search_index = ordered[np.isin(ordered, search_index)]
    groups = None
    if split_info["kind"] == "group":
        groups = np.array([str(v) for v in train_table.column(plan["split"]["column"]).to_pylist()])[search_index]
    Xs, ys = X_train[search_index], y_train[search_index]
    folds = folds_for(split_info["kind"], ys, groups, problem, len(ys))
    minutes = min(int(plan.get("search", {}).get("minutes", limits["searchMinutes"])), limits["searchMinutes"])
    cv = search(Xs, ys, folds, problem, classes, metric, kind, minutes * 60, int(limits.get("maxTrials", 25)), rng,
                log)
    chosen, best, tolerance = evaluate.choose(metric, cv)
    if cv["xgboost"].get("stoppedByBudget"):
        findings.add("SEARCH_BUDGET_REACHED", evidence={"minutes": minutes, "trials": cv["xgboost"]["trials"]},
                     suggestion={"action": "longer_search"})
    scored = [c for c in models.CANDIDATES if cv[c]["mean"] is not None]
    behind = {c: abs(cv[best]["mean"] - cv[c]["mean"]) for c in scored}
    findings.add("MODEL_CHOSEN", evidence={
        "chosen": chosen, "best": best, "metric": metric, "higherIsBetter": evaluate.HIGHER[metric],
        "tolerance": tolerance, "cv": {c: {"mean": cv[c]["mean"], "std": cv[c]["std"]} for c in models.CANDIDATES},
        # Which candidates the rule counts as about as good as the best one, so nobody has to work it out.
        "within": [c for c in scored if behind[c] <= tolerance + 1e-12],
        "outside": [c for c in scored if behind[c] > tolerance + 1e-12],
        "rule": "the simplest candidate within one standard deviation of the best one's cross-validated score"})

    # Every candidate once on the test part; the chosen one also on its own training rows (overfitting).
    fitted, test_scores, predictions, booster = {}, {}, {}, None
    for candidate in models.CANDIDATES:
        fitted[candidate] = models.fit(candidate, X_train, y_train, problem, classes, cv[candidate]["params"], SEED)
        predictions[candidate] = models.predict(candidate, fitted[candidate], X_test, problem, classes)
        test_scores[candidate] = evaluate.scores(kind, y_test, predictions[candidate])
    if chosen == "xgboost":
        booster = models.booster_of(fitted[chosen])
    test = test_scores[chosen][metric]
    baseline_test = test_scores["baseline"][metric]
    model_skill = evaluate.skill(metric, test, baseline_test)
    threshold = threshold_cost = None
    if kind == "binary":
        costs = plan.get("costs") or {"falsePositive": 1, "falseNegative": 1}
        oof = cv[chosen]["oof"]
        have = ~np.isnan(oof[:, 1]) if oof is not None else np.zeros(0, bool)
        if have.sum() >= 20:
            threshold, threshold_cost = evaluate.best_threshold(ys[have], oof[have, 1], costs["falsePositive"],
                                                                costs["falseNegative"])
        else:
            threshold = 0.5

    # How sure the figures are: the test rows redrawn, the chosen model and the baseline scored on the same redraws.
    log("Redrawing the test part to see how sure the figures are")
    redrawn = evaluate.redraw(
        lambda name, index: evaluate.score(metric, y_test[index], predictions[name][index]), (chosen, "baseline"),
        evaluate.resamples(len(y_test), split_info["kind"], SEED, test_order, test_groups))
    sure = evaluate.interval(redrawn[chosen])
    gap = None
    if test is not None and baseline_test is not None:
        gap = evaluate.lead(evaluate.HIGHER[metric], test, baseline_test, redrawn[chosen], redrawn["baseline"])
    practice = None
    if today is not None:
        practice = compare_practice(plan, kind, metric, y_test, predictions[chosen], today, have_today, threshold,
                                    split_info["kind"], test_order, test_groups)
    decided = evaluate.verdict(metric, chosen, test, baseline_test, gap, practice)
    in_sample = evaluate.score(metric, y_train, models.predict(chosen, fitted[chosen], X_train, problem, classes,
                                                               booster))
    cv_skill = evaluate.skill(metric, cv[chosen]["mean"], cv["baseline"]["mean"]) if cv[chosen]["mean"] is not None \
        else None
    train_skill = evaluate.skill(metric, in_sample, cv["baseline"]["mean"])
    if chosen != "baseline" and cv_skill is not None and train_skill is not None and \
            train_skill - cv_skill > OVERFIT_SKILL:
        findings.add("OVERFIT", evidence={"metric": metric, "train": in_sample, "cv": cv[chosen]["mean"],
                                          "trainSkill": train_skill, "cvSkill": cv_skill},
                     suggestion={"action": "simpler_model"})
    importance = models.importance(chosen, fitted[chosen], X_test if X_test.shape[0] else X_train,
                                   preprocessing.origin)
    report = {
        "data": data_section(source, profiled, plan, table, features, train_rows, test_rows, split_info, classes,
                             positive, problem, findings),
        "metric": {"name": metric, "higherIsBetter": evaluate.HIGHER[metric], "reason": reason},
        "candidates": [{"candidate": c, "label": models.ALGORITHMS[c], "params": cv[c]["params"],
                        "trials": cv[c]["trials"], "cv": {"mean": cv[c]["mean"], "std": cv[c]["std"],
                                                          "folds": cv[c]["folds"]},
                        "test": test_scores[c], "skill": evaluate.skill(metric, test_scores[c][metric], baseline_test)}
                       for c in models.CANDIDATES],
        "choice": {"chosen": chosen, "best": best, "tolerance": tolerance, "rule": "simplest within one standard "
                   "deviation of the best cross-validated score"},
        "verdict": decided,
        "test": {"metric": metric, "value": test, "baseline": baseline_test, "skill": model_skill,
                 "all": test_scores[chosen], "rows": len(y_test), "interval": sure, "lead": gap,
                 # How the ranges were made: the share of redraws they hold, how many, and what was redrawn.
                 "sure": {"level": evaluate.LEVEL, "redraws": evaluate.RESAMPLES,
                          "units": evaluate.UNITS[split_info["kind"]]}},
        "currentPractice": practice,
        "importance": [{"column": c, "share": s} for c, s in importance.items()],
    }
    evaluation_findings(findings, report, decided, metric, chosen, importance, practice)
    if kind == "binary":
        probability = predictions[chosen][:, 1]
        report["calibration"] = evaluate.calibration(y_test, probability)
        if report["calibration"]["error"] > evaluate.POOR_CALIBRATION and len(y_test) >= 200:
            findings.add("POORLY_CALIBRATED", evidence={"error": report["calibration"]["error"]},
                         suggestion={"action": "read_as_ranking"})
        report["threshold"] = {"suggested": threshold, "costs": costs, "curve": evaluate.threshold_curve(
            y_test, probability), "atSuggested": evaluate.confusion(y_test, probability, threshold)}
        findings.add("THRESHOLD_SUGGESTED", evidence={"threshold": threshold, "costs": costs,
                                                      "costPerRow": threshold_cost,
                                                      **report["threshold"]["atSuggested"]})
        test_scores[chosen].update(evaluate.scores(kind, y_test, predictions[chosen], threshold))
        report["test"]["atThreshold"] = {m: test_scores[chosen][m] for m in ("accuracy", "f1", "recall", "precision")}
    segments(report, findings, test_table, y_test, predictions[chosen], metric, test, kind, importance, preprocessing)
    report["learningCurve"] = learning_curve(chosen, cv[chosen]["params"], X_train, y_train, train_rows, time_order,
                                             problem, classes, metric, findings, tolerance, rng)
    report["inspection"] = inspection_section(
        test_table, y_test, predictions, chosen, kind, classes, plan, split_info, cv[chosen].get("oof"), ys)
    # What this run really checked for: "no overfitting" is a fact only when the check could have found it.
    results = findings.find("TEST_RESULTS")
    checked = []
    if decided == "usable":  # one verdict rules out the others; a model that is not usable is not "not weak"
        checked += ["TOO_GOOD_TO_BE_TRUE", "WEAK_MODEL", "NOT_BETTER_THAN_BASELINE"]
        checked += ["NOT_BETTER_THAN_CURRENT_PRACTICE"] if practice else []
    if chosen != "baseline":
        checked += ["OVERFIT"] if cv_skill is not None and train_skill is not None else []
        checked += ["ONE_FEATURE_DOMINATES"] if len(importance) > 1 else []
        checked += ["WEAK_SEGMENT"] if report["segments"] else []
        checked += ["MORE_ROWS_WOULD_HELP"] if len(report["learningCurve"]) >= 3 else []
        checked += ["POORLY_CALIBRATED"] if kind == "binary" and len(y_test) >= 200 else []
    results["evidence"]["clear"] = findings.clear(checked)
    report["findings"] = findings.read()

    # The model file and the tables.
    model_id = job["modelId"]
    file = json.dumps(models.bundle(candidate=chosen, fitted=fitted[chosen], problem=problem, classes=classes,
                                    positive=positive, target=plan["target"], preprocessing=preprocessing,
                                    threshold=threshold, plan_version=job["plan"]["version"], run=job["runId"],
                                    model_id=model_id), separators=(",", ":")).encode()
    if len(file) > limits["maxModelMb"] * 1024 * 1024:
        raise TrainError(f"The model file is {len(file) / 1e6:.0f} MB, more than the {limits['maxModelMb']} MB a "
                         "model may be. Use fewer columns or a shorter search.", "model_too_large")
    finished = time.time()
    from datetime import UTC, datetime

    def at(seconds):
        return datetime.fromtimestamp(seconds, UTC)

    run_row = {"run_id": job["runId"], "model_id": model_id, "plan_id": job["plan"]["id"],
               "plan_name": job["plan"]["name"], "plan_version": job["plan"]["version"], "team": job["team"],
               "environment": job["environment"], "problem": problem, "target": plan["target"],
               "source_database": job["source"]["database"],
               "source_table": ".".join([*job["source"]["namespace"], job["source"]["table"]]),
               "source_snapshot": source.snapshot, "rows_in_source": source.rows, "rows_used": table.num_rows,
               "sampled": source.sampled, "train_rows": int(train_rows.size), "test_rows": int(test_rows.size),
               "split": split_info["kind"], "metric": metric, "chosen": chosen, "test_score": test,
               "baseline_score": baseline_test, "skill": model_skill, "verdict": decided,
               "test_low": (sure or {}).get("low"), "test_high": (sure or {}).get("high"),
               "current_practice_score": practice["practice"] if practice else None,
               "approved_by": job.get("approvedBy", ""), "triggered_by": job.get("triggeredBy", ""),
               "started_at": at(started), "finished_at": at(finished), "plan": json.dumps(plan),
               "extension_version": job["extensionVersion"]}
    metric_rows = [{"run_id": job["runId"], "model_id": model_id, "candidate": c, "part": "cv", "metric": metric,
                    "value": cv[c]["mean"], "std": cv[c]["std"]} for c in models.CANDIDATES]
    metric_rows += [{"run_id": job["runId"], "model_id": model_id, "candidate": c, "part": "test", "metric": m,
                     "value": v, "std": None,
                     **({"low": sure["low"], "high": sure["high"]} if sure and c == chosen and m == metric else {})}
                    for c in models.CANDIDATES for m, v in test_scores[c].items()]
    metric_rows.append({"run_id": job["runId"], "model_id": model_id, "candidate": chosen, "part": "train",
                        "metric": metric, "value": in_sample, "std": None})
    importance_rows = [{"run_id": job["runId"], "model_id": model_id, "column_name": c, "importance": s,
                        "rank": i + 1} for i, (c, s) in enumerate(importance.items())]
    model_row = {"model_id": model_id, "run_id": job["runId"], "plan_id": job["plan"]["id"],
                 "plan_version": job["plan"]["version"], "name": f"{job['plan']['name']} v{job['plan']['version']}",
                 "problem": problem, "target": plan["target"], "candidate": chosen, "format": models.FORMAT,
                 "file": file, "threshold": threshold, "verdict": decided, "created_at": at(finished)}
    log("Writing the results to the team's database")
    published = lakehouse.write(catalogs(job["output"]["database"]), job, token, run_row=run_row, metrics=metric_rows,
                                findings=findings.items, importance=importance_rows, model_row=model_row)
    log(f"Done: {chosen} chosen, verdict {decided}, test {metric} {test}")
    return {"summary": {"verdict": decided, "chosen": chosen, "metric": metric, "test": test,
                        "testLow": (sure or {}).get("low"), "testHigh": (sure or {}).get("high"),
                        "baseline": baseline_test, "skill": model_skill, "rows": table.num_rows,
                        "sampled": source.sampled, "model": model_id},
            "report": report, "findings": findings.read(),
            "model": {"id": model_id, "candidate": chosen, "format": models.FORMAT, "threshold": threshold,
                      "verdict": decided, "sizeBytes": len(file), "problem": problem, "classes": classes,
                      "positiveClass": positive, "columns": features},
            "published": published}


def data_section(source, profiled, plan, table, features, train_rows, test_rows, split_info, classes, positive,
                 problem, findings):
    used = set(features)
    reasons = {}
    for entry in plan["features"].get("exclude") or []:
        # The plan names the profile's finding; the report names this run's own finding of the same code and column.
        code = entry.get("code") or next((f["code"] for f in findings.items if f["id"] == entry.get("finding")), None)
        own = findings.find(code, entry["column"]) if code else None
        reasons[entry["column"]] = {"code": code, "finding": own["id"] if own else None,
                                    "reason": entry.get("reason")}
    roles = [{"name": c["name"], "kind": c["kind"], "role": "target" if c["name"] == plan["target"] else c["role"],
              "used": c["name"] in used, "because": reasons.get(c["name"])} for c in profiled["columns"]]
    shares = None
    if problem == "classification":
        shares = profiled["target"].get("classes")
    return {"rows": source.rows,
            "rowsUsed": table.num_rows, "sampled": source.sampled, "snapshot": source.snapshot,
            "target": plan["target"], "problem": problem, "classes": classes, "positiveClass": positive,
            "classShares": shares, "row": plan.get("row"), "columns": roles, "trainRows": int(train_rows.size),
            "testRows": int(test_rows.size), "split": split_info}


def evaluation_findings(findings, report, decided, metric, chosen, importance, practice):
    """The test figures with their ranges, the finding that carries the verdict, and the comparison with today."""
    test = report["test"]
    evidence = {"metric": metric, "higherIsBetter": evaluate.HIGHER[metric], "chosen": chosen, "test": test["value"],
                "baseline": test["baseline"], "skill": test["skill"], "testRows": test["rows"],
                "interval": test["interval"], "lead": test["lead"], "level": evaluate.LEVEL}
    findings.add("TEST_RESULTS", evidence={**evidence, "all": test["all"],
                                           "candidates": {c["candidate"]: c["test"][metric]
                                                          for c in report["candidates"]}})
    if decided == "not_better_than_baseline":
        findings.add("NOT_BETTER_THAN_BASELINE", evidence=evidence, suggestion={"action": "more_signal"})
    elif decided == "suspicious":
        findings.add("TOO_GOOD_TO_BE_TRUE", evidence=evidence, suggestion={"action": "check_leakage"})
    elif decided == "weak":
        findings.add("WEAK_MODEL", evidence={**evidence, "weakBelow": evaluate.weak_below(metric)},
                     suggestion={"action": "more_signal"})
    else:  # usable, or better than guessing but not than what is done today
        findings.add("BEATS_BASELINE", evidence=evidence)
    if practice:
        findings.add("BEATS_CURRENT_PRACTICE" if practice["shown"] else "NOT_BETTER_THAN_CURRENT_PRACTICE",
                     column=practice["column"], evidence=practice_evidence(practice),
                     suggestion=None if practice["shown"] else {"action": "keep_current_practice"})
    if importance and len(importance) > 1:
        column, share = next(iter(importance.items()))
        if share >= ONE_FEATURE:
            findings.add("ONE_FEATURE_DOMINATES", column=column, evidence={"share": share},
                         suggestion={"action": "check_timing", "column": column})


def segments(report, findings, test_table, y_test, predicted, metric, overall, kind, importance, preprocessing):
    """The chosen model per level of the most important category columns, on the test part."""
    categories = [s["column"] for s in preprocessing.steps if s["kind"] == "category"]
    ranked = [c for c in importance if c in categories][:3]
    found = []
    for column in ranked:
        values = np.array([str(v) for v in test_table.column(column).to_pylist()], dtype=object)
        for level in np.unique(values):
            inside = values == level
            if inside.sum() < evaluate.MIN_SEGMENT_ROWS:
                continue
            value = evaluate.score(metric, y_test[inside], predicted[inside])
            if value is None:
                continue
            found.append({"column": column, "level": str(level), "rows": int(inside.sum()), "value": value})
    report["segments"] = found
    if overall is None:
        return
    for segment in found:
        worse = (overall - segment["value"]) if evaluate.HIGHER[metric] else (segment["value"] - overall)
        relative = worse / (abs(overall) if abs(overall) > 1e-9 else 1)
        if (evaluate.HIGHER[metric] and worse > 0.1) or (not evaluate.HIGHER[metric] and relative > 0.25):
            findings.add("WEAK_SEGMENT", column=segment["column"], evidence={
                "level": segment["level"], "rows": segment["rows"], "metric": metric, "segment": segment["value"],
                "overall": overall})


def learning_curve(candidate, params, X, y, train_rows, time_order, problem, classes, metric, findings, tolerance,
                   rng):
    """The chosen candidate on growing shares of the training part, judged on a fifth of it held back."""
    n = len(y)
    if n < 200 or candidate == "baseline":
        return []
    if time_order is not None:
        position = {row: i for i, row in enumerate(train_rows)}
        order = np.array([position[row] for row in time_order])
    else:
        order = rng.permutation(n)
    cut = int(n * 0.8)
    learn, hold = order[:cut], order[cut:]
    curve = []
    for share in (0.25, 0.5, 0.75, 1.0):
        part = learn[: max(20, int(len(learn) * share))] if time_order is None else learn[-max(20, int(len(learn) *
                                                                                                    share)):]
        if problem == "classification" and len(np.unique(y[part])) < len(classes):
            continue
        fitted = models.fit(candidate, X[part], y[part], problem, classes, params, SEED)
        value = evaluate.score(metric, y[hold], models.predict(candidate, fitted, X[hold], problem, classes))
        if value is not None:
            curve.append({"rows": len(part), "value": value})
    if len(curve) >= 3:
        gain = (curve[-1]["value"] - curve[-3]["value"]) * (1 if evaluate.HIGHER[metric] else -1)
        if gain > max(tolerance, 1e-6) * 2:
            findings.add("MORE_ROWS_WOULD_HELP", evidence={"metric": metric, "curve": curve, "gain": gain},
                         suggestion={"action": "more_rows"})
    return curve


def _downsample_indices(n, limit=MAX_INSPECTION_POINTS):
    if n <= limit:
        return np.arange(n, dtype=int)
    idx = np.unique(np.round(np.linspace(0, n - 1, limit)).astype(int))
    return idx


def _format_x(value):
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _histogram(values, bins=12):
    clean = values[np.isfinite(values)]
    if clean.size == 0:
        return []
    counts, edges = np.histogram(clean, bins=min(bins, max(1, len(np.unique(clean)))))
    return [{"from": round(float(edges[i]), 6), "to": round(float(edges[i + 1]), 6), "count": int(counts[i])}
            for i in range(len(counts))]


def inspection_section(test_table, y_test, predictions, chosen, kind, classes, plan, split_info, oof, ys):
    """Bounded, real test-set series and distributions for visual inspection in the report and chat."""
    n = len(y_test)
    is_time = split_info["kind"] == "time" and bool(split_info.get("column")) and \
        split_info["column"] in test_table.column_names
    x_label = split_info["column"] if is_time else "Test row"
    if kind == "regression":
        pred = np.asarray(predictions[chosen], dtype=float)
        base = np.asarray(predictions["baseline"], dtype=float)
        actual = np.asarray(y_test, dtype=float)
        # Conformal residual band from out-of-fold CV residuals when available, else test residuals.
        residuals = actual - pred
        band_residuals = residuals
        if oof is not None and len(oof) == len(ys):
            oof_arr = np.asarray(oof, dtype=float)
            valid = np.isfinite(oof_arr) & np.isfinite(ys)
            if valid.sum() >= 30:
                band_residuals = np.asarray(ys, dtype=float)[valid] - oof_arr[valid]
        clean_res = band_residuals[np.isfinite(band_residuals)]
        if clean_res.size:
            q10, q50, q90 = (float(v) for v in np.percentile(clean_res, [10, 50, 90]))
        else:
            q10, q50, q90 = 0.0, 0.0, 0.0
        if is_time:
            moments = as_float(test_table.column(split_info["column"]))
            moments = np.where(np.isnan(moments), -np.inf, moments)
            order = np.argsort(moments, kind="stable")
            x_raw = test_table.column(split_info["column"]).to_pylist()
        else:
            order = np.arange(n, dtype=int)
            x_raw = None
        take = order[_downsample_indices(n)]
        series = []
        for row_idx in take:
            i = int(row_idx)
            p = float(pred[i])
            series.append({
                "x": _format_x(x_raw[i]) if x_raw is not None else f"Row {i + 1}",
                "actual": round(float(actual[i]), 6),
                "predicted": round(p, 6),
                "baseline": round(float(base[i]), 6),
                "low": round(p + q10, 6),
                "high": round(p + q90, 6),
            })
        return {
            "kind": "regression",
            "xLabel": x_label,
            "isTime": is_time,
            "yLabel": plan["target"],
            "totalPoints": n,
            "bandLabel": "10%–90% prediction band",
            "residualQuantiles": {"q10": round(q10, 6), "q50": round(q50, 6), "q90": round(q90, 6)},
            "series": series,
            "residualHistogram": _histogram(residuals, bins=12),
        }
    if kind == "binary":
        prob = np.asarray(predictions[chosen][:, 1], dtype=float)
        edges = np.linspace(0.0, 1.0, 11)
        prob_hist = []
        for i in range(len(edges) - 1):
            lo, hi = float(edges[i]), float(edges[i + 1])
            mask = (prob >= lo) & (prob <= hi if i == len(edges) - 2 else prob < hi)
            prob_hist.append({
                "from": round(lo, 2), "to": round(hi, 2), "label": f"{int(lo * 100)}–{int(hi * 100)}%",
                "positive": int((mask & (y_test == 1)).sum()),
                "negative": int((mask & (y_test == 0)).sum()),
            })
        time_series = []
        if is_time and n > 0:
            moments = as_float(test_table.column(split_info["column"]))
            moments = np.where(np.isnan(moments), -np.inf, moments)
            order = np.argsort(moments, kind="stable")
            x_raw = test_table.column(split_info["column"]).to_pylist()
            buckets = min(40, max(1, n // 10))
            for chunk in np.array_split(order, buckets):
                if chunk.size == 0:
                    continue
                time_series.append({
                    "x": _format_x(x_raw[int(chunk[0])]),
                    "actualRate": round(float(np.mean(y_test[chunk] == 1)), 4),
                    "predictedRate": round(float(np.mean(prob[chunk])), 4),
                    "rows": int(chunk.size),
                })
        return {
            "kind": "binary",
            "xLabel": x_label if is_time else "Predicted probability",
            "isTime": is_time,
            "yLabel": plan["target"],
            "positiveClass": classes[1],
            "totalPoints": n,
            "probabilityHistogram": prob_hist,
            "timeSeries": time_series,
        }
    pred_cls = np.asarray(predictions[chosen]).argmax(axis=1)
    k = len(classes)
    matrix = [[int(((y_test == r) & (pred_cls == c)).sum()) for c in range(k)] for r in range(k)]
    return {
        "kind": "multiclass",
        "xLabel": "Class",
        "isTime": False,
        "yLabel": plan["target"],
        "classes": list(classes),
        "totalPoints": n,
        "confusion": {"classes": list(classes), "matrix": matrix},
    }
