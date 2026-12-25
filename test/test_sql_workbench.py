"""Core SQL Workbench tests: parser, RustFS saved-query store, user_portal REST/MCP API, and worker hardening."""

import io
import json
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from server.models import DatabaseInput, ServiceError, TeamInput, UserInput
from test.conftest import HEADERS, MemoryPolaris, members
from test.test_user_portal import TABLE_METADATA
from user_portal.app import create_app
from user_portal.directory import UserDirectory
from user_portal.sql.parser import parse_statements
from user_portal.sql.store import (
    RustFsSavedQueryBackend,
    SqlStore,
    parquet_layout,
    serialize_csv,
    serialize_parquet,
)
from user_portal.sql_worker.catalog_proxy import CatalogProxy, rewrite_s3_endpoint
from user_portal.sql_worker.runner import run_job


class FakeS3Storage:
    """Minimal in-memory RustFS/S3 fake matching RustFSStorage.call(...) + .s3 attribute."""

    def __init__(self):
        self.region = "us-east-1"
        self.s3 = object()
        self.buckets: dict[str, dict[str, bytes]] = {}
        self.tags: dict[str, list] = {}

    def create_bucket(self, name, team):
        self.buckets.setdefault(name, {})
        return name

    def owns_bucket(self, bucket, database):
        return bucket == database

    def close(self):
        pass

    def call(self, operation, **kwargs):
        bucket = kwargs["Bucket"]
        if operation == "head_bucket":
            if bucket not in self.buckets:
                raise ServiceError(404, "missing")
            return {}
        if operation == "create_bucket":
            self.buckets.setdefault(bucket, {})
            return {}
        if operation == "put_bucket_tagging":
            self.tags[bucket] = kwargs["Tagging"]["TagSet"]
            return {}
        if operation == "put_object":
            self.buckets[bucket][kwargs["Key"]] = kwargs["Body"]
            return {}
        if operation == "get_object":
            data = self.buckets.get(bucket, {}).get(kwargs["Key"])
            if data is None:
                raise ServiceError(404, "missing")
            return {"Body": io.BytesIO(data)}
        if operation == "delete_object":
            self.buckets.get(bucket, {}).pop(kwargs["Key"], None)
            return {}
        if operation == "list_objects_v2":
            prefix = kwargs.get("Prefix", "")
            keys = sorted(k for k in self.buckets.get(bucket, {}) if k.startswith(prefix))
            return {"Contents": [{"Key": k} for k in keys], "IsTruncated": False}
        raise AssertionError(f"Unexpected S3 op: {operation}")


# The limits the SQL service always sets on a worker job.
JOB_LIMITS = {"limit": 1000, "maxBytes": 8 * 1024 * 1024, "timeout": 60, "threads": 2, "memory": "512MB"}


class FakeSqlExecutor:
    def __init__(self):
        self.last_payload = None
        self.cancelled: list[str] = []

    async def close(self):
        pass

    async def execute(self, user_id: str, payload: dict) -> dict:
        self.last_payload = payload
        return {
            "ok": True,
            "columns": [{"name": "id", "type": "BIGINT"}, {"name": "station", "type": "VARCHAR"}],
            "rows": [[1, "SUB-01"], [2, "SUB-02"]],
            "rowCount": 2,
            "affectedRows": 1 if payload["mode"] == "write" else None,
            "truncated": False,
            "statementCount": 1,
            "statements": [{"index": 1, "kind": payload["mode"], "summary": "Returned 2 row(s).", "durationMs": 8}],
            "summary": "Returned 2 row(s).",
            "durationMs": 11,
        }

    async def cancel(self, query_id: str) -> bool:
        self.cancelled.append(query_id)
        return True


def test_sql_parser_classifies_read_write_views_and_blocks_dangerous_commands():
    stmts = parse_statements("SELECT 1; EXPLAIN SELECT 2;")
    assert [s.kind for s in stmts] == ["read", "read"]
    assert all(not s.is_write for s in stmts)

    view = parse_statements(
        'CREATE OR REPLACE VIEW energy."raw.telemetry".v_load AS SELECT * FROM energy."raw.telemetry".readings'
    )
    assert len(view) == 1 and view[0].kind == "create_view" and view[0].is_write
    spec = view[0].view_create
    assert spec is not None
    assert spec.catalog == "energy" and spec.namespace == ["raw", "telemetry"] and spec.name == "v_load"
    assert "energy." not in spec.portable_select_sql

    drop = parse_statements('DROP VIEW IF EXISTS energy."raw.telemetry".v_load')
    assert drop[0].kind == "drop_view" and drop[0].view_drop.if_exists is True

    for blocked in ("ATTACH 'foo.db'", "COPY t TO '/tmp/x'", "INSTALL httpfs", "PRAGMA version", "SET threads=4"):
        with pytest.raises(ValueError):
            parse_statements(blocked)

    # DuckDB runs the wrapped statement under EXPLAIN ANALYZE, so EXPLAIN is checked as what it wraps.
    for explained, kind in (
        ("EXPLAIN ANALYZE SELECT 2", "read"),
        ("EXPLAIN ANALYZE DELETE FROM t", "write"),
        ("EXPLAIN (FORMAT json, ANALYZE) CREATE TABLE t AS SELECT 1", "write"),
        ("EXPLAIN /* note */ ANALYZE INSERT INTO t VALUES (1)", "write"),
    ):
        assert [s.kind for s in parse_statements(explained)] == [kind], explained
    for blocked in ("EXPLAIN ANALYZE COPY t TO 's3://b/x'", "EXPLAIN (ANALYZE) ATTACH 'x.db'", "EXPLAIN"):
        with pytest.raises(ValueError):
            parse_statements(blocked)


