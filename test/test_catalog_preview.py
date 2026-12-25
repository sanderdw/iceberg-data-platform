"""Preview resource boundary, process isolation and DuckDB's rendering of rows."""

import json
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from server.catalog_metadata import columns
from server.models import ServiceError
from user_portal.preview import read_rows, run_preview


def test_nested_schema_fields_keep_ids_and_types():
    result = columns(
        {
            "fields": [
                {
                    "id": 1,
                    "name": "items",
                    "type": {
                        "type": "list",
                        "element-id": 2,
                        "element": {
                            "type": "struct",
                            "fields": [
                                {"id": 3, "name": "value", "type": "decimal(10, 2)", "required": True}
                            ],
                        },
                    },
                }
            ]
        }
    )
    assert [(c["id"], c["name"], c["type"]) for c in result] == [
        (1, "items", "list"),
        (2, "items.element", "struct"),
        (3, "items.element.value", "decimal(10, 2)"),
    ]


def test_preview_process_does_not_inherit_platform_secrets(monkeypatch):
    monkeypatch.setenv("POLARIS_CLIENT_SECRET", "platform-secret")
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout='{"rows": []}'))
    monkeypatch.setattr(subprocess, "run", run)
    assert run_preview({"token": "user-token"}) == {"rows": []}
    args, kwargs = run.call_args
    assert "platform-secret" not in str(kwargs)
    assert "user-token" not in str(args)
    assert json.loads(kwargs["input"])["token"] == "user-token"
    assert kwargs["timeout"] == 30
    run.return_value = SimpleNamespace(returncode=1, stdout="provider secret", stderr="storage secret")
    with pytest.raises(ServiceError, match="Preview unavailable"):
        run_preview({})
    run.side_effect = subprocess.TimeoutExpired("preview", 30)
    with pytest.raises(ServiceError, match="30 seconds"):
        run_preview({})


def test_a_crashing_preview_never_reaches_the_portal_process():
    # A real child process: no catalog is listening, so it fails, and only it fails.
    request = {
        "uri": "http://127.0.0.1:9",
        "database": "db",
        "namespace": ["analytics"],
        "table": "events",
        "snapshotId": None,
        "limit": 100,
        "token": "user-token",
        "s3Endpoint": "http://127.0.0.1:9",
    }
    with pytest.raises(ServiceError, match="Preview unavailable") as error:
        run_preview(request)
    assert error.value.status == 502 and "user-token" not in str(error.value)


def test_a_preview_killed_by_the_kernel_is_reported_as_unavailable(monkeypatch):
    killed = SimpleNamespace(returncode=-9, stdout="", stderr="")
    monkeypatch.setattr(subprocess, "run", Mock(return_value=killed))
    with pytest.raises(ServiceError, match="Preview unavailable"):
        run_preview({})


def test_rows_are_bounded_and_every_type_is_rendered_as_text():
    duckdb = pytest.importorskip("duckdb")
    connection = duckdb.connect()
    connection.execute("""
        CREATE TABLE events AS
        SELECT range AS id,
               9007199254740993 AS large_id,
               CASE WHEN range < 149 THEN repeat('x', 600) END AS event,
               CASE WHEN range > 0 THEN {'kind': 'door', 'who': {'badge': 7}}::VARIANT END AS payload,
               'POINT (5 52)'::GEOMETRY AS location,
               TIMESTAMP_NS '2026-09-21 14:13:20.000066225' AS measured_at
        FROM range(150)
    """)
    columns, rows, columns_truncated, cells_truncated = read_rows(connection, "events ORDER BY id", 100)
    assert [c["name"] for c in columns] == ["id", "large_id", "event", "payload", "location", "measured_at"]
    # Each column keeps its type, so the portal aligns numbers and sorts by value.
    assert [c["type"] for c in columns][:3] == ["BIGINT", "BIGINT", "VARCHAR"] and columns[5]["type"] == "TIMESTAMP_NS"
    assert len(rows) == 100 and cells_truncated and not columns_truncated
    assert rows[0][:2] == ["0", "9007199254740993"]  # Exact, beyond JavaScript's safe integers.
    assert len(rows[0][2]) == 513 and rows[0][2].endswith("…")
    assert rows[0][3] is None and rows[1][3] == '{"kind":"door","who":{"badge":7}}'
    assert rows[0][4:] == ["POINT (5 52)", "2026-09-21 14:13:20.000066225"]
    assert read_rows(connection, "events WHERE id = 149", 100)[1][0][2] is None
    # An empty table has columns but no rows, whatever is committed meanwhile.
    assert read_rows(connection, "events", 0)[:2] == (columns, [])


