"""Local diagnostics cross real MCP authentication, tool validation and the operator report."""

import asyncio
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("mcp")
from scripts.mcp_quality import DAY, READER, report
from test import test_mcp, test_mcp_admin
from test.test_mcp import stack  # noqa: F401
from test.test_mcp_admin import admin  # noqa: F401
from test.test_oidc import issuer  # noqa: F401
from user_portal import mcp_quality

ROOT = Path(__file__).resolve().parents[1]
FEEDBACK = {"tool": "list_databases", "category": "missing_information",
            "feedback": "Cannot tell which database is current.", "suggestion": "Mark the active database.",
            "intent": "Find a database"}


@pytest.fixture(autouse=True)
def diagnostics(monkeypatch, tmp_path):
    monkeypatch.setenv("MCP_QUALITY", "true")
    monkeypatch.setenv("MCP_QUALITY_DIR", str(tmp_path))
    return tmp_path / "events.sqlite3"


def read(path):
    with sqlite3.connect(path) as db:
        return [json.loads(row[0]) for row in db.execute("SELECT payload FROM events ORDER BY id")]


def test_admin_is_unaffected_even_when_enabled(admin, diagnostics):  # noqa: F811
    tools = asyncio.run(admin.app.state.mcp.list_tools())
    assert all(t.name != "send_feedback" and "intent" not in t.input_schema["properties"] for t in tools)
    test_mcp_admin.ok(admin, "list_teams")
    assert test_mcp_admin.call(admin, admin.token, "send_feedback", FEEDBACK).is_error
    assert not diagnostics.exists()


def test_feedback_and_trace_are_local_and_bounded(stack, diagnostics):  # noqa: F811
    tools = asyncio.run(stack.app.state.mcp.list_tools())
    assert all("intent" in t.input_schema["properties"] and
               "intent" not in t.input_schema.get("required", []) for t in tools)
    feedback = next(t for t in tools if t.name == "send_feedback")
    assert not feedback.annotations.read_only_hint and not feedback.annotations.open_world_hint
    call = test_mcp.call
    result = call(stack, stack.token, "list_databases", {"intent": "Find a database"})
    assert result.structured_content["databases"][0]["id"] == stack.databases[0]
    assert call(stack, stack.token, "list_tables", {"database": "private-value"}).is_error
    assert call(stack, stack.token, "list_tables", {
        "database": stack.databases[1], "namespace": ["private-value"], "intent": "Bearer hidden-value",
    }).is_error
    assert call(stack, stack.token, "send_feedback", FEEDBACK).structured_content == {"recorded": True}
    for change in ({"feedback": " "}, {"category": "unknown"}, {"intent": "x" * 121},
                   {"suggestion": "a" * 241}, {"feedback": "password=private-value"},
                   {"tool": "private-value"}, {"tool": "send_feedback"}):
        assert call(stack, stack.token, "send_feedback", {**FEEDBACK, **change}).is_error
    events = read(diagnostics)
    assert [e["outcome"] for e in events] == ["ok", "invalid_input", "refused", "feedback"]
    assert events[0]["intent"] == "Find a database" and events[2]["intent"] is None
    assert len({e["window"] for e in events}) == 1
    assert all(events[3][k] == v for k, v in FEEDBACK.items())
    data = diagnostics.read_bytes()
    for secret in [*stack.databases, stack.token, "alice", "subject-123", "private-value", "hidden-value",
                   "not available to you"]:
        assert secret.encode() not in data
    raw = subprocess.check_output([sys.executable, "-I", "-c", READER, "0"], text=True)
    assert [json.loads(line) for line in raw.splitlines()] == events
    output = subprocess.check_output([sys.executable, "scripts/mcp_quality.py", "--db", diagnostics, "--json"],
                                     cwd=ROOT, text=True)
    result = json.loads(output)
    assert result["calls"] == 3 and result["feedback"] == 1
    assert result["findings"][0]["evidence"] == [events[3]]


def test_access_checks_apply_to_feedback(stack, diagnostics):  # noqa: F811
    stack.principal["properties"]["portal.oidc-subject"] = "changed"
    assert test_mcp.call(stack, stack.token, "send_feedback", FEEDBACK).is_error
    assert not diagnostics.exists()


def test_storage_failure_isolated(stack, diagnostics):  # noqa: F811
    diagnostics.mkdir()
    assert not test_mcp.call(stack, stack.token, "list_databases", {"intent": 123}).is_error
    result = test_mcp.call(stack, stack.token, "send_feedback", FEEDBACK)
    assert result.is_error and "storage is unavailable" in test_mcp.text(result)


def test_eviction(diagnostics, monkeypatch):
    monkeypatch.setattr(mcp_quality, "MAX_EVENTS", 2)
    for ts in (1, 2, 3):
        mcp_quality.record(diagnostics, {"ts": ts})
    assert read(diagnostics) == [{"ts": 2}, {"ts": 3}]
    mcp_quality.record(diagnostics, {"ts": mcp_quality.RETENTION + 4})
    assert len(read(diagnostics)) == 1


def test_patterns_respect_caller_and_time():
    now = int(time.time())

    def call(ts, name, status="ok", window="a"):
        return {"ts": now + ts, "window": window, "tool": name, "outcome": status, "ms": 10}

    events = [
        call(-8 * DAY, "list_tables", "error"),
        call(-1200, "list_tables", "refused"), call(-1199, "list_tables"), call(-1198, "list_tables"),
        call(-1197, "query_semantic_model", "invalid_input"), call(-1196, "query_sql", window="b"),
        call(-1194, "query_sql"),
        call(-1100, "list_tables", "refused", window="b"),
        call(-300, "list_tables", "refused", window="c"),
        {**call(-10, "list_tables"), "ms": 5001},
    ]
    assert [f["pattern"] for f in report(events, now)["findings"]] == ["refused"]
    found = {f["pattern"]: f for f in report(events, now, minimum=1)["findings"]}
    assert {k: v["count"] for k, v in found.items()} == {
        "refused": 3, "retry": 1, "discovery": 1, "invalid_input": 1, "sql_fallback": 1,
        "last_call_failed": 1, "slow": 1, "error": 0,
    }
    assert found["error"]["previous"] == 1
    assert found["refused"]["calls"] == 6 and found["refused"]["previousCalls"] == 1


def test_regression_check_and_evidence():
    from scripts.mcp_quality import check

    now = int(time.time())
    event = {"tool": "list_tables", "ts": now, "ms": 100, "window": "a", "outcome": "ok"}
    failure = {**event, "outcome": "invalid_input", "ts": now - 1}
    feedback = {**event, "outcome": "feedback", "feedback": "Missing detail", "category": "other"}
    events = [failure, event, feedback]
    evidence = {f["pattern"]: f["evidence"] for f in report(events, now, minimum=1)["findings"]}
    assert evidence["retry"][0]["precedingCall"] == failure
    assert evidence["other"][0]["precedingCall"] == event
    assert check(events, now, "list_tables/retry") == 1
    assert check([event, feedback], now, "list_tables/retry") == 0
    with pytest.raises(SystemExit, match="No calls"):
        check([feedback], now, "list_tables/retry")
    with pytest.raises(SystemExit, match="Unknown trace"):
        check(events, now, "list_tables/typo")


@pytest.mark.parametrize("value", [
    "SELECT * FROM customers", "https://example.test/a", "user@example.test", "abc\ndef",
    "authorization: Bearer abc", "1234567890" * 4, {"a": "b"}, None,
])
def test_sensitive_prose_is_dropped(value):
    assert not mcp_quality.safe(value, 120)
