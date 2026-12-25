"""Public catalog metadata projections. Provider config and credentials stay server-side.

The user portal shows them to signed-in users; the Bridge publishes listings with them.
"""

import json
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit

SENSITIVE = re.compile(
    r"secret|token|credential|password|access.key|private.key|authorization", re.IGNORECASE
)
PRODUCER = "iceberg-data-platform."
QUALITY = {"pass", "warn", "fail"}


def utc_time(value):
    """An RFC 3339 UTC time with milliseconds, such as `2026-11-24T09:15:02.123Z`, or None.

    Takes epoch milliseconds, as Polaris and Iceberg metadata store them, or ISO-8601 text, as
    producers write it. A time without a zone is UTC; text that is not a time is None.
    """
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        if isinstance(value, int | float):
            moment = datetime.fromtimestamp(value / 1000, UTC)
        else:
            moment = datetime.fromisoformat(str(value).strip())
            moment = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
    except (ValueError, OverflowError, OSError):
        return None
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def text_or_none(value, limit=2000):
    """Absent is None, not an empty string."""
    return str(value)[:limit] if value not in (None, "") else None


def properties(values):
    return {str(k): str(v) for k, v in values.items() if not SENSITIVE.search(str(k))}


def lineage(values):
    """The lineage conventions of a table's properties: its input tables and the source system it was loaded from.

    Anyone with write access sets these, so inputs are validated and capped at 50, and the source
    system keeps only its two short strings.
    """
    inputs = []
    try:
        raw = json.loads(values.get(PRODUCER + "lineage.inputs") or "[]")
    except ValueError:
        raw = []
    for item in raw if isinstance(raw, list) else []:
        if (isinstance(item, dict) and isinstance(item.get("database"), str) and isinstance(item.get("name"), str)
                and isinstance(item.get("namespace"), list) and all(isinstance(p, str) for p in item["namespace"])):
            inputs.append({"database": item["database"][:256], "namespace": [p[:256] for p in item["namespace"][:20]],
                           "name": item["name"][:256]})
        if len(inputs) == 50:
            break
    return {"inputs": inputs, "inputsTruncated": values.get(PRODUCER + "lineage.inputs-truncated") == "true",
            "sourceSystem": source_system(values.get(PRODUCER + "lineage.source"))}


def source_system(value):
    """`{"type": …, "name": …}` from the `lineage.source` property, or None when it is absent or not that shape."""
    try:
        found = json.loads(value) if isinstance(value, str) and len(value) <= 1000 else None
    except ValueError:
        return None
    if not isinstance(found, dict):
        return None
    kind, name = found.get("type"), found.get("name")
    if not (isinstance(kind, str) and isinstance(name, str) and kind.strip() and name.strip()):
        return None
    return {"type": kind.strip()[:64], "name": name.strip()[:128]}


def producer(values, extensions):
    """The Bridge table-property conventions (contracts/bridge/v1/table-properties.md), made safe to show.

    Anyone with write access sets these, so every value is capped and typed, lineage entries are
    validated, and a link is kept only when its origin is a registered extension.
    """
    name = str(values.get(PRODUCER + "producer", "")).strip()
    if not name:
        return None

    def text(key, limit=200):
        value = values.get(PRODUCER + key)
        return str(value)[:limit] if value not in (None, "") else None

    link, extension = text("producer.url", 2000), None
    if link:
        parsed = urlsplit(link)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        extension = next((id for id, url in extensions.items() if url == origin), None)
        if parsed.scheme not in ("http", "https") or not extension:
            link = None
    status = text("quality.status", 10)
    return {
        "name": name[:40], "version": text("producer.version", 80), "extension": extension, "url": link,
        "runId": text("producer.run-id", 80), "runAt": text("producer.run-at", 40),
        "revision": text("producer.source-revision", 80), "node": text("producer.node", 300),
        **lineage(values),
        "quality": {"status": status, "summary": text("quality.summary"), "checkedAt": text("quality.checked-at", 40)}
        if status in QUALITY else None,
    }


