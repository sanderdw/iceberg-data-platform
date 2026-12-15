"""Scoring, the verdict gate, deleting a model and promoting a plan."""

import json
from datetime import UTC, datetime

import pyarrow as pa
import pytest

from evals.traps import by_name
from runner import lakehouse
from runner.features import Preprocessing
from runner.score import predict_piece, schema_for
from tests.conftest import TEAM, ToolRefused
from tests.lakehouse import put
from tests.test_plans import plan_from, ready

OUTPUT = {"namespace": ["scores"], "table": "churn"}


def trained(stack, trap="churn_leak", table="customers", **changes):
    _, _, profile = ready(stack, trap, table)
    document = plan_from(profile, table, **changes)
    plan = stack.call("POST", "/plans", json={"team": TEAM, "name": f"Plan {table}", "document": document}).json()
    run = stack.call("POST", f"/plans/{plan['id']}/train", json={"wait": 120}).json()
    assert run["status"] == "success", run
    return plan, stack.call("GET", f"/models/{run['model']}").json()


def test_scoring_preserves_source_fields_named_like_predictions(stack):
    moment = datetime(2026, 1, 1, tzinfo=UTC)
    now = datetime(2026, 2, 1, tzinfo=UTC)
    table = pa.table({"scored_at": [moment], "source_scored_at": [7], "prediction": ["old"],
                      "MODEL_ID": ["previous"], "reason_1_effect": [42], "x": [1.0]})
    keys = table.column_names[:-1]
    bundle = {"problem": "regression", "candidate": "baseline", "classes": [], "fitted": {"mean": 2.5},
              "model": "current"}
    schema = schema_for(bundle, table.schema, keys)
    assert len({name.casefold() for name in schema.names}) == len(schema)
    result, _ = predict_piece(bundle, Preprocessing.fit(table, ["x"]), table, keys, schema, 0.5, now, None)
    row = put(stack.catalog, "scores", "collisions", result).scan().to_arrow().to_pylist()[0]
    assert row["source_source_scored_at"] == moment and row["scored_at"] == now
    assert row["source_scored_at"] == 7
    assert row["source_prediction"] == "old" and row["prediction"] == 2.5
    assert row["source_MODEL_ID"] == "previous" and row["model_id"] == "current"
    assert row["source_reason_1_effect"] == 42 and row["reason_1_effect"] == 0


def test_scoring_writes_predictions_with_reasons(stack):
    plan, model = trained(stack)
    body = {"database": "sales", "namespace": ["marts"], "table": "customers", "output": OUTPUT, "wait": 120}
    assert stack.call("POST", f"/models/{model['id']}/score", "carol", json=body).status_code == 403
    run = stack.call("POST", f"/models/{model['id']}/score", "bob", json=body).json()
    assert run["status"] == "success", run
    assert run["kind"] == "score" and run["output"]["table"] == "churn" and run["summary"]["rows"] == 3000
    table = stack.catalog.load_table(("scores", "churn"))
    rows = table.scan().to_arrow()
    assert rows.num_rows == 3000
    assert {"customer_id", "prediction", "probability", "reason_1", "reason_1_effect", "model_id"} <= set(
        rows.column_names)
    split = plan["document"]["split"]
    assert split["kind"] == "time" and split["column"] in rows.column_names  # each prediction keeps its moment
    assert set(rows.column("prediction").to_pylist()) <= {"true", "false"}
    assert "cancel_date" not in set(rows.column("reason_1").to_pylist())  # left out, so it explains nothing
    properties = table.properties
    assert properties["iceberg-data-platform.producer"] == "ml"
    assert properties["iceberg-data-platform.quality.status"] == "pass"
    inputs = json.loads(properties["iceberg-data-platform.lineage.inputs"])
    assert [i["name"] for i in inputs] == ["customers", "customers"]
    # The threshold the person chose is what scoring uses.
    stack.call("PUT", f"/models/{model['id']}/threshold", json={"threshold": 0.99})
    again = stack.call("POST", f"/models/{model['id']}/score", json=body).json()
    assert again["summary"]["threshold"] == 0.99
    rows = stack.catalog.load_table(("scores", "churn")).scan().to_arrow()
    assert rows.num_rows == 3000  # replaced, not appended
    flagged = sum(1 for p in rows.column("prediction").to_pylist() if p == "true")
    assert flagged < 100


def test_a_model_that_is_not_usable_scores_only_when_accepted(stack):
    _plan, model = trained(stack, "no_signal", "visitors")
    assert model["verdict"] == "not_better_than_baseline"
    body = {"database": "sales", "namespace": ["marts"], "table": "visitors", "output": OUTPUT, "wait": 120}
    refused = stack.call("POST", f"/models/{model['id']}/score", json=body)
    assert refused.status_code == 409 and refused.json()["code"] == "verdict_not_accepted"
    assert stack.call("POST", f"/models/{model['id']}/score", json={**body, "acceptVerdict": "weak"}).status_code == 409
    run = stack.call("POST", f"/models/{model['id']}/score", "bob",
                     json={**body, "acceptVerdict": "not_better_than_baseline"}).json()
    assert run["status"] == "success" and run["acceptedVerdict"] == "not_better_than_baseline"
    properties = stack.catalog.load_table(("scores", "churn")).properties
    assert properties["iceberg-data-platform.quality.status"] == "warn"
    assert "used anyway by bob" in properties["iceberg-data-platform.quality.summary"]


