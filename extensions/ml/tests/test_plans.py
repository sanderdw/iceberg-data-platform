"""Plans through the API: the allowlist, versions, approval and training as the team's service account."""

import pytest

from evals.traps import by_name
from tests.conftest import DATABASES, TEAM, ToolRefused
from tests.lakehouse import put

SOURCE = {"database": "sales", "namespace": ["marts"], "table": "customers"}


def ready(stack, trap="churn_leak", table="customers"):
    trap = by_name(trap)
    put(stack.catalog, "marts", table, trap.table)
    stack.call("POST", f"/teams/{TEAM}/environments/development")
    run = stack.call("POST", "/profiles", "bob", json={
        "team": TEAM, **SOURCE, "table": table, "target": trap.target, "predictionTime": trap.prediction_time,
        "wait": 60}).json()
    profile = stack.call("GET", f"/profiles/{run['id']}").json()
    return trap, run, profile


def plan_from(profile, table="customers", **changes):
    document = {**profile["draft"], "source": {**SOURCE, "table": table}, "row": "one customer",
                "costs": {"falsePositive": 1, "falseNegative": 5}, **changes}
    return document


@pytest.mark.parametrize(("change", "field"), [
    ({"problem": "forecast"}, "problem"),
    ({"problem": "teleport"}, "problem"),
    ({"target": "../x"}, "target"),
    ({"features": {"include": ["churned"]}}, "features.include"),
    ({"features": {"include": []}}, "features.include"),
    ({"split": {"kind": "shuffle"}}, "split"),
    ({"split": {"kind": "time"}}, "split.column"),
    ({"split": {"kind": "random", "test": 0.9}}, "split.test"),
    ({"metric": "rmse"}, "metric"),
    ({"candidates": ["xgboost"]}, "candidates"),
    ({"search": {"minutes": 999}}, "search.minutes"),
    ({"costs": {"falsePositive": -1, "falseNegative": 1}}, "costs.falsePositive"),
    ({"currentPractice": "tenure_months"}, "currentPractice"),
    ({"currentPractice": {"column": "churned"}}, "currentPractice"),
    ({"currentPractice": {"column": "drop table"}}, "currentPractice.column"),
    ({"code": "import os"}, "code"),
])
def test_plans_are_checked_against_an_allowlist(stack, change, field):
    document = {"problem": "classification", "target": "churned", "features": {"include": ["tenure_months"]},
                **change}
    found = stack.call("POST", "/plans/validate", "carol", json={"document": document}).json()
    assert found["valid"] is False and found["problems"][0]["field"] == field, found
    if change.get("problem") == "forecast":
        assert found["problems"][0]["code"] == "not_available"


def test_validation_reads_the_profiles_findings(stack):
    _, run, profile = ready(stack)
    document = plan_from(profile)
    clean = stack.call("POST", "/plans/validate", json={"document": document, "profile": run["id"], "team": TEAM,
                                                        "environment": "development"}).json()
    assert clean["valid"] and clean["warnings"] == [], clean
    leak = next(f for f in profile["findings"] if f["code"] == "LEAKAGE_SUSPECT")
    bad = {**document, "features": {"include": [*document["features"]["include"], "cancel_date"], "exclude": []},
           "split": {"kind": "random"}}
    found = stack.call("POST", "/plans/validate", json={"document": bad, "profile": run["id"]}).json()
    assert found["valid"]
    assert {w["finding"] for w in found["warnings"]} >= {leak["id"]}
    assert any(w["code"] == "TIME_COLUMN" for w in found["warnings"])
    missing = stack.call("POST", "/plans/validate", json={"document": {**document, "target": "nope"},
                                                          "profile": run["id"]}).json()
    assert not missing["valid"] and missing["problems"][0]["field"] == "target"
    unknown = stack.call("POST", "/plans/validate", json={"document": document, "profile": "run-" + "0" * 24})
    assert (unknown.status_code, unknown.json()["code"]) == (422, "invalid_profile")
    # What is done today is a column with the target's own answers; a number is not, for a yes/no target.
    today = stack.call("POST", "/plans/validate", json={
        "document": {**document, "currentPractice": {"column": "monthly_fee"}}, "profile": run["id"]}).json()
    assert not today["valid"] and today["problems"][0]["field"] == "currentPractice.column"
    kept = stack.call("POST", "/plans/validate", json={
        "document": {**document, "currentPractice": {"column": "plan"}}, "profile": run["id"]}).json()
    assert kept["valid"] and kept["plan"]["currentPractice"] == {"column": "plan"}