def test_query_export_layout():
    cols = [{"name": "a", "type": "BIGINT"}, {"name": "a", "type": "VARCHAR"}]
    rows = [[n, None if n == 1 else "value"] for n in range(4096, 0, -1)]
    layout = parquet_layout(cols, rows)
    assert layout["bytes"] == len(serialize_parquet(cols, rows))
    assert len(layout["groups"]) == 1
    numeric, text = layout["groups"][0]["chunks"]
    assert numeric["min"] == "1" and numeric["max"] == "4096"
    assert text["nulls"] == 1 and text["codec"] and text["uncompressed"] > 0
    assert text["column"] == 1 and text["bytes"] > 0
    experiment = parquet_layout(cols, rows, 0)
    assert [g["rows"] for g in experiment["groups"]] == [2048, 2048]
    assert experiment["groups"][0]["chunks"][0]["max"] == "2048"
    assert rows[0][0] == 4096
    assert parquet_layout(cols, [])["groups"] == []


def test_rustfs_saved_query_store_and_exports():
    s3 = FakeS3Storage()
    store = SqlStore(RustFsSavedQueryBackend(s3))
    assert isinstance(store._saved, RustFsSavedQueryBackend)

    created = store.create_saved_query(
        team="team-" + "a" * 32,
        environment="development",
        name="Daily load",
        description="Checks substation load",
        sql_text="SELECT 1",
        default_database="grid-assets",
        author_id="portal-1",
        author_name="alice",
    )
    assert "portal-sql-state" in s3.buckets
    assert {"Key": "kind", "Value": "sql-state"} in s3.tags["portal-sql-state"]
    assert store.list_saved_queries("team-" + "a" * 32, "development", search="substation")[0]["id"] == created["id"]

    with pytest.raises(ServiceError) as dup:
        store.create_saved_query(
            team="team-" + "a" * 32,
            environment="development",
            name="daily load",
            description="",
            sql_text="SELECT 2",
            default_database=None,
            author_id="portal-1",
            author_name="alice",
        )
    assert dup.value.status == 409

    updated = store.update_saved_query(
        "team-" + "a" * 32, "development", created["id"], sql_text="SELECT 42", author_name="bob"
    )
    assert updated["sql"] == "SELECT 42" and updated["updatedBy"] == "bob"
    # One object per team and environment: listing is one read.
    assert list(s3.buckets["portal-sql-state"]) == ["saved-queries/" + "team-" + "a" * 32 + "/development.json"]
    assert store.delete_saved_query("team-" + "a" * 32, "development", created["id"]) is True
    assert store.list_saved_queries("team-" + "a" * 32, "development") == []

    cols = [{"name": "id", "type": "BIGINT"}, {"name": "name", "type": "VARCHAR"}]
    rows = [[1, "Alpha"], [2, None]]
    assert b"id,name\r\n1,Alpha\r\n2,\r\n" == serialize_csv(cols, rows)
    pq = serialize_parquet(cols, rows)
    assert pq[:4] == b"PAR1" and pq[-4:] == b"PAR1"

    # Parquet keeps the column types when every value converts; anything else stays text.
    import duckdb

    typed = serialize_parquet(
        [{"name": "n", "type": "BIGINT"}, {"name": "d", "type": "DATE"}, {"name": "j", "type": "STRUCT(a INTEGER)"},
         {"name": "big", "type": "HUGEINT"}],
        [[1, "2026-01-02", '{"a": 1}', "170141183460469231731687303715884105727"], [None, None, None, None]],
    )
    conn = duckdb.connect()
    path = __import__("pathlib").Path(__import__("tempfile").mkdtemp()) / "t.parquet"
    path.write_bytes(typed)
    assert [r[1] for r in conn.execute(f"DESCRIBE SELECT * FROM '{path}'").fetchall()] == [
        "BIGINT", "DATE", "VARCHAR", "VARCHAR"]

    # The result cache keeps results within its byte budget, oldest out first.
    cache = SqlStore(cache_bytes=1000)
    for i in range(3):
        run = cache.create_query_run(team="t", environment="development", owner_id="u", owner_name="u",
                                     mode="read", default_database=None, sql_text="SELECT 1")
        cache.finish_query_run(run["id"], status="success", columns=cols, rows=rows, result_bytes=400)
        last = run["id"]
    assert len(cache._results) == 2 and cache.get_query_result(last)
    run = cache.create_query_run(team="t", environment="development", owner_id="u", owner_name="u",
                                 mode="read", default_database=None, sql_text="SELECT 1")
    cache.finish_query_run(run["id"], status="success", columns=cols, rows=rows, result_bytes=5000)
    assert cache.get_query_result(run["id"]) is None


def test_sql_names_are_unique_and_never_reserved():
    from user_portal.sql.service import assign_sql_names

    owned = [{"id": "db-1", "name": "sales"}, {"id": "db-2", "name": "temp"}]
    shared = [{"id": "db-3", "name": "sales"}, {"id": "db-4", "name": "sales"}, {"id": "db-5", "name": "partner"}]
    assign_sql_names(owned, shared)
    assert [d["sqlName"] for d in owned + shared] == ["sales", "temp_db", "sales_shared", "sales_shared_2", "partner"]


def test_deleting_a_team_deletes_its_saved_queries():
    p = MemoryPolaris()
    p.storage = FakeS3Storage()
    from server.storage import RustFSStorage

    p.storage.delete_team_state = lambda team: RustFSStorage.delete_team_state(p.storage, team)
    team = p.save_team(TeamInput(name="energy"))["id"]
    other = p.save_team(TeamInput(name="other"))["id"]
    p.create_user(UserInput(name="alice", memberships=members([other], "writer")))
    store = SqlStore(RustFsSavedQueryBackend(p.storage))
    for t in (team, other):
        store.create_saved_query(team=t, environment="development", name="q", description="", sql_text="SELECT 1",
                                 default_database=None, author_id="u", author_name="u")
    p.delete_team(team)
    assert store.list_saved_queries(team, "development") == []
    assert len(store.list_saved_queries(other, "development")) == 1


