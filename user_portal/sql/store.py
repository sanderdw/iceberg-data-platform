"""Saved queries in RustFS (S3) + bounded in-memory query history and result cache.

Saved queries of one team and environment are one JSON object, `saved-queries/<team>/<environment>.json`
in the `portal-sql-state` bucket: one read lists them, and the user portal (a single replica) changes them
under a lock, so two people cannot save the same name at once. Deleting a team deletes its saved queries.
"""

import csv
import io
import json
import re
import tempfile
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from server.models import ServiceError
from server.storage import SQL_STATE_BUCKET, SQL_STATE_PREFIX

MAX_RUNS_PER_USER = 200
MAX_TOTAL_RUNS = 2000
# DuckDB types a Parquet export keeps; others (nested, binary, intervals, 128-bit integers, which Parquet
# would turn into doubles) are exported as text.
EXPORT_TYPES = re.compile(
    r"^(BOOLEAN|TINYINT|SMALLINT|INTEGER|BIGINT|UTINYINT|USMALLINT|UINTEGER|UBIGINT|FLOAT|DOUBLE"
    r"|DECIMAL\(\d+,\s*\d+\)|DATE|TIME|TIMESTAMP|TIMESTAMP WITH TIME ZONE|UUID|VARCHAR)$"
)


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def serialize_csv(columns: list[dict], rows: list[list]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([c["name"] for c in columns])
    for row in rows:
        writer.writerow(["" if v is None else v for v in row])
    return buf.getvalue().encode("utf-8")


@contextmanager
def _parquet_file(columns: list[dict], rows: list[list], sort_column: int | None = None):
    """Build the normal download, or a separately sorted layout for an explicit experiment."""
    import duckdb

    if not columns:
        columns = [{"name": "empty", "type": "VARCHAR"}]
    if sort_column is not None and not 0 <= sort_column < len(columns):
        raise ServiceError(422, "Unknown result column.")
    names, used = [], set()
    for i, column in enumerate(columns):
        base = column["name"] or f"column_{i + 1}"
        name, suffix = base, 1
        while name.casefold() in used:
            name, suffix = f"{base}_{suffix}", suffix + 1
        used.add(name.casefold())
        names.append('"' + name.replace('"', '""') + '"')
    with tempfile.TemporaryDirectory(prefix="iceberg-sql-export-") as tmp:
        out_path = Path(tmp) / "result.parquet"
        conn = duckdb.connect(":memory:", config={"threads": 1})
        try:
            conn.execute(f"CREATE TABLE export_data ({', '.join(f'{n} VARCHAR' for n in names)})")
            # One list per column for each 1,000 rows; executemany would run an insert per row. DuckDB emits the
            # lists in step and in order, so the table keeps the order of the result.
            lists = ", ".join("unnest(?::VARCHAR[])" for _ in columns)
            for start in range(0, len(rows), 1000):
                values = [
                    [None if v is None else (v if isinstance(v, str) else str(v)) for v in column]
                    for column in zip(*rows[start:start + 1000], strict=True)
                ]
                conn.execute(f"INSERT INTO export_data SELECT {lists}", values)
            selected = []
            for name, column in zip(names, columns, strict=True):
                kind = str(column.get("type", "")).upper()
                if kind != "VARCHAR" and EXPORT_TYPES.match(kind):
                    failed = conn.execute(
                        f"SELECT count(*) FROM export_data WHERE {name} IS NOT NULL AND TRY_CAST({name} AS {kind}) IS NULL"
                    ).fetchone()[0]
                    if not failed:
                        selected.append(f"CAST({name} AS {kind}) AS {name}")
                        continue
                selected.append(name)
            query = f"SELECT {', '.join(selected)} FROM export_data"
            options = "FORMAT PARQUET"
            if sort_column is not None:
                # Only a validated positional reference can reach the ORDER BY.
                query += f" ORDER BY {sort_column + 1} NULLS LAST"
                options += ", ROW_GROUP_SIZE 2048"
            conn.execute(f"COPY ({query}) TO ? ({options})", [str(out_path)])
            yield conn, out_path
        finally:
            conn.close()


def serialize_parquet(columns: list[dict], rows: list[list]) -> bytes:
    """Keep each column's type when every value converts."""
    with _parquet_file(columns, rows) as (_, path):
        return path.read_bytes()


def parquet_layout(columns: list[dict], rows: list[list], sort_column: int | None = None) -> dict:
    """Read only the generated result export. Never accept a file path or fetch source objects."""
    with _parquet_file(columns, rows, sort_column) as (conn, path):
        chunks = conn.execute(
            """SELECT row_group_id, row_group_num_rows, column_id, compression, type,
                      stats_min_value, stats_max_value, stats_null_count,
                      total_compressed_size, total_uncompressed_size
               FROM parquet_metadata(?) ORDER BY row_group_id, column_id""",
            [str(path)],
        ).fetchall()
        groups = []
        for group, count, column, codec, kind, low, high, nulls, size, raw in chunks:
            if group == len(groups):
                groups.append({"rows": count, "chunks": []})
            groups[group]["chunks"].append({
                "column": column, "codec": codec, "type": kind, "min": low, "max": high,
                "nulls": nulls, "bytes": size, "uncompressed": raw,
            })
        return {"bytes": path.stat().st_size, "groups": groups}


class RustFsSavedQueryBackend:
    """The saved queries of each team and environment as one JSON object in a private RustFS bucket."""

    def __init__(self, storage, bucket: str = SQL_STATE_BUCKET):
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
    def _key(team: str, environment: str) -> str:
        return f"{SQL_STATE_PREFIX}/{team}/{environment}.json"

    def load(self, team: str, environment: str) -> list[dict]:
        self._ensure_bucket()
        try:
            raw = self.storage.call("get_object", Bucket=self.bucket, Key=self._key(team, environment))["Body"].read()
        except ServiceError as exc:
            if exc.status == 404:
                return []
            raise
        return json.loads(raw.decode("utf-8"))["queries"]

    def save(self, team: str, environment: str, queries: list[dict]) -> None:
        self._ensure_bucket()
        self.storage.call(
            "put_object",
            Bucket=self.bucket,
            Key=self._key(team, environment),
            Body=json.dumps({"queries": queries}).encode("utf-8"),
            ContentType="application/json",
        )


class MemorySavedQueryBackend:
    """In-memory saved query backend for unit tests without RustFS."""

    def __init__(self):
        self._items: dict[tuple[str, str], list[dict]] = {}

    def load(self, team: str, environment: str) -> list[dict]:
        return json.loads(json.dumps(self._items.get((team, environment), [])))

    def save(self, team: str, environment: str, queries: list[dict]) -> None:
        self._items[(team, environment)] = json.loads(json.dumps(queries))


class SqlStore:
    """Saved queries in a backend (RustFS in the portal, memory in tests) + in-memory query history and result cache."""

    def __init__(self, saved=None, *, cache_bytes: int = 128 * 1024 * 1024):
        self._saved = saved or MemorySavedQueryBackend()
        self._saved_lock = threading.Lock()
        self._lock = threading.Lock()
        self._runs: OrderedDict[str, dict] = OrderedDict()
        # query id -> (expires, columns, rows, size in bytes); the total size stays within cache_bytes.
        self._results: OrderedDict[str, tuple[float, list[dict], list[list], int]] = OrderedDict()
        self.cache_bytes = cache_bytes

    # --- Saved Queries ---

    def list_saved_queries(self, team: str, environment: str, *, search: str = "") -> list[dict]:
        items = self._saved.load(team, environment)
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
        return next((q for q in self._saved.load(team, environment) if q["id"] == query_id), None)

    @staticmethod
    def _check_name(queries: list[dict], name: str, query_id: str | None = None):
        if any(q["id"] != query_id and q["name"].lower() == name.lower() for q in queries):
            raise ServiceError(409, f"A saved query named '{name}' already exists in this environment.")

    def create_saved_query(
        self,
        *,
        builder: dict | None = None,
        team: str,
        environment: str,
        name: str,
        description: str,
        sql_text: str,
        default_database: str | None,
        author_id: str,
        author_name: str,
    ) -> dict:
        now = now_iso()
        record = {
            "id": f"sq-{uuid4().hex}",
            **({"builder": builder} if builder is not None else {}),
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
        with self._saved_lock:
            queries = self._saved.load(team, environment)
            self._check_name(queries, name)
            self._saved.save(team, environment, [*queries, record])
        return record

    def update_saved_query(
        self,
        team: str,
        environment: str,
        query_id: str,
        *,
        builder: dict | None = None,
        name: str | None = None,
        description: str | None = None,
        sql_text: str | None = None,
        default_database: str | None = ...,
        author_name: str,
    ) -> dict | None:
        with self._saved_lock:
            queries = self._saved.load(team, environment)
            existing = next((q for q in queries if q["id"] == query_id), None)
            if not existing:
                return None
            new_name = existing["name"] if name is None else name
            self._check_name(queries, new_name, query_id)
            updated = {
                **existing,
                "name": new_name,
                "description": existing["description"] if description is None else description,
                "sql": existing["sql"] if sql_text is None else sql_text,
                "defaultDatabase": existing["defaultDatabase"] if default_database is ... else default_database,
                "updatedBy": author_name,
                "updatedAt": now_iso(),
            }
            # Editing SQL outside the builder invalidates any previous visual steps.
            if sql_text is not None:
                updated.pop("builder", None)
                if builder is not None:
                    updated["builder"] = builder
            self._saved.save(team, environment, [updated if q["id"] == query_id else q for q in queries])
        return updated

    def delete_saved_query(self, team: str, environment: str, query_id: str) -> bool:
        with self._saved_lock:
            queries = self._saved.load(team, environment)
            kept = [q for q in queries if q["id"] != query_id]
            if len(kept) == len(queries):
                return False
            self._saved.save(team, environment, kept)
        return True

    # --- In-Memory Query History & Result Cache ---

    def _evict_expired(self, now: float):
        expired = [k for k, entry in self._results.items() if entry[0] <= now]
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
        result_bytes: int = 0,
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
            if columns is not None and rows is not None and result_bytes <= self.cache_bytes:
                self._results[query_id] = (now + result_ttl, columns, rows, result_bytes)
                self._results.move_to_end(query_id)
                while sum(entry[3] for entry in self._results.values()) > self.cache_bytes:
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
            _, columns, rows, _ = entry
            return columns, rows
