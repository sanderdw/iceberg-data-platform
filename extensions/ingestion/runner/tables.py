"""What a run writes, read from dlt's normalized load package before it is loaded.

After normalize, each table of the load is one or more Parquet files with every column the table
has in dlt's schema, also those that got no value in this run (they are all null). That gives a
run's results and a preview the same answer: per table its columns and types, and the two shapes
that point at a wrong definition. A column's values are counted from the Parquet statistics, so
nothing is read into memory but the rows a preview returns.
"""

import pyarrow.parquet as pq

MAX_COLUMNS = 300
MAX_TEXT = 1000


def package_files(pipeline, load_id):
    """Parquet files per table of a normalized load package; dlt's own tables left out."""
    files = {}
    if not load_id:
        return files
    for jobs in pipeline.get_load_package_info(load_id).jobs.values():
        for job in jobs:
            table = job.job_file_info.table_name
            if not table.startswith("_dlt") and job.file_path.endswith(".parquet"):
                files.setdefault(table, []).append(job.file_path)
    return files


def filled(paths):
    """The columns that have at least one value in these files."""
    found = set()
    for path in paths:
        file = pq.ParquetFile(path)
        meta = file.metadata
        unknown = set()
        for g in range(meta.num_row_groups):
            group = meta.row_group(g)
            for c in range(group.num_columns):
                column = group.column(c)
                name = column.path_in_schema.split(".")[0]
                stats = column.statistics
                if stats is None or not stats.has_null_count:
                    unknown.add(name)
                elif group.num_rows - stats.null_count > 0:
                    found.add(name)
        for name in unknown - found:
            if file.read(columns=[name]).column(name).null_count < meta.num_rows:
                found.add(name)
    return found


def keys(columns):
    return {name for name, column in columns.items()
            if column.get("primary_key") or column.get("merge_key") or column.get("incremental")}


def warnings(table, columns, rows, values):
    """The shapes that signal a wrong definition, for a table that received rows."""
    if not rows:
        return []
    found = []
    data = [name for name in columns if not name.startswith("_dlt_")]
    got = [name for name in data if name in values]
    key = keys(columns)
    if all(name in key for name in got):
        listed = ", ".join(got) or "none"
        found.append({"code": "only_keys", "columns": got, "message": (
            f"{table} received values only in keys and dlt's own columns (data columns with values: {listed}). The "
            "values went elsewhere, probably to child tables of nested lists, or data_selector picked a list of "
            "keys. Preview the ingestion and check data_selector.")})
    elif got == ["value"]:
        found.append({"code": "list_of_values", "columns": ["value"], "message": (
            f"Each row of {table} is one plain value from a list. When the response holds parallel lists, one per "
            "field (such as {\"time\": [...], \"temperature\": [...]}), set lists_to_rows on the endpoint and point "
            "data_selector at the object of lists: each index then becomes one row.")})
    empty = [name for name in data if name not in values]
    if empty:
        found.append({"code": "empty_columns", "columns": empty, "message": (
            f"{', '.join(empty)} received no values in this run: left from an earlier definition, or fields the "
            "source did not send.")})
    return found


def plain(value):
    if isinstance(value, str) and len(value) > MAX_TEXT:
        return value[:MAX_TEXT] + "…"
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


def sample(paths, limit):
    rows = []
    for path in paths:
        for batch in pq.ParquetFile(path).iter_batches(batch_size=limit):
            rows.extend(plain(row) for row in batch.to_pylist()[: limit - len(rows)])
            if len(rows) >= limit:
                return rows
    return rows


def describe(pipeline, load_id, counts, job, limit=0):
    """Per table of the load: its catalog address, rows, columns, warnings and, with a limit, its first rows."""
    schema = pipeline.default_schema
    files = package_files(pipeline, load_id)
    described = {}
    for table, rows in counts.items():
        if table.startswith("_dlt"):
            continue
        columns = {name: column for name, column in schema.get_table_columns(table).items()
                   if column.get("data_type")} if table in schema.tables else {}
        paths = files.get(table, [])
        entry = {"database": job["warehouse"], "namespace": job["namespace"], "table": table, "rows": rows,
                 "columns": [{"name": name, "type": column["data_type"]}
                             for name, column in list(columns.items())[:MAX_COLUMNS]],
                 "warnings": warnings(table, columns, rows, filled(paths)) if paths else []}
        if limit:
            entry["sample"] = sample(paths, limit)
        described[table] = entry
    return described
