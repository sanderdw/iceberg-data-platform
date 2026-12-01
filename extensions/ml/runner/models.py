"""The ladder of candidates, and the model file: JSON that predicts and explains without running any code.

| Candidate | Classification | Regression |
| --- | --- | --- |
| baseline | always the class shares of the training part | always the training mean |
| linear | logistic regression (L2) | ridge regression |
| xgboost | gradient-boosted trees, XGBoost | gradient-boosted trees, XGBoost |

All three are always trained: the comparison is what the report teaches. A model file holds the
fitted preprocessing and the model as data (DECISIONS.md, spike 1): XGBoost's own JSON, or the
coefficients of the linear model. Loading one parses JSON; nothing in it is executed.
"""

import json
import warnings

import numpy as np

FORMAT = "iceberg-ml/1"
CANDIDATES = ("baseline", "linear", "xgboost")
ALGORITHMS = {"baseline": "Baseline", "linear": "Linear model", "xgboost": "Gradient boosting (XGBoost)"}


def softmax(z):
    z = z - z.max(axis=1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(axis=1, keepdims=True)


def sigmoid(z):
    return 1 / (1 + np.exp(-np.clip(z, -60, 60)))


# Fitting: y is integer class codes (classification) or floats (regression).

def fit_baseline(X, y, problem, classes):
    if problem == "classification":
        shares = np.bincount(y, minlength=len(classes)) / len(y)
        return {"shares": shares.tolist()}
    return {"mean": float(np.mean(y))}


def fit_linear(X, y, problem, classes, strength=1.0, seed=0):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if problem == "classification":
            from sklearn.linear_model import LogisticRegression

            model = LogisticRegression(C=strength, max_iter=2000, random_state=seed).fit(X, y)
            coef = model.coef_ if len(classes) > 2 else model.coef_[:1]
            intercept = model.intercept_ if len(classes) > 2 else model.intercept_[:1]
            return {"coef": np.asarray(coef).tolist(), "intercept": np.asarray(intercept).tolist(),
                    "strength": strength}
        from sklearn.linear_model import Ridge

        model = Ridge(alpha=strength).fit(X, y)
        return {"coef": [model.coef_.tolist()], "intercept": [float(model.intercept_)], "strength": strength}


def fit_xgboost(X, y, problem, classes, params, seed=0, threads=2):
    import xgboost as xgb

    settings = {"tree_method": "hist", "seed": seed, "nthread": threads, "verbosity": 0,
                **{k: v for k, v in params.items() if k != "n_estimators"}}
    if problem == "classification":
        if len(classes) > 2:
            settings.update(objective="multi:softprob", num_class=len(classes), eval_metric="mlogloss")
        else:
            settings.update(objective="binary:logistic", eval_metric="logloss")
    else:
        settings.update(objective="reg:squarederror", eval_metric="rmse")
    booster = xgb.train(settings, xgb.DMatrix(X, label=y), num_boost_round=int(params.get("n_estimators", 200)))
    return {"booster": json.loads(booster.save_raw("json")), "params": params}


def fit(candidate, X, y, problem, classes, params=None, seed=0):
    params = params or {}
    if candidate == "baseline":
        return fit_baseline(X, y, problem, classes)
    if candidate == "linear":
        return fit_linear(X, y, problem, classes, params.get("strength", 1.0), seed)
    return fit_xgboost(X, y, problem, classes, params, seed)


# Predicting and explaining from the fitted parameters (the same code reads a model file).

def booster_of(fitted):
    import xgboost as xgb

    booster = xgb.Booster()
    booster.load_model(bytearray(json.dumps(fitted["booster"]).encode()))
    return booster


def predict(candidate, fitted, X, problem, classes, booster=None):
    """Class probabilities (n × classes) or values (n)."""
    n = X.shape[0]
    if candidate == "baseline":
        if problem == "classification":
            return np.tile(np.asarray(fitted["shares"]), (n, 1))
        return np.full(n, fitted["mean"])
    if candidate == "linear":
        z = X @ np.asarray(fitted["coef"]).T + np.asarray(fitted["intercept"])
        if problem == "regression":
            return z[:, 0]
        if len(classes) == 2:
            p = sigmoid(z[:, 0])
            return np.column_stack([1 - p, p])
        return softmax(z)
    import xgboost as xgb

    booster = booster or booster_of(fitted)
    found = booster.predict(xgb.DMatrix(X))
    if problem == "regression":
        return found
    if len(classes) == 2:
        return np.column_stack([1 - found, found])
    return found


def contributions(candidate, fitted, X, problem, classes, chosen=None, booster=None):
    """Per row and matrix column, how much it pushed the prediction up or down (for the class `chosen` per row).

    Logistic models and trees explain on the log-odds scale, regression in the target's unit. The bias
    (what every row starts from) is left out.
    """
    n, width = X.shape
    if candidate == "baseline":
        return np.zeros((n, width))
    if candidate == "linear":
        coef = np.asarray(fitted["coef"])
        if problem == "classification" and len(classes) > 2:
            rows = chosen if chosen is not None else np.zeros(n, dtype=int)
            return X * coef[rows]
        return X * coef[0]
    import xgboost as xgb

    booster = booster or booster_of(fitted)
    found = booster.predict(xgb.DMatrix(X), pred_contribs=True)
    if found.ndim == 3:
        rows = chosen if chosen is not None else np.zeros(n, dtype=int)
        return found[np.arange(n), rows, :width]
    return found[:, :width]


def importance(candidate, fitted, X, origin):
    """How much each table column matters to the model, as shares that add up to 1."""
    if candidate == "baseline":
        return {}
    if candidate == "linear":
        coef = np.abs(np.asarray(fitted["coef"])).sum(axis=0)
        # The matrix is standardised, so a coefficient's size is the column's weight.
        weights = coef * (X.std(axis=0) if X.size else 1)
    else:
        weights = np.abs(contributions(candidate, fitted, X[:5000], "regression", [])).mean(axis=0) \
            if X.shape[0] else np.zeros(X.shape[1])
    totals = {}
    for column, weight in zip(origin, weights, strict=True):
        totals[column] = totals.get(column, 0.0) + float(weight)
    total = sum(totals.values()) or 1.0
    return dict(sorted(((c, w / total) for c, w in totals.items()), key=lambda item: -item[1]))


# The model file

def bundle(*, candidate, fitted, problem, classes, positive, target, preprocessing, threshold, plan_version, run,
           model_id):
    return {"format": FORMAT, "model": model_id, "run": run, "planVersion": plan_version, "candidate": candidate,
            "problem": problem, "target": target, "classes": [str(c) for c in classes], "positiveClass": positive,
            "threshold": threshold, "preprocessing": preprocessing.to_json(), "fitted": fitted}


def load(data):
    """A model file, checked: only known formats and candidates. Returns (bundle, Preprocessing)."""
    from runner.features import Preprocessing

    document = json.loads(data)
    if document.get("format") != FORMAT or document.get("candidate") not in CANDIDATES or \
            document.get("problem") not in ("classification", "regression"):
        raise ValueError("This is not a model file this runner can read.")
    return document, Preprocessing.from_json(document["preprocessing"])
