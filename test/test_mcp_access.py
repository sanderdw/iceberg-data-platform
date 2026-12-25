"""How often MCP tools read the caller's access: once before a worker, again after it, never kept."""
# ruff: noqa: F811 - pytest fixtures are imported and named as arguments

import json
import time
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

pytest.importorskip("mcp")
pytest.importorskip("authlib")

from server.models import ServiceError, ShareUpdate, TeamInput, UserInput
from test.conftest import members
from test.test_mcp import call, stack, text  # noqa: F401 - stack is a fixture
from test.test_oidc import issuer  # noqa: F401 - fixture
from test.test_shares import CREATOR, share_input
from test.test_user_portal import TABLE_METADATA
from user_portal.directory import UserSession

# A fact table with four dimension tables: five datasets, all in one database, as every model's are.
STAR_TABLES = ["events", "dim1", "dim2", "dim3", "dim4"]
STAR_MODEL = {
    "version": "0.3.0.dev0", "name": "star", "description": "Star.",
    "datasets": [{"name": t.upper(), "source": f"analytics.{t}", "primary_key": ["id"], "fields": [
        {"name": n, "expression": {"sql": n}, "dimension": {"is_time": False}} for n in ("id", "event")]}
        for t in STAR_TABLES],
    # DIM4 is only reachable through DIM3.
    "relationships": [{"name": f"{a}_{b}", "from": a.upper(), "to": b.upper(), "from_columns": ["id"],
                       "to_columns": ["id"]}
                      for a, b in [("events", "dim1"), ("events", "dim2"), ("events", "dim3"), ("dim3", "dim4")]],
    "metrics": [{"name": "total", "expression": {"sql": "count(EVENTS.id)"}}],
}
STAR_QUERY = {"model": "star", "metrics": ["total"], "dimensions": [{"field": "DIM1.event"}]}
AFTER_A_WORKER = [("preview_rows", {"table": "events"}), ("query_semantic_model", STAR_QUERY),
                  ("list_dimension_values", {"model": "star", "field": "DIM1.event"})]


@pytest.fixture
def star(stack, monkeypatch):
    """Serves STAR_MODEL. `log` lists each read of the caller's profile, catalog request and worker run, in
    order; `during` runs while the worker does; `broken` gives a table's requests an error status."""
    log, during, broken = [], [], {}

    def wire(request):
        log.append(name := request.url.path.rsplit("/", 1)[1])
        if name in broken:
            return httpx.Response(broken[name])
        if name in STAR_TABLES:
            return httpx.Response(200, json={"metadata": TABLE_METADATA, "config": {}})
        if name == "star":
            return httpx.Response(200, json={"document": {"semantic_model": json.dumps(STAR_MODEL)}, "entity-version": 1})
        return httpx.Response(200, json={"namespaces": [], "identifiers": []})

    def run(*args):
        log.append("worker")
        for change in during:
            change()
        return {"columns": [], "rows": [["door", 7]], "truncated": False, "snapshots": {}}

    profile = stack.directory.profile

    def counted(session):
        log.append("profile")
        return profile(session)

    monkeypatch.setattr(stack.directory, "profile", counted)
    monkeypatch.setattr("user_portal.mcp_server.run_preview", run)
    stack.directory.http = httpx.Client(transport=httpx.MockTransport(wire))
    return SimpleNamespace(log=log, during=during, broken=broken)


def share_star(stack, tables=STAR_TABLES):
    """Share the model and `tables` of the other team's database with alice's team."""
    objects = [{"kind": "semantic-model", "namespace": ["analytics"], "name": "star"},
               *({"kind": "table", "namespace": ["analytics"], "name": t} for t in tables)]
    database = stack.databases[1]
    share = stack.provider.create_share(share_input(database, objects=objects, recipientTeam=stack.teams[0]), CREATOR)
    return database, share["share"]["id"]