def test_wide_tables_show_the_first_fifty_columns():
    duckdb = pytest.importorskip("duckdb")
    connection = duckdb.connect()
    connection.execute(f"CREATE TABLE wide AS SELECT {', '.join(f'{i} AS c{i}' for i in range(60))}")
    columns, rows, columns_truncated, _ = read_rows(connection, "wide", 100)
    assert [c["name"] for c in columns] == [f"c{i}" for i in range(50)] and len(rows[0]) == 50 and columns_truncated


def test_quoted_column_names_cannot_inject_sql():
    duckdb = pytest.importorskip("duckdb")
    connection = duckdb.connect()
    connection.execute('CREATE TABLE odd AS SELECT 1 AS "a"" AS VARCHAR), (SELECT 42) AS (""b"')
    columns, rows, _, _ = read_rows(connection, "odd", 100)
    assert columns == [{"name": 'a" AS VARCHAR), (SELECT 42) AS ("b', "type": "INTEGER"}] and rows == [["1"]]


def test_leading_and_trailing_zeros_are_kept():
    duckdb = pytest.importorskip("duckdb")
    connection = duckdb.connect()
    connection.execute("""
        CREATE TABLE codes AS SELECT * FROM (VALUES ('007', 0.50::DECIMAL(10,2)), ('0010', -0.05::DECIMAL(10,2))) v(code, amount)
    """)
    columns, rows, _, _ = read_rows(connection, "codes", 100)
    # A code stays text and a decimal keeps its scale: nothing is parsed as a number on the way.
    assert [c["type"] for c in columns] == ["VARCHAR", "DECIMAL(10,2)"]
    assert rows == [["007", "0.50"], ["0010", "-0.05"]]


# A catalog and a DuckDB that answer with a few megabytes, so that an answer never fits in a pipe's buffer.
FAKES = """
import runpy, sys, types

class Fake:
    description = [("id", "VARCHAR")]
    text = ""
    headers = {}
    def __init__(self, **kwargs): pass
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def raise_for_status(self): pass
    def get(self, url, **kwargs): self.text = url; return self
    def json(self):
        if self.text.endswith("/config"): return {}
        keys = ("access-key-id", "secret-access-key", "session-token")
        return {"config": {"s3." + key: "x" for key in keys},
                "metadata": {"location": "s3://bucket/t", "snapshots": [{"snapshot-id": 1}]}}
    def execute(self, sql, *args): self.text = sql; return self
    def fetchall(self): return [("id", "VARCHAR")] if self.text.startswith("DESCRIBE") else [("x" * 500,)] * 4000
    def fetchmany(self, count): return [("x" * 500,)] * 4000
    def close(self): print("closed", file=sys.stderr)

sys.modules["httpx"] = types.SimpleNamespace(Client=Fake)
sys.modules["duckdb"] = types.SimpleNamespace(connect=lambda config: Fake())
import atexit
atexit.register(print, "teardown", file=sys.stderr)
runpy.run_module(sys.argv[1], run_name="__main__")
"""


@pytest.mark.parametrize(("module", "request_"), [
    ("user_portal.preview", {"database": "db", "namespace": ["analytics"], "table": "t", "snapshotId": "1"}),
    ("user_portal.semantic.worker", {"warehouse": "db", "bindings": [], "sql": "SELECT 1", "params": []}),
])
def test_a_read_process_ends_as_soon_as_its_whole_answer_is_written(module, request_):
    request = {"uri": "http://catalog", "token": "user-token", "s3Endpoint": "http://s3", "limit": 5000, **request_}
    done = subprocess.run([sys.executable, "-c", FAKES, module], input=json.dumps(request), capture_output=True,
                          text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["rows"] == [["x" * 500]] * 4000
    assert done.stderr == "closed\n"  # DuckDB is closed; Python's own teardown is skipped.


@pytest.mark.parametrize("module", ["user_portal.preview", "user_portal.semantic.worker"])
def test_a_read_process_starts_without_pydantic(module):
    code = f"import sys, {module}; sys.exit(', '.join({{'pydantic', 'server'}} & set(sys.modules)) or None)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr
