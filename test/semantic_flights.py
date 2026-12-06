"""The flights semantic model and local DuckDB fixture for governed-query tests.

Self-contained in core tests: reads `test/flights_model.yaml` (JSON) and generates the deterministic
synthetic flights tables directly in DuckDB without importing any extension code.
"""

import copy
import json
from pathlib import Path

import duckdb

from user_portal.semantic import ossie
from user_portal.semantic.rules import document

MODEL_PATH = Path(__file__).parent / "flights_model.yaml"
ICEBERG_TYPES = {
    "BIGINT": "long",
    "INTEGER": "int",
    "VARCHAR": "string",
    "DOUBLE": "double",
    "DATE": "date",
    "TIMESTAMP": "timestamp",
    "BOOLEAN": "boolean",
    "FLOAT": "float",
}
_RAW_MODEL = json.loads(MODEL_PATH.read_text())


def stored(flagged=False):
    """The model as Polaris returns it; without dimension flags by default."""
    m = copy.deepcopy(_RAW_MODEL)
    if not flagged:
        for dataset in m["datasets"]:
            for field in dataset["fields"]:
                field.pop("dimension", None)
    return {"document": document(m), "entity-version": 1}


ENVELOPE = stored()


def model():
    return ossie.parse(ENVELOPE)


def local(bindings=None):
    """DuckDB with one view per dataset over deterministic flights data, named like the dataset."""
    connection = duckdb.connect()
    connection.execute("""
        CREATE TEMP TABLE generated_airports AS
        SELECT code, name, city_nm, state_code, state_nm, city_nm AS market_nm,
               latitude::DOUBLE AS latitude, longitude::DOUBLE AS longitude,
               DATE '1980-01-01' AS opened, true AS synthetic
        FROM (VALUES
            ('QAA', 'Example Atlantic Airport', 'Example Atlantic', 'NY', 'New York', 40.6, -73.8),
            ('QAB', 'Example Pacific Airport', 'Example Pacific', 'CA', 'California', 33.9, -118.4),
            ('QAC', 'Example Lakes Airport', 'Example Lakes', 'IL', 'Illinois', 42.0, -87.9),
            ('QAD', 'Example Mountain Airport', 'Example Mountain', 'CO', 'Colorado', 39.8, -104.7),
            ('QAE', 'Example Gulf Airport', 'Example Gulf', 'TX', 'Texas', 30.0, -95.3),
            ('QAF', 'Example Northwest Airport', 'Example Northwest', 'WA', 'Washington', 47.4, -122.3),
            ('QAG', 'Example Desert Airport', 'Example Desert', 'AZ', 'Arizona', 33.4, -112.0),
            ('QAH', 'Example Southeast Airport', 'Example Southeast', 'GA', 'Georgia', 33.6, -84.4)
        ) AS a(code, name, city_nm, state_code, state_nm, latitude, longitude);

        CREATE TEMP TABLE generated_carriers AS
        SELECT *, true AS synthetic FROM (VALUES
            ('XA', 'Example Aurora Air'), ('XB', 'Example Blue Skies'), ('XC', 'Example Cloudline')
        ) AS c(code, name);

        CREATE TEMP TABLE generated_aircraft AS
        SELECT 'DEMO-SERIAL-' || c.code || '-' || n::VARCHAR AS serial_nr,
               'Example aircraft ' || c.code || '-' || n::VARCHAR AS name,
               (150 + n % 4 * 20)::INTEGER AS nr_seats,
               'DEMO-' || c.code || '-' || lpad(n::VARCHAR, 3, '0') AS tail_nr,
               c.code AS carrier_code, 'Example Aerospace' AS manufacturer,
               'DemoJet-' || (n % 4)::VARCHAR AS model,
               (2005 + n % 20)::VARCHAR AS year, (40000 + n % 4 * 5000)::BIGINT AS capacity,
               true AS synthetic
        FROM generated_carriers c CROSS JOIN range(40) AS aircraft(n);

        CREATE TEMP TABLE generated_routes AS
        WITH distances AS (
            SELECT o.code AS orig_airport_code, d.code AS dest_airport_code,
                   round(3958.7613 * 2 * asin(sqrt(least(1.0,
                       pow(sin(radians(d.latitude - o.latitude) / 2), 2)
                       + cos(radians(o.latitude)) * cos(radians(d.latitude))
                       * pow(sin(radians(d.longitude - o.longitude) / 2), 2)))), 1) AS distance,
                   o.code || ' -> ' || d.code AS id, o.name || ' to ' || d.name AS name
            FROM generated_airports o CROSS JOIN generated_airports d WHERE o.code <> d.code
        )
        SELECT *, least(10, greatest(1, ceil(distance / 300)))::INTEGER AS dist_grp,
               true AS synthetic FROM distances;

        CREATE TEMP TABLE generated_runways AS
        SELECT code AS airport_code, (8000 + n * 1000)::DOUBLE AS length,
               to_json([[latitude, longitude], [latitude + 0.01, longitude],
                        [latitude + 0.01, longitude + 0.001], [latitude, longitude + 0.001],
                        [latitude, longitude]])::VARCHAR AS shape,
               CASE n WHEN 0 THEN '09/27' ELSE '18/36' END AS designator, true AS synthetic
        FROM generated_airports CROSS JOIN range(2) AS runway(n);

        CREATE TEMP TABLE generated_flights AS
        WITH routes AS (
            SELECT *, row_number() OVER (ORDER BY id) - 1 AS route_index FROM generated_routes
        ), schedule AS (
            SELECT i, r.id AS route_id, r.distance AS route_distance,
                   ['XA', 'XB', 'XC'][1 + i % 3] AS carrier_code,
                   TIMESTAMP '2026-01-01 00:00:00' + (i // 400) * INTERVAL '1 day'
                       + (i % 400) * INTERVAL '3 minutes' AS scheduled_departure,
                   (ceil(r.distance / 7.5) + 40)::DOUBLE AS scheduled_duration,
                   i % 41 = 0 AS cancelled, i % 97 = 0 AND i % 41 <> 0 AS diverted,
                   CASE WHEN i % 11 = 0 THEN 40 + (i * 7) % 120 ELSE (i * 13) % 36 - 10 END
                       AS departure_offset
            FROM range(12000) AS instances(i) JOIN routes r ON r.route_index = (i * 17) % 56
        ), observed AS (
            SELECT *, scheduled_departure + scheduled_duration * INTERVAL '1 minute' AS scheduled_arrival,
                   CASE WHEN NOT cancelled THEN departure_offset::DOUBLE END AS dep_delay,
                   CASE WHEN NOT cancelled THEN
                       (departure_offset + (i * 19) % 21 - 10 + CASE WHEN diverted THEN 65 ELSE 0 END)::DOUBLE
                   END AS arr_delay
            FROM schedule
        ), actual AS (
            SELECT *, scheduled_departure + dep_delay * INTERVAL '1 minute' AS departure,
                   scheduled_arrival + arr_delay * INTERVAL '1 minute' AS arrival
            FROM observed
        )
        SELECT 'DEMO-' || lpad((i + 1)::VARCHAR, 6, '0') AS id,
               carrier_code || (100 + i % 300)::VARCHAR AS nr, carrier_code, route_id,
               'DEMO-' || carrier_code || '-' || lpad(((i // 3) % 40)::VARCHAR, 3, '0') AS tail_nr,
               scheduled_departure::DATE AS date, scheduled_departure, scheduled_arrival, scheduled_duration,
               departure, arrival, dep_delay, arr_delay,
               departure + INTERVAL '12 minutes' AS wheels_off,
               arrival - INTERVAL '8 minutes' AS wheels_on,
               date_diff('minute', departure, arrival)::DOUBLE AS duration,
               (date_diff('minute', departure, arrival) - 20)::DOUBLE AS air_time,
               CASE WHEN NOT cancelled THEN round(route_distance * CASE WHEN diverted THEN 1.15 ELSE 1.02 END, 1)
                   END AS distance,
               cancelled, diverted,
               CASE WHEN cancelled THEN ['A', 'B', 'C', 'D'][1 + (i // 41) % 4] END AS cancel_code,
               true AS synthetic
        FROM actual;
    """)
    table_map = {
        "FLIGHT": "generated_flights",
        "ROUTE": "generated_routes",
        "AIRPORT": "generated_airports",
        "CARRIER": "generated_carriers",
        "AIRCRAFT": "generated_aircraft",
        "RUNWAY": "generated_runways",
    }
    for dataset in _RAW_MODEL["datasets"]:
        name = dataset["name"]
        cols = ", ".join(f'"{f["name"]}"' for f in dataset["fields"])
        connection.execute(f'CREATE VIEW "{name}" AS SELECT {cols} FROM {table_map[name]}')
    return connection


def schemas(parsed=None):
    parsed = parsed or model()
    connection = local()
    return {
        d.name: {
            name: ICEBERG_TYPES.get(kind.split("(")[0], kind.lower())
            for name, kind, *_ in connection.execute(f'DESCRIBE "{d.name}"').fetchall()
        }
        for d in parsed.datasets
    }