@pytest.mark.parametrize("received", [False, True])
@pytest.mark.parametrize(("tool", "arguments"), [
    ("list_namespaces", {}), ("list_tables", {}), ("list_semantic_models", {}),
    ("describe_table", {"table": "events"}), ("describe_semantic_model", {"model": "star"}), *AFTER_A_WORKER,
])
def test_a_tool_reads_the_profile_once_and_again_after_a_worker(stack, star, tool, arguments, received):
    database = share_star(stack)[0] if received else stack.databases[0]
    for _ in range(2):  # Every call reads access itself; nothing is kept from the call before.
        star.log.clear()
        result = call(stack, stack.token, tool, {"database": database, "namespace": ["analytics"], **arguments})
        assert not result.is_error, text(result)
        before, _, after = " ".join(star.log).partition("worker")
        assert before.split()[0] == "profile" and before.split().count("profile") == 1
        # The second read comes first after the worker, before anything else is asked or returned.
        assert after.split()[:1] == (["profile"] if "worker" in star.log else [])
        assert after.split().count("profile") == ("worker" in star.log)


def test_publishing_a_model_reads_the_profile_once_for_all_its_tables(stack, star):
    # The checks before a write read access again, once instead of once per dataset.
    result = call(stack, stack.token, "publish_semantic_model", {
        "database": stack.databases[0], "namespace": ["analytics"], "model": "star", "definition": STAR_MODEL})
    assert result.is_error and "not valid" in text(result)
    assert star.log == ["profile", "profile", *STAR_TABLES]


@pytest.mark.parametrize(("tool", "arguments"), AFTER_A_WORKER)
@pytest.mark.parametrize("change", ["share revoked", "removed from the team", "identity unlinked", "outage"])
def test_access_lost_while_a_worker_runs_discards_its_result(stack, star, monkeypatch, tool, arguments, change):
    database, share = share_star(stack)
    other = stack.provider.save_team(TeamInput(name="elsewhere"))["id"]

    def outage(*args, **kwargs):
        raise ServiceError(503, "The data provider is unavailable.")

    star.during.append({
        "share revoked": lambda: stack.provider.delete_share(share),
        "removed from the team": lambda: stack.provider.update_memberships(stack.account["id"], {other: "reader"}),
        "identity unlinked": lambda: stack.principal["properties"].update({"portal.oidc-subject": "someone-else"}),
        "outage": lambda: monkeypatch.setattr(stack.provider, "list_databases", outage),
    }[change])
    result = call(stack, stack.token, tool, {"database": database, "namespace": ["analytics"], **arguments})
    assert "worker" in star.log and result.is_error and "door" not in text(result)
    # The refusal comes from the access check itself, not from a later catalog request.
    assert star.log[-2:] == ["worker", "profile"]


def test_a_received_model_reads_only_the_tables_its_share_names(stack, star):
    database, _ = share_star(stack, ["events", "dim1"])
    where = {"database": database, "namespace": ["analytics"]}
    assert not call(stack, stack.token, "query_semantic_model", {**where, **STAR_QUERY}).is_error
    assert not {"dim2", "dim3", "dim4"} & set(star.log), "a table outside the share is never asked for"
    star.log.clear()
    refused = call(stack, stack.token, "query_semantic_model", {
        **where, **STAR_QUERY, "dimensions": [{"field": "DIM2.event"}]})
    assert refused.is_error and "analytics.dim2" in text(refused) and "worker" not in star.log


def test_a_governed_query_reads_every_table_it_binds_and_no_other(stack, star):
    where = {"database": stack.databases[0], "namespace": ["analytics"], **STAR_QUERY}
    for field, tables in [("DIM1.event", ["dim1", "events"]), ("dim1.event", ["dim1", "events"]),
                          # No field names DIM3, but the join to DIM4 passes through it.
                          ("DIM4.event", ["dim4", "events", "dim3"])]:
        star.log.clear()
        result = call(stack, stack.token, "query_semantic_model", {**where, "dimensions": [{"field": field}]})
        assert not result.is_error, text(result)
        assert star.log[:star.log.index("worker")] == ["profile", "star", *tables]
    star.log.clear()
    result = call(stack, stack.token, "query_semantic_model", {
        **where, "dimensions": [], "filters": [{"field": "DIM2.id", "op": ">", "value": 1}]})
    assert not result.is_error and star.log[2:4] == ["dim2", "events"] and "BIGINT" in result.structured_content["sql"]