def test_user_portal_sql_api_end_to_end():
    p = MemoryPolaris()
    p.http = Mock()
    p.storage = FakeS3Storage()
    team = p.save_team(TeamInput(name="energy"))["id"]
    p.create_database(DatabaseInput(name="grid_assets", team=team, environment="development"))
    writer = p.create_user(UserInput(name="alice", memberships=members([team], "writer")))
    reader = p.create_user(UserInput(name="bob", memberships=members([team], "reader")))
    p.resources["principals"][writer["user"]["id"]]["clientId"] = writer["user"]["id"]
    p.resources["principals"][reader["user"]["id"]]["clientId"] = reader["user"]["id"]

    directory = UserDirectory({})
    directory.metadata.http.close()
    directory.metadata = p

    def wire(request):
        if request.url.path.endswith("/oauth/tokens"):
            return httpx.Response(200, json={"access_token": "user-polaris-token", "expires_in": 3600})
        if request.url.path.endswith("/tables/substations"):
            return httpx.Response(200, json={"metadata": TABLE_METADATA})
        if request.url.path.endswith("/tables"):
            return httpx.Response(200, json={"identifiers": [{"namespace": ["raw"], "name": "substations"}]})
        if request.url.path.endswith("/views"):
            return httpx.Response(200, json={"identifiers": []})
        if "parent=" in str(request.url):
            return httpx.Response(200, json={"namespaces": []})
        return httpx.Response(200, json={"namespaces": [["raw"]]})

    directory.http.close()
    directory.http = httpx.Client(transport=httpx.MockTransport(wire))
    executor = FakeSqlExecutor()
    app = create_app(directory, sql_executor=executor)

    with TestClient(app) as client:
        # Sign in as reader first
        assert client.post(
            "/api/session",
            json={"username": "bob", "secret": reader["credentials"]["clientSecret"]},
            headers=HEADERS,
        ).status_code == 200

        # Catalog tree & object details
        tree = client.get("/api/sql/catalog/tree")
        assert tree.status_code == 200
        assert tree.json()["databases"][0]["namespaces"][0]["tables"] == ["substations"]

        obj = client.get(
            "/api/sql/catalog/objects?database=grid_assets&namespace=raw&name=substations&kind=table"
        )
        assert obj.status_code == 200 and obj.json()["columns"][0]["name"] == "id"
        # The drawer's snapshots carry their operation, time and live row count.
        assert obj.json()["rowCount"] == 3
        assert obj.json()["snapshots"] == [{"id": "9007199254740993", "timestampMs": 1700000000000,
                                            "operation": "append", "rowCount": 3, "current": True}]

        # Reader denied write mode & DML
        assert client.post(
            "/api/sql/queries",
            json={"sql": "DELETE FROM grid_assets.raw.substations", "mode": "write"},
            headers=HEADERS,
        ).status_code == 403
        assert client.post(
            "/api/sql/queries",
            json={"sql": "DELETE FROM grid_assets.raw.substations", "mode": "read"},
            headers=HEADERS,
        ).status_code == 403

        # Reader runs read query
        r = client.post(
            "/api/sql/queries",
            json={"sql": "SELECT * FROM grid_assets.raw.substations", "mode": "read"},
            headers=HEADERS,
        )
        assert r.status_code == 200
        qid = r.json()["id"]
        assert executor.last_payload["catalogToken"] == "user-polaris-token"
        assert client.get(f"/api/sql/queries/{qid}/rows?offset=1&limit=1").json()["rows"] == [[2, "SUB-02"]]
        assert client.get(f"/api/sql/queries/{qid}/export?format=csv").status_code == 200
        assert client.get(f"/api/sql/queries/{qid}/export?format=parquet").content[:4] == b"PAR1"
        export_layout = client.get(f"/api/sql/queries/{qid}/storage").json()
        assert export_layout["groups"][0]["chunks"][1]["min"] == "SUB-01"
        assert client.get(f"/api/sql/queries/{qid}/storage?sortColumn=1").status_code == 200
        assert client.get(f"/api/sql/queries/{qid}/storage?sortColumn=2").status_code == 422
        assert client.get(f"/api/sql/queries/{qid}/storage?sortColumn=-1").status_code == 422

        # Reader cannot save query
        assert client.post(
            "/api/sql/saved-queries",
            json={"name": "Shared check", "sql": "SELECT 1"},
            headers=HEADERS,
        ).status_code == 403

        # Switch to writer
        assert client.post(
            "/api/session",
            json={"username": "alice", "secret": writer["credentials"]["clientSecret"]},
            headers=HEADERS,
        ).status_code == 200

        assert client.get(f"/api/sql/queries/{qid}/storage").status_code == 404

        # Writer can run write SQL and CRUD team-shared saved queries in RustFS
        w = client.post(
            "/api/sql/queries",
            json={"sql": "INSERT INTO grid_assets.raw.substations VALUES (3, 'SUB-03')", "mode": "write"},
            headers=HEADERS,
        )
        assert w.status_code == 200 and w.json()["affectedRows"] == 1

        saved = client.post(
            "/api/sql/saved-queries",
            json={"name": "Shared check", "sql": "SELECT 1"},
            headers=HEADERS,
        )
        assert saved.status_code == 201
        sid = saved.json()["id"]
        assert client.get("/api/sql/saved-queries").json()["savedQueries"][0]["id"] == sid
        path = f"/api/sql/saved-queries/{sid}"
        visual = {
            "version": 1,
            "source": {"database": "db-" + "a" * 32, "namespace": ["ops"], "name": "readings", "kind": "table"},
            "fields": ["r:feeder"], "filters": [], "groups": ["r:feeder"], "measures": [{"fn": "count"}],
            "having": [{"key": "m:count:", "op": "gt", "value": "1"}], "limit": 100,
        }
        assert client.patch(path, json={"builder": visual}, headers=HEADERS).status_code == 422
        change = {"sql": "SELECT feeder, count(*) FROM grid.ops.readings GROUP BY feeder HAVING count(*) > 1 LIMIT 100",
                  "builder": visual}
        assert client.patch(path, json=change, headers=HEADERS).json()["builder"] == visual
        assert client.patch(path, json={"description": "Revised"}, headers=HEADERS).json()["builder"] == visual
        assert client.get(path).json()["builder"] == visual
        unlimited = {k: v for k, v in visual.items() if k != "limit"}
        without_limit = {"sql": change["sql"].removesuffix(" LIMIT 100"), "builder": unlimited}
        assert client.patch(path, json=without_limit, headers=HEADERS).json()["builder"] == unlimited
        assert client.get(path).json()["builder"] == unlimited
        assert client.patch(path, json={"sql": "SELECT 2"}, headers=HEADERS).status_code == 200
        assert "builder" not in client.get(path).json()
        change["name"] = "Visual check"
        assert client.post("/api/sql/saved-queries", json=change, headers=HEADERS).json()["builder"] == visual
        change["builder"]["version"] = 2
        assert client.post("/api/sql/saved-queries", json=change, headers=HEADERS).status_code == 422
        assert client.request(
            "DELETE",
            f"/api/sql/saved-queries/{sid}",
            json={"confirmName": "wrong"},
            headers=HEADERS,
        ).status_code == 422
        assert client.request(
            "DELETE",
            f"/api/sql/saved-queries/{sid}",
            json={"confirmName": "Shared check"},
            headers=HEADERS,
        ).status_code == 200


