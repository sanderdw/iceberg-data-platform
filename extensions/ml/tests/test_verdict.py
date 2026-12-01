"""How sure a figure is, the comparison with what is done today, and the reading of every finding."""

import dataclasses

import numpy as np
import pyarrow as pa
import pytest

from evals.traps import all_traps, by_name
from ml.agent import checks
from runner import evaluate
from runner.readings import READERS
from runner.source import SourceError
from tests.training import draft_for, train_trap


def with_column(trap, name, values):
    return dataclasses.replace(trap, table=trap.table.append_column(name, pa.array(values)))


def finding(result, code):
    return next((f for f in result["findings"] if f["code"] == code), None)


def quoted(result):
    """Every reading, said word for word with its citation, passes the narration check."""
    return [f["code"] for f in result["findings"] if not f["reading"] or not checks.check_answer(
        f"{f['reading']} [{f['id']}]", {f["id"]: f})["grounded"]]


def test_a_lead_that_can_be_chance_is_not_a_lead():
    sure = {"value": 0.2, "low": 0.1, "high": 0.3}
    unsure = {"value": 0.12, "low": -0.02, "high": 0.25}
    assert evaluate.verdict("roc_auc", "linear", 0.72, 0.5, sure) == "usable"
    assert evaluate.verdict("roc_auc", "linear", 0.62, 0.5, unsure) == "not_better_than_baseline"
    assert evaluate.verdict("roc_auc", "baseline", 0.5, 0.5, sure) == "not_better_than_baseline"
    # ROC AUC starts at 0.5, so the bar for usable is an AUC of 0.7; other metrics keep a skill of 0.15.
    assert evaluate.verdict("roc_auc", "linear", 0.65, 0.5, sure) == "weak"
    assert evaluate.verdict("mae", "linear", 8.0, 10.0, sure) == "usable"
    assert evaluate.verdict("mae", "linear", 9.0, 10.0, sure) == "weak"
    today = {"shown": False}
    assert evaluate.verdict("roc_auc", "linear", 0.8, 0.5, sure, today) == "not_better_than_current_practice"
    assert evaluate.verdict("roc_auc", "linear", 0.8, 0.5, sure, {"shown": True}) == "usable"
    assert evaluate.verdict("roc_auc", "linear", 0.999, 0.5, sure, today) == "suspicious"  # leakage comes first


def test_test_rows_are_redrawn_the_way_they_depend_on_each_other():
    groups = np.repeat(np.arange(20), 5).astype(str)
    for index in evaluate.resamples(100, "group", groups=groups, count=5):
        _, sizes = np.unique(groups[index], return_counts=True)
        assert len(index) == 100 and (sizes % 5 == 0).all()  # whole groups, never part of one
    order = np.arange(1000)
    for index in evaluate.resamples(1000, "time", order=order, count=5):
        steps = np.diff(index)
        assert len(index) == 1000 and (steps == 1).mean() > 0.85  # runs of neighbours in time
    first = [i.tolist() for i in evaluate.resamples(50, "random", count=3)]
    assert first == [i.tolist() for i in evaluate.resamples(50, "random", count=3)]  # the same draws every run
    assert evaluate.interval(np.arange(10.0)) is None  # too few redraws could be scored: no range


def test_the_report_says_how_sure_the_test_score_is():
    result, _ = train_trap(by_name("regression_clean"))
    test = result["report"]["test"]
    assert test["interval"]["low"] < test["value"] < test["interval"]["high"]
    assert test["lead"]["low"] > 0 and test["sure"] == {"level": 0.95, "redraws": 200, "units": "rows"}
    assert result["summary"]["testLow"] == test["interval"]["low"]
    results = finding(result, "TEST_RESULTS")
    assert "would land between" in results["reading"] and results["evidence"]["interval"]
    assert "more than chance explains" in finding(result, "BEATS_BASELINE")["reading"]
    assert quoted(result) == []


def test_a_model_no_better_than_what_is_done_today_is_not_usable():
    trap = by_name("regression_clean")
    target = np.array(trap.table.column(trap.target).to_pylist(), dtype=float)
    noise = np.random.default_rng(0).normal(0, target.std() * 0.02, len(target))
    trap = with_column(trap, "planner_estimate", target + noise)  # today's estimate is nearly right already
    plan = {**draft_for(trap), "currentPractice": {"column": "planner_estimate"}}
    assert "planner_estimate" not in plan["features"]["include"]  # the profile saw that it gives the answer away
    result, _ = train_trap(trap, plan=plan)
    assert result["summary"]["verdict"] == "not_better_than_current_practice"
    today = finding(result, "NOT_BETTER_THAN_CURRENT_PRACTICE")
    assert today["column"] == "planner_estimate" and today["severity"] == "high"
    assert today["evidence"]["currentPractice"] < today["evidence"]["model"]  # mae: lower is better
    assert "not better than what is done today" in today["reading"]
    assert finding(result, "BEATS_BASELINE") and result["report"]["currentPractice"]["shown"] is False
    assert quoted(result) == []


