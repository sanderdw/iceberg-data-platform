"""The plan: the only thing the LLM fills in. A document checked against an allowlist, never code.

One format for every kind of problem; `problem` chooses the track. Release 1 trains classification
and regression; forecast, clustering and anomaly are refused with `not_available` until their
release. The runner takes a plan only after this check, and the gateway checks it again before
every training run.
"""

import math
import re

from .errors import MlError

NAME = re.compile(r"^[A-Za-z0-9_\-]{1,128}$")
FINDING_ID = re.compile(r"^F-[a-f0-9]{6}-\d{1,4}$")
PROBLEMS = ("classification", "regression")
LATER = ("forecast", "clustering", "anomaly")
SPLITS = ("random", "group", "time")
CANDIDATES = ["baseline", "linear", "xgboost"]
METRICS = {"classification": ("roc_auc", "pr_auc", "log_loss", "accuracy", "f1", "recall", "precision", "macro_f1"),
           "regression": ("mae", "rmse", "r2")}
# Which metrics can judge which kind of question, as the runner scores them (runner/evaluate.py METRICS;
# tests/test_plan.py keeps both the same): yes/no (two answers), one of several answers, or a number.
METRICS_BY_KIND = {"binary": ("roc_auc", "pr_auc", "log_loss", "accuracy", "f1", "recall", "precision"),
                   "multiclass": ("log_loss", "accuracy", "macro_f1", "roc_auc"),
                   "regression": ("mae", "rmse", "r2")}
# What each metric measures, in words for someone new to it.
METRIC_WORDS = {"accuracy": "accuracy (the share of rows it gets right)",
                "macro_f1": "macro_f1 (how well it does on every answer, a rare one counting as much as a common one)",
                "log_loss": "log_loss (how right it is, and how sure)",
                "roc_auc": "roc_auc (how well it ranks the right answer above the others)",
                "pr_auc": "pr_auc (how well it finds the rare yes)", "f1": "f1 (a balance of finding yes and being "
                "right when it says yes)", "recall": "recall (how many yes it finds)",
                "precision": "precision (how often a yes is right)"}
TOPICS = ("target", "row", "prediction_time", "costs", "current_practice")
KEYS = {"problem", "source", "row", "target", "targetRule", "positiveClass", "predictionTime", "features", "keys",
        "split", "candidates", "search", "metric", "costs", "currentPractice"}
# The kinds of column that can hold today's answer, per problem: a number, or the target's own answers.
PRACTICE_KINDS = {"regression": ("number", "integer"), "classification": ("boolean", "string", "integer")}
# Codes of data findings that mean "do not learn from this column".
BLOCKING = {"IDENTIFIER", "LEAKAGE_SUSPECT", "KNOWN_AFTER_PREDICTION_TIME", "FREE_TEXT", "CONSTANT_COLUMN",
            "TARGET_UNUSABLE"}


def bad(field, message):
    raise MlError(422, f"{field}: {message}", "invalid_plan", {"field": field})


def name(value, field):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        bad(field, "a column name of letters, digits, '_' or '-'.")
    return value