def test_a_metric_must_fit_the_targets_answers(stack):
    """pr_auc, f1, recall and precision judge a yes/no question: three segments need accuracy, macro_f1 or log_loss.
    The plan is refused when it is checked, saved and trained, in words that say why and what fits."""
    _, run, profile = ready(stack, "multiclass", "segments")
    document = {**plan_from(profile, "segments", metric="pr_auc"), "row": "one customer"}
    document.pop("costs")
    found = stack.call("POST", "/plans/validate", json={"document": document, "profile": run["id"]}).json()
    problem = found["problems"][0]
    assert not found["valid"] and problem["field"] == "metric" and problem["code"] == "metric_does_not_fit"
    assert "segment has 3 possible answers" in problem["message"] and "accuracy (the share" in problem["message"]
    refused = stack.call("POST", "/plans", json={"team": TEAM, "name": "Segments", "document": document})
    assert refused.status_code == 422 and refused.json()["detail"]["field"] == "metric", refused.text
    plan = stack.call("POST", "/plans", json={"team": TEAM, "name": "Segments",
                                              "document": {**document, "metric": "macro_f1"}}).json()
    assert plan["version"] == 1, plan
    changed = stack.call("PATCH", f"/plans/{plan['id']}", json={"document": document})
    assert changed.status_code == 422 and "possible answers" in changed.json()["error"], changed.text


def test_runner_and_plan_agree_on_the_metrics():
    from ml import plan
    from runner import evaluate
    assert plan.METRICS_BY_KIND == evaluate.METRICS
    assert set(plan.METRICS["classification"]) == set(evaluate.METRICS["binary"]) | set(evaluate.METRICS["multiclass"])
    assert set(plan.METRIC_WORDS) >= set(plan.METRICS["classification"])


def test_a_version_in_the_plans_name_is_not_repeated(stack):
    _, _, profile = ready(stack)
    plan = stack.call("POST", "/plans", json={"team": TEAM, "name": "load_type model v3 v3",
                                              "document": plan_from(profile)}).json()
    assert plan["name"] == "load_type model"
    renamed = stack.call("PATCH", f"/plans/{plan['id']}", json={"name": "Churn version 2"}).json()
    assert renamed["name"] == "Churn"


def test_create_version_train_and_read_the_model(stack):
    _, _, profile = ready(stack)
    document = plan_from(profile)
    body = {"team": TEAM, "name": "Churn", "document": document,
            "interview": {"target": "which customers will cancel", "costs": "a miss is worse"}}
    assert stack.call("POST", "/plans", "carol", json=body).json()["code"] == "forbidden_role"
    created = stack.call("POST", "/plans", "bob", json=body)
    assert created.status_code == 201, created.text
    plan = created.json()
    assert plan["version"] == 1 and plan["database"] == DATABASES[("sales", "development")]
    assert plan["document"]["candidates"] == ["baseline", "linear", "xgboost"]
    assert plan["interview"]["target"] == "which customers will cancel"
    assert stack.call("POST", "/plans", "bob", json=body).json()["code"] == "name_taken"
    same = stack.call("PATCH", f"/plans/{plan['id']}", "bob", json={"document": document}).json()
    assert same["version"] == 1  # the same document is not a new version
    changed = stack.call("PATCH", f"/plans/{plan['id']}", "bob", json={
        "document": {**document, "metric": "recall"}, "expectedVersion": 1}).json()
    assert changed["version"] == 2 and changed["document"]["metric"] == "recall"
    conflict = stack.call("PATCH", f"/plans/{plan['id']}", "bob", json={"name": "x", "expectedVersion": 1})
    assert conflict.json()["code"] == "version_conflict"
    run = stack.call("POST", f"/plans/{plan['id']}/train", "bob", json={"version": 1, "wait": 120})
    assert run.status_code == 202, run.text
    run = run.json()
    assert run["status"] == "success", run
    assert run["kind"] == "train" and run["planVersion"] == 1 and run["summary"]["approvedBy"] == "bob"
    assert stack.bridge.tokens[-1][1] == "write"
    model = stack.call("GET", f"/models/{run['model']}", "carol").json()
    assert model["verdict"] == "usable" and model["planVersion"] == 1 and model["metric"] == "pr_auc"
    assert model["report"]["threshold"]["costs"] == {"falsePositive": 1, "falseNegative": 5}
    assert {f["code"] for f in model["findings"]} >= {"MODEL_CHOSEN", "TEST_RESULTS", "LEAKAGE_SUSPECT"}
    assert stack.tool("get_model", "carol", model=model["id"]) == model
    detail = stack.call("GET", f"/plans/{plan['id']}").json()
    assert [v["version"] for v in detail["versions"]] == [2, 1] and detail["models"][0]["id"] == model["id"]
    assert detail["lastRun"]["id"] == run["id"]
    listed = stack.call("GET", "/models").json()["models"]
    assert [m["id"] for m in listed] == [model["id"]] and "report" not in listed[0]
    suggested = model["threshold"]
    moved = stack.call("PUT", f"/models/{model['id']}/threshold", "bob", json={"threshold": 0.3}).json()
    assert moved["threshold"] == 0.3 and moved["thresholdBy"] == "bob" and suggested != 0.3
    assert stack.call("PUT", f"/models/{model['id']}/threshold", "carol", json={"threshold": 0.3}).status_code == 403
    assert stack.call("GET", f"/models/{model['id']}", "dave").json()["code"] == "unknown_model"


