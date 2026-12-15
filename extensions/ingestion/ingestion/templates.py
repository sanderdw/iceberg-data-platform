"""Starting points for an ingestion: a complete definition to adapt, with the secrets it needs."""

TEMPLATES = [
    {
        "id": "cbs-statline",
        "title": "Public REST API: CBS StatLine (OData, paginated JSON)",
        "description": "Statistics Netherlands open data (CC BY 4.0). Loads the observations of table 83140NED "
                       "(energy balance), 100,000 rows per page, following @odata.nextLink. Change the table id "
                       "to load another StatLine table.",
        "sourceType": "rest_api",
        "namespace": "raw_cbs",
        "source": {
            "client": {"base_url": "https://datasets.cbs.nl/odata/v1/CBS/83140NED/",
                       "paginator": {"type": "json_link", "next_url_path": "['@odata.nextLink']"}},
            "resources": [{"name": "observations", "endpoint": {"path": "Observations", "data_selector": "value"}}],
        },
        "resources": {"observations": {"writeDisposition": "replace"}},
        "secrets": [],
    },
    {
        "id": "open-meteo-daily",
        "title": "Public REST API: Open-Meteo daily weather history for a town (parallel lists)",
        "description": "Daily weather of Amsterdam from Open-Meteo's historical forecast API (free for "
                       "non-commercial use, CC BY 4.0), from 2025-01-01 up to yesterday, growing by a day on each "
                       "run. Open-Meteo answers with one list per variable, so lists_to_rows makes one row per "
                       "day; the incremental cursor on time sets start_date, and merge on time keeps one row per "
                       "day. Change latitude, longitude and timezone for another town, and preview it first.",
        "sourceType": "rest_api",
        "namespace": "raw_weather",
        "source": {
            "client": {"base_url": "https://historical-forecast-api.open-meteo.com/v1/"},
            "resources": [{"name": "daily_weather", "endpoint": {
                "path": "forecast", "paginator": "single_page", "data_selector": "daily", "lists_to_rows": True,
                "params": {"latitude": 52.37, "longitude": 4.89, "timezone": "Europe/Amsterdam",
                           "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,wind_speed_10m_max",
                           "end_date": {"type": "date", "days": -1}},
                "incremental": {"cursor_path": "time", "start_param": "start_date", "initial_value": "2025-01-01"},
            }}],
        },
        "resources": {"daily_weather": {"writeDisposition": "merge", "primaryKey": ["time"]}},
        "secrets": [],
    },
    {
        "id": "postgres-incremental",
        "title": "PostgreSQL table, incremental on updated_at",
        "description": "Loads rows changed since the last run, by updated_at, and merges them on id. A cursor does "
                       "not see deleted rows: run a full refresh now and then. Give the account read-only "
                       "rights at the source.",
        "sourceType": "sql_database",
        "namespace": "raw_crm",
        "source": {"dialect": "postgresql", "host": "db.example.com", "port": 5432, "database": "crm",
                   "username": "reader", "password": "$secret:password", "tls": "verify-full", "schema": "public",
                   "tables": [{"name": "customers", "incremental": {"cursor": "updated_at"}}]},
        "resources": {"customers": {"writeDisposition": "merge", "primaryKey": ["id"]}},
        "secrets": ["password"],
    },
    {
        "id": "mysql-tables",
        "title": "MySQL or MariaDB tables, full copy",
        "description": "Copies whole tables on every run, replacing the previous copy. The table keeps its "
                       "identity, so data shares and descriptions stay.",
        "sourceType": "sql_database",
        "namespace": "raw_shop",
        "source": {"dialect": "mysql", "host": "db.example.com", "port": 3306, "database": "shop",
                   "username": "reader", "password": "$secret:password", "tls": "verify-full",
                   "tables": [{"name": "orders"}, {"name": "products"}]},
        "resources": {"orders": {"writeDisposition": "replace"}, "products": {"writeDisposition": "replace"}},
        "secrets": ["password"],
    },
    {
        "id": "airports-csv",
        "title": "CSV file over HTTPS: airport codes",
        "description": "The airport codes of datahub.io's core datasets (ODC Public Domain Dedication and License), "
                       "one CSV file, replaced on every run. Pairs with the flights example.",
        "sourceType": "filesystem",
        "namespace": "raw_airports",
        "source": {"url": "https://raw.githubusercontent.com/datasets/airport-codes/main/data/airport-codes.csv",
                   "format": "csv", "table": "airports"},
        "resources": {"airports": {"writeDisposition": "replace"}},
        "secrets": [],
    },
]


def find(id):
    return next((t for t in TEMPLATES if t["id"] == id), None)
