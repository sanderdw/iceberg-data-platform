"""The shipped examples and the physical invariants of their synthetic data."""

import pytest

from notebooks_portal.notebook_files import EXAMPLES


def test_the_examples_run_against_the_lakehouse_and_need_no_input():
    def read(name):
        return (EXAMPLES / name).read_text()

    assert "mo.sql(" in read("02_duckdb_visualization.py") and "app = marimo.App" in read("02_duckdb_visualization.py")
    assert "engine=lakehouse" in read("03_duckdb_iceberg.py")
    for name in ("04_duckdb_iceberg_v3_write.py", "05_duckdb_iceberg_v3_read.py"):
        source = read(name)
        assert "engine=lakehouse" in source
        # These examples run from top to bottom without input.
        assert "mo.ui." not in source and "mo.stop(" not in source
    assert "'format-version' = 3" in read("04_duckdb_iceberg_v3_write.py")
    explained = read("11_duckdb_iceberg_explained.py")
    # Replaces only its own table on a rerun, and runs from top to bottom without input.
    assert "drop_example_table(" in explained and "EXAMPLE_PROPERTY" in explained
    assert "mo.ui." not in explained and "mo.stop(" not in explained
    evolution = read("12_pyiceberg_partition_evolution.py")
    assert "mo.ui." not in evolution and "mo.stop(" not in evolution


