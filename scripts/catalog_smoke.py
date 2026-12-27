"""Verify user catalog details and disposable previews on temporary Polaris data."""

import os
from pathlib import Path

import httpx
import pyarrow as pa
from pyiceberg.catalog import load_catalog
from pyiceberg.view import ViewVersion

from scripts.smoke import stack_resources, token
from server.models import DatabaseInput, ServiceError, TeamInput, UserInput
from user_portal import duckdb_extensions
from user_portal.directory import UserDirectory
from user_portal.preview import run_preview
from user_portal.semantic.rules import document as semantic_document


def main():
    # Previews never download DuckDB extensions. The portal image installs them at
    # build; this host run installs them the same way, where run_preview looks.
    os.environ.setdefault("DUCKDB_EXTENSION_DIRECTORY", str(Path.home() / ".duckdb" / "extensions"))
    Path(os.environ["DUCKDB_EXTENSION_DIRECTORY"]).mkdir(parents=True, exist_ok=True)
    duckdb_extensions.main()
    with stack_resources() as (provider, teams, databases, users, suffix):
        teams.append(provider.save_team(TeamInput(name=f"catalog-{suffix}"))["id"])
        db = provider.create_database(DatabaseInput(name=f"catalog_{suffix}", team=teams[0]))["id"]
        databases.append(db)
        writer = provider.create_user(UserInput(name=f"writer-{suffix}", memberships=[{"team": t, "role": "writer"} for t in teams]))
        users.append(writer["user"]["id"])
        reader = provider.create_user(UserInput(name=f"reader-{suffix}", memberships=[{"team": t, "role": "reader"} for t in teams]))
        users.append(reader["user"]["id"])
        credentials = writer["credentials"]
        catalog = load_catalog(
            db,
            type="rest",
            uri=f"{provider.public_url}/api/catalog",
            warehouse=db,
            credential=f"{credentials['clientId']}:{credentials['clientSecret']}",
            scope="PRINCIPAL_ROLE:ALL",
            **{
                "header.X-Iceberg-Access-Delegation": "vended-credentials",
                "oauth2-server-uri": f"{provider.public_url}/api/catalog/v1/oauth/tokens",
            },
        )
        catalog.create_namespace("analytics")
        catalog.create_namespace(("analytics", "nested"), properties={"owner": "catalog-test"})
        data = pa.table(
            {"id": list(range(150)), "event": ["test"] * 150, "details": [{"source": "sensor"}] * 150}
        )
        table = catalog.create_table(("analytics", "nested", "events"), schema=data.schema)
        table.append(data)
        old = str(table.current_snapshot().snapshot_id)
        table.overwrite(pa.table({"id": [999], "event": ["new"], "details": [{"source": "other"}]}))
        catalog.create_view(
            ("analytics", "nested", "report"),
            schema=data.schema,
            view_version=ViewVersion(
                schema_id=0,
                default_namespace=("analytics", "nested"),
                representations=[{"type": "sql", "dialect": "spark", "sql": "SELECT * FROM events"}],
            ),
        )
        directory = UserDirectory(
            {**os.environ, "POLARIS_URL": provider.url, "S3_INTERNAL_ENDPOINT": os.environ["S3_ENDPOINT"]}
        )
        try:
            session = directory.login(reader["user"]["name"], reader["credentials"]["clientSecret"], suffix)
            ns = ["analytics", "nested"]
            details = directory.details(session, db, ns, "table", "events")
            assert len(details["snapshots"]) >= 2 and old in {s["id"] for s in details["snapshots"]}
            assert details["columns"][-1]["name"] == "details.source"
            assert directory.details(session, db, ns, "namespace")["properties"]["owner"] == "catalog-test"
            assert (
                directory.details(session, db, ns, "view", "report")["versions"][0]["representations"][0][
                    "dialect"
                ]
                == "spark"
            )
            old_preview = run_preview(directory.preview_request(session, db, ns, "events", old, 100))
            assert len(old_preview["rows"]) == 100 and old_preview["snapshotId"] == old
            assert [c["name"] for c in old_preview["columns"]] == ["id", "event", "details"]
            latest = run_preview(directory.preview_request(session, db, ns, "events", None, 100))
            assert latest["rows"][0][:2] == ["999", "new"] and len(latest["rows"]) == 1
            print(
                "PASS: reader inspects nested namespaces, table/schema/snapshots, view SQL and real previews",
                flush=True,
            )
            print(
                "PASS: isolated process reads current and historical snapshots, nested values and 100-row limit",
                flush=True,
            )
            check_semantic_models(provider, directory, session, db, ns, writer["credentials"])
            check_conditional_reads(provider, directory, session, db, ns, reader, teams, users, suffix)
            provider.delete_user(reader["user"]["id"])
            users.remove(reader["user"]["id"])
            try:
                directory.preview_request(session, db, ns, "events", None, 100)
            except ServiceError as exc:
                assert exc.status == 401
            else:
                raise AssertionError("Revoked reader retained portal access")
            print("PASS: deleted user cannot prepare another preview", flush=True)
        finally:
            directory.close()


