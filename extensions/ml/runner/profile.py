"""Profile a table as machine learning sees it: what each column holds, its role, and what stands out.

Everything here is computed by fixed rules, so the same table always gives the same profile. The
LLM sees the result, never the rows: per column its statistics and at most a few example values,
and none for columns that look like identifiers, e-mail addresses or free text.

With a target, the profile also says how each column relates to it (one small decision tree per
column, cross-validated), which finds columns that give the answer away (LEAKAGE_SUSPECT), and it
drafts a plan from the findings.
"""

import re
import warnings

import numpy as np
import pyarrow as pa

from runner.columns import ID_NAME, as_float, as_text, kind, looks_like_email, looks_like_text
from runner.findings import Findings

# Rules. Changing one changes what the profile says, so each is named and tested.
MOSTLY_MISSING = 0.6
IDENTIFIER_UNIQUE = 0.95
HIGH_CARDINALITY = 50
REPEATED_MIN = 20
LEAKAGE_AUC = 0.98
LEAKAGE_R2 = 0.97
# Strong but not perfect on its own: worth asking whether it is known at the moment of prediction.
STRONG_AUC = 0.9
STRONG_R2 = 0.85
# An id-like column is an entity (several rows per customer, patient, …) when it has this many values per row.
ENTITY_SHARE = 0.05
# Times that are planned are known in advance, though they lie after the moment of prediction.
PLANNED = re.compile(r"(^|_)(scheduled|planned|due|expected|estimated|deadline|booked|target)(_|$)", re.IGNORECASE)
KNOWN_AFTER_SHARE = 0.5
IMBALANCE = 0.1
SEVERE_IMBALANCE = 0.02
FEW_ROWS = 200
# What every profile checks for, and what a profile with a usable target adds; TABLE_SUMMARY lists those it did
# not find under `clear`.
TABLE_CHECKS = ("IDENTIFIER", "CONSTANT_COLUMN", "MOSTLY_MISSING", "FREE_TEXT", "HIGH_CARDINALITY", "DUPLICATE_ROWS",
                "REPEATED_ENTITY", "FEW_ROWS")
TARGET_CHECKS = ("LEAKAGE_SUSPECT", "STRONG_PREDICTOR", "TARGET_MISSING")
FEW_PER_CLASS = 30
CLASSIFICATION_LEVELS = 20
RELATION_ROWS = 20_000
TIME_SPAN_DAYS = 30
EXAMPLE_LENGTH = 40


def short(value):
    text = str(value)
    return text if len(text) <= EXAMPLE_LENGTH else text[:EXAMPLE_LENGTH - 1] + "…"


def number_stats(values):
    present = values[~np.isnan(values)]
    if not present.size:
        return {}
    p05, p50, p95 = np.percentile(present, [5, 50, 95])
    return {"min": float(present.min()), "max": float(present.max()), "mean": float(present.mean()),
            "std": float(present.std()), "p05": float(p05), "median": float(p50), "p95": float(p95),
            "zeroShare": float((present == 0).mean())}


def top_levels(values, limit=10):
    present = [v for v in values if v is not None]
    if not present:
        return []
    levels, counts = np.unique(np.array(present, dtype=object).astype(str), return_counts=True)
    order = np.argsort(-counts, kind="stable")[:limit]
    return [{"value": short(levels[i]), "share": float(counts[i] / len(values))} for i in order]


def codes(values):
    """Categories as integers by frequency (0 = most common), -1 for missing: what a tree can split on."""
    present = np.array([str(v) for v in values if v is not None], dtype=object)
    if not present.size:
        return np.full(len(values), -1.0)
    levels, counts = np.unique(present, return_counts=True)
    rank = {levels[i]: r for r, i in enumerate(np.argsort(-counts, kind="stable"))}
    return np.array([rank[str(v)] if v is not None else -1 for v in values], dtype="float64")


def problem_for(target_kind, distinct):
    if target_kind in ("boolean", "string"):
        return "classification"
    if target_kind == "integer" and distinct <= 10:
        return "classification"
    if target_kind in ("integer", "number"):
        return "regression"
    return None


