import marimo

__generated_with = "0.26.1"
app = marimo.App(width="medium", app_title="12 · Partition evolution with PyIceberg")


@app.cell(hide_code=True)
def _():
    from datetime import UTC, datetime, timedelta

    import marimo as mo
    import pyarrow as pa
    from notebook.connection import connect
    from notebook.display import plain_table
    from notebook.duckdb_connection import EXAMPLE_PROPERTY
    from pyiceberg.exceptions import NoSuchTableError
    from pyiceberg.transforms import DayTransform, HourTransform

    IDENTIFIER = ("synthetic", "meter_readings")
    EXAMPLE = "12_pyiceberg_partition_evolution"

    def readings(day):
        """One reading per hour from each of three fictional meters."""
        start = datetime(2026, 9, day, tzinfo=UTC)
        rows = [
            {"meter": f"METER-{meter}", "measured_at": start + timedelta(hours=hour), "kwh": meter + hour / 10}
            for hour in range(24)
            for meter in (1, 2, 3)
        ]
        schema = pa.schema(
            [("meter", pa.string()), ("measured_at", pa.timestamp("us", tz="UTC")), ("kwh", pa.float64())]
        )
        return pa.Table.from_pylist(rows, schema=schema)

    def specs(table):
        """Every partition spec the table has had, and the one new files use."""
        names = {field.field_id: field.name for field in table.schema().fields}
        return [
            {
                "spec": spec_id,
                "partitioned by": ", ".join(f"{f.transform}({names[f.source_id]})" for f in spec.fields) or "-",
                "used for new files": "yes" if spec_id == table.spec().spec_id else "",
            }
            for spec_id, spec in sorted(table.specs().items())
        ]

    def files(table):
        """How many data files each spec has in the current snapshot, and what they hold."""
        counts = {}
        for task in table.scan().plan_files():
            files_and_rows = counts.setdefault(task.file.spec_id, [0, 0])
            files_and_rows[0] += 1
            files_and_rows[1] += task.file.record_count
        return [{"spec": spec, "data files": n, "rows": rows} for spec, (n, rows) in sorted(counts.items())]

    def paths(table):
        return {task.file.file_path for task in table.scan().plan_files()}

    return (
        DayTransform,
        EXAMPLE,
        EXAMPLE_PROPERTY,
        HourTransform,
        IDENTIFIER,
        NoSuchTableError,
        connect,
        files,
        mo,
        paths,
        plain_table,
        readings,
        specs,
    )


@app.cell(hide_code=True)
def _(mo):
    mo.md("""
    # Partition evolution
    **Example 12 of 12 · Changing how a table is partitioned with PyIceberg**

    Partitioning keeps rows that belong together in the same files, so a query can
    skip the files it does not need. In many systems the choice is final: another
    partitioning means writing the whole table again.

    Iceberg keeps a list of **partition specs** with the table. Changing the
    partitioning adds a spec to that list, and every data file remembers the spec it
    was written with. Old files stay as they are.

    The readings below are invented. Running the notebook again replaces only the table
    that this example created. It needs write permissions.
    """)


@app.cell(hide_code=True)
def _(mo):
    mo.md("""
    ## 1. Start without partitions
    Three meters report once an hour. The first two days arrive in one write.
    """)


@app.cell
def _(EXAMPLE, EXAMPLE_PROPERTY, IDENTIFIER, NoSuchTableError, connect, readings):
    catalog = connect()
    catalog.create_namespace_if_not_exists(IDENTIFIER[:-1])

    # Replaces only a table that an earlier run of this example created.
    try:
        _owner = catalog.load_table(IDENTIFIER).properties.get(EXAMPLE_PROPERTY)
    except NoSuchTableError:
        pass
    else:
        if _owner != EXAMPLE:
            raise RuntimeError(
                f"{'.'.join(IDENTIFIER)} already exists and this example did not create it, "
                "so it is not replaced. Choose another IDENTIFIER in the first cell."
            )
        catalog.drop_table(IDENTIFIER)

    table = catalog.create_table(
        IDENTIFIER, schema=readings(1).schema, properties={EXAMPLE_PROPERTY: EXAMPLE}
    )
    with table.transaction() as _transaction:
        _transaction.append(readings(1))
        _transaction.append(readings(2))
    created = True
    return created, table


@app.cell
def _(created, files, mo, plain_table, specs, table):
    assert created
    mo.vstack([plain_table(specs(table), label="Partition specs"), plain_table(files(table), label="Data files")])


@app.cell(hide_code=True)
def _(mo):
    mo.md("""
    ## 2. Partition by day
    `update_spec` changes only the metadata. No data file is read or written, so this
    takes as long on a large table as on this one.
    """)


@app.cell
def _(DayTransform, created, paths, readings, table):
    assert created
    first_files = paths(table)
    with table.update_spec() as _update:
        _update.add_field("measured_at", DayTransform(), "measured_day")
    assert paths(table) == first_files  # The same files as before the change.

    table.append(readings(3))
    by_day = True
    return by_day, first_files


@app.cell
def _(by_day, files, mo, plain_table, specs, table):
    assert by_day
    mo.vstack([plain_table(specs(table), label="Partition specs"), plain_table(files(table), label="Data files")])


@app.cell(hide_code=True)
def _(mo):
    mo.md("""
    ## 3. Partition by hour
    Suppose there are far more readings now, and a day has become too much for one
    partition. The change is the same: remove one field, add another. The next day is
    written to 24 files, one for each hour.
    """)


@app.cell
def _(HourTransform, by_day, first_files, paths, readings, table):
    assert by_day
    with table.update_spec() as _update:
        _update.remove_field("measured_day")
        _update.add_field("measured_at", HourTransform(), "measured_hour")
    table.append(readings(4))

    # The files from step 1 are still part of the table, unchanged.
    assert first_files <= paths(table)
    by_hour = True
    return (by_hour,)


@app.cell
def _(by_hour, files, mo, plain_table, specs, table):
    assert by_hour
    mo.vstack([plain_table(specs(table), label="Partition specs"), plain_table(files(table), label="Data files")])


@app.cell(hide_code=True)
def _(mo):
    mo.md("""
    ## 4. Query it as one table
    A query filters on `measured_at` and never names a partition. Iceberg translates
    the filter for each spec, so a query written before the change still works, and
    reads fewer files where the partitioning is finer.
    """)


@app.cell
def _(by_hour, plain_table, table):
    assert by_hour
    morning = [
        {
            "day": f"September {_day}",
            "rows": _scan.to_arrow().num_rows,
            "data files read": len(_tasks),
            "rows in those files": sum(_task.file.record_count for _task in _tasks),
        }
        for _day in (1, 2, 3, 4)
        for _scan in [
            table.scan(
                row_filter=f"measured_at >= '2026-09-0{_day}T06:00:00+00:00' "
                f"and measured_at < '2026-09-0{_day}T08:00:00+00:00'"
            )
        ]
        for _tasks in [list(_scan.plan_files())]
    ]
    plain_table(morning, label="Readings between 06:00 and 08:00 UTC")
    return (morning,)


@app.cell(hide_code=True)
def _(mo):
    mo.md("""
    Every day returns the same six rows. For the first three days a whole day is read to
    find them; for the last day only the two files of those hours. The first two days
    have no partitions, but Iceberg also keeps the lowest and highest value of each
    column per file, which is why it can skip the other day's file.

    To give the old files the new layout as well, rewrite them, for example with the
    `rewrite_data_files` procedure in Spark. Until then the table simply uses all three.
    """)


if __name__ == "__main__":
    app.run()
