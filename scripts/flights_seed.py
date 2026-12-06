"""Publish the flights data product in a partner team and share it with a recipient team.

For demos of the Conversational BI and Evaluations extensions and their CI. Generates 12,000
synthetic flights with DuckDB, writes the six Iceberg tables to the `ai_flights` namespace and
stores the `flights` semantic model in Polaris. A team share then gives the recipient team (by
default `demo-team`) the model and exactly the tables it reads.

    uv run --all-groups python -m scripts.flights_seed                  # partner team `flights-partner`
    uv run --all-groups python -m scripts.flights_seed --own demo-demo  # also into a recipient database
    uv run --all-groups python -m scripts.flights_seed --remove         # share, database and team

It writes as a temporary administrator of the partner team, removed at the end. Reruns replace
the example's tables and model. No token or secret is printed.
"""

import argparse
import json
import os
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import httpx
from dotenv import load_dotenv

from server.models import DatabaseInput, ShareInput, TeamInput, UserInput
from server.polaris import PolarisProvider
from server.storage import RustFSStorage
from test.semantic_flights import MODEL_PATH
from test.semantic_flights import local as generate_local_flights
from user_portal import duckdb_extensions
from user_portal.semantic.rules import document as semantic_document

NAMESPACE = ["ai_flights"]
MODEL = "flights"
SEEDER = {"id": "portal-" + "0" * 32, "name": "flights-seed"}


def team_named(provider, name, *, create=False):
    team = next((t for t in provider.list_teams() if t["name"] == name), None)
    if team is None and create:
        team = provider.save_team(TeamInput(name=name))
    if team is None:
        raise SystemExit(f"Team {name!r} does not exist.")
    return team["id"]


def database_named(provider, team, name, environment, *, create=False):
    found = next(
        (
            d
            for d in provider.list_databases()
            if (d["team"], d["name"], d["environment"]) == (team, name, environment) and d["status"] == "ready"
        ),
        None,
    )
    if found is None and create:
        found = provider.create_database(DatabaseInput(name=name, team=team, environment=environment))
    if found is None:
        raise SystemExit(f"Database {name!r} ({environment}) does not exist in that team.")
    return found["id"]


@contextmanager
def writer_token(provider, team):
    """A temporary team administrator and its Polaris OAuth bearer token."""
    created = provider.create_user(
        UserInput(name=f"flights-seed-{uuid4().hex[:8]}", memberships=[{"team": team, "role": "admin"}])
    )
    creds = created["credentials"]
    try:
        res = httpx.post(
            provider.url + "/api/catalog/v1/oauth/tokens",
            data={
                "grant_type": "client_credentials",
                "client_id": creds["clientId"],
                "client_secret": creds["clientSecret"],
                "scope": "PRINCIPAL_ROLE:ALL",
            },
            timeout=20,
        )
        res.raise_for_status()
        yield res.json()["access_token"]
    finally:
        provider.delete_user(created["user"]["id"])


def sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def publish(provider, team, database):
    """Generate the six flights tables in DuckDB, write them to Iceberg and store the semantic model."""
    model = json.loads(MODEL_PATH.read_text())
    s3_endpoint = os.environ.get("S3_ENDPOINT", "http://localhost:9000")
    s3_url = s3_endpoint.removeprefix("http://").removeprefix("https://")
    use_ssl = "true" if s3_endpoint.startswith("https://") else "false"
    with writer_token(provider, team) as access_token:
        con = generate_local_flights()
        try:
            con.execute(f"SET extension_directory = {sql_literal(os.environ['DUCKDB_EXTENSION_DIRECTORY'])}")
            con.execute("LOAD httpfs; LOAD iceberg;")
            con.execute(
                f"CREATE SECRET s3_cfg (TYPE S3, ENDPOINT {sql_literal(s3_url)}, "
                f"URL_STYLE 'path', USE_SSL {use_ssl}, REGION 'us-east-1');"
            )
            con.execute(
                f"CREATE SECRET cat_cfg (TYPE ICEBERG, TOKEN {sql_literal(access_token)}, "
                f"ENDPOINT {sql_literal(provider.url + '/api/catalog')});"
            )
            con.execute(
                f"ATTACH {sql_literal(database)} AS lakehouse (TYPE ICEBERG, "
                f"ENDPOINT {sql_literal(provider.url + '/api/catalog')}, SECRET cat_cfg);"
            )
            con.execute('CREATE SCHEMA IF NOT EXISTS lakehouse."ai_flights";')
            tables = []
            for dataset in model["datasets"]:
                table = dataset["source"].split(".")[-1]
                con.execute(f'DROP TABLE IF EXISTS lakehouse."ai_flights"."{table}";')
                con.execute(f'CREATE TABLE lakehouse."ai_flights"."{table}" AS SELECT * FROM "{dataset["name"]}";')
                tables.append(table)
        finally:
            con.close()

        base = f"{provider.url}/api/catalog/polaris/v1/{database}/namespaces/{'%1F'.join(NAMESPACE)}/semantic-models"
        headers = {"Authorization": f"Bearer {access_token}"}
        existing = httpx.get(f"{base}/{MODEL}", headers=headers, timeout=15)
        if existing.status_code == 200:
            version = str(existing.json()["entity-version"])
            res = httpx.put(
                f"{base}/{MODEL}",
                json={"document": semantic_document(model), "expected-entity-version": version},
                headers=headers,
                timeout=15,
            )
            action = "updated"
        else:
            res = httpx.post(
                base,
                json={"name": MODEL, "document": semantic_document(model)},
                headers=headers,
                timeout=15,
            )
            action = "created"
        res.raise_for_status()
    tables.sort()
    print(f"Published {len(tables)} tables and the semantic model ({action}) in {database}.")
    return tables


def share(provider, database, recipient, tables):
    objects = [{"kind": "semantic-model", "namespace": NAMESPACE, "name": MODEL}] + [
        {"kind": "table", "namespace": NAMESPACE, "name": t} for t in tables
    ]
    for existing in provider.list_shares(database):
        if existing["name"] == MODEL:
            provider.delete_share(existing["id"])
    result = provider.create_share(
        ShareInput.model_validate(
            {
                "database": database,
                "name": MODEL,
                "external": False,
                "recipientTeam": recipient,
                "description": "Synthetic flights product with its semantic model",
                "objects": objects,
            }
        ),
        SEEDER,
    )
    print(f"Shared the model and {len(tables)} tables with the recipient team ({result['share']['id']}).")


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--partner", default="flights-partner", help="team that owns the product")
    parser.add_argument("--database", default="flights", help="the partner team's database")
    parser.add_argument("--recipient", default="demo-team", help="team that receives the share")
    parser.add_argument("--environment", default="development")
    parser.add_argument("--own", metavar="DATABASE", help="also publish into this database of the recipient team")
    parser.add_argument("--remove", action="store_true", help="remove the share, database and partner team")
    args = parser.parse_args()
    provider = PolarisProvider(
        {**os.environ, "POLARIS_URL": os.environ.get("POLARIS_URL", "http://localhost:8181")},
        RustFSStorage(os.environ),
    )
    try:
        if args.remove:
            partner = team_named(provider, args.partner)
            for database in provider.list_databases():
                if database["team"] == partner:
                    provider.delete_database(database["id"])
            provider.delete_team(partner)
            print(f"Removed team {args.partner!r} with its databases and shares.")
            return
        os.environ.setdefault("DUCKDB_EXTENSION_DIRECTORY", str(Path.home() / ".duckdb" / "extensions"))
        Path(os.environ["DUCKDB_EXTENSION_DIRECTORY"]).mkdir(parents=True, exist_ok=True)
        duckdb_extensions.main()
        partner = team_named(provider, args.partner, create=True)
        recipient = team_named(provider, args.recipient)
        database = database_named(provider, partner, args.database, args.environment, create=True)
        share(provider, database, recipient, publish(provider, partner, database))
        if args.own:
            publish(provider, recipient, database_named(provider, recipient, args.own, args.environment))
    finally:
        provider.close()


if __name__ == "__main__":
    main()