def labels(column):
    """The target's values as strings (classification), with None for missing."""
    return np.array([None if v is None else str(v).lower() if isinstance(v, bool) else str(v)
                     for v in column.to_pylist()], dtype=object)


def relation(x, y, problem, seed=0):
    """How well one column alone predicts the target: cross-validated AUC (classes) or R² (numbers)."""
    from sklearn.metrics import r2_score, roc_auc_score
    from sklearn.model_selection import KFold, StratifiedKFold
    from sklearn.tree import DecisionTreeClassifier, DecisionTreeRegressor

    missing = np.isnan(x)
    filled = np.where(missing, np.nanmin(x) - 1 if (~missing).any() else 0.0, x)
    features = np.column_stack([filled, missing.astype(float)])
    out = np.zeros(len(y)) if problem == "regression" else None
    if problem == "regression":
        folds = KFold(3, shuffle=True, random_state=seed)
        for train, test in folds.split(features):
            model = DecisionTreeRegressor(max_depth=4, min_samples_leaf=20, random_state=seed)
            out[test] = model.fit(features[train], y[train]).predict(features[test])
        return {"measure": "r2", "value": float(max(0.0, r2_score(y, out)))}
    classes = np.unique(y)
    probabilities = np.zeros((len(y), len(classes)))
    folds = StratifiedKFold(3, shuffle=True, random_state=seed)
    for train, test in folds.split(features, y):
        model = DecisionTreeClassifier(max_depth=4, min_samples_leaf=20, random_state=seed)
        model.fit(features[train], y[train])
        found = model.predict_proba(features[test])
        for i, label in enumerate(model.classes_):
            probabilities[test, np.searchsorted(classes, label)] = found[:, i]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if len(classes) == 2:
            auc = roc_auc_score(y == classes[1], probabilities[:, 1])
        else:
            auc = roc_auc_score(y, probabilities, multi_class="ovr", labels=classes)
    return {"measure": "auc", "value": float(max(auc, 1 - auc) if len(classes) == 2 else auc)}