def test_sensor_events_are_reproducible_and_need_iceberg_v3_types():
    pytest.importorskip("pyarrow", reason="Run with --all-groups for notebook data tests")
    import json

    from notebook.synthetic import generate_sensor_events

    data = generate_sensor_events()
    assert data.num_rows == 12 * 40 == 480
    assert data.equals(generate_sensor_events())
    assert str(data.schema.field("measured_at").type) == "timestamp[ns]"
    rows = data.to_pylist()
    assert [r["event_id"] for r in rows] == list(range(1, 481))
    assert all(r["synthetic"] and r["site"].startswith("Example") for r in rows)
    assert all(r["location_wkt"].startswith("POINT (") for r in rows)
    # Free-form payloads: several shapes, one of them nested.
    shapes = {tuple(sorted(json.loads(r["payload"]))) for r in rows}
    assert len(shapes) == 4 and ("code", "details", "kind") in shapes
    # Nanoseconds identify events that microseconds would merge.
    nanoseconds = {(r["device_id"], r["measured_at"].value) for r in rows}
    microseconds = {(r["device_id"], r["measured_at"].value // 1_000) for r in rows}
    assert len(microseconds) < len(nanoseconds) == len(rows)
    # Sizes too small for a microsecond collision are still valid.
    assert generate_sensor_events(devices=1, events=1).num_rows == 1
    assert generate_sensor_events(devices=0).num_rows == 0


def test_energy_data_is_reproducible_and_balanced():
    pytest.importorskip("pyarrow", reason="Run with --all-groups for notebook data tests")
    from notebook.synthetic import generate_energy_data

    data = generate_energy_data()
    assert data.num_rows == 40 * 7 * 96 == 26880
    assert data.equals(generate_energy_data())
    assert str(data.schema.field("timestamp_utc").type) == "timestamp[us, tz=UTC]"
    rows = data.to_pylist()
    assert len({(r["home_id"], r["timestamp_utc"]) for r in rows}) == len(rows)
    assert len({r["street"] for r in rows}) == 4
    assert all(r["synthetic"] and r["postal_code"] == "0000 ZZ" for r in rows)
    assert all(
        abs(r["consumption_kwh"] - r["generation_kwh"] - r["grid_draw_kwh"] + r["grid_export_kwh"]) < 1e-8
        for r in rows
    )
    assert all(r["grid_draw_kwh"] >= 0 and r["grid_export_kwh"] >= 0 for r in rows)


@pytest.mark.slow
def test_duckdb_notebook_executes_sql_with_plain_street_setting(monkeypatch):
    pytest.importorskip("marimo")
    pytest.importorskip("pyarrow")
    pytest.importorskip("sqlglot")
    import importlib.util
    from pathlib import Path

    from notebook.synthetic import generate_energy_data

    monkeypatch.setenv("ICEBERG_DATABASE", "test_database")
    path = Path(__file__).parents[1] / "runner/notebook/examples/02_duckdb_visualization.py"
    spec = importlib.util.spec_from_file_location("energy_analysis", path)
    notebook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(notebook)
    frame = generate_energy_data().to_pandas()
    frame = frame.assign(
        local_timestamp=frame["timestamp_utc"].dt.tz_convert("Europe/Amsterdam").dt.tz_localize(None)
    )
    for choice in ("All streets", "Example Solar Street"):
        _, definitions = notebook.app.run(
            defs={"energy_frame": frame, "STREET": choice}
        )
        hourly = definitions["hourly_energy"]
        streets = definitions["street_totals"]
        expected = frame if choice == "All streets" else frame.loc[frame["street"] == choice]
        assert len(hourly) == 7 * 24
        assert len(streets) == 4
        assert streets["homes"].sum() == 40
        assert hourly["consumption_kwh"].sum() == pytest.approx(expected["consumption_kwh"].sum())
        assert hourly["generation_kwh"].sum() == pytest.approx(expected["generation_kwh"].sum())


@pytest.mark.slow
def test_plain_writer_runs_without_a_button_and_skips_existing_rows(monkeypatch):
    pytest.importorskip("marimo")
    pytest.importorskip("pyarrow")
    import importlib.util
    from pathlib import Path
    from unittest.mock import Mock

    from notebook.synthetic import generate_energy_data

    monkeypatch.setenv("ICEBERG_DATABASE", "test_database")
    data = generate_energy_data()
    table = Mock()
    table.scan.return_value.count.side_effect = [0, data.num_rows]
    table.scan.return_value.to_arrow.return_value = data.slice(0, 10)
    catalog = Mock()
    catalog.create_table_if_not_exists.return_value = table
    catalog.load_table.return_value = table
    monkeypatch.setattr("notebook.connection.connect", lambda: catalog)
    path = Path(__file__).parents[1] / "runner/notebook/examples/01_pyiceberg_neighborhood.py"
    spec = importlib.util.spec_from_file_location("plain_energy_writer", path)
    notebook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(notebook)
    first = notebook.app.run()[1]
    second = notebook.app.run()[1]
    assert first["write_message"] == "Created and populated: 26,880 rows."
    assert second["write_message"] == "Table already contains 26,880 rows; append skipped."
    table.append.assert_called_once()


def test_catalog_properties_sign_in_as_the_notebook_owner(monkeypatch):
    pytest.importorskip("pyiceberg")
    from notebook import connection

    for name, value in {
        "ICEBERG_DATABASE": "db-1", "ICEBERG_CATALOG_URI": "http://polaris:8181/api/catalog",
        "ICEBERG_S3_ENDPOINT": "http://rustfs:9000",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(connection, "access_token", lambda: pytest.fail("no token until a request is signed"))
    properties = connection.catalog_properties()
    assert properties["type"] == "rest" and properties["warehouse"] == "db-1"
    assert properties["auth"] == {"type": "custom", "impl": "notebook.connection.SessionAuthManager"}
    assert not {"token", "credential", "scope", "oauth2-server-uri"} & set(properties)
    assert properties["header.X-Iceberg-Access-Delegation"] == "vended-credentials"
    assert properties["py-io-impl"] == "notebook.connection.InternalS3FileIO"


def test_session_catalog_signs_requests_and_keeps_plain_string_properties(monkeypatch):
    pytest.importorskip("pyiceberg")
    import requests
    from notebook import connection
    from pyiceberg.catalog.rest import RestCatalog

    for name, value in {
        "ICEBERG_DATABASE": "db-1", "ICEBERG_CATALOG_URI": "http://polaris:8181/api/catalog",
        "ICEBERG_S3_ENDPOINT": "http://rustfs:9000",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(connection, "access_token", lambda: "fresh")
    monkeypatch.setattr(RestCatalog, "_fetch_config", lambda self: None)
    catalog = connection.connect()
    # Polars' Iceberg sink copies these and refuses anything but strings, such as a nested auth dict.
    assert isinstance(catalog, connection.SessionRestCatalog)
    assert all(isinstance(value, str) for value in catalog.properties.values())
    request = catalog._session.prepare_request(requests.Request("GET", "http://polaris:8181/api/catalog/v1/config"))
    assert request.headers["Authorization"] == "Bearer fresh"


def test_dlt_tables_take_the_catalog_location(monkeypatch):
    pytest.importorskip("dlt")
    import dlt.common.libs.pyiceberg as dlt_iceberg
    from notebook import connection

    calls = []
    monkeypatch.setattr(dlt_iceberg, "create_table", lambda catalog, table_id, location, *a, **kw: calls.append(location))
    connection.patch_dlt_table_location()
    connection.patch_dlt_table_location()
    dlt_iceberg.create_table("catalog", "raw.stations", "file:///tmp/local/raw/stations/", schema=None)
    # Wrapped once, and Polaris chooses the location inside the database's bucket.
    assert calls == [None]


@pytest.mark.slow
def test_dlt_notebook_loads_and_merges_without_duplicates(monkeypatch, tmp_path):
    pytest.importorskip("marimo")
    pytest.importorskip("dlt")
    import importlib.util
    from pathlib import Path

    import dlt
    import dlt.common.libs.pyiceberg as dlt_iceberg
    from notebook import connection
    from pyiceberg.catalog.sql import SqlCatalog

    # Undo the notebook's wrapper after the test.
    monkeypatch.setattr(dlt_iceberg, "create_table", dlt_iceberg.create_table)
    config = {"type": "sql", "uri": f"sqlite:///{tmp_path}/catalog.db", "warehouse": f"file://{tmp_path}/warehouse"}
    monkeypatch.setenv("ICEBERG_DATABASE", "test_database")
    monkeypatch.setenv("RUNTIME__DLTHUB_TELEMETRY", "false")

    def local_destination(local_dir):
        # The notebook's destination, with a local SQL catalog in place of Polaris.
        dlt.config["iceberg_catalog.iceberg_catalog_type"] = "sql"
        dlt.config["iceberg_catalog.iceberg_catalog_config"] = dict(config)
        connection.patch_dlt_table_location()
        return dlt.destinations.filesystem(bucket_url=f"file://{local_dir}")

    monkeypatch.setattr("notebook.connection.dlt_destination", local_destination)
    monkeypatch.setattr("notebook.connection.connect", lambda: SqlCatalog("default", **config))
    path = Path(__file__).parents[1] / "runner/notebook/examples/08_dlt_ingest.py"
    spec = importlib.util.spec_from_file_location("dlt_ingest", path)
    notebook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(notebook)
    first = notebook.app.run()[1]
    second = notebook.app.run()[1]
    assert first["load_message"] == "Loaded 12 stations and 24 sensors. The table now holds 12 stations."
    assert second["load_message"] == "Loaded 12 stations and 24 sensors. The table now holds 12 stations."
    stations = second["stored_table"].scan().to_arrow()
    assert sorted(stations["station_id"].to_pylist()) == list(range(1, 13))
    assert {"_dlt_id", "_dlt_load_id"} <= set(stations.column_names)
    # The bookkeeping stayed in the run's local folder.
    assert SqlCatalog("default", **config).list_tables("raw_dlt_demo") == [
        ("raw_dlt_demo", "stations"), ("raw_dlt_demo", "stations__sensors")]


def test_partition_evolution_keeps_old_files_and_replaces_only_its_own_table(monkeypatch, tmp_path):
    pytest.importorskip("marimo")
    pytest.importorskip("pyiceberg")
    import importlib.util

    from notebook.duckdb_connection import EXAMPLE_PROPERTY
    from pyiceberg.catalog.sql import SqlCatalog

    # A local SQL catalog in place of Polaris.
    catalog = SqlCatalog("default", uri=f"sqlite:///{tmp_path}/catalog.db", warehouse=f"file://{tmp_path}/warehouse")
    monkeypatch.setattr("notebook.connection.connect", lambda: catalog)
    spec = importlib.util.spec_from_file_location(
        "partition_evolution", EXAMPLES / "12_pyiceberg_partition_evolution.py")
    notebook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(notebook)
    for _ in range(2):  # A rerun starts over with a new table.
        definitions = notebook.app.run()[1]
        table = catalog.load_table(definitions["IDENTIFIER"])
        assert definitions["specs"](table) == [
            {"spec": 0, "partitioned by": "-", "used for new files": ""},
            {"spec": 1, "partitioned by": "day(measured_at)", "used for new files": ""},
            {"spec": 2, "partitioned by": "hour(measured_at)", "used for new files": "yes"},
        ]
        assert definitions["files"](table) == [
            {"spec": 0, "data files": 2, "rows": 144},
            {"spec": 1, "data files": 1, "rows": 72},
            {"spec": 2, "data files": 24, "rows": 72},
        ]
        assert [(row["rows"], row["data files read"], row["rows in those files"]) for row in definitions["morning"]] \
            == [(6, 1, 72), (6, 1, 72), (6, 1, 72), (6, 2, 6)]

    # Somebody else's table of the same name stays.
    with table.transaction() as transaction:
        transaction.set_properties({EXAMPLE_PROPERTY: "another example"})
    with pytest.raises(Exception, match="this example did not create it"):
        notebook.app.run()
    assert catalog.load_table(definitions["IDENTIFIER"]).scan().count() == 288