def row_count(snapshot):
    """How many rows a table has now, from its current snapshot's summary; 0 without a snapshot.

    `total-records` counts every row in the data files, also those a position delete or deletion
    vector removed (a dbt replace writes those), so they are subtracted. The rows an equality delete
    removes are only known by reading the table: then, or without `total-records`, it is None.
    """
    if snapshot is None:
        return 0
    summary = snapshot.get("summary") or {}

    def number(key):
        value = str(summary.get(key, "0"))
        return int(value) if value.isdigit() else None

    total, position, equality = number("total-records"), number("total-position-deletes"), number("total-equality-deletes")
    if "total-records" not in summary or None in (total, position, equality) or equality:
        return None
    return max(total - position, 0)


def identifier(value):
    return str(value) if value is not None else None


def columns(schema):
    result = []

    def visit(fields, prefix=""):
        for field in fields:
            name = prefix + field["name"]
            kind = field["type"]
            result.append(
                {
                    "id": field["id"],
                    "name": name,
                    "type": kind if isinstance(kind, str) else kind["type"],
                    "required": field.get("required", False),
                    "doc": field.get("doc", ""),
                }
            )
            if isinstance(kind, dict):
                if kind["type"] == "struct":
                    visit(kind["fields"], name + ".")
                elif kind["type"] == "list":
                    visit(
                        [
                            {
                                "name": "element",
                                "id": kind["element-id"],
                                "type": kind["element"],
                                "required": kind.get("element-required", False),
                            }
                        ],
                        name + ".",
                    )
                elif kind["type"] == "map":
                    visit(
                        [
                            {
                                "name": part,
                                "id": kind[f"{part}-id"],
                                "type": kind[part],
                                "required": part == "key" or kind.get("value-required", False),
                            }
                            for part in ("key", "value")
                        ],
                        name + ".",
                    )

    visit(schema.get("fields", []))
    return result


def object_details(kind, loaded, extensions=None):
    metadata = loaded["metadata"]
    schemas = metadata.get("schemas", [])
    versions = metadata.get("versions", [])
    version = next((v for v in versions if v["version-id"] == metadata.get("current-version-id")), {})
    schema_id = metadata.get("current-schema-id") if kind == "table" else version.get("schema-id")
    schema = next((s for s in schemas if s["schema-id"] == schema_id), {})
    result = {
        "kind": kind,
        "uuid": metadata.get(f"{kind}-uuid"),
        "location": metadata.get("location"),
        "formatVersion": metadata.get("format-version"),
        "schemaId": schema_id,
        "columns": columns(schema),
        "properties": properties(metadata.get("properties", {})),
        "comment": str(metadata.get("properties", {}).get("comment", ""))[:2000],
        "producer": producer(metadata.get("properties", {}), extensions or {}),
    }
    if kind == "view":
        result.update(
            {
                "currentVersionId": metadata.get("current-version-id"),
                "versions": [
                    {
                        "id": v["version-id"],
                        "timestamp": v.get("timestamp-ms"),
                        "schemaId": v.get("schema-id"),
                        "defaultNamespace": v.get("default-namespace", []),
                        "defaultCatalog": v.get("default-catalog"),
                        "representations": [
                            {"dialect": r.get("dialect"), "sql": r.get("sql", "")}
                            for r in v.get("representations", [])
                            if r.get("type") == "sql"
                        ],
                    }
                    for v in reversed(versions)
                ],
            }
        )
        return result
    current = next((s for s in metadata.get("snapshots", [])
                    if s["snapshot-id"] == metadata.get("current-snapshot-id")), None)
    result.update(
        {
            "rowCount": row_count(current),
            "updatedAt": metadata.get("last-updated-ms"),
            "currentSnapshotId": identifier(metadata.get("current-snapshot-id"))
            if metadata.get("current-snapshot-id") != -1
            else None,
            "snapshots": [
                {
                    "id": str(s["snapshot-id"]),
                    "parentId": identifier(s.get("parent-snapshot-id")),
                    "timestamp": s.get("timestamp-ms"),
                    "schemaId": s.get("schema-id"),
                    "summary": {
                        k: str(v)
                        for k, v in s.get("summary", {}).items()
                        if k == "operation" or k.startswith(("total-", "added-", "deleted-", "removed-"))
                    },
                }
                for s in reversed(metadata.get("snapshots", []))
            ],
            "history": [
                {"snapshotId": str(h["snapshot-id"]), "timestamp": h["timestamp-ms"]}
                for h in reversed(metadata.get("snapshot-log", []))
            ],
            "refs": [
                {
                    "name": name,
                    "snapshotId": str(ref["snapshot-id"]),
                    "type": ref["type"],
                    "minSnapshotsToKeep": ref.get("min-snapshots-to-keep"),
                    "maxSnapshotAgeMs": ref.get("max-snapshot-age-ms"),
                    "maxRefAgeMs": ref.get("max-ref-age-ms"),
                }
                for name, ref in metadata.get("refs", {}).items()
            ],
            "partitionSpecs": metadata.get("partition-specs", []),
            "defaultSpecId": metadata.get("default-spec-id"),
            "sortOrders": metadata.get("sort-orders", []),
            "defaultSortOrderId": metadata.get("default-sort-order-id"),
        }
    )
    return result