def test_sql_worker_preserves_decimal_row_identity_in_json():
    import duckdb

    from user_portal.sql_worker.runner import fetch_rows

    with duckdb.connect() as conn:
        cursor = conn.execute("""
            SELECT amount::DECIMAL(20,18), 'old' AS note
            FROM (VALUES (0.100000000000000001), (0.100000000000000000), (0.000000000000000001)) t(amount)
            ORDER BY amount DESC
        """)
        rows, truncated = fetch_rows(cursor, 10, 1024)
    assert not truncated
    assert json.loads(json.dumps(rows)) == [
        ["0.100000000000000001", "old"],
        ["0.100000000000000000", "old"],
        ["0.000000000000000001", "old"],
    ]


def test_sql_worker_runner_enforces_local_filesystem_lock_and_proxy_scrubbing():
    assert rewrite_s3_endpoint(
        {"config": {"s3.endpoint": "http://localhost:9000"}},
        {"http://localhost:9000"},
        "http://rustfs:9000",
    ) == {"config": {"s3.endpoint": "http://rustfs:9000"}}

    # Verify runner executes read SQL in-memory and blocks LocalFileSystem access
    ok = run_job({**JOB_LIMITS,
        "queryId": "q-test",
        "mode": "read",
        "sql": "SELECT 42 AS answer, 'ok' AS status",
        "catalogToken": "super-secret-polaris-token",
        "catalogUri": "http://127.0.0.1:9/api/catalog",
        "internalS3Endpoint": "http://rustfs:9000",
        "ownedDatabases": [],
        "sharedDatabases": [],
    })
    assert ok["ok"] is True and ok["rows"] == [[42, "ok"]]

    blocked = run_job({**JOB_LIMITS,
        "queryId": "q-test-fs",
        "mode": "read",
        "sql": "SELECT * FROM read_csv('/etc/passwd')",
        "catalogToken": "super-secret-polaris-token",
        "catalogUri": "http://127.0.0.1:9/api/catalog",
        "internalS3Endpoint": "http://rustfs:9000",
        "ownedDatabases": [],
        "sharedDatabases": [],
    })
    assert blocked["ok"] is False
    assert "super-secret-polaris-token" not in blocked["error"]

    proxy = CatalogProxy("http://127.0.0.1:9/api/catalog", {"tok": "real"}, {"http://localhost:9000"}, "http://rustfs:9000")
    uri = proxy.start()
    try:
        assert uri.startswith("http://127.0.0.1:")
    finally:
        proxy.close()