@pytest.mark.parametrize("status", [403, 404])
@pytest.mark.parametrize("table", ["dim4", "events", "dim3"])  # selected, counted, and only joined through
def test_a_query_that_binds_an_unreadable_table_never_starts(stack, star, table, status):
    star.broken[table] = status
    where = {"database": stack.databases[0], "namespace": ["analytics"], **STAR_QUERY}
    result = call(stack, stack.token, "query_semantic_model", {**where, "dimensions": [{"field": "DIM4.event"}]})
    assert result.is_error and f"analytics.{table}." in text(result) and "worker" not in star.log


def test_an_outage_of_a_table_fails_only_the_queries_that_bind_it(stack, star):
    where = {"database": stack.databases[0], "namespace": ["analytics"], **STAR_QUERY}
    star.broken["dim3"] = 503
    assert not call(stack, stack.token, "query_semantic_model", where).is_error
    star.log.clear()
    result = call(stack, stack.token, "query_semantic_model", {**where, "dimensions": [{"field": "DIM4.event"}]})
    assert result.is_error and "temporarily unavailable" in text(result) and "worker" not in star.log
    # A mistake in the query is reported before a table it would only join through.
    result = call(stack, stack.token, "query_semantic_model", {
        **where, "dimensions": [{"field": "DIM4.event", "grain": "day"}]})
    assert result.is_error and "no day grain" in text(result)


@pytest.mark.parametrize("table", ["dim4", "events", "dim3"])
@pytest.mark.parametrize("change", ["no longer shared", "no longer granted"])
def test_a_table_lost_while_a_query_runs_discards_its_result(stack, star, table, change):
    database, share = share_star(stack)
    rest = ShareUpdate.model_validate({"objects": [
        {"kind": "semantic-model", "namespace": ["analytics"], "name": "star"},
        *({"kind": "table", "namespace": ["analytics"], "name": t} for t in STAR_TABLES if t != table)]})
    star.during.append({"no longer shared": lambda: stack.provider.update_share(share, rest),
                        "no longer granted": lambda: star.broken.update({table: 403})}[change])
    result = call(stack, stack.token, "query_semantic_model", {
        "database": database, "namespace": ["analytics"], **STAR_QUERY, "dimensions": [{"field": "DIM4.event"}]})
    assert "worker" in star.log and result.is_error and "door" not in text(result)


def test_owned_and_received_databases_combine_over_all_teams_of_the_caller(stack, star):
    third = stack.provider.save_team(TeamInput(name="team-2"))["id"]
    stack.provider.update_memberships(stack.account["id"], {stack.teams[0]: "reader", third: "reader"})
    database, share = share_star(stack)
    for db in (stack.databases[0], database):
        result = call(stack, stack.token, "query_semantic_model", {"database": db, "namespace": ["analytics"], **STAR_QUERY})
        assert not result.is_error, text(result)
    # A member of the owning team keeps the database when the share between their own teams ends.
    stack.provider.update_memberships(stack.account["id"], {t: "reader" for t in (*stack.teams, third)})
    star.during.append(lambda: stack.provider.delete_share(share))
    result = call(stack, stack.token, "query_semantic_model", {
        "database": database, "namespace": ["analytics"], **STAR_QUERY})
    assert not result.is_error, text(result)


def test_a_profile_answers_only_for_its_own_user_and_team(stack):
    profile = stack.directory.profile
    own, other = stack.databases
    share_star(stack)
    until = time.monotonic() + 60
    alice = UserSession("a", stack.account["id"], "alice", "", "", stack.token, until, until, stack.teams[0])
    bob = stack.provider.create_user(UserInput(name="bob", memberships=members(stack.teams)))["user"]
    with pytest.raises(ValueError, match="another user"):
        stack.directory.database(alice, own, profile(replace(alice, user_id=bob["id"])))
    # After a team switch the earlier team's profile refuses what only that team received.
    before = profile(alice)
    assert stack.directory.database(alice, other, before)["shared"]
    with pytest.raises(ServiceError, match="active team"):
        stack.directory.database(replace(alice, team="team-elsewhere"), other, before)
