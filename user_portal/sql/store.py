"""Saved queries in RustFS (S3) + bounded in-memory query history and result cache."""

import csv
import io
import json
import os
import tempfile
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from server.models import ServiceError

DEFAULT_BUCKET = "portal-sql-state"
SAVED_PREFIX = "saved-queries"
MAX_RUNS_PER_USER = 200
MAX_TOTAL_RUNS = 2000
MAX_CACHED_RESULTS = 100


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def serialize_csv(columns: list[dict], rows: list[list]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([c["name"] for c in columns])
    for row in rows:
        writer.writerow(["" if v is None else v for v in row])
    return buf.getvalue().encode("utf-8")


def serialize_parquet(columns: list[dict], rows: list[list]) -> bytes:
    """Serialize query results to Parquet using DuckDB in-memory (no extra dependencies)."""
    import duckdb

    if not columns:
        columns = [{"name": "empty", "type": "VARCHAR"}]
    with tempfile.TemporaryDirectory(prefix="iceberg-sql-export-") as tmp:
        out_path = Path(tmp) / "result.parquet"
        conn = duckdb.connect(":memory:")
        try:
            col_defs = ", ".join(
                f'"{c["name"].replace(chr(34), chr(34) * 2)}" VARCHAR' for c in columns
            )
            conn.execute(f"CREATE TABLE export_data ({col_defs})")
            if rows:
                placeholders = ", ".join("?" for _ in columns)
                normalized = [
                    [None if v is None else (str(v) if not isinstance(v, str) else v) for v in r]
                    for r in rows
                ]
                conn.executemany(f"INSERT INTO export_data VALUES ({placeholders})", normalized)
            escaped = str(out_path).replace("'", "''")
            conn.execute(f"COPY export_data TO '{escaped}' (FORMAT PARQUET)")
        finally:
            conn.close()
        return out_path.read_bytes()


class RustFsSavedQueryBackend:
    """Team-shared saved queries stored as JSON objects in a private RustFS bucket."""

    def __init__(self, storage, bucket: str = DEFAULT_BUCKET):
        self.storage = storage
        self.bucket = bucket
        self._bucket_ready = False
        self._lock = threading.Lock()

    def _ensure_bucket(self):
        if self._bucket_ready:
            return
        with self._lock:
            if self._bucket_ready:
                return
            try:
                self.storage.call("head_bucket", Bucket=self.bucket)
            except ServiceError as exc:
                if exc.status != 404:
                    raise
                extra = (
                    {}
                    if self.storage.region == "us-east-1"
                    else {"CreateBucketConfiguration": {"LocationConstraint": self.storage.region}}
                )
                self.storage.call("create_bucket", Bucket=self.bucket, **extra)
                self.storage.call(
                    "put_bucket_tagging",
                    Bucket=self.bucket,
                    Tagging={
                        "TagSet": [
                            {"Key": "managed-by", "Value": "iceberg-portal"},
                            {"Key": "kind", "Value": "sql-state"},
                        ]
                    },
                )
            self._bucket_ready = True

    @staticmethod
    def _key(team: str, environment: str, query_id: str) -> str:
        return f"{SAVED_PREFIX}/{team}/{environment}/{query_id}.json"

    def list(self, team: str, environment: str) -> list[dict]:
        self._ensure_bucket()
        prefix = f"{SAVED_PREFIX}/{team}/{environment}/"
        items: list[dict] = []
        token = None
        while True:
            kwargs = {"Bucket": self.bucket, "Prefix": prefix}
            if token:
                kwargs["ContinuationToken"] = token
            resp = self.storage.call("list_objects_v2", **kwargs)
            for obj in resp.get("Contents") or []:
                key = obj.get("Key", "")
                if not key.endswith(".json"):
                    continue
                try:
                    raw = self.storage.call("get_object", Bucket=self.bucket, Key=key)["Body"].read()
                    items.append(json.loads(raw.decode("utf-8")))
                except (ServiceError, ValueError, KeyError):
                    continue
            if not resp.get("IsTruncated"):
                break
            token = resp.get("NextContinuationToken")
        return items

    def get(self, team: str, environment: str, query_id: str) -> dict | None:
        self._ensure_bucket()
        try:
            raw = self.storage.call("get_object", Bucket=self.bucket, Key=self._key(team, environment, query_id))[
                "Body"
            ].read()
            return json.loads(raw.decode("utf-8"))
        except ServiceError as exc:
            if exc.status == 404:
                return None
            raise

    def put(self, record: dict) -> None:
        self._ensure_bucket()
        self.storage.call(
            "put_object",
            Bucket=self.bucket,
            Key=self._key(record["team"], record["environment"], record["id"]),
            Body=json.dumps(record).encode("utf-8"),
            ContentType="application/json",
        )

    def delete(self, team: str, environment: str, query_id: str) -> None:
        self._ensure_bucket()
        try:
            self.storage.call("delete_object", Bucket=self.bucket, Key=self._key(team, environment, query_id))
        except ServiceError as exc:
            if exc.status != 404:
                raise


class MemorySavedQueryBackend:
    """In-memory saved query backend for unit tests without RustFS."""

    def __init__(self):
        self._items: dict[tuple[str, str, str], dict] = {}

    def list(self, team: str, environment: str) -> list[dict]:
        return [dict(v) for (t, e, _), v in self._items.items() if t == team and e == environment]

    def get(self, team: str, environment: str, query_id: str) -> dict | None:
        item = self._items.get((team, environment, query_id))
        return dict(item) if item else None

    def put(self, record: dict) -> None:
        self._items[(record["team"], record["environment"], record["id"])] = dict(record)

    def delete(self, team: str, environment: str, query_id: str) -> None:
        self._items.pop((team, environment, query_id), None)


class SqlStore:
    """Saved queries in RustFS (or memory in tests) + in-memory query history and result cache."""

    def __init__(self, storage=None, *, bucket: str | None = None):
        bucket_name = bucket or os.environ.get("SQL_STATE_BUCKET", DEFAULT_BUCKET)
        if storage is not None and hasattr(storage, "s3") and hasattr(storage, "call"):
            self._saved = RustFsSavedQueryBackend(storage, bucket_name)
        else:
            self._saved = MemorySavedQueryBackend()
        self._lock = threading.Lock()
        self._runs: OrderedDict[str, dict] = OrderedDict()
        self._results: OrderedDict[str, tuple[float, list[dict], list[list]]] = OrderedDict()

    # --- Saved Queries ---

    def list_saved_queries(self, team: str, environment: str, *, search: str = "") -> list[dict]:
        items = self._saved.list(team, environment)
        if search:
            needle = search.strip().lower()
            items = [
                q for q in items
                if needle in (q.get("name") or "").lower()
                or needle in (q.get("description") or "").lower()
                or needle in (q.get("sql") or "").lower()
            ]
        return sorted(items, key=lambda q: (q.get("updatedAt") or "", q.get("name") or ""), reverse=True)

    def get_saved_query(self, team: str, environment: str, query_id: str) -> dict | None:
        return self._saved.get(team, environment, query_id)

    def create_saved_query(
        self,
        *,
        team: str,
        environment: str,
        name: str,
        description: str,
        sql_text: str,
        default_database: str | None,
        author_id: str,
        author_name: str,
    ) -> dict:
        existing = self._saved.list(team, environment)
        if any(q["name"].lower() == name.lower() for q in existing):
            raise ServiceError(409, f"A saved query named '{name}' already exists in this environment.")
        now = now_iso()
        record = {
            "id": f"sq-{uuid4().hex}",
            "team": team,
            "environment": environment,
            "name": name,
            "description": description or "",
            "sql": sql_text,
            "defaultDatabase": default_database,
            "createdBy": author_name,
            "createdById": author_id,
            "updatedBy": author_name,
            "createdAt": now,
            "updatedAt": now,
        }
        self._saved.put(record)
        return record

    def update_saved_query(
        self,
        team: str,
        environment: str,
        query_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
        sql_text: str | None = None,
        default_database: str | None = ...,
        author_name: str,
    ) -> dict | None:
        existing = self._saved.get(team, environment, query_id)
        if not existing:
            return None
        new_name = existing["name"] if name is None else name
        if new_name.lower() != existing["name"].lower():
            others = self._saved.list(team, environment)
            if any(q["id"] != query_id and q["name"].lower() == new_name.lower() for q in others):
                raise ServiceError(409, f"A saved query named '{new_name}' already exists in this environment.")
        updated = {
            **existing,
            "name": new_name,
            "description": existing["description"] if description is None else description,
            "sql": existing["sql"] if sql_text is None else sql_text,
            "defaultDatabase": existing["defaultDatabase"] if default_database is ... else default_database,
            "updatedBy": author_name,
            "updatedAt": now_iso(),
        }
        self._saved.put(updated)
        return updated

    def delete_saved_query(self, team: str, environment: str, query_id: str) -> bool:
        existing = self._saved.get(team, environment, query_id)
        if not existing:
            return False
        self._saved.delete(team, environment, query_id)
        return True

    # --- In-Memory Query History & Result Cache ---

    def _evict_expired(self, now: float):
        expired = [k for k, (exp, _, _) in self._results.items() if exp <= now]
        for k in expired:
            self._results.pop(k, None)

    def create_query_run(
        self,
        *,
        team: str,
        environment: str,
        owner_id: str,
        owner_name: str,
        mode: str,
        default_database: str | None,
        sql_text: str,
    ) -> dict:
        qid = f"q-{uuid4().hex}"
        record = {
            "id": qid,
            "team": team,
            "environment": environment,
            "ownerId": owner_id,
            "ownerName": owner_name,
            "mode": mode,
            "defaultDatabase": default_database,
            "sql": sql_text,
            "status": "running",
            "statementCount": 0,
            "rowCount": 0,
            "affectedRows": None,
            "truncated": False,
            "durationMs": None,
            "summary": None,
            "error": None,
            "errorCode": None,
            "statements": [],
            "startedAt": now_iso(),
            "finishedAt": None,
        }
        with self._lock:
            self._runs[qid] = record
            self._runs.move_to_end(qid)
            # Enforce per-user and global bounds
            user_ids = [k for k, v in self._runs.items() if v["ownerId"] == owner_id]
            while len(user_ids) > MAX_RUNS_PER_USER:
                old = user_ids.pop(0)
                self._runs.pop(old, None)
                self._results.pop(old, None)
            while len(self._runs) > MAX_TOTAL_RUNS:
                old, _ = self._runs.popitem(last=False)
                self._results.pop(old, None)
        return dict(record)

    def finish_query_run(
        self,
        query_id: str,
        *,
        status: str,
        statement_count: int = 0,
        row_count: int = 0,
        affected_rows: int | None = None,
        truncated: bool = False,
        duration_ms: int | None = None,
        summary: str | None = None,
        error: str | None = None,
        error_code: str | None = None,
        statements: list[dict] | None = None,
        columns: list[dict] | None = None,
        rows: list[list] | None = None,
        result_ttl: int = 900,
    ) -> dict | None:
        now = time.monotonic()
        with self._lock:
            run = self._runs.get(query_id)
            if not run:
                return None
            run.update(
                {
                    "status": status,
                    "statementCount": statement_count,
                    "rowCount": row_count,
                    "affectedRows": affected_rows,
                    "truncated": truncated,
                    "durationMs": duration_ms,
                    "summary": summary,
                    "error": error,
                    "errorCode": error_code,
                    "statements": statements or [],
                    "finishedAt": now_iso(),
                }
            )
            self._evict_expired(now)
            if columns is not None and rows is not None:
                self._results[query_id] = (now + result_ttl, columns, rows)
                self._results.move_to_end(query_id)
                while len(self._results) > MAX_CACHED_RESULTS:
                    self._results.popitem(last=False)
            return dict(run)

    def get_query_run(self, query_id: str, *, owner_id: str) -> dict | None:
        with self._lock:
            run = self._runs.get(query_id)
            if not run or run["ownerId"] != owner_id:
                return None
            return dict(run)

    def list_query_runs(
        self, *, owner_id: str, team: str, environment: str, limit: int = 50
    ) -> list[dict]:
        with self._lock:
            matched = [
                dict(r)
                for r in reversed(self._runs.values())
                if r["ownerId"] == owner_id and r["team"] == team and r["environment"] == environment
            ]
        return matched[:limit]

    def get_query_result(self, query_id: str) -> tuple[list[dict], list[list]] | None:
        now = time.monotonic()
        with self._lock:
            self._evict_expired(now)
            entry = self._results.get(query_id)
            if not entry:
                return None
            _, columns, rows = entry
            return columns, rows
