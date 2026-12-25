"""Core SQL Workbench service shared by the User Portal REST API and MCP server."""

import asyncio
import json
import os
import re
import time
import weakref
from dataclasses import replace

from starlette.concurrency import run_in_threadpool

from server.catalog_metadata import row_count
from server.models import ENVIRONMENTS, ServiceError
from user_portal.sql_worker.job import WorkerJob

from .parser import parse_statements
from .store import parquet_layout, serialize_csv, serialize_parquet

WRITERS = {"writer", "admin", "bucket-admin"}
SAVED_NAME = re.compile(r"^[A-Za-z0-9 ._/\-]{1,80}$")
MAX_NAMESPACES = 200
TREE_TTL = 30.0
DRAWER_SNAPSHOTS = 12  # A table loaded every 15 minutes has 1,000 snapshots in 10 days.
# A cached catalog token is used until this many seconds before it expires.
TOKEN_MARGIN = 120
# DuckDB's own catalogs: a database with one of these names gets a suffix in SQL.
RESERVED_SQL_NAMES = {"memory", "system", "temp", "main"}


def assign_sql_names(owned: list[dict], shared: list[dict]) -> None:
    """Give every database a unique name to use in SQL (`sqlName`): owned databases keep their own name; a
    received share or reserved name that clashes gets `_shared` (or `_db`), then a number."""
    taken = set(RESERVED_SQL_NAMES)
    for db, suffix in [*((d, "db") for d in owned), *((d, "shared") for d in shared)]:
        base = db["name"].lower()
        name, n = base, 1
        while name in taken:
            name = f"{base}_{suffix}" if n == 1 else f"{base}_{suffix}_{n}"
            n += 1
        taken.add(name)
        db["sqlName"] = name


def _number(env, name: str, default: int, low: int, high: int) -> int:
    return max(low, min(int(float(env.get(name) or default)), high))


