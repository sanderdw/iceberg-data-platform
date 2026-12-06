"""Disposable DuckDB 2.0.1 query subprocess: hardened, token-hidden, multi-database, read & write + Iceberg views."""

import datetime
import decimal
import json
import math
import os
import secrets
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from user_portal.sql.parser import ParsedStatement, ViewCreateSpec, ViewDropSpec, parse_statements
from user_portal.sql_worker.catalog_proxy import CatalogProxy

MAX_JS_INT = 2**53 - 1
POLARIS_HEADERS = {"Polaris-Realm": "POLARIS"}


def sql_literal(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def sql_ident(*parts: str) -> str:
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts)


def plain_value(value):
    """Convert a DuckDB Python value into exact, safe JSON for the browser."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value if abs(value) <= MAX_JS_INT else str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, decimal.Decimal):
        return float(value) if value.is_finite() and abs(value) < 10**15 else str(value)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, datetime.timedelta):
        return value.total_seconds()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return "0x" + bytes(value[:64]).hex()
    if isinstance(value, (list, dict)):
        try:
            return json.dumps(value, default=str)
        except (TypeError, ValueError):
            return str(value)[:1024]
    return str(value)[:1024]


def duckdb_type_to_iceberg(dtype: str) -> str:
    t = dtype.upper().strip()
    if t in ("BOOLEAN", "BOOL"):
        return "boolean"
    if t in ("TINYINT", "SMALLINT", "INTEGER", "INT", "INT4"):
        return "int"
    if t in ("BIGINT", "INT8", "HUGEINT"):
        return "long"
    if t in ("FLOAT", "REAL", "FLOAT4"):
        return "float"
    if t in ("DOUBLE", "FLOAT8"):
        return "double"
    if t.startswith("DECIMAL"):
        return t.lower()
    if t == "DATE":
        return "date"
    if t.startswith("TIMESTAMP WITH TIME ZONE") or t == "TIMESTAMPTZ":
        return "timestamptz"
    if t.startswith("TIMESTAMP"):
        return "timestamp"
    if t == "UUID":
        return "uuid"
    if t in ("BLOB", "BYTEA"):
        return "binary"
    return "string"


def polaris_base(catalog_uri: str, warehouse: str, token: str) -> str:
    headers = {**POLARIS_HEADERS, "Authorization": f"Bearer {token}"}
    with httpx.Client(timeout=20, trust_env=False, headers=headers) as client:
        resp = client.get(f"{catalog_uri}/v1/config", params={"warehouse": warehouse})
        resp.raise_for_status()
        cfg = resp.json()
        prefix = {**cfg.get("defaults", {}), **cfg.get("overrides", {})}.get("prefix", "")
        return f"{catalog_uri}/v1" + (f"/{quote(prefix, safe='/')}" if prefix else "")


def schema_signature(schema: dict) -> list[tuple]:
    return [(f["name"], f["type"], bool(f.get("required", False))) for f in schema.get("fields", [])]


def create_or_replace_view(
    conn,
    catalog_uri: str,
    warehouse: str,
    token: str,
    spec: ViewCreateSpec,
    namespace: list[str],
    duckdb_version: str,
) -> dict:
    """Validate SELECT in DuckDB and commit an Iceberg View (dialect=duckdb) to Polaris REST."""
    described = conn.execute(f"DESCRIBE {spec.user_select_sql}").fetchall()
    fields = [
        {"id": i + 1, "name": name, "required": False, "type": duckdb_type_to_iceberg(str(kind))}
        for i, (name, kind, *_) in enumerate(described)
    ]
    schema = {"type": "struct", "schema-id": 0, "fields": fields}

    base = polaris_base(catalog_uri, warehouse, token)
    ns_enc = quote(chr(31).join(namespace), safe="")
    headers = {**POLARIS_HEADERS, "Authorization": f"Bearer {token}"}
    now_ms = int(time.time() * 1000)

    with httpx.Client(timeout=20, trust_env=False, headers=headers) as client:
        view_url = f"{base}/namespaces/{ns_enc}/views/{quote(spec.name, safe='')}"
        existing = client.get(view_url)
        if existing.status_code == 404:
            payload = {
                "name": spec.name,
                "schema": schema,
                "view-version": {
                    "version-id": 1,
                    "schema-id": 0,
                    "timestamp-ms": now_ms,
                    "summary": {"engine-name": "duckdb", "engine-version": duckdb_version},
                    "representations": [{"type": "sql", "sql": spec.portable_select_sql, "dialect": "duckdb"}],
                    "default-namespace": namespace,
                },
                "properties": {"iceberg-platform.producer.tool": "sql-workbench"},
            }
            resp = client.post(f"{base}/namespaces/{ns_enc}/views", json=payload)
            if resp.is_error:
                raise RuntimeError(f"Polaris rejected CREATE VIEW ({resp.status_code}).")
            return {"action": "created", "version": 1, "view": f"{'.'.join(namespace)}.{spec.name}"}
        if existing.status_code == 200:
            if not spec.replace:
                raise RuntimeError(
                    f"View {'.'.join(namespace)}.{spec.name} already exists. Use CREATE OR REPLACE VIEW."
                )
            meta = existing.json()["metadata"]
            next_ver = max(v["version-id"] for v in meta["versions"]) + 1
            matching = next(
                (s["schema-id"] for s in meta["schemas"] if schema_signature(s) == schema_signature(schema)),
                None,
            )
            updates = []
            if matching is not None:
                target_schema_id = matching
            else:
                target_schema_id = max(s["schema-id"] for s in meta["schemas"]) + 1
                schema["schema-id"] = target_schema_id
                updates.append({"action": "add-schema", "schema": schema, "last-column-id": len(fields)})
            updates.append({
                "action": "add-view-version",
                "view-version": {
                    "version-id": next_ver,
                    "schema-id": target_schema_id,
                    "timestamp-ms": now_ms,
                    "summary": {"engine-name": "duckdb", "engine-version": duckdb_version},
                    "representations": [{"type": "sql", "sql": spec.portable_select_sql, "dialect": "duckdb"}],
                    "default-namespace": namespace,
                },
            })
            updates.append({"action": "set-current-view-version", "view-version-id": next_ver})
            resp = client.post(
                view_url,
                json={"requirements": [{"type": "assert-view-uuid", "uuid": meta["view-uuid"]}], "updates": updates},
            )
            if resp.status_code == 409:
                raise RuntimeError("View changed concurrently in Polaris (409 conflict). Run the statement again.")
            if resp.is_error:
                raise RuntimeError(f"Polaris rejected CREATE OR REPLACE VIEW ({resp.status_code}).")
            return {"action": "replaced", "version": next_ver, "view": f"{'.'.join(namespace)}.{spec.name}"}
        raise RuntimeError(f"Polaris could not check view existence ({existing.status_code}).")


def drop_view(catalog_uri: str, warehouse: str, token: str, spec: ViewDropSpec, namespace: list[str]) -> dict:
    base = polaris_base(catalog_uri, warehouse, token)
    ns_enc = quote(chr(31).join(namespace), safe="")
    headers = {**POLARIS_HEADERS, "Authorization": f"Bearer {token}"}
    with httpx.Client(timeout=20, trust_env=False, headers=headers) as client:
        resp = client.delete(f"{base}/namespaces/{ns_enc}/views/{quote(spec.name, safe='')}")
        if resp.status_code == 404 and spec.if_exists:
            return {"action": "skipped", "view": f"{'.'.join(namespace)}.{spec.name}"}
        if resp.status_code == 404:
            raise RuntimeError(f"View {'.'.join(namespace)}.{spec.name} does not exist.")
        if resp.is_error:
            raise RuntimeError(f"Polaris rejected DROP VIEW ({resp.status_code}).")
        return {"action": "dropped", "view": f"{'.'.join(namespace)}.{spec.name}"}


def bind_shared_database(
    conn,
    catalog_uri: str,
    db_info: dict,
    catalog_token: str,
    internal_s3: str,
):
    """Attach explicitly shared tables from a non-listable shared database into an in-memory read-only catalog."""
    alias = db_info["name"]
    warehouse = db_info["id"]
    objects = [o for o in db_info.get("sharedObjects", []) if o.get("kind") == "table"]
    if not objects:
        return
    base = polaris_base(catalog_uri, warehouse, catalog_token)
    headers = {
        **POLARIS_HEADERS,
        "Authorization": f"Bearer {catalog_token}",
        "X-Iceberg-Access-Delegation": "vended-credentials",
    }
    s3_int = urlsplit(internal_s3)
    conn.execute(f"ATTACH ':memory:' AS {sql_ident(alias)}")
    with httpx.Client(timeout=20, trust_env=False, headers=headers) as client:
        for idx, obj in enumerate(objects):
            ns = obj["namespace"]
            ns_schema = ".".join(ns)
            ns_enc = quote(chr(31).join(ns), safe="")
            tbl = obj["name"]
            resp = client.get(f"{base}/namespaces/{ns_enc}/tables/{quote(tbl, safe='')}")
            if resp.is_error:
                continue
            data = resp.json()
            storage, meta = data["config"], data["metadata"]
            location = meta["location"].rstrip("/") + "/"
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS {sql_ident(alias, ns_schema)}")
            conn.execute(f"""
                CREATE SECRET {sql_ident(f'shared_{alias}_{idx}')} (
                    TYPE s3,
                    KEY_ID {sql_literal(storage['s3.access-key-id'])},
                    SECRET {sql_literal(storage['s3.secret-access-key'])},
                    SESSION_TOKEN {sql_literal(storage.get('s3.session-token', ''))},
                    REGION {sql_literal(storage.get('s3.region', 'us-east-1'))},
                    ENDPOINT {sql_literal(s3_int.netloc)},
                    URL_STYLE 'path',
                    USE_SSL {str(s3_int.scheme == 'https').lower()},
                    SCOPE {sql_literal(location)}
                )
            """)
            if meta.get("current-snapshot-id") in (None, -1):
                schema = next(
                    (s for s in meta.get("schemas", []) if s.get("schema-id") == meta.get("current-schema-id")),
                    {},
                )
                cols = ", ".join(f"NULL AS {sql_ident(f['name'])}" for f in schema.get("fields", [])) or "NULL AS empty"
                conn.execute(f"CREATE VIEW {sql_ident(alias, ns_schema, tbl)} AS SELECT {cols} WHERE false")
            else:
                conn.execute(
                    f"CREATE VIEW {sql_ident(alias, ns_schema, tbl)} AS "
                    f"SELECT * FROM iceberg_scan({sql_literal(data['metadata-location'])})"
                )


def sanitize_duckdb_error(exc: Exception, secrets_to_scrub: list[str]) -> str:
    msg = str(exc)
    for secret in secrets_to_scrub:
        if secret and len(secret) > 6:
            msg = msg.replace(secret, "[REDACTED]")
    if "409" in msg and "conflict" in msg.lower():
        return "Concurrent table modification conflict (409). Run your query again."
    return msg[:1000]


def resolve_view_warehouse(
    spec_catalog: str | None,
    spec_namespace: list[str],
    default_db: str | None,
    owned_by_name: dict[str, str],
) -> tuple[str, list[str]]:
    alias = spec_catalog or default_db
    if not alias:
        raise RuntimeError(
            "Specify the target database for this view (e.g. database.schema.view_name) or pick a default database."
        )
    warehouse = owned_by_name.get(alias.lower())
    if not warehouse:
        raise RuntimeError(f"Database '{alias}' is not a writable database of this team and environment.")
    if not spec_namespace:
        raise RuntimeError("Specify a schema/namespace for this view (e.g. database.schema.view_name).")
    return warehouse, spec_namespace


def run_job(job: dict) -> dict:
    import duckdb

    started = time.perf_counter()
    mode = job["mode"]
    catalog_token = job["catalogToken"]
    catalog_uri = job["catalogUri"].rstrip("/")
    internal_s3 = job["internalS3Endpoint"].rstrip("/")
    public_s3 = set(job.get("publicS3Endpoints") or [])
    owned_dbs = job.get("ownedDatabases") or []
    shared_dbs = job.get("sharedDatabases") or []
    default_db = job.get("defaultDatabase")
    row_limit = int(job.get("limit", 1000))
    threads = int(job.get("threads", 2))
    memory = str(job.get("memory", "1GB"))

    try:
        statements: list[ParsedStatement] = parse_statements(job["sql"])
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "errorCode": "invalid_sql", "durationMs": 0}

    if mode == "read":
        for stmt in statements:
            if stmt.is_write:
                return {
                    "ok": False,
                    "error": "Switch to Write mode to run data-modifying or DDL statements.",
                    "errorCode": "read_only_mode",
                    "durationMs": int((time.perf_counter() - started) * 1000),
                }

    proxy_secret = secrets.token_urlsafe(24)
    proxy = CatalogProxy(catalog_uri, {proxy_secret: catalog_token}, public_s3, internal_s3)
    proxy_uri = proxy.start()

    settings = {
        "threads": threads,
        "async_threads": max(4, 4 * threads),
        "memory_limit": memory,
        "autoinstall_known_extensions": False,
        "autoload_known_extensions": False,
        "allow_community_extensions": False,
    }
    if directory := os.environ.get("DUCKDB_EXTENSION_DIRECTORY"):
        settings["extension_directory"] = directory

    secrets_to_scrub = [t for t in (catalog_token, proxy_secret) if t]
    conn = duckdb.connect(config=settings)
    try:
        conn.execute("SET TimeZone = 'UTC'")
        if owned_dbs or shared_dbs:
            conn.execute("LOAD httpfs; LOAD avro; LOAD iceberg;")
            conn.execute("SET iceberg_use_metadata_log = false")
            conn.execute(f"CREATE SECRET polaris_proxy (TYPE iceberg, TOKEN {sql_literal(proxy_secret)})")

        owned_by_name: dict[str, str] = {}
        ro_clause = ", READ_ONLY" if mode != "write" else ""
        for db in owned_dbs:
            alias = db["name"]
            owned_by_name[alias.lower()] = db["id"]
            conn.execute(
                f"ATTACH {sql_literal(db['id'])} AS {sql_ident(alias)} ("
                f"TYPE iceberg, URI {sql_literal(proxy_uri)}, SECRET polaris_proxy, "
                f"SUPPORT_NESTED_NAMESPACES true{ro_clause})"
            )

        for db in shared_dbs:
            bind_shared_database(conn, catalog_uri, db, catalog_token, internal_s3)

        if default_db and any(d["name"] == default_db for d in [*owned_dbs, *shared_dbs]):
            try:
                conn.execute(f"USE {sql_ident(default_db)}")
            except duckdb.CatalogException:
                pass

        conn.execute("SET disabled_filesystems = 'LocalFileSystem'")
        conn.execute("SET lock_configuration = true")

        stmt_summaries: list[dict] = []
        last_columns: list[dict] = []
        last_rows: list[list] = []
        last_truncated = False
        total_affected: int | None = None
        active_default = default_db

        for idx, stmt in enumerate(statements):
            t0 = time.perf_counter()
            if stmt.kind == "create_view" and stmt.view_create:
                wh, ns = resolve_view_warehouse(
                    stmt.view_create.catalog, stmt.view_create.namespace, active_default, owned_by_name
                )
                info = create_or_replace_view(
                    conn, catalog_uri, wh, catalog_token, stmt.view_create, ns, duckdb.__version__
                )
                stmt_summaries.append({
                    "index": idx + 1,
                    "kind": "create_view",
                    "summary": f"View {info['view']} {info['action']} (version {info['version']}).",
                    "durationMs": int((time.perf_counter() - t0) * 1000),
                })
                continue

            if stmt.kind == "drop_view" and stmt.view_drop:
                wh, ns = resolve_view_warehouse(
                    stmt.view_drop.catalog, stmt.view_drop.namespace, active_default, owned_by_name
                )
                info = drop_view(catalog_uri, wh, catalog_token, stmt.view_drop, ns)
                stmt_summaries.append({
                    "index": idx + 1,
                    "kind": "drop_view",
                    "summary": f"View {info['view']} {info['action']}.",
                    "durationMs": int((time.perf_counter() - t0) * 1000),
                })
                continue

            cursor = conn.execute(stmt.sql)
            if stmt.kind == "use" and stmt.use_target:
                active_default = stmt.use_target.strip('"').split(".")[0]
            desc = cursor.description
            if desc:
                cols = [{"name": d[0], "type": str(d[1])} for d in desc]
                fetched = cursor.fetchmany(row_limit + 1)
                truncated = len(fetched) > row_limit
                rows = [[plain_value(v) for v in r] for r in fetched[:row_limit]]
                if stmt.is_write and len(cols) == 1 and cols[0]["name"].lower() == "count" and len(rows) == 1:
                    count_val = rows[0][0]
                    if isinstance(count_val, int):
                        total_affected = (total_affected or 0) + count_val
                    stmt_summaries.append({
                        "index": idx + 1,
                        "kind": stmt.kind,
                        "affectedRows": count_val if isinstance(count_val, int) else None,
                        "summary": f"Affected {count_val} row(s).",
                        "durationMs": int((time.perf_counter() - t0) * 1000),
                    })
                else:
                    last_columns, last_rows, last_truncated = cols, rows, truncated
                    stmt_summaries.append({
                        "index": idx + 1,
                        "kind": stmt.kind,
                        "rowCount": len(rows),
                        "truncated": truncated,
                        "summary": f"Returned {len(rows)} row(s){' (truncated)' if truncated else ''}.",
                        "durationMs": int((time.perf_counter() - t0) * 1000),
                    })
            else:
                stmt_summaries.append({
                    "index": idx + 1,
                    "kind": stmt.kind,
                    "summary": "Statement completed.",
                    "durationMs": int((time.perf_counter() - t0) * 1000),
                })

        duration_ms = int((time.perf_counter() - started) * 1000)
        summary = stmt_summaries[-1]["summary"] if stmt_summaries else "Completed."
        return {
            "ok": True,
            "columns": last_columns,
            "rows": last_rows,
            "rowCount": len(last_rows),
            "affectedRows": total_affected,
            "truncated": last_truncated,
            "statementCount": len(statements),
            "statements": stmt_summaries,
            "summary": summary,
            "durationMs": duration_ms,
        }
    except (duckdb.Error, RuntimeError) as exc:
        return {
            "ok": False,
            "error": sanitize_duckdb_error(exc, secrets_to_scrub),
            "errorCode": "sql_error",
            "durationMs": int((time.perf_counter() - started) * 1000),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": f"Query execution failed ({type(exc).__name__}).",
            "errorCode": "worker_error",
            "durationMs": int((time.perf_counter() - started) * 1000),
        }
    finally:
        conn.close()
        proxy.close()


if __name__ == "__main__":
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (8 * 1024**3, 8 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CPU, (300, 300))
    try:
        Path("/proc/self/oom_score_adj").write_text("1000")
    except OSError:
        pass
    try:
        payload = json.load(sys.stdin)
        result = run_job(payload)
        print(json.dumps(result, separators=(",", ":")))
    except Exception as exc:  # noqa: BLE001
        err = {"ok": False, "error": f"Worker startup error ({type(exc).__name__}).", "errorCode": "worker_error"}
        print(json.dumps(err))
        sys.exit(1)