HISTORY_PAGE = 100
HISTORY_KEYS = {"snapshots": ("id",), "history": ("timestamp", "snapshotId")}


def history_cursor(what, entry):
    return "-".join(str(entry[key]) for key in HISTORY_KEYS[what])


def history_page(details, what, before=None, limit=HISTORY_PAGE):
    """Up to `limit` entries of `snapshots` or `history` from new to old, after the entry `before` names.

    The place is an entry, not an offset, so a commit between two pages neither repeats nor skips one.
    Returns None when that entry is gone: it expired, or another table took the name.
    """
    entries, start = details[what], 0
    if before is not None:
        start = next((i for i, e in enumerate(entries, 1) if history_cursor(what, e) == before), None)
        if start is None:
            return None
    items = entries[start:start + limit]
    more = start + limit < len(entries)
    return {"items": items, "total": len(entries), "next": history_cursor(what, items[-1]) if more else None}


def without_older_history(details):
    """A table's details with the first page of its snapshots and history, and its current snapshot."""
    pages = {what: history_page(details, what) for what in HISTORY_KEYS}
    current = next((s for s in details["snapshots"] if s["id"] == details["currentSnapshotId"]), None)
    return {**details, "currentSnapshot": current, **{what: page["items"] for what, page in pages.items()},
            "older": {what: {"total": page["total"], "next": page["next"]} for what, page in pages.items()}}