class SqlService:
    def __init__(self, directory, store, executor, env=None):
        env = os.environ if env is None else env
        self.directory = directory
        self.store = store
        self.executor = executor
        self.max_rows = _number(env, "SQL_MAX_ROWS", 10_000, 100, 100_000)
        self.default_rows = min(1_000, self.max_rows)
        self.max_result_bytes = _number(env, "SQL_MAX_RESULT_MB", 8, 1, 64) * 1024 * 1024
        self.max_query_timeout = _number(env, "SQL_MAX_QUERY_TIMEOUT", 300, 10, 600)
        self.query_timeout = min(60, self.max_query_timeout)
        self.duckdb_memory = f"{_number(env, 'SQL_DUCKDB_MEMORY_MB', 512, 128, 65_536)}MB"
        self.duckdb_threads = _number(env, "SQL_DUCKDB_THREADS", 2, 1, 16)
        self.result_ttl = _number(env, "SQL_RESULT_TTL", 900, 60, 86_400)
        self.s3_public = (env.get("S3_ENDPOINT") or "http://localhost:9000").rstrip("/")
        self.s3_internal = (env.get("S3_INTERNAL_ENDPOINT") or "http://rustfs:9000").rstrip("/")
        self._user_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
        # (user, team, environment, access) -> (use until, scope it was issued for, token)
        self._tokens: dict[tuple[str, str, str, str], tuple[float, tuple, str]] = {}
        self._tree_cache: dict[tuple[str, str, str], tuple[float, dict]] = {}

    def limits(self) -> dict:
        return {
            "defaultRows": self.default_rows,
            "maxRows": self.max_rows,
            "maxResultBytes": self.max_result_bytes,
            "queryTimeout": self.query_timeout,
            "maxQueryTimeout": self.max_query_timeout,
        }

    def _scoped_session(self, session, team: str | None, environment: str | None):
        target_team = team or session.team
        target_env = environment or session.environment
        if target_env not in ENVIRONMENTS:
            raise ServiceError(422, f"Environment must be one of {', '.join(ENVIRONMENTS)}.")
        if target_team == session.team and target_env == session.environment and not session.all_teams:
            return session
        return replace(session, team=target_team, environment=target_env, all_teams=False)

    def _context(self, session, team: str | None = None, environment: str | None = None):
        scoped = self._scoped_session(session, team, environment)
        profile = self.directory.profile(scoped)
        member = next((t for t in profile["teams"] if t["id"] == scoped.team), None)
        if not member:
            raise ServiceError(403, "You are not a member of this team.")
        owned = [
            {"id": d["id"], "name": d["name"]}
            for d in profile["databases"]
            if d["team"] == scoped.team and d["environment"] == scoped.environment
        ]
        shared = [
            {
                "id": d["id"],
                "name": d["name"],
                "sharedObjects": d.get("sharedObjects") or [],
            }
            for d in profile.get("sharedDatabases", [])
            if d.get("environment") == scoped.environment
            and (d.get("sharedWithTeam") == scoped.team or scoped.all_teams)
        ]
        owned.sort(key=lambda d: d["name"])
        shared.sort(key=lambda d: (d["name"], d["id"]))
        assign_sql_names(owned, shared)
        return scoped, profile, member["role"], owned, shared

    async def _catalog_token(self, session, role: str, access: str, owned: list, shared: list) -> str:
        """A personal Polaris token scoped to the session's team and environment.

        Issuing one binds the scope roles (many catalog calls), so a token is reused until shortly before it
        expires, or until the team's role, databases or received shares change. Removing a user from the team
        unbinds the roles at once, which also ends a cached token. Sessions signed in with a principal's own
        credentials (no Keycloak identity) use their session token.
        """
        if not session.oidc_subject:
            return session.token
        key = (session.user_id, session.team, session.environment, access)
        scope = (
            role,
            frozenset(d["id"] for d in owned),
            frozenset((d["id"], json.dumps(d.get("sharedObjects"), sort_keys=True)) for d in shared),
        )

        def cached():
            hit = self._tokens.get(key)
            return hit[2] if hit and hit[0] > time.monotonic() and hit[1] == scope else None

        if token := cached():
            return token
        lock = self._user_locks.setdefault(session.user_id, asyncio.Lock())
        async with lock:
            if token := cached():
                return token
            issued = await run_in_threadpool(
                self.directory.metadata.issue_user_token,
                session.user_id, session.team, session.environment, role, access,
            )
            now = time.monotonic()
            self._tokens = {k: v for k, v in self._tokens.items() if v[0] > now}
            self._tokens[key] = (now + max(0, int(issued.get("expires_in", 0)) - TOKEN_MARGIN), scope,
                                 issued["access_token"])
            return issued["access_token"]

    def invalidate_tree(self, team: str | None = None, environment: str | None = None):
        if team is None:
            self._tree_cache.clear()
            return
        self._tree_cache = {
            k: v for k, v in self._tree_cache.items() if (k[1], k[2]) != (team, environment)
        }

    # --- Catalog Browser ---

    def _walk_owned_database(self, scoped, db: dict) -> dict:
        queue: list[list[str]] = [[]]
        seen: set[tuple[str, ...]] = set()
        namespaces: list[dict] = []
        while queue and len(namespaces) < MAX_NAMESPACES:
            parent = queue.pop(0)
            try:
                page = self.directory.contents(scoped, db["id"], parent)
            except ServiceError:
                continue
            if parent:
                namespaces.append(
                    {
                        "name": parent,
                        "label": ".".join(parent),
                        "tables": [t["name"] for t in page.get("tables", [])],
                        "views": [v["name"] for v in page.get("views", [])],
                    }
                )
            for child in page.get("namespaces", []):
                key = tuple(child)
                if key not in seen:
                    seen.add(key)
                    queue.append(list(child))
        namespaces.sort(key=lambda n: n["name"])
        return {"id": db["id"], "name": db["sqlName"], "label": db["name"], "shared": False, "namespaces": namespaces}

    @staticmethod
    def _shared_database_node(db: dict) -> dict:
        grouped: dict[tuple[str, ...], dict[str, list[str]]] = {}
        for obj in db.get("sharedObjects", []):
            kind = obj.get("kind")
            if kind not in ("table", "view"):
                continue
            ns = tuple(obj.get("namespace") or [])
            bucket = grouped.setdefault(ns, {"tables": [], "views": []})
            key = "tables" if kind == "table" else "views"
            if obj["name"] not in bucket[key]:
                bucket[key].append(obj["name"])
        namespaces = [
            {
                "name": list(ns),
                "label": ".".join(ns),
                "tables": sorted(objs["tables"]),
                "views": sorted(objs["views"]),
            }
            for ns, objs in sorted(grouped.items())
        ]
        return {"id": db["id"], "name": db["sqlName"], "label": db["name"], "shared": True, "namespaces": namespaces}

    async def catalog_tree(
        self, session, *, team: str | None = None, environment: str | None = None, refresh: bool = False
    ) -> dict:
        scoped, _, _, owned, shared = await run_in_threadpool(self._context, session, team, environment)
        cache_key = (scoped.user_id, scoped.team, scoped.environment)
        now = time.monotonic()
        if not refresh:
            hit = self._tree_cache.get(cache_key)
            if hit and hit[0] > now:
                return hit[1]

        def build():
            nodes = [self._walk_owned_database(scoped, db) for db in owned]
            nodes.extend(self._shared_database_node(db) for db in shared)
            return {"team": scoped.team, "environment": scoped.environment, "databases": nodes}

        result = await run_in_threadpool(build)
        self._tree_cache[cache_key] = (now + TREE_TTL, result)
        return result

    async def describe_object(
        self,
        session,
        *,
        database: str,
        namespace: list[str],
        name: str,
        kind: str,
        team: str | None = None,
        environment: str | None = None,
    ) -> dict:
        if kind not in ("table", "view"):
            raise ServiceError(422, "Object kind must be 'table' or 'view'.")
        scoped, _, _, owned, shared = await run_in_threadpool(self._context, session, team, environment)
        all_dbs = [*owned, *shared]
        target = next((d for d in all_dbs if database in (d["id"], d["sqlName"], d["name"])), None)
        if not target:
            raise ServiceError(404, f"Database '{database}' is not available in this team and environment.")
        is_shared = target in shared
        raw = await run_in_threadpool(self.directory.details, scoped, target["id"], namespace, kind, name)
        columns = [
            {
                "name": c.get("name", ""),
                "type": c.get("type", "unknown"),
                "nullable": not bool(c.get("required")),
                "doc": c.get("doc") or None,
            }
            for c in (raw.get("columns") or [])
        ]
        snapshots = [
            {
                "id": str(s.get("id", "")),
                "timestampMs": s.get("timestamp"),
                "operation": (s.get("summary") or {}).get("operation"),
                # Live rows: the records in the data files minus the position deletes.
                "rowCount": row_count(s),
                "current": s.get("id") == raw.get("currentSnapshotId"),
                **{field: s["summary"][key] for field, key in (
                    ("dataFiles", "total-data-files"), ("deleteFiles", "total-delete-files"),
                    ("fileBytes", "total-files-size"),
                ) if key in (s.get("summary") or {})},
            }
            for s in (raw.get("snapshots") or [])[:DRAWER_SNAPSHOTS]
        ]
        refs = [
            {
                "name": r.get("name", ""),
                "type": r.get("type", ""),
                "snapshotId": str(r["snapshotId"]) if r.get("snapshotId") is not None else None,
            }
            for r in (raw.get("refs") or [])
        ]
        version = next((v for v in raw.get("versions") or [] if v.get("id") == raw.get("currentVersionId")), {})
        sql_list = [{"dialect": r.get("dialect"), "sql": r.get("sql")} for r in version.get("representations") or []]
        chosen_sql = next((r for r in sql_list if (r.get("dialect") or "").lower() == "duckdb"), None)
        if not chosen_sql and sql_list:
            chosen_sql = sql_list[0]
        props = raw.get("properties") or {}
        return {
            "kind": kind,
            "database": target["id"],
            "databaseName": target["sqlName"],
            "namespace": namespace,
            "name": name,
            "shared": is_shared,
            "formatVersion": raw.get("formatVersion"),
            "description": props.get("comment") or None,
            "columns": columns,
            "rowCount": raw.get("rowCount"),
            "snapshots": snapshots,
            "snapshotCount": len(raw.get("snapshots") or []),
            "refs": refs,
            "producer": raw.get("producer"),
            "viewSql": chosen_sql.get("sql") if chosen_sql else None,
            "viewDialect": chosen_sql.get("dialect") if chosen_sql else None,
            "viewVersion": raw.get("currentVersionId"),
        }

    # --- Query Execution, History, Rows, Export, Cancel ---

    async def run_query(
        self,
        session,
        *,
        sql: str,
        mode: str = "read",
        default_database: str | None = None,
        limit: int | None = None,
        timeout: int | None = None,
        team: str | None = None,
        environment: str | None = None,
    ) -> dict:
        if mode not in ("read", "write"):
            raise ServiceError(422, "Mode must be 'read' or 'write'.")
        if len(sql or "") > 200_000:
            raise ServiceError(422, "SQL text exceeds the 200 KB limit.")

        # The request's limit and timeout are upper bounds, lowered to what this platform allows.
        row_limit = min(self.default_rows if limit is None else max(1, limit), self.max_rows)
        query_timeout = min(self.query_timeout if timeout is None else max(5, timeout), self.max_query_timeout)

        try:
            statements = parse_statements(sql)
        except ValueError as exc:
            raise ServiceError(422, str(exc)) from None

        scoped, _, role, owned, shared = await run_in_threadpool(self._context, session, team, environment)
        if mode == "write":
            if role not in WRITERS:
                raise ServiceError(403, "Only team writers and administrators can run write SQL.")
        elif any(s.is_write for s in statements):
            raise ServiceError(403, "This query modifies data or schema. Switch to Write mode to execute it.")

        resolved_default = None
        if default_database:
            match = next(
                (d for d in [*owned, *shared] if default_database in (d["id"], d["name"], d["sqlName"])),
                None,
            )
            if not match:
                raise ServiceError(422, f"Unknown database '{default_database}'.")
            resolved_default = match["sqlName"]

        catalog_token = await self._catalog_token(scoped, role, mode, owned, shared)
        catalog_uri = self.directory.url.rstrip("/") + "/api/catalog"
        public_s3 = [u for u in (self.s3_public, self.s3_internal) if u]

        run_record = self.store.create_query_run(
            team=scoped.team,
            environment=scoped.environment,
            owner_id=scoped.user_id,
            owner_name=scoped.name,
            mode=mode,
            default_database=resolved_default,
            sql_text=sql,
        )

        worker_payload = WorkerJob(
            queryId=run_record["id"],
            mode=mode,
            sql=sql,
            catalogToken=catalog_token,
            catalogUri=catalog_uri,
            internalS3Endpoint=self.s3_internal,
            publicS3Endpoints=public_s3,
            ownedDatabases=owned,
            sharedDatabases=shared,
            defaultDatabase=resolved_default,
            limit=row_limit,
            maxBytes=self.max_result_bytes,
            timeout=query_timeout,
            threads=self.duckdb_threads,
            memory=self.duckdb_memory,
        ).model_dump()

        try:
            outcome = await self.executor.execute(scoped.user_id, worker_payload)
            if outcome.get("errorCode") == "catalog_unauthorized" and scoped.oidc_subject:
                # The cached token's roles were unbound and bound again (a membership change): issue a new one.
                self._tokens.pop((scoped.user_id, scoped.team, scoped.environment, mode), None)
                worker_payload["catalogToken"] = await self._catalog_token(scoped, role, mode, owned, shared)
                outcome = await self.executor.execute(scoped.user_id, worker_payload)
        except ServiceError as exc:
            self.store.finish_query_run(run_record["id"], status="error", error=str(exc))
            raise

        if outcome.get("ok"):
            columns = outcome.get("columns") or []
            rows = outcome.get("rows") or []
            finished = self.store.finish_query_run(
                run_record["id"],
                status="success",
                statement_count=outcome.get("statementCount", len(statements)),
                row_count=len(rows),
                affected_rows=outcome.get("affectedRows"),
                truncated=bool(outcome.get("truncated")),
                duration_ms=outcome.get("durationMs"),
                summary=outcome.get("summary"),
                statements=outcome.get("statements") or [],
                columns=columns,
                rows=rows,
                result_bytes=outcome.get("responseBytes", 0),
                result_ttl=self.result_ttl,
            )
            if mode == "write":
                self.invalidate_tree(scoped.team, scoped.environment)
            return {**finished, "columns": columns, "rows": rows}

        err_code = outcome.get("errorCode") or "sql_error"
        status = "cancelled" if err_code == "cancelled" else "failed"
        finished = self.store.finish_query_run(
            run_record["id"],
            status=status,
            duration_ms=outcome.get("durationMs"),
            error=outcome.get("error") or "Query failed.",
            error_code=err_code,
            statements=outcome.get("statements") or [],
        )
        return {**finished, "columns": [], "rows": []}

    async def cancel_query(self, session, query_id: str) -> dict:
        run = self.store.get_query_run(query_id, owner_id=session.user_id)
        if not run:
            raise ServiceError(404, "Query run not found.")
        cancelled = await self.executor.cancel(query_id)
        if cancelled:
            self.store.finish_query_run(query_id, status="cancelled", error="Query was cancelled.")
        return {"queryId": query_id, "cancelled": cancelled}

    async def list_history(
        self, session, *, team: str | None = None, environment: str | None = None, limit: int = 50
    ) -> dict:
        scoped, *_ = await run_in_threadpool(self._context, session, team, environment)
        clamped = max(1, min(limit, 200))
        runs = self.store.list_query_runs(
            owner_id=scoped.user_id, team=scoped.team, environment=scoped.environment, limit=clamped
        )
        return {"queries": runs}

    async def get_query(self, session, query_id: str) -> dict:
        run = self.store.get_query_run(query_id, owner_id=session.user_id)
        if not run:
            raise ServiceError(404, "Query run not found.")
        cached = self.store.get_query_result(query_id)
        return {**run, "resultsAvailable": cached is not None}

    def _cached_result(self, session, query_id: str):
        run = self.store.get_query_run(query_id, owner_id=session.user_id)
        if not run:
            raise ServiceError(404, "Query run not found.")
        cached = self.store.get_query_result(query_id)
        if not cached:
            raise ServiceError(410, "Cached results for this query have expired. Run the query again.")
        return cached

    async def get_query_rows(self, session, query_id: str, *, offset: int = 0, limit: int = 200) -> dict:
        columns, rows = self._cached_result(session, query_id)
        start = max(0, offset)
        page_size = max(1, min(limit, 2000))
        sliced = rows[start : start + page_size]
        return {
            "queryId": query_id,
            "columns": columns,
            "rows": sliced,
            "offset": start,
            "limit": page_size,
            "totalRows": len(rows),
            "hasMore": start + len(sliced) < len(rows),
        }

    async def query_storage(self, session, query_id: str, *, sort_column: int | None = None) -> dict:
        columns, rows = self._cached_result(session, query_id)
        if not columns:
            raise ServiceError(422, "This query has no tabular result.")
        return await run_in_threadpool(parquet_layout, columns, rows, sort_column)

    async def export_query(self, session, query_id: str, *, fmt: str = "csv") -> tuple[bytes, str, str]:
        if fmt not in ("csv", "parquet"):
            raise ServiceError(422, "Format must be 'csv' or 'parquet'.")
        columns, rows = self._cached_result(session, query_id)
        if fmt == "csv":
            return serialize_csv(columns, rows), "text/csv; charset=utf-8", f"{query_id}.csv"
        data = await run_in_threadpool(serialize_parquet, columns, rows)
        return data, "application/vnd.apache.parquet", f"{query_id}.parquet"

    # --- Saved Queries (Team-Shared in RustFS) ---

    async def list_saved_queries(
        self, session, *, team: str | None = None, environment: str | None = None, search: str = ""
    ) -> dict:
        scoped, *_ = await run_in_threadpool(self._context, session, team, environment)
        items = await run_in_threadpool(
            self.store.list_saved_queries, scoped.team, scoped.environment, search=search
        )
        return {"savedQueries": items}

    async def get_saved_query(
        self, session, saved_id: str, *, team: str | None = None, environment: str | None = None
    ) -> dict:
        scoped, *_ = await run_in_threadpool(self._context, session, team, environment)
        item = await run_in_threadpool(self.store.get_saved_query, scoped.team, scoped.environment, saved_id)
        if not item:
            raise ServiceError(404, "Saved query not found.")
        return item

    async def create_saved_query(
        self,
        session,
        *,
        builder: dict | None = None,
        name: str,
        sql: str,
        description: str = "",
        default_database: str | None = None,
        team: str | None = None,
        environment: str | None = None,
    ) -> dict:
        clean_name = (name or "").strip()
        if not SAVED_NAME.match(clean_name):
            raise ServiceError(
                422, "Saved query name must be 1–80 characters (letters, digits, spaces, ., _, /, -)."
            )
        if not (sql or "").strip() or len(sql) > 200_000:
            raise ServiceError(422, "SQL must be between 1 and 200,000 characters.")
        scoped, _, role, *_ = await run_in_threadpool(self._context, session, team, environment)
        if role not in WRITERS:
            raise ServiceError(403, "Only team writers and administrators can save queries.")
        return await run_in_threadpool(
            self.store.create_saved_query,
            builder=builder,
            team=scoped.team,
            environment=scoped.environment,
            name=clean_name,
            description=(description or "").strip()[:500],
            sql_text=sql,
            default_database=default_database or None,
            author_id=scoped.user_id,
            author_name=scoped.name,
        )

    async def update_saved_query(
        self,
        session,
        saved_id: str,
        *,
        builder: dict | None = None,
        name: str | None = None,
        sql: str | None = None,
        description: str | None = None,
        default_database: str | None = ...,
        team: str | None = None,
        environment: str | None = None,
    ) -> dict:
        scoped, _, role, *_ = await run_in_threadpool(self._context, session, team, environment)
        if role not in WRITERS:
            raise ServiceError(403, "Only team writers and administrators can update saved queries.")
        clean_name = None
        if name is not None:
            clean_name = name.strip()
            if not SAVED_NAME.match(clean_name):
                raise ServiceError(422, "Saved query name must be 1–80 characters.")
        if sql is not None and (not sql.strip() or len(sql) > 200_000):
            raise ServiceError(422, "SQL must be between 1 and 200,000 characters.")
        if builder is not None and sql is None:
            raise ServiceError(422, "Include the SQL snapshot when updating a visual query.")
        updated = await run_in_threadpool(
            self.store.update_saved_query,
            scoped.team,
            scoped.environment,
            saved_id,
            builder=builder,
            name=clean_name,
            description=None if description is None else description.strip()[:500],
            sql_text=sql,
            default_database=default_database,
            author_name=scoped.name,
        )
        if not updated:
            raise ServiceError(404, "Saved query not found.")
        return updated

    async def delete_saved_query(
        self,
        session,
        saved_id: str,
        *,
        confirm_name: str,
        team: str | None = None,
        environment: str | None = None,
    ) -> dict:
        scoped, _, role, *_ = await run_in_threadpool(self._context, session, team, environment)
        if role not in WRITERS:
            raise ServiceError(403, "Only team writers and administrators can delete saved queries.")
        existing = await run_in_threadpool(self.store.get_saved_query, scoped.team, scoped.environment, saved_id)
        if not existing:
            raise ServiceError(404, "Saved query not found.")
        if (confirm_name or "").strip() != existing["name"]:
            raise ServiceError(422, f"Type '{existing['name']}' to confirm deletion.")
        await run_in_threadpool(self.store.delete_saved_query, scoped.team, scoped.environment, saved_id)
        return {"deleted": True, "savedQuery": saved_id}
