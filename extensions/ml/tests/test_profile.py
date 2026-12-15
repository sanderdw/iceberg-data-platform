"""Profiles: every trap table gives the findings its construction promises, through the API and alone."""

from types import SimpleNamespace
from unittest.mock import Mock

import pyarrow as pa
import pytest

from evals.traps import all_traps, by_name
from runner.findings import Findings
from runner.profile import profile
from runner.source import Source, SourceError, read_table, total_rows
from tests.conftest import DATABASES, TEAM, ToolRefused
from tests.lakehouse import put

TRAPS = all_traps()


def found(result):
    """The findings that say something is wrong or worth acting on; info findings only describe."""
    return {(f["code"], f["column"]) for f in result["findings"] if f["severity"] != "info"}


def matches(expected, findings):
    code, column = expected
    return any((code == "ANY" or code == c) and (column is None or column == col) for c, col in findings)


def snapshot(**summary):
    properties = {key.replace("_", "-"): str(value) for key, value in summary.items()}
    return SimpleNamespace(summary=SimpleNamespace(additional_properties=properties))


def test_a_tables_rows_leave_out_the_deleted_ones():
    # A dbt replace deletes the old rows by position and appends the new ones: three builds of 1,878 rows.
    assert total_rows(snapshot(total_records=5634, total_position_deletes=3756, total_equality_deletes=0)) == 1878
    assert total_rows(snapshot(total_records=1878)) == 1878
    assert total_rows(snapshot(total_records=10, total_equality_deletes=2)) is None
    assert total_rows(snapshot()) is None
    assert total_rows(None) == 0


@pytest.mark.parametrize("rows", [0, 25, 40, 500])
@pytest.mark.parametrize("summary", [{}, {"total_records": 600, "total_equality_deletes": 2}])
def test_unknown_snapshot_count_uses_live_rows_before_sampling(rows, summary):
    catalog = Mock()
    table = catalog.load_table.return_value
    snap = snapshot(**summary)
    snap.snapshot_id = 42
    table.current_snapshot.return_value = snap
    table.schema.return_value.fields = []
    data = pa.table({"id": range(rows)})
    scan = table.scan.return_value
    scan.count.return_value = rows
    scan.to_arrow.return_value = data
    scan.to_arrow_batch_reader.return_value = data.to_reader(max_chunksize=15)
    source = read_table(catalog, ("marts", "customers"), 40, ["id"])
    table.scan.assert_called_once_with(snapshot_id=42, selected_fields=("id",))
    assert source.rows == rows and source.sampled == (rows > 40)
    if rows <= 40:
        assert source.data.equals(data)
    else:
        assert 0 < source.data.num_rows <= 40


@pytest.mark.parametrize("error", [NotImplementedError, ValueError])
def test_unsupported_equality_deletes_explain_the_failure_without_a_file_path(error):
    catalog = Mock()
    table = catalog.load_table.return_value
    snap = snapshot(total_records=600, total_equality_deletes=2)
    snap.snapshot_id = 42
    table.current_snapshot.return_value = snap
    table.scan.return_value.count.side_effect = error("PyIceberg does not yet support equality deletes: s3://private")
    with pytest.raises(SourceError) as exc:
        read_table(catalog, ("marts", "customers"), 40)
    assert exc.value.code == "equality_deletes_unsupported" and "private" not in str(exc.value)


@pytest.mark.parametrize("trap", TRAPS, ids=[t.name for t in TRAPS])
def test_every_trap_gives_its_findings(trap):
    source = Source(data=trap.table, kind="table", rows=trap.table.num_rows, snapshot="1",
                    types={f.name: str(f.type) for f in trap.table.schema})
    result = profile(source, Findings("run-" + "c" * 24), target=trap.target, prediction_time=trap.prediction_time)
    findings = found(result)
    assert [p for p in trap.present if not matches(p, findings)] == [], findings
    assert [a for a in trap.absent if matches(a, findings)] == [], findings
    if result["draft"]:
        assert result["draft"]["split"]["kind"] == trap.split
        excluded = {e["column"] for e in result["draft"]["features"]["exclude"]}
        assert set(trap.excluded) <= excluded
        assert trap.target not in result["draft"]["features"]["include"]
    # What it checked for and did not find is a finding too, so "no column leaks" has something to cite.
    summary = next(f for f in result["findings"] if f["code"] == "TABLE_SUMMARY")
    assert not set(summary["evidence"]["clear"]) & {code for code, _ in findings}
    assert summary["evidence"]["columnNames"] == trap.table.column_names
    # Every finding says in words what it found, and saying that word for word passes the narration check.
    from ml.agent import checks

    unread = [f["code"] for f in result["findings"] if not f["reading"] or not checks.check_answer(
        f"{f['reading']} [{f['id']}]", {f["id"]: f})["grounded"]]
    assert unread == []