@pytest.fixture
def fake_catalog():
    """A catalog that answers every request, and the Authorization headers it received."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen = []

    class Catalog(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen.append(self.headers["Authorization"])
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Catalog)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/api/catalog", seen
    server.shutdown()
    server.server_close()


def test_catalog_proxy_sends_the_body_without_waiting_for_an_acknowledgement(fake_catalog):
    import socket

    proxy = CatalogProxy(fake_catalog[0], {"tok": "real"}, set(), "")
    uri = proxy.start()
    accept, accepted = proxy._server.get_request, []

    def get_request():
        accepted.append(accept())
        return accepted[-1]

    proxy._server.get_request = get_request
    try:
        with httpx.Client(trust_env=False, headers={"Authorization": "Bearer tok"}) as client:
            assert client.get(f"{uri}/v1/config").text == "{}"
            (connection, _), = accepted
            assert connection.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)
    finally:
        proxy.close()


@pytest.mark.skipif(sys.platform != "linux", reason="Only Linux wakes a listening socket that is shut down.")
def test_catalog_proxy_closes_without_waiting_for_its_poll(monkeypatch, fake_catalog):
    import threading
    from http.server import ThreadingHTTPServer

    # Without a poll, only close() itself can end the server.
    serve_forever = ThreadingHTTPServer.serve_forever
    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", lambda self: serve_forever(self, None))
    proxy = CatalogProxy(fake_catalog[0], {"tok": "real"}, set(), "")
    uri = proxy.start()
    with httpx.Client(trust_env=False, headers={"Authorization": "Bearer tok"}) as client:
        assert client.get(f"{uri}/v1/config").status_code == 200
        closing = threading.Thread(target=proxy.close, daemon=True)
        closing.start()
        closing.join(10)
        assert not closing.is_alive()
        # The connection that is still open no longer reaches the catalog, and a new one is refused.
        assert client.get(f"{uri}/v1/config").status_code == 403
    assert fake_catalog[1] == ["Bearer real"]
    with pytest.raises(httpx.ConnectError):
        httpx.get(f"{uri}/v1/config", trust_env=False, headers={"Authorization": "Bearer tok"})


def test_personal_catalog_tokens_are_reused_until_the_scope_changes():
    import asyncio
    from types import SimpleNamespace

    from user_portal.sql.service import SqlService

    issued = []

    def issue_user_token(user_id, team, environment, role, access):
        issued.append((user_id, team, environment, role, access))
        return {"access_token": f"token-{len(issued)}", "expires_in": 3600}

    directory = SimpleNamespace(metadata=SimpleNamespace(issue_user_token=issue_user_token))
    service = SqlService(directory, SqlStore(), FakeSqlExecutor(), env={})
    session = SimpleNamespace(oidc_subject="sub", user_id="portal-1", team="team-a", environment="development",
                              token="keycloak")
    owned, shared = [{"id": "db-1", "name": "sales"}], []

    async def run():
        first = await service._catalog_token(session, "writer", "read", owned, shared)
        assert await service._catalog_token(session, "writer", "read", owned, shared) == first
        # Another access level, a new database or a changed role issues a new token.
        await service._catalog_token(session, "writer", "write", owned, shared)
        await service._catalog_token(session, "writer", "read", [*owned, {"id": "db-2", "name": "x"}], shared)
        await service._catalog_token(session, "reader", "read", owned, shared)

    asyncio.run(run())
    assert [i[3:] for i in issued] == [("writer", "read"), ("writer", "write"), ("writer", "read"), ("reader", "read")]


def test_runner_caps_result_bytes_and_binds_only_named_shares():
    from user_portal.sql_worker.runner import MAX_TEXT_CHARS, referenced_names

    capped = run_job({**JOB_LIMITS,
        "queryId": "q-bytes", "mode": "read",
        "sql": "SELECT repeat('x', 1000) AS t FROM range(5000)",
        "catalogToken": "t", "catalogUri": "http://127.0.0.1:9/api/catalog", "internalS3Endpoint": "http://rustfs:9000",
        "limit": 5000, "maxBytes": 100_000,
    })
    assert capped["ok"] and capped["truncated"] and 90 <= len(capped["rows"]) < 100

    huge = run_job({**JOB_LIMITS,
        "queryId": "q-cell", "mode": "read", "sql": "SELECT repeat('y', 200000) AS t",
        "catalogToken": "t", "catalogUri": "http://127.0.0.1:9/api/catalog", "internalS3Endpoint": "http://rustfs:9000",
    })
    assert len(huge["rows"][0][0]) == MAX_TEXT_CHARS + len("… [cut]")

    names = referenced_names(parse_statements('SELECT * FROM sales_shared.raw.orders o JOIN "Partner".x.y USING (id)'))
    assert {"sales_shared", "partner"} <= names and "other_share" not in names

    # A share the SQL does not name is never loaded (its catalog is unreachable here).
    ok = run_job({**JOB_LIMITS,
        "queryId": "q-lazy", "mode": "read", "sql": "SELECT 1",
        "catalogToken": "t", "catalogUri": "http://127.0.0.1:9/api/catalog", "internalS3Endpoint": "http://rustfs:9000",
        "sharedDatabases": [{"id": "db-9", "name": "far", "sqlName": "far",
                             "sharedObjects": [{"kind": "table", "namespace": ["a"], "name": "b"}]}],
    })
    assert ok["ok"], ok


def test_the_worker_hands_every_limit_to_the_runner_and_refuses_unknown_fields():
    from fastapi.testclient import TestClient

    from user_portal.sql_worker.app import create_worker_app

    token = "w" * 32
    job = {**JOB_LIMITS, "queryId": "q-http", "mode": "read", "sql": "SELECT repeat('x', 1000) AS t FROM range(5000)",
           "catalogToken": "t", "catalogUri": "http://127.0.0.1:9/api/catalog", "internalS3Endpoint": "http://rustfs:9000",
           "limit": 5000, "maxBytes": 100_000}
    with TestClient(create_worker_app(worker_token=token)) as client:
        result = client.post("/run", json=job, headers={"X-Worker-Token": token}).json()
        assert result["ok"] and result["truncated"] and len(result["rows"]) < 100, result
        refused = client.post("/run", json={**job, "maxBytez": 1}, headers={"X-Worker-Token": token})
        assert refused.status_code == 422


def test_sql_worker_refuses_to_start_or_run_without_its_token():
    from user_portal.sql_worker.app import create_worker_app

    with pytest.raises(RuntimeError):
        create_worker_app(worker_token="")
    app = create_worker_app(worker_token="w" * 40)
    with TestClient(app) as client:
        assert client.post("/run", json={"queryId": "q", "mode": "read", "sql": "SELECT 1", "catalogToken": "t",
                                         "catalogUri": "u", "internalS3Endpoint": "s"}).status_code == 403


@pytest.fixture
def sql_worker(monkeypatch):
    """A running worker, and every runner it started, with its arguments."""
    from types import SimpleNamespace

    from user_portal.sql_worker import app as worker

    started = []
    start = worker.Runner.start

    async def recorded(*args):
        runner = await start(*args)
        started.append((args, runner))
        return runner

    monkeypatch.setattr(worker.Runner, "start", recorded)
    # A busy test machine may start a runner slowly.
    monkeypatch.setattr(worker.Spare, "START_SECONDS", 60.0)
    monkeypatch.setattr(worker.Spare, "ANSWER_SECONDS", 10.0)
    token = "w" * 32
    app = worker.create_worker_app(worker_token=token)

    def run(sql="SELECT 1", **fields):
        job = {**JOB_LIMITS, "queryId": "q", "mode": "read", "sql": sql, "catalogToken": "t",
               "catalogUri": "http://127.0.0.1:9/api/catalog", "internalS3Endpoint": "http://rustfs:9000", **fields}
        return client.post("/run", json=job, headers={"X-Worker-Token": token}).json()

    def spare_is_started(count):
        """Wait until runner number `count` is the spare. Its answer to a query comes only when it is ready."""
        _until(lambda: len(started) == count and app.state.spare._runner is started[-1][1])
        return started[-1][1]

    # The event loop uvicorn uses in the image; it reports a dead process in its own way.
    with TestClient(app, backend_options={"use_uvloop": True}) as client:
        yield SimpleNamespace(run=run, started=started, spare_is_started=spare_is_started, client=client, token=token,
                              spare=app.state.spare, Spare=worker.Spare)
    assert all(runner.proc.returncode is not None for _, runner in started), "No runner outlives the worker."
    assert not any(Path(runner.home.name).exists() for _, runner in started)


def _until(condition, seconds=60):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "Timed out."
        time.sleep(0.01)


def test_each_query_gets_its_own_runner_and_the_spare_serves_only_the_next(sql_worker):
    assert sql_worker.started == [], "Nothing is started before the first query."
    for query in range(1, 4):
        assert sql_worker.run(f"SELECT {query}")["rows"] == [[query]]
        sql_worker.spare_is_started(query + 1)
    # One cold runner, then one spare per query: the three that served a query ended with it.
    assert [args for args, _ in sql_worker.started] == [(), ("--spare",), ("--spare",), ("--spare",)]
    assert [runner.proc.returncode for _, runner in sql_worker.started] == [0, 0, 0, None]


@pytest.mark.skipif(sys.platform != "linux", reason="Reads /proc.")
def test_a_waiting_spare_holds_nothing_of_a_query_or_the_worker(sql_worker, monkeypatch):
    monkeypatch.setenv("SOME_SECRET", "worker-only")
    sql_worker.run("SELECT 'marker-sql'", catalogToken="marker-token")
    spare = sql_worker.spare_is_started(2)
    proc = Path(f"/proc/{spare.proc.pid}")
    _until(lambda: b"--spare" in (proc / "cmdline").read_bytes())
    environment = dict(line.split("=", 1) for line in (proc / "environ").read_text().split("\0") if line)
    allowed = {"PATH", "HOME", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "DUCKDB_EXTENSION_DIRECTORY"}
    assert set(environment) <= allowed and environment["HOME"] == spare.home.name
    assert (proc / "cwd").readlink() == Path(spare.home.name) and not list(Path(spare.home.name).iterdir())
    assert "marker" not in (proc / "cmdline").read_text()


def test_a_spare_runs_a_query_with_the_same_settings_as_a_new_runner(sql_worker):
    # The secret directory is in the runner's own random home.
    settings = "SELECT name, value FROM duckdb_settings() WHERE name <> 'secret_directory' ORDER BY name"
    limits = {"memory": "300MB", "threads": 3}
    new = sql_worker.run(settings, **limits)["rows"]
    sql_worker.spare_is_started(2)
    assert sql_worker.run(settings, **limits)["rows"] == new
    assert {"lock_configuration": "true", "threads": "3"}.items() <= dict(new).items()
    sql_worker.spare_is_started(3)
    assert "LocalFileSystem" in sql_worker.run("SELECT * FROM read_text('/etc/passwd')")["error"]


def test_a_spare_connection_serves_only_jobs_that_use_a_catalog():
    job = {**JOB_LIMITS, "queryId": "q", "mode": "read", "sql": "SELECT 1", "catalogToken": "t", "memory": "300MB",
           "catalogUri": "http://127.0.0.1:9/api/catalog", "internalS3Endpoint": "http://rustfs:9000"}
    # Without a database: the connection that loaded httpfs is closed unused.
    unused = Mock()
    assert run_job(job, unused)["rows"] == [[1]]
    assert [call[0] for call in unused.mock_calls] == ["close"]

    used = Mock()
    used.execute.return_value.description = None
    assert run_job({**job, "ownedDatabases": [{"id": "db-1", "sqlName": "sales"}]}, used)["ok"]
    ran = [call.args[0] for call in used.execute.call_args_list]
    assert ran[:4] == ["SET threads = '2'", "SET async_threads = '8'", "SET memory_limit = '300MB'",
                       "SET TimeZone = 'UTC'"]
    assert ran[-3:] == ["SET disabled_filesystems = 'LocalFileSystem'", "SET lock_configuration = true", "SELECT 1"]
    assert not any("LOAD" in sql for sql in ran) and used.close.call_count == 1


def test_a_spare_that_ended_or_hangs_is_replaced_before_it_gets_the_job(sql_worker, monkeypatch):
    sql_worker.run()
    sql_worker.spare_is_started(2).proc.kill()
    assert sql_worker.run("SELECT 'after a dead spare'")["rows"] == [["after a dead spare"]]
    assert [args for args, _ in sql_worker.started[:3]] == [(), ("--spare",), ()]

    hung = sql_worker.spare_is_started(4)
    monkeypatch.setattr(sql_worker.Spare, "START_SECONDS", 0.0)
    monkeypatch.setattr(sql_worker.Spare, "ANSWER_SECONDS", 0.2)
    hung.proc.send_signal(signal.SIGSTOP)
    assert sql_worker.run("SELECT 'after a hung spare'")["rows"] == [["after a hung spare"]]
    assert hung.proc.returncode == -signal.SIGKILL


def test_a_query_can_be_cancelled_or_time_out_while_it_waits_for_a_spare(sql_worker):
    sql_worker.run()
    sql_worker.spare_is_started(2).proc.send_signal(signal.SIGSTOP)
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(sql_worker.run, queryId="q-wait")
        _until(lambda: sql_worker.client.post("/cancel/q-wait", headers={"X-Worker-Token": sql_worker.token})
               .json()["cancelled"])
        assert waiting.result()["errorCode"] == "cancelled"
    # The job of a cancelled query is not given to another runner.
    assert [args for args, _ in sql_worker.started if not args] == [()]

    sql_worker.spare_is_started(3).proc.send_signal(signal.SIGSTOP)
    assert sql_worker.run(timeout=1)["errorCode"] == "query_timeout"


def test_concurrent_queries_never_share_the_spare(sql_worker):
    sql_worker.run()
    sql_worker.spare_is_started(2)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda n: sql_worker.run(f"SELECT {n}", queryId=f"q-{n}")["rows"], range(4)))
    assert results == [[[n]] for n in range(4)]
    served = [runner for _, runner in sql_worker.started if runner.proc.returncode == 0]
    assert len(served) == 5


def test_a_spare_is_started_only_when_no_query_is_running(sql_worker):
    with ThreadPoolExecutor(1) as pool:
        long = pool.submit(sql_worker.run, "SELECT count(*) FROM range(1000000000000) t(i) WHERE hash(i) % 7 = 3",
                           queryId="q-long", threads=1, timeout=300)
        _until(lambda: len(sql_worker.started) == 1)
        for query in range(3):
            assert sql_worker.run(f"SELECT {query}")["ok"]
        assert [args for args, _ in sql_worker.started] == [()] * 4
        sql_worker.client.post("/cancel/q-long", headers={"X-Worker-Token": sql_worker.token})
        assert long.result()["errorCode"] == "cancelled"
    sql_worker.spare_is_started(5)
    assert sql_worker.started[-1][0] == ("--spare",)


def test_an_unused_spare_is_stopped(sql_worker, monkeypatch):
    monkeypatch.setattr(sql_worker.spare, "_idle_seconds", 0.1)
    sql_worker.run()
    _until(lambda: len(sql_worker.started) == 2 and sql_worker.started[1][1].proc.returncode is not None)
    assert sql_worker.run("SELECT 5")["rows"] == [[5]], "The next query starts its own runner."


def test_the_spare_can_be_switched_off(sql_worker, monkeypatch):
    monkeypatch.setattr(sql_worker.spare, "_idle_seconds", 0)
    for query in range(3):
        assert sql_worker.run(f"SELECT {query}")["rows"] == [[query]]
    assert [args for args, _ in sql_worker.started] == [(), (), ()]


STUB_RUNNER = """
import json, pathlib, sys
if sys.argv[1:]:
    if not sys.stdin.readline():
        sys.exit()
    print("ready", flush=True)