def profile(source, findings: Findings, *, target=None, prediction_time=None, examples=5, max_columns=200):
    data = source.data
    rows = data.num_rows
    names = data.column_names[:max_columns]
    columns, values = [], {}
    if len(data.column_names) > max_columns:
        findings.add("COLUMN_LEFT_OUT", evidence={"columns": len(data.column_names), "kept": max_columns},
                     suggestion={"action": "reduce_columns"}, severity="medium")
    if source.rows < FEW_ROWS:
        findings.add("FEW_ROWS", evidence={"rows": source.rows, "minimum": FEW_ROWS},
                     suggestion={"action": "more_rows"})
    for name in names:
        column = data.column(name)
        k = kind(column.type)
        missing = column.null_count / rows if rows else 0.0
        entry = {"name": name, "type": source.types.get(name, str(column.type)), "kind": k,
                 "description": source.docs.get(name, ""), "missing": float(missing), "role": "feature",
                 "examples": [], "stats": {}}
        present_rows = rows - column.null_count
        if k == "string":
            text = as_text(column)
            values[name] = text
            distinct = len({v for v in text if v is not None})
            entry["distinct"] = distinct
            entry["stats"] = {"levels": top_levels(text)}
            if present_rows and looks_like_email(text):
                entry["role"] = "identifier"
                findings.add("IDENTIFIER", column=name, evidence={"looksLike": "e-mail address", "distinct": distinct},
                             suggestion={"action": "exclude", "column": name})
            elif looks_like_text(text):
                entry["role"] = "text"
                findings.add("FREE_TEXT", column=name, evidence={"distinct": distinct},
                             suggestion={"action": "exclude", "column": name})
            elif present_rows >= 50 and distinct / present_rows >= IDENTIFIER_UNIQUE:
                entry["role"] = "identifier"
                findings.add("IDENTIFIER", column=name, evidence={
                    "distinct": distinct, "rows": present_rows, "uniqueShare": distinct / present_rows},
                    suggestion={"action": "exclude", "column": name, "keep": "key"})
            elif ID_NAME.search(name) and distinct >= REPEATED_MIN and present_rows and \
                    distinct / present_rows >= ENTITY_SHARE:
                entry["role"] = "entity"
                findings.add("REPEATED_ENTITY", column=name, evidence={
                    "distinct": distinct, "rows": present_rows, "rowsPerValue": present_rows / distinct},
                    suggestion={"action": "group_split", "column": name})
            elif distinct > HIGH_CARDINALITY:
                findings.add("HIGH_CARDINALITY", column=name, evidence={"distinct": distinct, "kept": 20},
                             suggestion={"action": "keep_top_levels", "column": name})
            if entry["role"] == "feature" or entry["role"] == "entity":
                entry["examples"] = [lv["value"] for lv in entry["stats"]["levels"][:examples]]
        elif k in ("number", "integer", "boolean", "date", "timestamp"):
            numbers = as_float(column)
            values[name] = numbers
            present = numbers[~np.isnan(numbers)]
            distinct = int(np.unique(present).size)
            entry["distinct"] = distinct
            if k == "boolean":
                entry["stats"] = {"trueShare": float(present.mean()) if present.size else None}
            elif k in ("date", "timestamp"):
                if present.size:
                    low = column.filter(pa.array(numbers == present.min())).to_pylist()[0]
                    high = column.filter(pa.array(numbers == present.max())).to_pylist()[0]
                    entry["stats"] = {"min": str(low), "max": str(high),
                                      "spanDays": float(present.max() - present.min())}
            else:
                entry["stats"] = number_stats(numbers)
            sequential = k == "integer" and present.size and distinct == present.size and \
                (present.max() - present.min() + 1) <= 1.05 * distinct
            if k == "integer" and present_rows >= 50 and distinct / present_rows >= IDENTIFIER_UNIQUE and (
                    ID_NAME.search(name) or sequential):
                entry["role"] = "identifier"
                findings.add("IDENTIFIER", column=name, evidence={
                    "distinct": distinct, "rows": present_rows, "uniqueShare": distinct / present_rows,
                    "sequential": bool(sequential)}, suggestion={"action": "exclude", "column": name, "keep": "key"})
            elif k == "integer" and ID_NAME.search(name) and distinct >= REPEATED_MIN and present_rows and \
                    ENTITY_SHARE <= distinct / present_rows < IDENTIFIER_UNIQUE:
                entry["role"] = "entity"
                findings.add("REPEATED_ENTITY", column=name, evidence={
                    "distinct": distinct, "rows": present_rows, "rowsPerValue": present_rows / distinct},
                    suggestion={"action": "group_split", "column": name})
            if entry["role"] in ("feature", "entity") and k not in ("date", "timestamp"):
                entry["examples"] = [short(v) for v in column.drop_null().unique().to_pylist()[:examples]]
            elif k in ("date", "timestamp"):
                entry["examples"] = [short(v) for v in column.drop_null().unique().to_pylist()[:min(examples, 3)]]
        else:
            entry["role"] = "unsupported"
            entry["distinct"] = None
            findings.add("COLUMN_LEFT_OUT", column=name, evidence={"type": entry["type"], "reason": "type"},
                         suggestion={"action": "exclude", "column": name}, severity="low")
        if entry["role"] in ("identifier", "text"):
            # Values of identifiers, e-mail addresses and free text never reach the LLM, not even as statistics.
            entry["stats"], entry["examples"] = {}, []
        if entry["role"] == "feature" and entry.get("distinct") is not None and entry["distinct"] <= 1:
            entry["role"] = "constant"
            findings.add("CONSTANT_COLUMN", column=name, evidence={"distinct": entry["distinct"]},
                         suggestion={"action": "exclude", "column": name})
        if entry["role"] == "feature" and missing >= MOSTLY_MISSING:
            entry["role"] = "mostly_missing"
            findings.add("MOSTLY_MISSING", column=name, evidence={"missingShare": missing},
                         suggestion={"action": "exclude", "column": name})
        columns.append(entry)
    by_name = {c["name"]: c for c in columns}
    duplicates(data, findings, names)
    time_column(by_name, values, prediction_time, findings)
    summary = findings.add("TABLE_SUMMARY", evidence={"rows": source.rows, "columns": len(data.column_names),
                                                      "rowsProfiled": rows, "columnNames": data.column_names[:100]})
    result = {"table": {"kind": source.kind, "rows": source.rows, "rowsProfiled": rows, "sampled": source.sampled,
                        "snapshot": source.snapshot, "description": source.description,
                        "columns": len(data.column_names)},
              "columns": columns, "target": None}
    if target:
        result["target"] = target_profile(data, target, by_name, values, findings)
        summarise_target(result["target"], findings)
        if result["target"].get("problem"):
            relations(data, target, result["target"], by_name, values, findings)
            related = sorted(((c["relation"]["value"], c["name"]) for c in columns if c.get("relation")), reverse=True)
            if related:
                findings.add("RELATIONS", column=target, evidence={
                    "measure": next(c["relation"]["measure"] for c in columns if c.get("relation")),
                    "columns": {name: value for value, name in related[:15]}})
        if prediction_time:
            known_after(prediction_time, by_name, values, findings)
        result["draft"] = draft(result, findings, target, prediction_time)
    checked = TABLE_CHECKS + (TARGET_CHECKS if target and (result["target"] or {}).get("problem") else ()) + \
        (("KNOWN_AFTER_PREDICTION_TIME",) if target and prediction_time else ())
    summary["evidence"]["clear"] = findings.clear(checked)
    result["findings"] = findings.read()
    return result


