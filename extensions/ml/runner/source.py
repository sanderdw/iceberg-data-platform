"""Read the table or view a run works on, as Arrow, within a row limit.

Tables are read with PyIceberg at one snapshot, recorded so the result can be reproduced. A table
larger than the limit is sampled while it is read, batch by batch, with a fixed seed: every row has
the same chance, so each class keeps its share. Views are read with DuckDB, which runs a view's
`duckdb` SQL; DuckDB gets storage credentials per table the view reads, on the internal endpoint
(DECISIONS.md, spike 7).
"""

import json
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import numpy as np
import pyarrow as pa

ENDPOINT = "iceberg-platform.storage-endpoint"
SEED = 20261128
MAX_VIEW_DEPTH = 3


class SourceError(Exception):
    """A source the run cannot read; `code` is stable and the message is for a person."""

    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


@dataclass
class Source:
    data: pa.Table
    kind: str  # table or view
    rows: int  # rows in the source
    snapshot: str | None  # table snapshot id, or the view's version
    description: str = ""
    docs: dict = field(default_factory=dict)  # column -> Iceberg field doc
    types: dict = field(default_factory=dict)  # column -> Iceberg type, as text
    inputs: list = field(default_factory=list)  # the tables a view reads: [namespace..., name]

    @property
    def sampled(self):
        return self.data.num_rows < self.rows


def catalogs(job, token):
    """A function from a database id (an Iceberg warehouse) to its catalog, opened once each."""
    from pyiceberg.catalog import load_catalog

    from runner import iceberg_io  # noqa: F401 - binds tables to their renewing FileIO

    os.environ["ICEBERG_S3_ENDPOINT"] = job["storageEndpoint"]
    opened = {}

    def catalog(warehouse):
        if warehouse not in opened:
            opened[warehouse] = load_catalog(f"ml-{warehouse}", **{
                "type": "rest", "uri": job["catalogUri"], "warehouse": warehouse, "token": token,
                "header.X-Iceberg-Access-Delegation": "vended-credentials",
                "py-io-impl": "runner.iceberg_io.InternalS3FileIO", ENDPOINT: job["storageEndpoint"]})
        return opened[warehouse]

    return catalog


def total_rows(snapshot):
    """The snapshot's live rows from its summary, or None when the summary can't tell.

    `total-records` counts every row in the data files, also the ones a position delete or deletion
    vector removed (a dbt replace, for one, writes those); an equality delete's rows are only known
    by reading the table."""
    if snapshot is None:
        return 0
    summary = (snapshot.summary.additional_properties if snapshot.summary else {})
    value = summary.get("total-records")
    if value is None or int(summary.get("total-equality-deletes", 0)):
        return None
    return int(value) - int(summary.get("total-position-deletes", 0))


def sample_batches(batches, keep, total, seed=SEED):
    """At most `keep` rows of `total`, each with the same chance, read batch by batch."""
    rng = np.random.default_rng(seed)
    if total <= keep:
        return pa.Table.from_batches(list(batches)) if batches else None
    share = min(1.0, keep * 1.02 / total)
    parts = []
    for batch in batches:
        mask = rng.random(batch.num_rows) < share
        if mask.any():
            parts.append(batch.filter(pa.array(mask)))
    table = pa.Table.from_batches(parts) if parts else None
    if table is not None and table.num_rows > keep:
        chosen = np.sort(rng.choice(table.num_rows, keep, replace=False))
        table = table.take(pa.array(chosen))
    return table


def read_snapshot(table, snapshot, selected, keep):
    scan = table.scan(snapshot_id=snapshot.snapshot_id, selected_fields=selected)
    rows = total_rows(snapshot)
    if rows is None:
        rows = scan.count()
    if rows <= keep:
        data = scan.to_arrow()
        return data, data.num_rows
    reader = scan.to_arrow_batch_reader()
    data = sample_batches(reader, keep, rows)
    return data if data is not None else reader.schema.empty_table(), rows


def read_table(catalog, identifier, keep, columns=None):
    table = catalog.load_table(identifier)
    snapshot = table.current_snapshot()
    schema = table.schema()
    selected = tuple(columns) if columns else ("*",)
    if snapshot is None:
        data = schema.as_arrow().empty_table()
        rows = 0
    else:
        try:
            data, rows = read_snapshot(table, snapshot, selected, keep)
        except (ValueError, NotImplementedError) as exc:
            if "does not yet support equality deletes" not in str(exc):
                raise
            raise SourceError("The table reader cannot apply equality deletes. Rewrite the affected data files "
                              "before reading this table.", "equality_deletes_unsupported") from None
    return Source(
        data=data, kind="table", rows=rows, snapshot=str(snapshot.snapshot_id) if snapshot else None,
        description=table.properties.get("comment", ""),
        docs={f.name: f.doc for f in schema.fields if f.doc}, types={f.name: str(f.field_type) for f in schema.fields})


def quoted(value):
    return "'" + str(value).replace("'", "''") + "'"


def ident(*parts):
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts)


