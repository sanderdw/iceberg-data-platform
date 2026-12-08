"""Model evaluation by fixed rules: the metrics, skill against the baseline, the choice and the verdict.

Skill says how much of the way from the baseline to a perfect score a model goes: 0 is no better
than always guessing, 1 is perfect. The verdict comes from rules on the test part, in this order:

| Verdict | When |
| --- | --- |
| `not_better_than_baseline` | the rule chose the baseline, or the model is not shown to be better than it |
| `suspicious` | the test score is close to perfect (AUC, accuracy or R² of 0.995 or more): usually leakage |
| `not_better_than_current_practice` | the plan names what is done today, and the model is not shown to beat it |
| `weak` | skill below 0.15; for ROC AUC below 0.4, an AUC of 0.7 |
| `usable` | otherwise |

"Shown to be better" is a statement about chance. The test part is one draw of rows; another draw gives
another score. `resamples` redraws the test rows 200 times the way they depend on each other, and a
difference counts as shown when 95% of those redraws agree on its direction.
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
# ROC AUC starts at 0.5 for guessing, so a skill of 0.15 is an AUC of 0.575. Below 0.7 an AUC is commonly read as
# poor discrimination (Hosmer and Lemeshow, Applied Logistic Regression), so there the bar is a skill of 0.4.
WEAK_SKILL_BY_METRIC = {"roc_auc": 0.4}
TOO_GOOD = 0.995
RESAMPLES = 200
LEVEL = 0.95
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


def weak_below(metric):
    return WEAK_SKILL_BY_METRIC.get(metric, WEAK_SKILL)


def verdict(metric, chosen, test, baseline_test, gap=None, practice=None):
    """`gap` is the model's lead over the baseline with its interval; `practice` the comparison with what is done
    today, when the plan names it."""
    if chosen == "baseline" or test is None or baseline_test is None or not better(metric, test, baseline_test):
        return "not_better_than_baseline"
    if gap and gap.get("low") is not None and gap["low"] <= 0:
        return "not_better_than_baseline"  # better on these rows, but not more than chance explains
    if metric in ("roc_auc", "accuracy", "r2", "pr_auc", "macro_f1") and test >= TOO_GOOD:
        return "suspicious"
    if practice is not None and not practice["shown"]:
        return "not_better_than_current_practice"
    if (skill(metric, test, baseline_test) or 0) < weak_below(metric):
        return "weak"
    return "usable"


# How sure a figure is: the test rows redrawn, the score computed again each time.

def resamples(n, kind, seed=0, order=None, groups=None, count=RESAMPLES):
    """Row positions of `count` redraws of n test rows, drawn the way the rows depend on each other.

    Rows of a random split stand alone, so they are drawn one by one. Rows of a time split resemble their
    neighbours in time, so runs of neighbouring rows are drawn together (`order` is the rows in time order). Rows
    of a group split belong to an entity, so whole entities are drawn (`groups` names each row's entity).
    Drawing those row by row would make every figure look surer than it is.
    """
    rng = np.random.default_rng(seed)
    if kind == "group" and groups is not None:
        _, inverse = np.unique(groups, return_inverse=True)
        by_group = np.argsort(inverse, kind="stable")
        bounds = np.searchsorted(inverse[by_group], np.arange(inverse.max() + 2))
        for _ in range(count):
            picked = rng.integers(len(bounds) - 1, size=len(bounds) - 1)
            yield np.concatenate([by_group[bounds[g]:bounds[g + 1]] for g in picked])
    elif kind == "time" and order is not None:
        length = max(1, round(n ** (1 / 3)))
        blocks = -(-n // length)
        for _ in range(count):
            starts = rng.integers(n, size=blocks)
            yield order[((starts[:, None] + np.arange(length)[None, :]).ravel() % n)[:n]]
    else:
        for _ in range(count):
            yield rng.integers(n, size=n)


UNITS = {"random": "rows", "time": "runs of rows next to each other in time", "group": "whole groups"}


def redraw(score_of, names, draws):
    """Per name the score on every redraw; a redraw on which any score cannot be computed is left out for all."""
    values = {name: [] for name in names}
    for index in draws:
        row = {name: score_of(name, index) for name in names}
        if any(value is None or value != value for value in row.values()):
            continue
        for name, value in row.items():
            values[name].append(value)
    return {name: np.asarray(found, dtype=float) for name, found in values.items()}


def interval(values, level=LEVEL):
    """The range that holds `level` of the redraws, or None when too few redraws could be scored."""
    if len(values) < RESAMPLES // 2:
        return None
    low, high = np.percentile(values, [(1 - level) / 2 * 100, (1 + level) / 2 * 100])
    return {"low": float(low), "high": float(high)}


def lead(higher, value, other, values, others):
    """How much better `value` is than `other` (above 0 is better), with the range over the redraws."""
    sign = 1.0 if higher else -1.0
    found = interval(sign * (values - others)) or {"low": None, "high": None}
    return {"value": float(sign * (value - other)), **found}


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