def duplicates(data, findings, names):
    import duckdb

    if data.num_rows < 2:
        return
    usable = [n for n in names if kind(data.schema.field(n).type) != "unsupported"]
    if not usable:
        return
    connection = duckdb.connect()
    try:
        connection.register("profiled", data.select(usable))
        distinct = connection.execute("SELECT count(*) FROM (SELECT DISTINCT * FROM profiled)").fetchone()[0]
    finally:
        connection.close()
    share = 1 - distinct / data.num_rows
    if share >= 0.01:
        findings.add("DUPLICATE_ROWS", evidence={"duplicateRows": data.num_rows - distinct, "share": share},
                     suggestion={"action": "check_grain"})


def time_column(by_name, values, prediction_time, findings):
    temporal = [c for c in by_name.values()
                if c["kind"] in ("date", "timestamp") and c.get("stats", {}).get("spanDays")]
    if prediction_time and prediction_time in by_name:
        chosen = by_name[prediction_time]
        # With a moment of prediction, new rows come after the old ones: test on the latest, however short the span.
        if chosen.get("stats", {}).get("spanDays", 0) >= 1:
            findings.add("TIME_COLUMN", column=chosen["name"], evidence={
                "from": chosen["stats"]["min"], "to": chosen["stats"]["max"],
                "spanDays": chosen["stats"]["spanDays"]}, suggestion={"action": "time_split", "column": chosen["name"]})
        return
    else:
        long_enough = [c for c in temporal if c["stats"]["spanDays"] >= TIME_SPAN_DAYS and (c["distinct"] or 0) >= 10]
        chosen = max(long_enough, key=lambda c: c["distinct"], default=None)
    if chosen and chosen.get("stats", {}).get("spanDays", 0) >= TIME_SPAN_DAYS:
        findings.add("TIME_COLUMN", column=chosen["name"], evidence={
            "from": chosen["stats"]["min"], "to": chosen["stats"]["max"], "spanDays": chosen["stats"]["spanDays"]},
            suggestion={"action": "time_split", "column": chosen["name"]})