def dicts(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def text(value):
    """Ossie documents are user-written: show only scalars and JSON for anything nested."""
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def expressions(item):
    """An Ossie expression as rows: the portable `sql` as OSSIE_SQL_2026, then each dialect."""
    found = item.get("expression")
    if not isinstance(found, dict):
        return []
    rows = [{"dialect": "OSSIE_SQL_2026", "expression": text(found["sql"])}] if found.get("sql") else []
    return rows + [{"dialect": text(e.get("dialect")), "expression": text(e.get("expression"))}
                   for e in dicts(found.get("dialects"))]


TIME_DATATYPES = ("Date", "Time", "DateTime", "DateTimeTz")


def dimension(field):
    """Ossie marks a dimension with an object, `{"is_time": bool}`.
    Without `is_time`, a temporal `datatype` makes it a time dimension, as the specification says.

    Returns (is a dimension, is a time dimension).
    """
    value = field.get("dimension")
    if isinstance(value, dict):
        is_time = value.get("is_time")
        return True, is_time if isinstance(is_time, bool) else field.get("datatype") in TIME_DATATYPES
    return False, False


def synonyms(item):
    """Ossie's synonyms of one field or metric, from its own `ai_context`."""
    context = item.get("ai_context")
    found = context.get("synonyms") if isinstance(context, dict) else None
    return [text(s) for s in found if isinstance(s, str)] if isinstance(found, list) else []


def ossie_model(payload):
    """The model of a stored Apache Ossie 0.3.0.dev0 document, which holds one model at its root."""
    return payload if isinstance(payload, dict) and ("datasets" in payload or "metrics" in payload) else None


def dataset_target(source):
    """The Iceberg table a dataset reads: its `source` is `<namespace>….<table>` in the model's catalog.

    Polaris resolves every source this way when it stores a model; None when the source is not one.
    """
    parts = text(source).split(".")
    return {"namespace": parts[:-1], "name": parts[-1]} if len(parts) >= 2 and all(parts) else None


def context_rows(value, skip=()):
    """AI context as label/value rows: Ossie uses an object such as {instructions, synonyms}.

    `skip` leaves out keys shown elsewhere, such as the synonyms of a field or metric.
    """
    if value in (None, "", [], {}):
        return []
    if not isinstance(value, dict):
        value = {"context": value}
    return [
        {"label": text(key).replace("_", " ").capitalize(),
         "value": ", ".join(text(v) for v in item) if isinstance(item, list) else text(item)}
        for key, item in value.items() if key not in skip and item not in (None, "", [], {})
    ]


def metric_details(m):
    return {
        "name": text(m.get("name")),
        "description": text(m.get("description")),
        "datatype": text(m.get("datatype")),
        "synonyms": synonyms(m),
        "aiContext": context_rows(m.get("ai_context"), skip=("synonyms",)),
        "expressions": expressions(m),
    }


def key_list(value):
    return [text(k) for k in value] if isinstance(value, list) else []


def model_details(model, name, namespace):
    return {
        "name": text(model.get("name")) or name,
        "description": text(model.get("description")),
        "aiContext": context_rows(model.get("ai_context")),
        "datasets": [
            {
                "name": text(d.get("name")),
                "description": text(d.get("description")),
                "source": text(d.get("source")),
                "table": dataset_target(d.get("source")),
                "primaryKey": key_list(d.get("primary_key")),
                "uniqueKeys": [key_list(k) for k in d["unique_keys"] if isinstance(k, list)]
                if isinstance(d.get("unique_keys"), list) else [],
                "aiContext": context_rows(d.get("ai_context")),
                "fields": [
                    {
                        "name": text(f.get("name")),
                        "label": text(f.get("label")),
                        "description": text(f.get("description")),
                        "datatype": text(f.get("datatype")),
                        "dimension": dimension(f)[0],
                        "timeDimension": dimension(f)[1],
                        "synonyms": synonyms(f),
                        "aiContext": context_rows(f.get("ai_context"), skip=("synonyms",)),
                        "expressions": expressions(f),
                    }
                    for f in dicts(d.get("fields"))
                ],
                # Dataset-scoped metrics; queries name them DATASET.metric.
                "metrics": [metric_details(m) for m in dicts(d.get("metrics"))],
            }
            for d in dicts(model.get("datasets"))
        ],
        "relationships": [
            {
                "name": text(r.get("name")),
                "from": text(r.get("from")),
                "to": text(r.get("to")),
                "fromColumns": key_list(r.get("from_columns")),
                "toColumns": key_list(r.get("to_columns")),
            }
            for r in dicts(model.get("relationships"))
        ],
        "metrics": [metric_details(m) for m in dicts(model.get("metrics"))],
    }


def semantic_model_details(name, namespace, loaded):
    document = loaded.get("document") or {}
    raw = document.get("semantic_model")
    payload = raw
    if isinstance(raw, str):
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = None
    model = ossie_model(payload)
    return {
        "kind": "semantic-model",
        "name": name,
        "namespace": list(namespace),
        "specVersion": text(document.get("version")),
        "entityVersion": text(loaded.get("entity-version")),
        # None when the stored text is not an Ossie document the portal can read.
        "model": model_details(model, name, namespace) if model is not None else None,
        # The stored text, pretty-printed when it is JSON, so users can copy exactly what Polaris holds.
        "definition": json.dumps(payload, indent=2, ensure_ascii=False) if payload is not None else text(raw),
    }


# Listings: what the Bridge publishes about a listed share to a data catalog. Definitions only:
# no view SQL, locations, snapshots, refs or other properties.


def column_tree(fields):
    """Iceberg fields as nested columns; struct, list and map types carry their parts as children."""
    result = []
    for field in fields:
        kind = field["type"]
        children = []
        if isinstance(kind, dict):
            if kind["type"] == "struct":
                children = column_tree(kind["fields"])
            elif kind["type"] == "list":
                children = column_tree([{"name": "element", "id": kind["element-id"], "type": kind["element"],
                                         "required": kind.get("element-required", False)}])
            elif kind["type"] == "map":
                children = column_tree([
                    {"name": part, "id": kind[f"{part}-id"], "type": kind[part],
                     "required": part == "key" or kind.get("value-required", False)}
                    for part in ("key", "value")
                ])
        result.append({
            "id": field["id"], "name": field["name"],
            "type": kind if isinstance(kind, str) else type_name(kind),
            "required": field.get("required", False), "doc": text_or_none(field.get("doc")),
            "children": children,
        })
    return result


def type_name(kind):
    """An Iceberg type as text, such as `list<string>` or `struct<id: long>`."""
    if isinstance(kind, str):
        return kind
    if kind["type"] == "list":
        return f"list<{type_name(kind['element'])}>"
    if kind["type"] == "map":
        return f"map<{type_name(kind['key'])}, {type_name(kind['value'])}>"
    if kind["type"] == "struct":
        return "struct<" + ", ".join(f"{f['name']}: {type_name(f['type'])}" for f in kind["fields"]) + ">"
    return str(kind["type"])


def listed_producer(values, extensions, database, listed):
    """The producer conventions, with lineage limited to objects listed in the same share."""
    found = producer(values, extensions)
    if found:
        found["inputs"] = [i for i in found["inputs"]
                           if i["database"] == database and (tuple(i["namespace"]), i["name"]) in listed]
        found["runAt"] = utc_time(found["runAt"])
        if found["quality"]:
            found["quality"]["checkedAt"] = utc_time(found["quality"]["checkedAt"])
    return found


def listed_table(namespace, name, loaded, *, database, listed, extensions=None):
    metadata = loaded["metadata"]
    schema = next((s for s in metadata.get("schemas", []) if s["schema-id"] == metadata.get("current-schema-id")), {})
    by_id = {f["id"]: f["name"] for f in schema.get("fields", [])}
    spec = next((s for s in metadata.get("partition-specs", []) if s.get("spec-id") == metadata.get("default-spec-id")),
                {})
    snapshot = next((s for s in metadata.get("snapshots", [])
                     if s["snapshot-id"] == metadata.get("current-snapshot-id")), None)
    values = metadata.get("properties", {})
    return {
        "kind": "table", "namespace": list(namespace), "name": name, "uuid": metadata.get("table-uuid"),
        "comment": text_or_none(values.get("comment")),
        "columns": column_tree(schema.get("fields", [])),
        "partitionFields": [
            {"name": f["name"], "sourceColumn": by_id.get(f.get("source-id")), "transform": f["transform"]}
            for f in spec.get("fields", [])
        ],
        "rowCount": row_count(snapshot),
        "updatedAt": utc_time(metadata.get("last-updated-ms")),
        "producer": listed_producer(values, extensions or {}, database, listed),
    }


def listed_view(namespace, name, loaded):
    metadata = loaded["metadata"]
    version = next((v for v in metadata.get("versions", [])
                    if v["version-id"] == metadata.get("current-version-id")), {})
    schema = next((s for s in metadata.get("schemas", []) if s["schema-id"] == version.get("schema-id")), {})
    return {
        "kind": "view", "namespace": list(namespace), "name": name, "uuid": metadata.get("view-uuid"),
        "comment": text_or_none(metadata.get("properties", {}).get("comment")),
        "columns": column_tree(schema.get("fields", [])),
        "updatedAt": utc_time(version.get("timestamp-ms")),
    }


def listed_semantic_model(namespace, name, loaded):
    details = semantic_model_details(name, namespace, loaded)
    # The normalized models only: the stored text may hold anything its writer added.
    return {"kind": "semantic-model", "namespace": list(namespace), "name": name,
            "specVersion": details["specVersion"], "entityVersion": details["entityVersion"],
            "model": details["model"]}