def test_identifiers_and_text_never_show_their_values():
    trap = by_name("text_and_email")
    source = Source(data=trap.table, kind="table", rows=trap.table.num_rows, snapshot="1")
    result = profile(source, Findings("run-" + "c" * 24), target="escalated")
    columns = {c["name"]: c for c in result["columns"]}
    for name in ("email", "description"):
        assert columns[name]["examples"] == [] and columns[name]["stats"] == {}, name
    assert "@" not in str(result) and "printer" not in str(result)
    assert columns["priority"]["examples"] and columns["priority"]["relation"]["measure"] == "auc"


def test_finding_ids_are_stable_and_cited_by_the_draft():
    trap = by_name("churn_leak")
    source = Source(data=trap.table, kind="table", rows=trap.table.num_rows, snapshot="1")
    result = profile(source, Findings("run-" + "0" * 18 + "abc123"), target="churned", prediction_time="snapshot_date")
    ids = [f["id"] for f in result["findings"]]
    assert ids == [f"F-abc123-{i}" for i in range(1, len(ids) + 1)]
    cited = {e["finding"] for e in result["draft"]["features"]["exclude"]}
    assert cited <= set(ids) and None not in cited
    assert result["draft"]["predictionTime"] == "snapshot_date" and result["draft"]["keys"] == ["customer_id"]
    assert result["target"]["positive"] == "true" and result["target"]["problem"] == "classification"


def test_profile_through_the_api(stack):
    trap = by_name("churn_leak")
    put(stack.catalog, "marts", "customers", trap.table)
    body = {"team": TEAM, "database": "sales", "namespace": ["marts"], "table": "customers"}
    assert stack.call("POST", "/profiles", "carol", json=body).json()["code"] == "forbidden_role"
    refused = stack.call("POST", "/profiles", "bob", json=body)
    assert refused.status_code == 409 and refused.json()["code"] == "environment_not_enabled"
    stack.call("POST", f"/teams/{TEAM}/environments/development")
    run = stack.call("POST", "/profiles", "bob", json={**body, "target": "churned", "wait": 30})
    assert run.status_code == 202, run.text
    run = run.json()
    assert run["kind"] == "profile" and run["status"] == "success", run
    assert run["source"] == {"database": DATABASES[("sales", "development")], "databaseName": "sales",
                             "namespace": ["marts"], "table": "customers", "shared": False}
    # A profile reads with a read token of the team's service account, never the person's.
    assert stack.bridge.tokens[-1][1] == "read"
    profiled = stack.call("GET", f"/profiles/{run['id']}", "carol").json()
    assert profiled["table"]["rows"] == trap.table.num_rows and profiled["target"]["name"] == "churned"
    assert ("LEAKAGE_SUSPECT", "cancel_date") in found(profiled)
    assert stack.tool("get_profile", "carol", profile=run["id"]) == profiled
    logs = stack.call("GET", f"/runs/{run['id']}/logs").json()
    assert any("Profile ready" in line for line in logs["lines"]) and "token-read" not in str(logs)
    assert stack.call("GET", "/runs?kind=profile").json()["runs"][0]["id"] == run["id"]
    assert stack.call("GET", f"/profiles/{run['id']}", "dave").json()["code"] == "unknown_profile"


def test_sources_must_be_the_teams(stack):
    stack.call("POST", f"/teams/{TEAM}/environments/development")
    body = {"team": TEAM, "database": DATABASES[("sales", "production")], "namespace": ["marts"], "table": "x"}
    assert stack.call("POST", "/profiles", json=body).json()["code"] == "invalid_database"
    body = {**body, "database": "sales", "namespace": ["../etc"]}
    assert stack.call("POST", "/profiles", json=body).status_code == 422
    with pytest.raises(ToolRefused, match="invalid_database"):
        stack.tool("profile_table", team=TEAM, database="nope", namespace=["marts"], table="x")


def test_a_missing_table_fails_the_run_with_its_code(stack):
    stack.call("POST", f"/teams/{TEAM}/environments/development")
    stack.catalog.create_namespace("marts")
    run = stack.call("POST", "/profiles", json={"team": TEAM, "database": "sales", "namespace": ["marts"],
                                                "table": "missing", "wait": 30}).json()
    assert run["status"] == "failed" and run["summary"]["errorCode"] in ("unknown_source", "view_failed"), run
