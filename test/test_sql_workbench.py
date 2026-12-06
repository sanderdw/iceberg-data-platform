"""Core SQL Workbench tests: parser, RustFS saved-query store, user_portal REST/MCP API, and worker hardening."""

import io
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
from user_portal.sql.store import RustFsSavedQueryBackend, SqlStore, serialize_csv, serialize_parquet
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


def test_rustfs_saved_query_store_and_exports():
    s3 = FakeS3Storage()
    store = SqlStore(s3, bucket="portal-sql-state")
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
    assert store.delete_saved_query("team-" + "a" * 32, "development", created["id"]) is True
    assert store.list_saved_queries("team-" + "a" * 32, "development") == []

    cols = [{"name": "id", "type": "BIGINT"}, {"name": "name", "type": "VARCHAR"}]
    rows = [[1, "Alpha"], [2, None]]
    assert b"id,name\r\n1,Alpha\r\n2,\r\n" == serialize_csv(cols, rows)
    pq = serialize_parquet(cols, rows)
    assert pq[:4] == b"PAR1" and pq[-4:] == b"PAR1"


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


def test_sql_worker_runner_enforces_local_filesystem_lock_and_proxy_scrubbing():
    assert rewrite_s3_endpoint(
        {"config": {"s3.endpoint": "http://localhost:9000"}},
        {"http://localhost:9000"},
        "http://rustfs:9000",
    ) == {"config": {"s3.endpoint": "http://rustfs:9000"}}

    # Verify runner executes read SQL in-memory and blocks LocalFileSystem access
    ok = run_job({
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

    blocked = run_job({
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