def check_conditional_reads(provider, directory, session, db, ns, reader, teams, users, suffix):
    """Polaris decides whether the caller may read a table before it compares the caller's ETag.

    `get_table_lineage` relies on that order: a 304 stands for "you may read this, and it did not change".
    """
    teams.append(provider.save_team(TeamInput(name=f"outside-{suffix}"))["id"])
    outsider = provider.create_user(
        UserInput(name=f"outsider-{suffix}", memberships=[{"team": teams[-1], "role": "admin"}]))
    users.append(outsider["user"]["id"])
    url = f"{provider.url}/api/catalog/v1/{db}/namespaces/{'%1F'.join(ns)}/tables/events"
    bearer = {"reader": session.token, "outsider": token(provider, outsider["credentials"])}
    etag = httpx.get(url, headers={"Authorization": f"Bearer {session.token}"}, timeout=15).headers["ETag"]

    def ask(user):
        response = httpx.get(url, headers={"Authorization": f"Bearer {bearer[user]}", "If-None-Match": etag}, timeout=15)
        return response.status_code

    def lineage(profile):
        return directory.lineage_table(session, profile, db, ns, "events")

    profile = directory.profile(session)
    first = lineage(profile)
    assert first is not None and lineage(profile) == first
    assert ask("reader") == 304, "The ETag of an unchanged table must match"
    assert ask("outsider") == 403, "A matching ETag must not replace a grant"
    # The reader leaves the team, with a token, a profile and lineage from before.
    provider.update_memberships(reader["user"]["id"], {teams[-1]: "reader"})
    assert ask("reader") == 403, "A revoked grant must take effect at once, also with a matching ETag"
    assert lineage(profile) is None
    provider.update_memberships(reader["user"]["id"], {teams[0]: "reader"})
    assert ask("reader") == 304 and lineage(profile) == first
    print("PASS: a matching ETag answers 304 only to a user with a grant, and revoking the grant ends it at once", flush=True)


def check_semantic_models(provider, directory, session, db, ns, credentials):
    """A writer stores an Ossie model; the reader lists and opens it but cannot change it.

    The model stays behind on purpose: the stack cleanup drops this database, which fails with
    409 "Namespace is not empty" unless clear_namespace removes semantic models first.
    """
    model = {
        "version": "0.3.0.dev0",
        "name": "Events",
        "datasets": [
            {
                "name": "EVENTS",
                "source": "analytics.nested.events",
                "primary_key": ["id"],
                "fields": [{"name": "id", "expression": {"sql": "id"}}],
            }
        ],
        "metrics": [{"name": "events", "expression": {"sql": "COUNT(*)"}}],
    }
    base = f"{provider.public_url}/api/catalog/polaris/v1/{db}/namespaces/{'%1F'.join(ns)}/semantic-models"
    writer_headers = {"Authorization": f"Bearer {token(provider, credentials)}"}
    if directory.semantic_models(session, db, ns):
        raise AssertionError("Unexpected semantic model before publication")
    envelope = {"name": "events", "document": semantic_document(model)}
    created = httpx.post(base, json=envelope, headers=writer_headers, timeout=15)
    assert created.status_code in (200, 201), created.text
    assert directory.semantic_models(session, db, ns) == [{"name": "events", "namespace": ns}]
    assert directory.contents(session, db, ns)["semanticModels"][0]["name"] == "events"
    detail = directory.details(session, db, ns, "semantic-model", "events")
    assert detail["entityVersion"] == "1" and detail["specVersion"] == "0.3.0.dev0"
    assert detail["model"]["datasets"][0]["table"] == {"namespace": ["analytics", "nested"], "name": "events"}
    assert detail["model"]["metrics"][0]["expressions"][0]["expression"] == "COUNT(*)"
    explored = provider.explorer_contents(db, ns)
    assert explored["semanticModels"] == [{"name": "events", "namespace": ns}]
    assert "COUNT(*)" not in str(explored), "The administration explorer must list model names only"
    reader_headers = {"Authorization": f"Bearer {session.token}"}
    loaded = httpx.get(f"{base}/events", headers=reader_headers, timeout=15)
    assert loaded.status_code == 200
    assert httpx.put(
        f"{base}/events",
        json={"document": semantic_document(model), "entity-version": "1"},
        headers=reader_headers,
        timeout=15,
    ).status_code == 403
    assert httpx.delete(f"{base}/events", headers=reader_headers, timeout=15).status_code == 403
    print(
        "PASS: writer stores a semantic model, reader lists and opens it, Polaris refuses reader changes "
        "and the administration explorer lists its name only",
        flush=True,
    )


if __name__ == "__main__":
    main()