def number(value, field, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or \
            not low <= value <= high:
        bad(field, f"a number from {low} to {high}.")
    return value


def check(document, max_minutes):
    """The plan, normalised, or MlError(invalid_plan) naming the field."""
    if not isinstance(document, dict):
        bad("plan", "an object.")
    unknown = sorted(set(document) - KEYS)
    if unknown:
        bad(unknown[0], f"not part of a plan. A plan has {', '.join(sorted(KEYS))}.")
    problem = document.get("problem")
    if problem in LATER:
        raise MlError(422, f"{problem} comes in a later release; this one trains classification and regression.",
                      "not_available", {"field": "problem"})
    if problem not in PROBLEMS:
        bad("problem", "classification or regression.")
    plan = {"problem": problem, "target": name(document.get("target"), "target")}
    source = document.get("source")
    if source is not None:
        if not isinstance(source, dict) or set(source) - {"database", "namespace", "table"}:
            bad("source", "database, namespace and table.")
        namespace = source.get("namespace")
        if not isinstance(namespace, list) or not 1 <= len(namespace) <= 8:
            bad("source.namespace", "a list of names.")
        plan["source"] = {"database": str(source.get("database", ""))[:100],
                          "namespace": [name(p, "source.namespace") for p in namespace],
                          "table": name(source.get("table"), "source.table")}
    if document.get("row") is not None:
        if not isinstance(document["row"], str) or len(document["row"]) > 200:
            bad("row", "a short text, such as 'one customer per month'.")
        plan["row"] = document["row"].strip()
    if document.get("targetRule") is not None:
        rule = document["targetRule"]
        if problem != "classification" or not isinstance(rule, dict) or set(rule) != {"above"}:
            bad("targetRule", "{\"above\": number}, for a yes/no question about a number, such as a delay above 15.")
        plan["targetRule"] = {"above": number(rule["above"], "targetRule.above", -1e12, 1e12)}
    if document.get("positiveClass") is not None:
        if problem != "classification" or not isinstance(document["positiveClass"], (str, bool, int)):
            bad("positiveClass", "the class the question is about, such as 'true' or 'churned'.")
        value = document["positiveClass"]
        plan["positiveClass"] = str(value).lower() if isinstance(value, bool) else str(value)[:100]
    if document.get("predictionTime") is not None:
        plan["predictionTime"] = name(document["predictionTime"], "predictionTime")
    features = document.get("features")
    if not isinstance(features, dict) or set(features) - {"include", "exclude"}:
        bad("features", "{\"include\": [columns], \"exclude\": [{\"column\", \"finding\"}]}.")
    include = features.get("include")
    if not isinstance(include, list) or not 1 <= len(include) <= 1000:
        bad("features.include", "a list of at least one column.")
    include = [name(c, "features.include") for c in include]
    if len(set(include)) != len(include):
        bad("features.include", "each column once.")
    if plan["target"] in include:
        bad("features.include", "the target cannot be a feature: that is what the model predicts.")
    exclude = []
    for i, item in enumerate(features.get("exclude") or []):
        field = f"features.exclude[{i}]"
        if not isinstance(item, dict) or "column" not in item or set(item) - {"column", "finding", "code", "reason"}:
            bad(field, "{\"column\", \"finding\" (a finding id), \"code\" or \"reason\"}.")
        entry = {"column": name(item["column"], field + ".column")}
        if item.get("finding") is not None:
            if not isinstance(item["finding"], str) or not FINDING_ID.fullmatch(item["finding"]):
                bad(field + ".finding", "a finding id such as F-3a9c1d-4.")
            entry["finding"] = item["finding"]
        if item.get("code") is not None:
            entry["code"] = str(item["code"])[:40]
        if item.get("reason") is not None:
            entry["reason"] = str(item["reason"])[:200]
        if entry["column"] in include:
            bad(field, f"{entry['column']} is also included.")
        exclude.append(entry)
    plan["features"] = {"include": include, "exclude": exclude}
    keys = document.get("keys") or []
    if not isinstance(keys, list) or len(keys) > 3:
        bad("keys", "up to 3 columns that identify a row, copied next to each prediction.")
    plan["keys"] = [name(k, "keys") for k in keys]
    split = document.get("split") or {"kind": "random"}
    if not isinstance(split, dict) or split.get("kind") not in SPLITS or set(split) - {"kind", "column", "test"}:
        bad("split", "{\"kind\": random, group or time, \"column\" for group and time, \"test\": share}.")
    plan["split"] = {"kind": split["kind"], "test": number(split.get("test", 0.2), "split.test", 0.1, 0.4)}
    if split["kind"] in ("group", "time"):
        plan["split"]["column"] = name(split.get("column"), "split.column")
    candidates = document.get("candidates")
    if candidates is not None and sorted(candidates) != sorted(CANDIDATES):
        bad("candidates", "baseline, linear and xgboost: all three are always trained, the comparison is the point.")
    plan["candidates"] = list(CANDIDATES)
    search = document.get("search") or {}
    if not isinstance(search, dict) or set(search) - {"minutes"}:
        bad("search", "{\"minutes\": number}.")
    plan["search"] = {"minutes": int(number(search.get("minutes", min(10, max_minutes)), "search.minutes", 1,
                                            max_minutes))}
    if document.get("metric") is not None:
        if document["metric"] not in METRICS[problem]:
            bad("metric", f"one of {', '.join(METRICS[problem])}.")
        plan["metric"] = document["metric"]
    if document.get("costs") is not None:
        costs = document["costs"]
        if problem != "classification" or not isinstance(costs, dict) or set(costs) != {"falsePositive",
                                                                                       "falseNegative"}:
            bad("costs", "{\"falsePositive\": number, \"falseNegative\": number}, how much each mistake costs.")
        plan["costs"] = {k: number(costs[k], f"costs.{k}", 0.001, 1e6) for k in ("falsePositive", "falseNegative")}
    if document.get("currentPractice") is not None:
        practice = document["currentPractice"]
        if not isinstance(practice, dict) or set(practice) != {"column"}:
            bad("currentPractice", "{\"column\": name}: the column that holds what is decided or estimated today, "
                                   "to compare the model with.")
        plan["currentPractice"] = {"column": name(practice["column"], "currentPractice.column")}
        if plan["currentPractice"]["column"] == plan["target"]:
            bad("currentPractice", "the target itself cannot be what is done today: name the column with today's "
                                   "answer.")
    used = {plan["target"], *include, *plan["keys"], *([plan["split"].get("column")] if plan["split"].get("column")
                                                       else []),
            *([plan["currentPractice"]["column"]] if plan.get("currentPractice") else [])}
    if len(used) > 1000:
        bad("features", "at most 1000 columns.")
    return plan


def against_profile(plan, profile):
    """Problems (the plan cannot train) and warnings (it can, but a finding says otherwise), from a profile."""
    problems, warnings = [], []
    if not profile or not profile.get("columns"):
        return problems, warnings
    columns = {c["name"]: c for c in profile["columns"]}
    for field, names in (("target", [plan["target"]]), ("features.include", plan["features"]["include"]),
                         ("keys", plan["keys"]), ("split.column", [plan["split"].get("column")]),
                         ("predictionTime", [plan.get("predictionTime")]),
                         ("currentPractice.column", [(plan.get("currentPractice") or {}).get("column")])):
        for column in names:
            if column and column not in columns:
                problems.append({"field": field, "message": f"The table has no column {column}."})
    practice = columns.get((plan.get("currentPractice") or {}).get("column"))
    if practice and practice["kind"] not in PRACTICE_KINDS[plan["problem"]]:
        wanted = "a number: today's estimate of the target" if plan["problem"] == "regression" else \
            "the same answers as the target"
        problems.append({"field": "currentPractice.column", "message":
                         f"{practice['name']} is a {practice['kind']} column. What is done today needs {wanted}."})
    metric_problem = metric_fit(plan, profile.get("target") or {})
    if metric_problem:
        problems.append(metric_problem)
    findings = profile.get("findings") or []
    for finding in findings:
        column = finding.get("column")
        if finding["code"] in BLOCKING and column in plan["features"]["include"]:
            warnings.append({"finding": finding["id"], "code": finding["code"], "column": column,
                             "message": f"{column} is included, but {finding['code']} says to leave it out."})
        if finding["code"] == "TARGET_UNUSABLE" and column == plan["target"]:
            problems.append({"field": "target", "message": "The profile found this target unusable.",
                             "finding": finding["id"]})
    codes = {f["code"]: f for f in findings}
    if plan["split"]["kind"] == "random" and "TIME_COLUMN" in codes and plan.get("predictionTime"):
        warnings.append({"finding": codes["TIME_COLUMN"]["id"], "code": "TIME_COLUMN",
                         "message": "The rows have a time order and predictions are made at a moment: a time split "
                                    "tests the model as it will be used."})
    if plan["split"]["kind"] != "group" and "REPEATED_ENTITY" in codes:
        warnings.append({"finding": codes["REPEATED_ENTITY"]["id"], "code": "REPEATED_ENTITY",
                         "message": "The same entity appears in several rows: a group split keeps it on one side."})
    if plan.get("metric") == "accuracy" and "CLASS_IMBALANCE" in codes:
        warnings.append({"finding": codes["CLASS_IMBALANCE"]["id"], "code": "CLASS_IMBALANCE",
                         "message": "With a rare class, accuracy rewards never predicting it; pr_auc or recall fit "
                                    "better."})
    return problems, warnings


def metric_fit(plan, target):
    """A problem when the plan's metric cannot judge the target's kind of answer, or None.

    pr_auc, f1, recall and precision score one yes/no answer, macro_f1 several: the profile knows how many answers the
    target has. A targetRule turns a number into yes/no."""
    metric = plan.get("metric")
    if plan["problem"] != "classification" or not metric or target.get("name") != plan["target"] or \
            not target.get("classes"):
        return None
    answers = [c["value"] for c in target["classes"]]
    kind = "binary" if plan.get("targetRule") or len(answers) == 2 else "multiclass"
    if metric in METRICS_BY_KIND[kind]:
        return None
    fits = ", ".join(METRIC_WORDS[m] for m in METRICS_BY_KIND[kind])
    if kind == "multiclass":
        shown = ", ".join(answers[:4]) + (", …" if len(answers) > 4 else "")
        message = (f"{plan['target']} has {len(answers)} possible answers ({shown}), and {metric} can only judge a "
                   f"yes/no question. Choose one that judges a choice between several answers: {fits}.")
    else:
        message = (f"{plan['target']} has two answers, and {metric} is meant for a choice between several. Choose "
                   f"one for a yes/no question: {fits}.")
    return {"field": "metric", "message": message, "code": "metric_does_not_fit"}
