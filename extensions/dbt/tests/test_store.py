"""The store's own queries: the latest result of each node, over a history that only grows."""

import pytest

from dbt_portal.store import Store
from tests.conftest import TEAM


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "dbt.db")
    yield store
    store.close()


def build(store, project, ref, finished_at, nodes, environment="development", status="success"):
    run = store.create_run(project=project, environment=environment, command="build", ref=ref, revision="a" * 40,
                           access="write", triggered_by="alice")["id"]
    store.record_nodes(run, project, environment, [{"node": n, "status": s} for n, s in nodes.items()], finished_at)
    store.update_run(run, status=status, finished_at=finished_at)
    return run


def latest(store, *scope):
    """Node to (run, status), the last row winning as in the pipeline graph."""
    return {row["node"]: (row["run"], row["status"]) for row in store.latest_nodes(*scope)}


def test_latest_nodes_across_runs_and_of_one_ref(store):
    shop, other = (store.create_project(TEAM, name, "", "", "alice")["id"] for name in ("shop", "other"))
    first = build(store, shop, "main", 10, {"a": "success", "b": "success", "removed": "success"})
    branch = build(store, shop, "feature", 20, {"a": "error", "b": "success", "new": "success"}, status="failed")
    rerun = build(store, shop, "main", 30, {"a": "error"}, status="cancelled")
    build(store, shop, "main", 40, {})  # a run that recorded nothing
    store.create_run(project=shop, environment="development", command="build", ref="feature", revision="a" * 40,
                     access="write", triggered_by="alice")  # still queued
    production = build(store, shop, "main", 50, {"a": "success"}, environment="production")
    elsewhere = build(store, other, "main", 60, {"a": "success"})

    assert latest(store, shop, "development") == {
        "a": (rerun, "error"), "b": (branch, "success"), "new": (branch, "success"), "removed": (first, "success")}
    assert latest(store, shop, "development", "main") == {
        "a": (rerun, "error"), "b": (first, "success"), "removed": (first, "success")}
    assert latest(store, shop, "development", "feature") == {
        "a": (branch, "error"), "b": (branch, "success"), "new": (branch, "success")}
    assert latest(store, shop, "development", "unknown") == {}
    assert latest(store, shop, "production", "main") == {"a": (production, "success")}
    assert latest(store, other, "development") == {"a": (elsewhere, "success")}
    assert latest(store, other, "production") == {}


def test_latest_nodes_of_runs_that_finished_together(store):
    shop = store.create_project(TEAM, "shop", "", "", "alice")["id"]
    main = build(store, shop, "main", 10, {"a": "success"})
    feature = build(store, shop, "feature", 10, {"a": "error"})

    # Both are the latest; the one recorded last comes last. A ref never sees the other's result.
    assert [row["run"] for row in store.latest_nodes(shop, "development")] == [main, feature]
    assert latest(store, shop, "development", "main") == {"a": (main, "success")}
    assert latest(store, shop, "development", "feature") == {"a": (feature, "error")}


@pytest.mark.parametrize("ref", [None, "main", "old"])
def test_latest_nodes_does_not_read_the_history(store, ref):
    """The work depends on the number of nodes, not on how often they were built, whichever ref is asked for."""
    shop = store.create_project(TEAM, "shop", "", "", "alice")["id"]
    nodes = {f"model.shop.m_{i}": "success" for i in range(50)}

    def steps():
        count = 0

        def step():
            nonlocal count
            count += 1

        store.db.set_progress_handler(step, 1)
        rows = store.latest_nodes(shop, "development", ref)
        store.db.set_progress_handler(None, 0)
        assert len(rows) == len(nodes)
        return count

    build(store, shop, "old", 1, nodes)
    for at in range(2, 5):
        build(store, shop, "main", at, nodes)
    few = steps()
    for at in range(5, 105):
        build(store, shop, "main", at, nodes)
    assert steps() < 2 * few