job = json.loads(sys.stdin.read() or "{}")
if job:
    with open(pathlib.Path(__file__).with_name("ran"), "a") as ran:
        ran.write(job["queryId"] + chr(10))
    print(json.dumps({"ok": True}))
"""


@pytest.mark.parametrize("event_loop", ["asyncio", "uvloop"])
@pytest.mark.parametrize("spare_state", ["none", "ready", "dead", "hung"])
@pytest.mark.parametrize("fault", ["cancel", "cancel twice", "timeout", "no process"])
def test_a_fault_at_any_await_leaves_no_process_directory_or_count_behind(
    tmp_path, monkeypatch, event_loop, spare_state, fault
):
    """Break a query at its first suspension, then at its second, and so on until it finishes unbroken."""
    import asyncio
    import tempfile
    import types

    from user_portal.sql_worker import app as worker

    package = tmp_path / "code" / "user_portal" / "sql_worker"
    package.mkdir(parents=True)
    (package / "runner.py").write_text(STUB_RUNNER)
    (tmp_path / "homes").mkdir()
    monkeypatch.setattr(worker, "ROOT", tmp_path / "code")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "homes"))
    monkeypatch.setattr(worker.Spare, "START_SECONDS", 0.0)
    monkeypatch.setattr(worker.Spare, "ANSWER_SECONDS", 0.3)
    processes, limits = [], []
    spawn, limit = asyncio.create_subprocess_exec, asyncio.timeout

    async def recorded_spawn(*args, **kwargs):
        if recorded_spawn.broken:
            raise OSError("no process")
        processes.append(await spawn(*args, **kwargs))
        return processes[-1]

    def recorded_limit(seconds):
        limits.append(limit(seconds))
        return limits[-1]

    monkeypatch.setattr(worker.asyncio, "create_subprocess_exec", recorded_spawn)
    monkeypatch.setattr(worker.asyncio, "timeout", recorded_limit)

    @types.coroutine
    def broken_at(coroutine, step, breaks):
        """Run a coroutine and call `breaks` at its suspension number `step`."""
        error = None
        while True:
            try:
                waits_for = coroutine.throw(error) if error else coroutine.send(None)
            except StopIteration as end:
                return end.value
            step -= 1
            if step == 0 or (step == -1 and fault == "cancel twice"):
                breaks()
            error = None
            try:
                yield waits_for
            except BaseException as raised:  # noqa: BLE001
                error = raised

    def job(query_id):
        return worker.WorkerJob(**{**JOB_LIMITS, "queryId": query_id, "mode": "read", "sql": "SELECT 1",
                                   "catalogToken": "t", "catalogUri": "u", "internalS3Endpoint": "s"})

    async def attempt(step):
        """One worker and one broken query; whether the query got as far as the fault."""
        recorded_spawn.broken = False
        app = worker.create_worker_app(worker_token="w" * 32)
        run_query = next(route.endpoint for route in app.routes if route.path == "/run")
        spare, reached = app.state.spare, []

        async def spare_is_ready():
            async with asyncio.timeout(10):
                while not spare._runner:
                    await asyncio.sleep(0.001)
            return spare._runner.proc

        if spare_state != "none":
            assert (await run_query(job("warm-up")))["ok"]
            idle = await spare_is_ready()
            if spare_state == "dead":
                idle.kill()
                await idle.wait()
            elif spare_state == "hung":
                idle.send_signal(signal.SIGSTOP)

        def breaks():
            reached.append(step)
            if fault.startswith("cancel"):
                task.cancel()
            elif fault == "timeout":
                limits[-1].reschedule(asyncio.get_running_loop().time())
            else:
                recorded_spawn.broken = True

        recorded_spawn.broken = fault == "no process" and step == 0

        async def broken_query():
            return await broken_at(run_query(job(f"broken-{step}")), step, breaks)

        task = asyncio.create_task(broken_query())
        (outcome,) = await asyncio.gather(task, return_exceptions=True)
        if isinstance(outcome, dict):
            assert outcome.get("ok") or outcome["errorCode"] == "query_timeout", outcome
        else:
            assert isinstance(outcome, (asyncio.CancelledError, OSError)), outcome

        # The worker goes on: the next query runs, and only a new spare is left afterwards.
        recorded_spawn.broken = False
        assert (await run_query(job(f"next-{step}")))["ok"]
        left = await spare_is_ready()
        async with asyncio.timeout(10):
            while any(proc.returncode is None for proc in processes if proc is not left):
                await asyncio.sleep(0.001)
        assert spare._queries == 0 and len(list((tmp_path / "homes").iterdir())) == 1
        await spare.close()
        assert left.returncode is not None and not list((tmp_path / "homes").iterdir())
        return bool(reached) or step == 0

    async def sweep():
        step = 0
        while await attempt(step):
            step += 1
        return step

    loop_factory = pytest.importorskip("uvloop").new_event_loop if event_loop == "uvloop" else None
    assert asyncio.run(sweep(), loop_factory=loop_factory) > 2, "The query has several suspensions."
    ran = (package / "ran").read_text().split()
    assert all(ran.count(query) == 1 for query in set(ran) - {"warm-up"}), "A job runs once at most."


def test_a_large_result_arrives_whole(sql_worker):
    # The runner ends without Python's teardown, so it must have written everything itself.
    for _ in ("new runner", "spare"):
        rows = sql_worker.run("SELECT i, repeat('x', 1000) FROM range(5000) t(i)", limit=5000)["rows"]
        assert len(rows) == 5000 and rows[-1] == [4999, "x" * 1000]
        _until(lambda: sql_worker.started[-1][0] == ("--spare",))


def test_a_spare_ends_when_its_worker_is_gone():
    ended = subprocess.run([sys.executable, "-m", "user_portal.sql_worker.runner", "--spare"], input=b"",
                           capture_output=True, timeout=30, check=False)
    assert (ended.returncode, ended.stdout) == (0, b"")


def test_parser_reads_summarize_and_pivot_and_blocks_secrets():
    for read in ("SUMMARIZE SELECT 1", "SUMMARIZE t", "PIVOT t ON a USING sum(b)"):
        assert [s.kind for s in parse_statements(read)] == ["read"], read
    for blocked in ("CREATE SECRET s (TYPE http)", "CREATE OR REPLACE PERSISTENT SECRET s (TYPE s3)",
                    "DROP SECRET s", "RESET threads"):
        with pytest.raises(ValueError):
            parse_statements(blocked)


def test_a_refused_cached_token_is_issued_again_once():
    import asyncio
    from types import SimpleNamespace

    from user_portal.sql.service import SqlService

    issued = []

    def issue_user_token(*args):
        issued.append(args)
        return {"access_token": f"token-{len(issued)}", "expires_in": 3600}

    class Executor(FakeSqlExecutor):
        def __init__(self):
            super().__init__()
            self.tokens = []

        async def execute(self, user_id, payload):
            self.tokens.append(payload["catalogToken"])
            if len(self.tokens) == 2:
                # The roles behind the cached token were unbound and bound again.
                return {"ok": False, "error": "Unauthorized_401", "errorCode": "catalog_unauthorized"}
            return await super().execute(user_id, payload)

    executor = Executor()
    service = SqlService(SimpleNamespace(metadata=SimpleNamespace(issue_user_token=issue_user_token)), SqlStore(),
                         executor, env={})
    service._context = lambda *a: (SimpleNamespace(oidc_subject="s", user_id="u", team="t", environment="development",
                                                   name="u", token="k"), {}, "reader", [], [])
    service.directory.url = "http://polaris:8181"
    session = SimpleNamespace()
    for _ in range(2):
        result = asyncio.run(service.run_query(session, sql="SELECT 1"))
        assert result["status"] == "success"
    assert executor.tokens == ["token-1", "token-1", "token-2"]


def test_replacing_a_view_reuses_an_identical_version_and_adds_a_changed_one(monkeypatch):
    """Iceberg keeps one copy of identical view versions; a replace with unchanged SQL makes that one current."""
    import duckdb

    from user_portal.sql.parser import ViewCreateSpec
    from user_portal.sql_worker import runner

    schema = {"type": "struct", "schema-id": 0, "fields": [{"id": 1, "name": "x", "required": False, "type": "int"}]}
    existing = {"version-id": 1, "schema-id": 0, "default-namespace": ["ns"],
                "representations": [{"type": "sql", "sql": "SELECT 1::INTEGER AS x", "dialect": "duckdb"}]}
    sent = []

    def handler(request):
        if request.url.path.endswith("/config"):
            return httpx.Response(200, json={"defaults": {}, "overrides": {"prefix": "db"}})
        if request.method == "GET":
            return httpx.Response(200, json={"metadata": {
                "view-uuid": "u-1", "versions": [existing, {**existing, "version-id": 2, "representations": [
                    {"type": "sql", "sql": "SELECT 2::INTEGER AS x", "dialect": "duckdb"}]}], "schemas": [schema]}})
        sent.append(json.loads(request.read()))
        return httpx.Response(200, json={"metadata": {}})

    real_client = httpx.Client
    monkeypatch.setattr(runner.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))

    def replace(sql):
        spec = ViewCreateSpec(None, ["ns"], "v", True, sql, sql)
        return runner.create_or_replace_view(duckdb.connect(), "http://p/api/catalog", "db", "t", spec, ["ns"], "2.0.1")

    assert replace("SELECT 1::INTEGER AS x")["version"] == 1
    assert sent[-1]["updates"] == [{"action": "set-current-view-version", "view-version-id": 1}]
    assert replace("SELECT 3::INTEGER AS x")["version"] == 3
    actions = [u["action"] for u in sent[-1]["updates"]]
    assert actions == ["add-view-version", "set-current-view-version"]
    assert sent[-1]["updates"][1]["view-version-id"] == 3