def view_tables(connection, sql):
    """The (schema, name) pairs a view's SQL reads, from DuckDB's own parser."""
    tree = json.loads(connection.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()[0])
    if tree.get("error"):
        raise SourceError("DuckDB cannot read this view's SQL.", "view_sql")
    found = set()

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "BASE_TABLE" and node.get("table_name"):
                found.add((node.get("schema_name") or "", node["table_name"]))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(tree)
    return found


def storage_secret(connection, name, properties, location, endpoint):
    s3 = urlsplit(endpoint)
    connection.execute(f"""
        CREATE OR REPLACE SECRET {ident(name)} (
            TYPE s3, KEY_ID {quoted(properties["s3.access-key-id"])},
            SECRET {quoted(properties["s3.secret-access-key"])},
            SESSION_TOKEN {quoted(properties.get("s3.session-token", ""))},
            REGION {quoted(properties.get("s3.region", "us-east-1"))}, ENDPOINT {quoted(s3.netloc)},
            URL_STYLE 'path', USE_SSL {str(s3.scheme == "https").lower()}, SCOPE {quoted(location)})""")


def view_definition(catalog, identifier):
    """The view's DuckDB SQL, default namespace, version and description, from the catalog."""
    from pyiceberg.exceptions import NoSuchViewError

    try:
        view = catalog.load_view(identifier)
    except NoSuchViewError:
        raise SourceError("No such table or view.", "unknown_source") from None
    version = view.current_version()
    dialects = {r.dialect.lower(): r.sql for r in version.representations if r.type == "sql"}
    if "duckdb" not in dialects:
        raise SourceError(f"The view has SQL for {', '.join(sorted(dialects)) or 'no engine'} only; the runner reads "
                          "views with DuckDB, so it needs a duckdb representation. Train on its tables, or create "
                          "the view with DuckDB.", "view_dialect")
    return (dialects["duckdb"], list(version.default_namespace or identifier[:-1]), str(version.version_id),
            view.properties.get("comment", ""))


def read_view(catalog, job, token, identifier, keep):
    import duckdb

    settings = {"threads": 2, "memory_limit": os.environ.get("ML_DUCKDB_MEMORY", "1GB")}
    if directory := os.environ.get("DUCKDB_EXTENSION_DIRECTORY"):
        settings["extension_directory"] = directory
        settings["autoinstall_known_extensions"] = False
    connection = duckdb.connect(config=settings)
    try:
        connection.execute("LOAD httpfs; LOAD iceberg; SET TimeZone = 'UTC'")
        connection.execute(f"CREATE SECRET polaris (TYPE iceberg, TOKEN {quoted(token)})")
        connection.execute(f"ATTACH {quoted(job['source']['database'])} AS lakehouse (TYPE iceberg, "
                           f"URI {quoted(job['catalogUri'])}, SECRET polaris, ACCESS_DELEGATION_MODE 'none', "
                           "SUPPORT_NESTED_NAMESPACES true, READ_ONLY)")
        sql, default, version, description = view_definition(catalog, identifier)
        inputs, seen, pending = [], set(), [(sql, default, 0)]
        while pending:
            text, namespace, depth = pending.pop()
            for schema, name in view_tables(connection, text):
                parts = tuple(schema.split(".")) if schema else tuple(namespace)
                if (parts, name) in seen:
                    continue
                seen.add((parts, name))
                try:
                    table = catalog.load_table((*parts, name))
                except Exception:  # noqa: BLE001 - not a table: a view on a view
                    if depth + 1 >= MAX_VIEW_DEPTH:
                        raise SourceError("The view reads views more than 3 levels deep.", "view_depth") from None
                    nested, nested_default, _, _ = view_definition(catalog, (*parts, name))
                    pending.append((nested, nested_default, depth + 1))
                    continue
                storage_secret(connection, f"t{len(inputs)}", table.io.properties,
                               table.metadata.location.rstrip("/") + "/", job["storageEndpoint"])
                inputs.append([*parts, name])
        source = "lakehouse." + ident(".".join(identifier[:-1]), identifier[-1])
        rows = connection.execute(f"SELECT count(*) FROM {source}").fetchone()[0]
        sample = f" USING SAMPLE reservoir({int(keep)} ROWS) REPEATABLE ({SEED})" if rows > keep else ""
        data = connection.execute(f"SELECT * FROM {source}{sample}").fetch_arrow_table()
    except duckdb.Error as exc:
        # DuckDB's messages can hold generated SQL with credentials: only the type goes out.
        raise SourceError(f"DuckDB could not read the view ({type(exc).__name__}).", "view_failed") from None
    finally:
        connection.close()
    return Source(data=data, kind="view", rows=rows, snapshot=version, description=description, inputs=inputs,
                  types={f.name: str(f.type) for f in data.schema})


def read(catalog, job, token, keep, columns=None, source=None):
    """The run's source (or `source`): a table, else a view. `columns` limits what is read, for tables."""
    from pyiceberg.exceptions import NoSuchTableError

    source = source or job["source"]
    identifier = (*source["namespace"], source["table"])
    if not re.fullmatch(r"[A-Za-z0-9_\-]{1,128}", source["table"]):
        raise SourceError("Invalid table name.", "unknown_source")
    try:
        return read_table(catalog, identifier, keep, columns)
    except NoSuchTableError:
        return read_view(catalog, {**job, "source": source}, token, identifier, keep)
