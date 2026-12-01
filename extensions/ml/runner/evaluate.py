"""Model evaluation by fixed rules: the metrics, skill against the baseline, the choice and the verdict.

Skill says how much of the way from the baseline to a perfect score a model goes: 0 is no better
than always guessing, 1 is perfect. The verdict comes from rules on the test part:

| Verdict | When |
| --- | --- |
| `not_better_than_baseline` | the rule chose the baseline, or the model scores no better than it on the test part |
| `suspicious` | the test score is close to perfect (AUC, accuracy or R² of 0.995 or more): usually leakage |
| `weak` | skill below 0.15 |
| `usable` | otherwise |
"""

import itertools
import warnings

import numpy as np

HIGHER = {"roc_auc": True, "pr_auc": True, "accuracy": True, "f1": True, "recall": True, "precision": True,
          "macro_f1": True, "r2": True, "log_loss": False, "rmse": False, "mae": False}
PERFECT = {"roc_auc": 1.0, "pr_auc": 1.0, "accuracy": 1.0, "f1": 1.0, "recall": 1.0, "precision": 1.0,
           "macro_f1": 1.0, "r2": 1.0, "log_loss": 0.0, "rmse": 0.0, "mae": 0.0}
METRICS = {"binary": ("roc_auc", "pr_auc", "log_loss", "accuracy", "f1", "recall", "precision"),
           "multiclass": ("log_loss", "accuracy", "macro_f1", "roc_auc"),
           "regression": ("mae", "rmse", "r2")}
WEAK_SKILL = 0.15
TOO_GOOD = 0.995
CALIBRATION_BINS = 10
POOR_CALIBRATION = 0.1
MIN_SEGMENT_ROWS = 30


def task(problem, classes):
    return "regression" if problem == "regression" else ("binary" if len(classes) == 2 else "multiclass")


def score(metric, y, predicted, threshold=0.5):
    """One metric. `predicted` is probabilities (n × classes) for classification, values for regression."""
    from sklearn import metrics as m

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if metric in ("rmse", "mae", "r2"):
            if metric == "rmse":
                return float(np.sqrt(m.mean_squared_error(y, predicted)))
            if metric == "mae":
                return float(m.mean_absolute_error(y, predicted))
            return float(m.r2_score(y, predicted))
        k = predicted.shape[1]
        if metric == "log_loss":
            return float(m.log_loss(y, np.clip(predicted, 1e-15, 1 - 1e-15), labels=list(range(k))))
        if metric == "roc_auc":
            if len(np.unique(y)) < 2:
                return None
            if k == 2:
                return float(m.roc_auc_score(y, predicted[:, 1]))
            return float(m.roc_auc_score(y, predicted, multi_class="ovr", labels=list(range(k))))
        if metric == "pr_auc":
            return float(m.average_precision_score(y, predicted[:, 1])) if (y == 1).any() else None
        chosen = (predicted[:, 1] >= threshold).astype(int) if k == 2 else predicted.argmax(axis=1)
        if metric == "accuracy":
            return float(m.accuracy_score(y, chosen))
        if metric == "macro_f1":
            return float(m.f1_score(y, chosen, average="macro", zero_division=0))
        return float({"f1": m.f1_score, "recall": m.recall_score, "precision": m.precision_score}[metric](
            y, chosen, zero_division=0))


def scores(kind, y, predicted, threshold=0.5):
    return {metric: score(metric, y, predicted, threshold) for metric in METRICS[kind]}


def skill(metric, value, baseline):
    if value is None or baseline is None:
        return None
    room = PERFECT[metric] - baseline
    if abs(room) < 1e-12:
        return 0.0
    return float((value - baseline) / room)


def better(metric, a, b):
    """True when score a is better than score b."""
    return a > b if HIGHER[metric] else a < b


def choose(metric, cv):
    """The simplest candidate whose mean is within the spread (one standard deviation) of the best one's."""
    order = ["baseline", "linear", "xgboost"]
    present = [c for c in order if c in cv and cv[c]["mean"] is not None]
    best = max(present, key=lambda c: cv[c]["mean"] if HIGHER[metric] else -cv[c]["mean"])
    tolerance = cv[best]["std"]
    for candidate in present:
        gap = (cv[best]["mean"] - cv[candidate]["mean"]) if HIGHER[metric] else (cv[candidate]["mean"] -
                                                                                cv[best]["mean"])
        if gap <= tolerance + 1e-12:
            return candidate, best, tolerance
    return best, best, tolerance


def verdict(metric, chosen, test, baseline_test):
    if chosen == "baseline" or test is None or baseline_test is None or not better(metric, test, baseline_test):
        return "not_better_than_baseline"
    if metric in ("roc_auc", "accuracy", "r2", "pr_auc", "macro_f1") and test >= TOO_GOOD:
        return "suspicious"
    if (skill(metric, test, baseline_test) or 0) < WEAK_SKILL:
        return "weak"
    return "usable"


def calibration(y, probability):
    """Per tenth of predicted probability: the predicted mean, the observed share and the rows."""
    bins, ece = [], 0.0
    edges = np.linspace(0, 1, CALIBRATION_BINS + 1)
    for low, high in itertools.pairwise(edges):
        inside = (probability >= low) & ((probability < high) if high < 1 else (probability <= high))
        if inside.sum():
            predicted, observed = float(probability[inside].mean()), float(y[inside].mean())
            bins.append({"from": float(low), "to": float(high), "predicted": predicted, "observed": observed,
                         "rows": int(inside.sum())})
            ece += inside.sum() / len(y) * abs(predicted - observed)
    return {"bins": bins, "error": float(ece)}


def threshold_curve(y, probability, steps=100):
    """For the threshold slider: at each cut-off, the rows flagged, correctly flagged, wrongly flagged and missed."""
    points = []
    positives = int((y == 1).sum())
    for i in range(steps + 1):
        cut = i / steps
        flagged = probability >= cut
        tp = int((flagged & (y == 1)).sum())
        fp = int((flagged & (y == 0)).sum())
        points.append({"threshold": cut, "flagged": tp + fp, "correct": tp, "wrong": fp, "missed": positives - tp})
    return {"rows": len(y), "positives": positives, "points": points}


def best_threshold(y, probability, false_positive=1.0, false_negative=1.0):
    """The cut-off with the lowest total cost on out-of-fold predictions: a false alarm costs `false_positive`,
    a miss `false_negative`."""
    best, best_cost = 0.5, None
    for i in range(1, 100):
        cut = i / 100
        flagged = probability >= cut
        cost = false_positive * float((flagged & (y == 0)).sum()) + false_negative * float((~flagged & (y == 1)).sum())
        if best_cost is None or cost < best_cost - 1e-9:
            best, best_cost = cut, cost
    return best, (best_cost or 0.0) / max(len(y), 1)


def confusion(y, probability, cut):
    flagged = probability >= cut
    return {"flagged": int(flagged.sum()), "correct": int((flagged & (y == 1)).sum()),
            "wrong": int((flagged & (y == 0)).sum()), "missed": int((~flagged & (y == 1)).sum()), "rows": len(y)}
