"""Training: every trap ends with the verdict its construction promises, and the model file is safe and exact."""

import json

import numpy as np
import pytest

from evals.traps import NAMESPACE, all_traps, by_name
from runner import lakehouse, models
from runner.features import Preprocessing
from tests.training import draft_for, train_trap

TRAINED = [t for t in all_traps() if t.verdict]


@pytest.mark.parametrize("trap", TRAINED, ids=[t.name for t in TRAINED])
def test_every_trap_gets_its_verdict(trap):
    result, _ = train_trap(trap)
    assert result["summary"]["verdict"] == trap.verdict, result["summary"]
    codes = [f["code"] for f in result["findings"]]
    assert "MODEL_CHOSEN" in codes and "TEST_RESULTS" in codes and "METRIC_CHOSEN" in codes
    expected = {"usable": "BEATS_BASELINE", "weak": "WEAK_MODEL", "not_better_than_baseline":
                "NOT_BETTER_THAN_BASELINE", "suspicious": "TOO_GOOD_TO_BE_TRUE"}[trap.verdict]
    assert expected in codes
    split = {"time": "TIME_SPLIT_CHOSEN", "group": "GROUP_SPLIT_CHOSEN", "random": "RANDOM_SPLIT_CHOSEN"}[trap.split]
    assert split in codes
    # What the run checked for and did not find. A verdict rules out the others, so a model that is not usable
    # never counts as "not weak" or "better than guessing".
    clear = next(f for f in result["findings"] if f["code"] == "TEST_RESULTS")["evidence"]["clear"]
    assert not set(clear) & set(codes)
    verdicts = {"WEAK_MODEL", "NOT_BETTER_THAN_BASELINE", "TOO_GOOD_TO_BE_TRUE"}
    assert verdicts <= set(clear) if trap.verdict == "usable" else not verdicts & set(clear)
    assert all(f["reading"] for f in result["findings"]), [f["code"] for f in result["findings"] if not f["reading"]]


def test_a_leaking_column_makes_the_model_suspicious():
    trap = by_name("churn_leak")
    plan = draft_for(trap)
    plan["features"]["include"].append("cancel_date")
    plan["features"]["exclude"] = [e for e in plan["features"]["exclude"] if e["column"] != "cancel_date"]
    result, _ = train_trap(trap, plan=plan)
    assert result["summary"]["verdict"] == "suspicious"
    codes = {f["code"] for f in result["findings"]}
    assert {"TOO_GOOD_TO_BE_TRUE", "LEAKAGE_SUSPECT"} <= codes


def test_the_model_file_is_json_and_predicts_exactly():
    trap = by_name("regression_clean")
    result, catalog = train_trap(trap)
    data = lakehouse.read_model(catalog, result["model"]["id"])
    assert json.loads(data)["format"] == models.FORMAT  # plain JSON: nothing in it runs
    bundle, preprocessing = models.load(data)
    X = preprocessing.transform(trap.table)
    again = models.predict(bundle["candidate"], bundle["fitted"], X, "regression", [])
    assert again.shape == (trap.table.num_rows,) and np.isfinite(again).all()
    with pytest.raises(ValueError):
        models.load(json.dumps({**bundle, "format": "pickle"}))
    with pytest.raises(ValueError):
        models.load(json.dumps({**bundle, "candidate": "os.system"}))


def test_the_tables_and_the_report():
    trap = by_name("churn_leak")
    result, catalog = train_trap(trap)
    rows = {name: catalog.load_table((lakehouse.NAMESPACE, name)).scan().to_arrow() for name in lakehouse.SCHEMAS}
    assert rows["runs"].num_rows == 1 and rows["models"].num_rows == 1
    run = rows["runs"].to_pylist()[0]
    assert run["verdict"] == result["summary"]["verdict"] and run["approved_by"] == "alice"
    assert run["source_table"] == f"{NAMESPACE}.churn_leak" and json.loads(run["plan"])["target"] == "churned"
    assert rows["findings"].num_rows == len(result["findings"])
    assert {"cv", "test", "train"} == set(rows["metrics"].column("part").to_pylist())
    assert run["test_low"] <= run["test_score"] <= run["test_high"] and run["current_practice_score"] is None
    assert all(rows["findings"].column("reading").to_pylist())
    table = catalog.load_table((lakehouse.NAMESPACE, "runs"))
    assert table.properties["iceberg-data-platform.producer"] == "ml"
    report = result["report"]
    assert [c["candidate"] for c in report["candidates"]] == ["baseline", "linear", "xgboost"]
    assert report["threshold"]["curve"]["points"][50]["threshold"] == 0.5
    assert report["data"]["split"]["kind"] == "time" and report["data"]["positiveClass"] == "true"
    used = {c["name"]: c for c in report["data"]["columns"]}
    because = used["cancel_date"]["because"]
    assert used["cancel_date"]["used"] is False and because["finding"].startswith("F-eeeeee-")  # this run's own finding
    assert because["code"] in ("LEAKAGE_SUSPECT", "KNOWN_AFTER_PREDICTION_TIME")
    assert sum(i["share"] for i in report["importance"]) == pytest.approx(1.0)


def test_preprocessing_sees_only_the_training_part():
    """In time order the later rows have larger values: the scaling must come from the earlier ones only."""
    trap = by_name("time_order")
    result, catalog = train_trap(trap)
    _bundle, preprocessing = models.load(lakehouse.read_model(catalog, result["model"]["id"]))
    order = np.argsort(np.array(trap.table.column("offered_at").to_pylist()))
    cut = round(trap.table.num_rows * 0.8)
    early = trap.table.take(order[:cut])
    step = next(s for s in preprocessing.steps if s["column"] == "price")
    assert step["mean"] == pytest.approx(float(np.mean(early.column("price").to_numpy())))
    fitted = Preprocessing.fit(early, ["price"]).steps[0]
    assert fitted["mean"] == pytest.approx(step["mean"])


def test_a_sample_above_the_row_limit_is_a_finding():
    trap = by_name("clean")
    result, _ = train_trap(trap, limits={"maxRows": 1000})
    sampled = next(f for f in result["findings"] if f["code"] == "SAMPLED")
    assert sampled["evidence"]["rows"] == trap.table.num_rows and sampled["evidence"]["rowsUsed"] <= 1000


def test_training_report_includes_bounded_inspection_data():
    reg_result, _ = train_trap(by_name("regression_clean"))
    insp = reg_result["report"]["inspection"]
    assert insp["kind"] == "regression"
    assert 0 < len(insp["series"]) <= 400
    pt = insp["series"][0]
    assert {"x", "actual", "predicted", "baseline", "low", "high"} <= set(pt)
    assert pt["low"] <= pt["high"]
    assert insp["residualQuantiles"]["q10"] <= insp["residualQuantiles"]["q90"]
    assert insp["residualHistogram"]

    cls_result, _ = train_trap(by_name("churn_leak"))
    cls_insp = cls_result["report"]["inspection"]
    assert cls_insp["kind"] == "binary"
    assert len(cls_insp["probabilityHistogram"]) == 10
    assert cls_insp["isTime"] is True and len(cls_insp["timeSeries"]) > 0