def test_a_model_that_beats_what_is_done_today_says_so():
    trap = by_name("regression_clean")
    shuffled = np.random.default_rng(0).permutation(trap.table.column(trap.target).to_pylist())
    trap = with_column(trap, "last_time", shuffled)
    result, _ = train_trap(trap, plan={**draft_for(trap), "currentPractice": {"column": "last_time"}})
    assert result["summary"]["verdict"] == "usable"
    today = finding(result, "BEATS_CURRENT_PRACTICE")
    assert today["evidence"]["gap"]["low"] > 0 and "better than what is done today" in today["reading"]
    clear = finding(result, "TEST_RESULTS")["evidence"]["clear"]
    assert "NOT_BETTER_THAN_CURRENT_PRACTICE" in clear


def test_a_yes_or_no_practice_is_compared_by_what_its_mistakes_cost():
    trap = by_name("clean")
    coin = np.random.default_rng(0).random(trap.table.num_rows) < 0.5
    trap = with_column(trap, "officer_says", coin)
    plan = {**draft_for(trap), "currentPractice": {"column": "officer_says"},
            "costs": {"falsePositive": 1, "falseNegative": 2}}
    result, _ = train_trap(trap, plan=plan)
    today = finding(result, "BEATS_CURRENT_PRACTICE")
    evidence = today["evidence"]
    assert evidence["measure"] == "cost" and evidence["model"] < evidence["currentPractice"]
    assert evidence["practiceCounts"]["rows"] == evidence["modelCounts"]["rows"] == evidence["rows"]
    assert "flags" in today["reading"] and "per row" in today["reading"]
    assert quoted(result) == []


@pytest.mark.parametrize(("trap", "column", "values"), [
    ("regression_clean", "notes", lambda n: ["x"] * n),  # a number needs a number
    ("clean", "score", lambda n: [0.3] * n),  # a category needs the target's own answers
    ("clean", "mostly_empty", lambda n: [True] * 10 + [None] * (n - 10)),  # too few rows to compare with
])
def test_what_is_done_today_must_be_comparable(trap, column, values):
    trap = by_name(trap)
    trap = with_column(trap, column, values(trap.table.num_rows))
    plan = {**draft_for(trap), "currentPractice": {"column": column}}
    plan["features"]["include"] = [c for c in plan["features"]["include"] if c != column]
    with pytest.raises(SourceError) as refused:
        train_trap(trap, plan=plan)
    assert refused.value.code == "invalid_plan" and column in str(refused.value)


PRACTICES = [(trap, column, verdict) for trap in all_traps() for column, verdict in trap.practice.items()]


@pytest.mark.parametrize(("trap", "column", "verdict"), PRACTICES, ids=[f"{t.name}.{c}" for t, c, _ in PRACTICES])
def test_every_practice_trap_gets_its_verdict(trap, column, verdict):
    """A plan that names the trap's column for what is done today ends as its construction promises."""
    result, _ = train_trap(trap, plan={**draft_for(trap), "currentPractice": {"column": column}})
    assert result["summary"]["verdict"] == verdict, result["report"]["currentPractice"]
    code = "BEATS_CURRENT_PRACTICE" if verdict == "usable" else "NOT_BETTER_THAN_CURRENT_PRACTICE"
    assert finding(result, code)["column"] == column and quoted(result) == []


def test_the_cases_name_real_tables_and_columns():
    import yaml

    from scripts.agent_eval import CASES

    cases = yaml.safe_load(CASES.read_text())["cases"]
    assert len({c["name"] for c in cases}) == len(cases)
    named = 0
    for case in cases:
        trap = by_name(case["inputs"]["table"])  # StopIteration: a case about a table that is no trap
        plan = case["expected_output"].get("plan") or {}
        if plan.get("current_practice"):
            named += 1
            assert plan["current_practice"] in trap.practice, case["name"]
            if case["expected_output"].get("verdict"):
                assert case["expected_output"]["verdict"] == trap.practice[plan["current_practice"]], case["name"]
    assert named >= 3 and any("current_practice" in (c["expected_output"].get("plan") or {}) and
                              c["expected_output"]["plan"]["current_practice"] is None for c in cases)


def test_the_choice_names_who_was_about_as_good():
    result, _ = train_trap(by_name("no_signal"))
    chosen = finding(result, "MODEL_CHOSEN")
    evidence = chosen["evidence"]
    assert sorted(evidence["within"] + evidence["outside"]) == ["baseline", "linear", "xgboost"]
    assert evidence["chosen"] in evidence["within"] and "About as good:" in chosen["reading"]
    assert "chose the baseline" in finding(result, "NOT_BETTER_THAN_BASELINE")["reading"]


def test_every_finding_code_has_a_reading():
    from runner.findings import CODES

    assert set(READERS) == set(CODES)