def test_a_regression_model_has_no_threshold(stack):
    _, _, profile = ready(stack, "regression_clean", "deliveries")
    document = plan_from(profile, "deliveries")
    document.pop("costs")
    plan = stack.call("POST", "/plans", json={"team": TEAM, "name": "Minutes", "document": document}).json()
    run = stack.call("POST", f"/plans/{plan['id']}/train", json={"wait": 120}).json()
    assert run["status"] == "success", run
    refused = stack.call("PUT", f"/models/{run['model']}/threshold", json={"threshold": 0.4})
    assert refused.json()["code"] == "no_threshold"


def test_production_needs_an_administrator(stack):
    put(stack.catalog, "marts", "customers", by_name("clean").table)
    stack.call("POST", f"/teams/{TEAM}/environments/production")
    body = {"team": TEAM, "environment": "production", "database": "sales", "namespace": ["marts"],
            "table": "customers"}
    assert stack.call("POST", "/profiles", "bob", json=body).json()["code"] == "forbidden_role"
    assert stack.call("POST", "/profiles", "alice", json=body).status_code == 202


def test_one_training_at_a_time(stack):
    _, _, profile = ready(stack)
    plan = stack.call("POST", "/plans", json={"team": TEAM, "name": "Churn", "document": plan_from(profile)}).json()
    stack.launcher.hold = True
    first = stack.call("POST", f"/plans/{plan['id']}/train", json={})
    assert first.status_code == 202
    second = stack.call("POST", f"/plans/{plan['id']}/train", json={})
    assert second.json()["code"] == "run_in_progress"
    with pytest.raises(ToolRefused, match="run_in_progress"):
        stack.tool("train_plan", plan=plan["id"])
    assert stack.call("POST", f"/runs/{first.json()['id']}/cancel", "bob").json()["cancelling"] is True


def test_deleting_a_plan_keeps_what_it_wrote(stack):
    _, _, profile = ready(stack)
    plan = stack.call("POST", "/plans", json={"team": TEAM, "name": "Churn", "document": plan_from(profile)}).json()
    run = stack.call("POST", f"/plans/{plan['id']}/train", json={"wait": 120}).json()
    assert stack.call("DELETE", f"/plans/{plan['id']}?confirmName=Churn", "carol").status_code == 403
    assert stack.call("DELETE", f"/plans/{plan['id']}?confirmName=x").json()["code"] == "confirmation_mismatch"
    deleted = stack.call("DELETE", f"/plans/{plan['id']}?confirmName=Churn", "bob").json()
    assert deleted == {"deleted": True, "plan": plan["id"], "note": deleted["note"]}
    assert stack.call("GET", f"/plans/{plan['id']}").json()["code"] == "unknown_plan"
    assert stack.call("GET", f"/models/{run['model']}").json()["code"] == "unknown_model"
    assert stack.catalog.load_table(("ml", "models")).scan().to_arrow().num_rows == 1
    store = stack.services.store
    assert store.version(plan["id"], 1) is None and not store.runs([TEAM], plan=plan["id"])


def test_a_plan_is_deleted_whole_or_not_at_all(stack):
    import sqlite3

    _, _, profile = ready(stack)
    plan = stack.call("POST", "/plans", json={"team": TEAM, "name": "Churn", "document": plan_from(profile)}).json()
    run = stack.call("POST", f"/plans/{plan['id']}/train", json={"wait": 120}).json()
    store = stack.services.store
    store.db.execute("CREATE TRIGGER refuse BEFORE DELETE ON plans BEGIN SELECT RAISE(ABORT, 'refused'); END")
    with pytest.raises(sqlite3.IntegrityError):
        store.delete_plan(plan["id"])
    # The runs and the model deleted before the plan came back with it.
    assert store.plan(plan["id"]) and store.runs([TEAM], plan=plan["id"]) and store.model(run["model"])