def target_profile(data, target, by_name, values, findings):
    if target not in by_name:
        findings.add("TARGET_UNUSABLE", column=target, evidence={"reason": "not_found"},
                     suggestion={"action": "choose_target"})
        return {"name": target, "problem": None}
    entry = by_name[target]
    entry["role"] = "target"
    entry["examples"] = entry["examples"] or []
    problem = problem_for(entry["kind"], entry.get("distinct") or 0)
    info = {"name": target, "kind": entry["kind"], "problem": problem, "missing": entry["missing"]}
    if problem is None:
        findings.add("TARGET_UNUSABLE", column=target, evidence={"reason": "type", "type": entry["type"]},
                     suggestion={"action": "choose_target"})
        info["problem"] = None
        return info
    if entry["missing"] > 0:
        findings.add("TARGET_MISSING", column=target, evidence={
            "missingShare": entry["missing"], "missingRows": round(entry["missing"] * data.num_rows)},
            suggestion={"action": "drop_rows"}, severity="high" if entry["missing"] > 0.5 else None)
    labelled = round((1 - entry["missing"]) * data.num_rows)
    if problem == "classification":
        y = labels(data.column(target))
        present = y[y != np.array(None)]
        levels, counts = np.unique(present.astype(str), return_counts=True)
        order = np.argsort(-counts, kind="stable")
        info["classes"] = [{"value": str(levels[i]), "count": int(counts[i]), "share": float(counts[i] / len(present))}
                           for i in order]
        if len(levels) < 2:
            findings.add("TARGET_UNUSABLE", column=target, evidence={"reason": "one_class", "classes": len(levels)},
                         suggestion={"action": "choose_target"})
            info["problem"] = None
            return info
        if len(levels) > CLASSIFICATION_LEVELS:
            findings.add("TARGET_UNUSABLE", column=target, evidence={"reason": "too_many_classes",
                                                                     "classes": len(levels)},
                         suggestion={"action": "group_classes"})
            info["problem"] = None
            return info
        minority = info["classes"][-1]
        if minority["share"] < IMBALANCE:
            findings.add("CLASS_IMBALANCE", column=target, evidence={
                "minorityClass": minority["value"], "minorityShare": minority["share"],
                "minorityRows": minority["count"]},
                suggestion={"action": "metric", "metric": "pr_auc"},
                severity="high" if minority["share"] < SEVERE_IMBALANCE else None)
        if minority["count"] < FEW_PER_CLASS and not findings.find("FEW_ROWS"):
            findings.add("FEW_ROWS", column=target, evidence={
                "minorityClass": minority["value"], "minorityRows": minority["count"], "minimum": FEW_PER_CLASS},
                suggestion={"action": "more_rows"})
        if len(levels) == 2:
            info["positive"] = minority["value"]
    else:
        info["stats"] = entry["stats"]
        if (entry.get("distinct") or 0) <= 1:
            findings.add("TARGET_UNUSABLE", column=target, evidence={"reason": "constant"},
                         suggestion={"action": "choose_target"})
            info["problem"] = None
            return info
    if labelled < FEW_ROWS and not findings.find("FEW_ROWS"):
        findings.add("FEW_ROWS", column=target, evidence={"rows": labelled, "minimum": FEW_ROWS},
                     suggestion={"action": "more_rows"})
    return info


def summarise_target(info, findings):
    if info.get("classes"):
        findings.add("TARGET_SUMMARY", column=info["name"], evidence={
            "classes": {c["value"]: {"rows": c["count"], "share": c["share"]} for c in info["classes"][:10]},
            "missingShare": info.get("missing")})
    elif info.get("stats"):
        findings.add("TARGET_SUMMARY", column=info["name"], evidence={
            k: info["stats"][k] for k in ("min", "median", "mean", "max", "std") if k in info["stats"]})