def test_scoring_reports_drift_and_refuses_foreign_tables(stack):
    _plan, model = trained(stack, "regression_clean", "deliveries", costs=None)
    shifted = by_name("regression_clean").table
    distance = pa.array([v * 3 for v in shifted.column("distance_km").to_pylist()])
    shifted = shifted.set_column(shifted.schema.get_field_index("distance_km"), "distance_km", distance)
    shifted = shifted.drop_columns(["vehicle"])
    put(stack.catalog, "marts", "next_week", shifted)
    body = {"database": "sales", "namespace": ["marts"], "table": "next_week",
            "output": {"namespace": ["scores"], "table": "minutes"}, "wait": 120}
    run = stack.call("POST", f"/models/{model['id']}/score", json=body).json()
    assert run["status"] == "success", run
    result = stack.services.store.result(run["id"])
    codes = {(f["code"], f["column"]) for f in result["findings"]}
    assert ("DISTRIBUTION_SHIFTED", "distance_km") in codes and ("COLUMN_MISSING", "vehicle") in codes
    # get_run exposes the bounded scoring inspection preview; list_runs stays lean without it.
    detailed = stack.call("GET", f"/runs/{run['id']}").json()
    assert detailed["inspection"]["kind"] == "regression"
    assert detailed["inspection"]["hasBand"] is True
    assert 0 < len(detailed["inspection"]["series"]) <= 400
    assert detailed["inspection"]["topDrivers"]
    listed = stack.call("GET", "/runs", params={"kind": "score"}).json()["runs"]
    assert all("inspection" not in item for item in listed)
    put(stack.catalog, "marts", "someone_elses", shifted)
    taken = stack.call("POST", f"/models/{model['id']}/score", json={
        **body, "output": {"namespace": ["marts"], "table": "someone_elses"}}).json()
    assert taken["status"] == "failed" and taken["summary"]["errorCode"] == "output_taken"
    ml = stack.call("POST", f"/models/{model['id']}/score", json={**body, "output": {"namespace": ["ml"],
                                                                                     "table": "x"}})
    assert ml.status_code == 422


def test_deleting_a_model(stack):
    _plan, model = trained(stack)
    assert stack.call("DELETE", f"/models/{model['id']}?confirmName={model['name']}", "bob").status_code == 403
    wrong = stack.call("DELETE", f"/models/{model['id']}?confirmName=nope")
    assert wrong.json()["code"] == "confirmation_mismatch"
    with pytest.raises(ToolRefused, match="confirmation_mismatch"):
        stack.tool("delete_model", model=model["id"], confirm_name="nope")
    deleted = stack.call("DELETE", f"/models/{model['id']}?confirmName={model['name']}").json()
    assert deleted["deleted"] is True and deleted["model"] == model["id"]
    assert stack.call("GET", f"/models/{model['id']}").json()["code"] == "unknown_model"
    with pytest.raises(LookupError):
        lakehouse.read_model(stack.catalog, model["id"])
    assert stack.catalog.load_table(("ml", "runs")).scan().to_arrow().num_rows == 1  # history stays


def test_promotion_trains_again_in_the_next_environment(stack):
    plan, model = trained(stack)
    assert stack.call("POST", f"/plans/{plan['id']}/promote", json={"environment": "production"}).json()["code"] == \
        "invalid_environment"
    refused = stack.call("POST", f"/plans/{plan['id']}/promote", json={"wait": 120})
    assert refused.json()["code"] == "environment_not_enabled", refused.json()
    stack.call("POST", f"/teams/{TEAM}/environments/acceptance")
    promoted = stack.call("POST", f"/plans/{plan['id']}/promote", "bob", json={"wait": 120}).json()
    assert promoted["run"]["status"] == "success", promoted
    there = promoted["plan"]
    assert there["environment"] == "acceptance" and there["promotedFrom"] == plan["id"]
    assert there["document"]["source"]["database"] != plan["document"]["source"]["database"]
    other = stack.call("GET", f"/models/{promoted['run']['model']}").json()
    assert other["environment"] == "acceptance" and other["comparison"]["model"] == model["id"]
    assert other["comparison"]["environment"] == "development"
    # To production only a team administrator, and only from acceptance.
    stack.call("POST", f"/teams/{TEAM}/environments/production")
    assert stack.call("POST", f"/plans/{there['id']}/promote", "bob", json={}).json()["code"] == "forbidden_role"
    again = stack.call("POST", f"/plans/{plan['id']}/promote", "bob", json={"wait": 120}).json()
    assert again["plan"]["id"] == there["id"]  # the same plan there, a new version only when it changed


def test_promotion_never_writes_to_a_shared_database(stack, monkeypatch):
    plan, _ = trained(stack)
    stack.call("POST", f"/teams/{TEAM}/environments/acceptance")
    me = stack.bridge.me

    async def shared_only(token, fresh=False):
        # In acceptance the team has no sales of its own, only one another team shares with it.
        found = await me(token, fresh)
        own = [d for d in found["databases"] if (d["name"], d["environment"]) == ("sales", "acceptance")]
        found["databases"] = [d for d in found["databases"] if d not in own]
        found["sharedDatabases"] = [{**d, "team": "team-" + "c" * 32, "sharedWithTeam": TEAM} for d in own]
        return found

    monkeypatch.setattr(stack.bridge, "me", shared_only)
    refused = stack.call("POST", f"/plans/{plan['id']}/promote", "bob", json={"wait": 120}).json()
    assert refused["code"] == "database_missing", refused
    assert [p["environment"] for p in stack.call("GET", "/plans").json()["plans"]] == ["development"]
