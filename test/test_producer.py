"""The catalog's projection of the Bridge table-property conventions: typed, capped and link-safe."""

import json

from server.catalog_metadata import lineage, object_details, producer, row_count

P = "iceberg-data-platform."
EXTENSIONS = {"dbt": "http://localhost:3004"}


def values(**extra):
    return {
        P + "producer": "dbt", P + "producer.version": "iceberg-dbt 0.1.0",
        P + "producer.url": "http://localhost:3004/#/projects/prj-1/pipeline?node=model.shop.orders",
        P + "producer.run-at": "2026-09-29T20:00:00+00:00", P + "producer.source-revision": "a" * 40,
        P + "producer.node": "model.shop.orders",
        P + "lineage.inputs": json.dumps([{"database": "db-1", "namespace": ["staging"], "name": "stg_orders"}]),
        P + "quality.status": "pass", P + "quality.summary": "3 passed", **extra,
    }


def test_producer_is_projected_with_its_lineage_and_quality():
    result = producer(values(), EXTENSIONS)
    assert result["name"] == "dbt" and result["extension"] == "dbt"
    assert result["url"].startswith("http://localhost:3004/#/projects/prj-1")
    assert result["inputs"] == [{"database": "db-1", "namespace": ["staging"], "name": "stg_orders"}]
    assert result["quality"] == {"status": "pass", "summary": "3 passed", "checkedAt": None}
    assert producer({"comment": "x"}, EXTENSIONS) is None


def test_untrusted_values_are_neutralized():
    hostile = producer(values(**{
        P + "producer.url": "https://evil.example/#/phish",
        P + "lineage.inputs": json.dumps([{"database": 1}, "x", {"database": "db-2", "namespace": "a", "name": "b"},
                                          *({"database": "db-3", "namespace": ["n"], "name": f"t{i}"} for i in range(80))]),
        P + "quality.status": "<script>", P + "producer": "d" * 500,
    }), EXTENSIONS)
    assert hostile["url"] is None and hostile["extension"] is None
    assert len(hostile["inputs"]) == 50 and all(i["database"] == "db-3" for i in hostile["inputs"])
    assert hostile["quality"] is None and len(hostile["name"]) == 40
    assert producer(values(**{P + "producer.url": "javascript:alert(1)"}), EXTENSIONS)["url"] is None
    assert producer(values(**{P + "lineage.inputs": "not json"}), EXTENSIONS)["inputs"] == []


def test_table_details_carry_comment_and_producer():
    loaded = {"metadata": {"table-uuid": "u", "format-version": 2, "current-schema-id": 0, "schemas": [
        {"schema-id": 0, "fields": [{"id": 1, "name": "id", "type": "int", "doc": "Key"}]}],
        "properties": {**values(), "comment": "Orders per day"}}}
    detail = object_details("table", loaded, EXTENSIONS)
    assert detail["comment"] == "Orders per day" and detail["producer"]["node"] == "model.shop.orders"
    assert detail["columns"][0]["doc"] == "Key"
    assert object_details("table", loaded)["producer"]["url"] is None


def test_source_system_names_where_a_table_was_loaded_from():
    source = {P + "lineage.source": '{"type":"rest_api","name":"energy-readings"}'}
    assert producer(values(**source), EXTENSIONS)["sourceSystem"] == {"type": "rest_api",
                                                                      "name": "energy-readings"}
    assert producer(values(), EXTENSIONS)["sourceSystem"] is None
    # Written by anyone with write access: only two short strings survive.
    for hostile in ("not json", "[]", '{"type": "x"}', '{"type": 1, "name": "n"}', '{"type": " ", "name": "n"}',
                    '{"type": "x", "name": "' + "n" * 2000 + '"}'):
        assert lineage({P + "lineage.source": hostile})["sourceSystem"] is None, hostile
    capped = lineage({P + "lineage.source": json.dumps({"type": "t" * 100, "name": "n" * 300, "url": "https://x"})})
    assert capped["sourceSystem"] == {"type": "t" * 64, "name": "n" * 128}


def summary(**values):
    return {"summary": {k.replace("_", "-"): str(v) for k, v in values.items()}}


def test_row_count_leaves_out_the_rows_position_deletes_removed():
    assert row_count(summary(total_records=42)) == 42
    # dbt's replace keeps the old rows in the data files and writes position deletes over them.
    assert row_count(summary(total_records=50, total_position_deletes=8, total_equality_deletes=0)) == 42
    # The rows an equality delete removes are only known by reading the table.
    assert row_count(summary(total_records=50, total_equality_deletes=3)) is None
    assert row_count(summary(operation="append")) is None
    assert row_count(summary(total_records="many")) is None
    assert row_count(None) == 0


def test_table_details_count_the_live_rows_of_the_current_snapshot():
    loaded = {"metadata": {"table-uuid": "u", "format-version": 2, "current-schema-id": 0, "current-snapshot-id": 2,
                           "schemas": [{"schema-id": 0, "fields": []}], "properties": {},
                           "snapshots": [{"snapshot-id": 1, **summary(total_records=10)},
                                         {"snapshot-id": 2, **summary(total_records=20, total_position_deletes=10)}]}}
    assert object_details("table", loaded)["rowCount"] == 10
    loaded["metadata"].update({"current-snapshot-id": -1, "snapshots": []})
    assert object_details("table", loaded)["rowCount"] == 0


def test_snapshots_are_listed_newest_first_whatever_the_order_of_the_metadata():
    def ids(*snapshots):
        loaded = {"metadata": {"current-snapshot-id": -1, "snapshots": [
            {"snapshot-id": i, "sequence-number": sequence, "timestamp-ms": at} for i, sequence, at in snapshots]}}
        return [s["id"] for s in object_details("table", loaded)["snapshots"]]

    # The sequence number decides, also when a writer's clock ran behind.
    assert ids((1, 3, 100), (2, 1, 300), (3, 2, 200)) == ["1", "3", "2"]
    # Format v1 has none: the commit time decides, then the list's own order.
    assert ids((1, None, 200), (2, None, 100), (3, None, 200)) == ["3", "1", "2"]
    # A table upgraded from v1 keeps its old snapshots last.
    assert ids((1, 1, 100), (2, None, 200)) == ["1", "2"]