def relations(data, target, info, by_name, values, findings):
    rng = np.random.default_rng(0)
    if info["problem"] == "classification":
        y_all = labels(data.column(target))
        keep = y_all != np.array(None)
    else:
        y_all = as_float(data.column(target))
        keep = ~np.isnan(y_all)
    index = np.flatnonzero(keep)
    if index.size > RELATION_ROWS:
        index = np.sort(rng.choice(index, RELATION_ROWS, replace=False))
    if index.size < 30:
        return
    y = y_all[index]
    if info["problem"] == "classification":
        y = y.astype(str)
    for entry in by_name.values():
        if entry["name"] == target or entry["role"] not in ("feature", "entity", "mostly_missing"):
            continue
        raw = values.get(entry["name"])
        if raw is None:
            continue
        x = codes(raw) if entry["kind"] == "string" else raw
        x = np.asarray(x, dtype="float64")[index]
        if np.all(np.isnan(x)) or (np.nanstd(x) == 0 and not np.isnan(x).any()):
            continue
        try:
            found = relation(x, y, info["problem"])
        except ValueError:
            continue
        entry["relation"] = found
        strong = (found["measure"] == "auc" and found["value"] >= LEAKAGE_AUC) or (
            found["measure"] == "r2" and found["value"] >= LEAKAGE_R2)
        notable = (found["measure"] == "auc" and found["value"] >= STRONG_AUC) or (
            found["measure"] == "r2" and found["value"] >= STRONG_R2)
        if notable and not strong and entry["role"] == "feature":
            findings.add("STRONG_PREDICTOR", column=entry["name"], evidence={"measure": found["measure"],
                                                                             "value": found["value"]},
                         suggestion={"action": "check_timing", "column": entry["name"]})
        if strong and entry["role"] != "entity":
            evidence = {"measure": found["measure"], "value": found["value"]}
            if info["problem"] == "classification" and len(info.get("classes", [])) == 2:
                present = np.array([v is not None for v in raw]) if entry["kind"] == "string" else ~np.isnan(raw)
                filled = present[index]
                if filled.mean() < 0.99:  # the column's presence itself tells the classes apart
                    evidence["filledShareByClass"] = {c: float(filled[y == c].mean()) for c in np.unique(y)}
            entry["role"] = "leakage"
            findings.add("LEAKAGE_SUSPECT", column=entry["name"], evidence=evidence,
                         suggestion={"action": "exclude", "column": entry["name"]})


def known_after(prediction_time, by_name, values, findings):
    if prediction_time not in values or by_name.get(prediction_time, {}).get("kind") not in ("date", "timestamp"):
        return
    moment = values[prediction_time]
    for entry in by_name.values():
        if entry["kind"] not in ("date", "timestamp") or entry["name"] == prediction_time or \
                entry["role"] in ("target", "identifier") or PLANNED.search(entry["name"]):
            continue
        other = values[entry["name"]]
        both = ~np.isnan(other) & ~np.isnan(moment)
        if both.sum() < 10:
            continue
        later = float((other[both] > moment[both] + 1e-9).mean())
        if later >= KNOWN_AFTER_SHARE:
            gap = float(np.median(other[both] - moment[both]))
            entry["role"] = "known_after"
            findings.add("KNOWN_AFTER_PREDICTION_TIME", column=entry["name"], evidence={
                "predictionTime": prediction_time, "laterShare": later, "medianDaysLater": gap},
                suggestion={"action": "exclude", "column": entry["name"]})


EXCLUDED_ROLES = {"identifier": "IDENTIFIER", "constant": "CONSTANT_COLUMN", "mostly_missing": "MOSTLY_MISSING",
                  "text": "FREE_TEXT", "leakage": "LEAKAGE_SUSPECT", "known_after": "KNOWN_AFTER_PREDICTION_TIME",
                  "unsupported": "COLUMN_LEFT_OUT", "entity": "REPEATED_ENTITY"}


def draft(result, findings, target, prediction_time):
    """A plan from the findings alone: the agent adds what the person said (costs, the metric) and explains it."""
    info = result["target"]
    if not info or not info.get("problem"):
        return None
    include, exclude, keys = [], [], []
    for column in result["columns"]:
        name, role = column["name"], column["role"]
        if name == target:
            continue
        if role == "feature":
            include.append(name)
        elif role in EXCLUDED_ROLES:
            found = findings.find(EXCLUDED_ROLES[role], name)
            exclude.append({"column": name, "finding": found["id"] if found else None, "code": EXCLUDED_ROLES[role]})
            if role == "identifier":
                keys.append(name)
    split = {"kind": "random", "test": 0.2}
    entity = findings.find("REPEATED_ENTITY")
    time = findings.find("TIME_COLUMN")
    if time and (prediction_time or not entity):
        split = {"kind": "time", "column": time["column"], "test": 0.2}
    elif entity:
        split = {"kind": "group", "column": entity["column"], "test": 0.2}
    plan = {"problem": info["problem"], "target": target, "features": {"include": include, "exclude": exclude},
            "split": split, "candidates": ["baseline", "linear", "xgboost"], "keys": keys[:3]}
    if prediction_time:
        plan["predictionTime"] = prediction_time
    if info.get("positive"):
        plan["positiveClass"] = info["positive"]
    return plan
