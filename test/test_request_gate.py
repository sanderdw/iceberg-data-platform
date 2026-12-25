"""Requests of different users run together; what must not overlap still does not."""

import asyncio
import json
import re
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

pytest.importorskip("mcp")
pytest.importorskip("authlib")
from mcp import Client
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

from server.mcp_auth import KeycloakVerifier
from server.models import ServiceError, ShareInput, UserInput
from server.polaris import PolarisProvider
from test.conftest import SEMANTIC_MODEL, members
from test.test_mcp import sign, stack  # noqa: F401 - fixture
from test.test_oidc import ISSUER, issuer  # noqa: F401 - fixture
from test.test_user_portal import HEADERS, login, users  # noqa: F401 - fixture
from user_portal import app as user_app
from user_portal import mcp_server
from user_portal.app import COOKIE, SHARED_ROUTES
from user_portal.directory import UserDirectory
from user_portal.gate import Gate
from user_portal.semantic.compiler import QuerySpec

PAST = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()


async def until(condition):
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.002)


async def settle():
    """Long enough for a request that is free to run to reach the directory."""
    await asyncio.sleep(0.05)


class Hold:
    """Stops a method in its worker thread, after `after=True` or before its work, until `release`."""

    def __init__(self, monkeypatch, target, name, when=lambda *args: True, after=False):
        self.entered, self.running, self.peak = 0, 0, 0
        self.gate, self.count = threading.Event(), threading.Lock()
        original = getattr(target, name)

        def held(*args, **kwargs):
            if not when(*args):
                return original(*args, **kwargs)
            result = original(*args, **kwargs) if after else None
            with self.count:
                self.entered += 1
                self.running += 1
                self.peak = max(self.peak, self.running)
            try:
                assert self.gate.wait(5)
            finally:
                with self.count:
                    self.running -= 1
            return result if after else original(*args, **kwargs)

        held.__name__ = name
        monkeypatch.setattr(target, name, held)

    def release(self):
        self.gate.set()


# --- The gate itself ---


def test_reads_run_together_and_a_waiting_change_is_not_overtaken():
    async def run():
        gate, log, go = Gate(4), [], asyncio.Event()

        async def use(mode, name):
            async with mode():
                log.append(name)
                await go.wait()
                log.append("/" + name)

        tasks = []
        for mode, name in ((gate.shared, "r1"), (gate.shared, "r2"), (gate.exclusive, "w"), (gate.shared, "r3")):
            tasks.append(asyncio.create_task(use(mode, name)))
            await asyncio.sleep(0)
        await settle()
        assert log == ["r1", "r2"]  # The change waits for them, and the later read waits for the change.
        go.set()
        await asyncio.gather(*tasks)
        assert log == ["r1", "r2", "/r1", "/r2", "w", "/w", "r3", "/r3"]

    asyncio.run(run())


@pytest.mark.parametrize("waiting", ["shared", "exclusive"])
@pytest.mark.parametrize("holding", ["shared", "exclusive"])
def test_a_cancelled_request_leaves_nothing_behind(holding, waiting):
    async def run():
        gate = Gate(1)

        async def use(mode):
            async with getattr(gate, mode)():
                await asyncio.sleep(60)

        holder = asyncio.create_task(use(holding))
        await settle()
        waiter = asyncio.create_task(use(waiting))
        await settle()
        for task in (waiter, holder):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        async with asyncio.timeout(1):
            for mode in ("shared", "exclusive", "shared"):
                async with getattr(gate, mode)():
                    pass

    asyncio.run(run())


def test_reads_leave_worker_threads_for_others():
    async def run():
        gate, active, peak = Gate(3), 0, 0

        async def read():
            nonlocal active, peak
            async with gate.shared():
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(0)
                active -= 1

        await asyncio.gather(*(read() for _ in range(20)))
        assert peak == 3

    asyncio.run(run())
    assert user_app.READERS < 40  # The worker threads that handlers, health checks and SQL share.


# --- The user portal's API ---


def client_for(app, cookie=None):
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver", headers=HEADERS)
    if cookie:
        client.cookies.set(COOKIE, cookie)
    return client


def sign_in(users, count=1):  # noqa: F811 - pytest fixture
    cookies = []
    for _ in range(count):
        users.client.cookies.clear()
        login(users.client)
        cookies.append(users.client.cookies.get(COOKIE))
    users.client.cookies.clear()
    return cookies


def administrator(users):  # noqa: F811 - pytest fixture
    """Administrator of the first team and reader of the second."""
    users.provider.update_memberships(users.account["id"], {users.teams[0]: "admin", users.teams[1]: "reader"})


def test_every_route_is_classified(users):  # noqa: F811 - pytest fixture
    routes = {
        (method, route.path) for route in users.app.routes for method in getattr(route, "methods", None) or ()
        if route.path.startswith("/api/") and not route.path.startswith("/api/sql/")
    }
    # These take no part in the gate, or take it for part of the request only.
    outside = {("GET", "/api/health"), ("POST", "/api/preview")}
    alone = {
        ("POST", "/api/session"), ("POST", "/api/databases"), ("PATCH", "/api/databases/{id}"),
        ("DELETE", "/api/databases/{id}"), ("POST", "/api/shares"), ("PATCH", "/api/shares/{id}"),
        ("POST", "/api/shares/{id}/rotate"), ("DELETE", "/api/shares/{id}"),
    }
    # A new route fails here until someone decides; without a decision it runs alone.
    assert routes == SHARED_ROUTES | alone | outside


def test_one_users_slow_read_holds_up_only_that_user(users, monkeypatch):  # noqa: F811 - pytest fixture
    slow, other = sign_in(users, 2)
    hold = Hold(monkeypatch, users.directory, "contents", lambda session, *_: session.id == slow)

    async def run():
        async with client_for(users.app, slow) as a, client_for(users.app, other) as b:
            params = {"database": users.databases[0]}
            stuck = asyncio.create_task(a.get("/api/contents", params=params))
            await until(lambda: hold.entered)
            mine = asyncio.create_task(a.get("/api/workspace"))
            async with asyncio.timeout(3):
                assert (await b.get("/api/contents", params=params)).status_code == 200
                assert (await b.patch("/api/team", json={"team": users.teams[1]})).status_code == 200
                assert (await b.get("/api/workspace")).json()["activeTeam"] == users.teams[1]
                assert (await b.request("DELETE", "/api/session", json={})).status_code == 200
            assert not mine.done() and not stuck.done()
            hold.release()
            assert (await stuck).status_code == (await mine).status_code == 200

    asyncio.run(run())


def test_a_change_runs_alone(users, monkeypatch):  # noqa: F811 - pytest fixture
    administrator(users)
    reader, writer, late = sign_in(users, 3)
    reading = Hold(monkeypatch, users.directory, "contents", lambda session, *_: session.id == reader)
    changing = Hold(monkeypatch, users.provider, "create_database")

    async def run():
        async with (client_for(users.app, reader) as a, client_for(users.app, writer) as b,
                    client_for(users.app, late) as c):
            read = asyncio.create_task(a.get("/api/contents", params={"database": users.databases[0]}))
            await until(lambda: reading.entered)
            change = asyncio.create_task(b.post("/api/databases", json={"name": "fresh"}))
            await settle()
            after = asyncio.create_task(c.get("/api/workspace"))
            await settle()
            assert not changing.entered and not after.done()
            reading.release()
            await until(lambda: changing.entered)
            await settle()
            assert read.done() and not after.done()
            changing.release()
            assert (await change).status_code == 201
            assert "fresh" in {d["name"] for d in (await after).json()["databases"]}

    asyncio.run(run())


def test_a_team_switch_never_lands_between_a_role_check_and_the_change(users, monkeypatch):  # noqa: F811
    administrator(users)
    cookie, = sign_in(users)
    checked = Hold(monkeypatch, users.directory, "manage_team", after=True)

    async def run():
        async with client_for(users.app, cookie) as c:
            change = asyncio.create_task(c.post("/api/databases", json={"name": "fresh"}))
            await until(lambda: checked.entered)
            switch = asyncio.create_task(c.patch("/api/team", json={"team": users.teams[1]}))
            await settle()
            assert not switch.done()
            checked.release()
            assert (await change).json()["team"] == users.teams[0]
            assert (await switch).json()["activeTeam"] == users.teams[1]

    asyncio.run(run())


@pytest.mark.parametrize("change", ["team", "environment", "sign-out"])
def test_a_session_changes_only_between_its_own_reads(users, monkeypatch, change):  # noqa: F811 - pytest fixture
    cookie, = sign_in(users)
    checked = Hold(monkeypatch, users.directory, "database", after=True)

    async def run():
        async with client_for(users.app, cookie) as c:
            read = asyncio.create_task(c.get("/api/contents", params={"database": users.databases[0]}))
            await until(lambda: checked.entered)
            changed = asyncio.create_task({
                "team": lambda: c.patch("/api/team", json={"team": users.teams[1]}),
                "environment": lambda: c.patch("/api/environment", json={"environment": "production"}),
                "sign-out": lambda: c.request("DELETE", "/api/session", json={}),
            }[change]())
            await settle()
            queued = asyncio.create_task(c.get("/api/workspace"))
            await settle()
            assert not changed.done() and not queued.done()
            checked.release()
            assert (await read).status_code == (await changed).status_code == 200
            assert (await queued).status_code == (401 if change == "sign-out" else 200)

    asyncio.run(run())


def test_a_session_that_ends_while_a_request_waits_is_refused(users, monkeypatch):  # noqa: F811
    administrator(users)
    signed_in, original = [], users.directory.login
    monkeypatch.setattr(users.directory, "login", lambda *args: signed_in.append(original(*args)) or signed_in[-1])
    writer, ending = sign_in(users, 2)
    changing = Hold(monkeypatch, users.provider, "create_database")

    async def run():
        async with client_for(users.app, writer) as a, client_for(users.app, ending) as b:
            change = asyncio.create_task(a.post("/api/databases", json={"name": "fresh"}))
            await until(lambda: changing.entered)
            waiting = asyncio.create_task(b.get("/api/share-teams"))
            await settle()
            signed_in[1].expires = 0
            changing.release()
            assert (await waiting).status_code == 401
            await change

    asyncio.run(run())


def hold_the_sweep(users, monkeypatch, after=False):  # noqa: F811 - pytest fixture
    """Hold the sweep's membership reads: only the sweep reads one outside a profile."""
    here, profile = threading.local(), users.directory.profile

    def reading(session):
        here.profile = True
        try:
            return profile(session)
        finally:
            here.profile = False

    monkeypatch.setattr(users.directory, "profile", reading)
    return Hold(monkeypatch, users.directory, "membership", lambda *_: not getattr(here, "profile", False), after)


@pytest.mark.parametrize("late", [False, True])
def test_reads_run_beside_the_sweep(users, monkeypatch, late):  # noqa: F811 - pytest fixture
    first, other = sign_in(users, 2)
    if late:
        monkeypatch.setattr(user_app, "SWEEP_SECONDS", 0)
    checking = hold_the_sweep(users, monkeypatch)

    async def run():
        async with client_for(users.app, first) as a, client_for(users.app, other) as b:
            sweep = asyncio.create_task(users.app.state.sweep_once())
            await until(lambda: checking.entered)
            async with asyncio.timeout(3):
                for client in (a, b):
                    assert (await client.get("/api/workspace")).status_code == 200
            assert not sweep.done()
            checking.release()
            await sweep

    asyncio.run(run())


def test_the_sweep_keeps_a_switch_made_during_its_check(users, monkeypatch):  # noqa: F811 - pytest fixture
    cookie, = sign_in(users)
    checked = hold_the_sweep(users, monkeypatch, after=True)

    async def run():
        async with client_for(users.app, cookie) as c:
            sweep = asyncio.create_task(users.app.state.sweep_once())
            await until(lambda: checked.entered)  # The sweep has read the memberships from before this one.
            users.provider.update_memberships(users.account["id"], dict.fromkeys(users.teams, "reader"))
            assert (await c.patch("/api/team", json={"team": users.teams[2]})).status_code == 200
            checked.release()
            await sweep
            assert (await c.get("/api/workspace")).json()["activeTeam"] == users.teams[2]

    asyncio.run(run())


def test_a_hanging_request_does_not_put_off_revoking_other_sessions(users, monkeypatch):  # noqa: F811
    signed_in, original = [], users.directory.login
    monkeypatch.setattr(users.directory, "login", lambda *args: signed_in.append(original(*args)) or signed_in[-1])
    hanging, revoked = sign_in(users, 2)
    hold = Hold(monkeypatch, users.directory, "contents", lambda session, *_: session.id == hanging)

    async def run():
        async with client_for(users.app, hanging) as a, client_for(users.app, revoked) as b:
            stuck = asyncio.create_task(a.get("/api/contents", params={"database": users.databases[0]}))
            await until(lambda: hold.entered)
            membership = users.directory.membership

            def check(session):
                if session.id == revoked:
                    raise ServiceError(403, "No access.")
                return membership(session)

            monkeypatch.setattr(users.directory, "membership", check)
            # The hanging session lost its team meanwhile; it keeps it until its request is done.
            users.provider.update_memberships(users.account["id"], {users.teams[1]: "reader"})
            async with asyncio.timeout(3):
                await users.app.state.sweep_once()
                assert (await b.get("/api/session")).json() == {"authenticated": False}
            assert signed_in[0].team == users.teams[0]
            hold.release()
            assert (await stuck).status_code == 403
            await users.app.state.sweep_once()
            assert signed_in[0].team == users.teams[1]

    asyncio.run(run())


def test_many_parallel_requests_of_one_session_use_one_slot(users, monkeypatch):  # noqa: F811 - pytest fixture
    busy, other = sign_in(users, 2)
    hold = Hold(monkeypatch, users.directory, "contents", lambda session, *_: session.id == busy)

    async def run():
        async with client_for(users.app, busy) as a, client_for(users.app, other) as b:
            params = {"database": users.databases[0]}
            flood = [asyncio.create_task(a.get("/api/contents", params=params)) for _ in range(user_app.READERS * 3)]
            await until(lambda: hold.entered)
            async with asyncio.timeout(3):
                assert (await b.get("/api/contents", params=params)).status_code == 200
            hold.release()
            assert {r.status_code for r in await asyncio.gather(*flood)} == {200}
            assert hold.peak == 1

    asyncio.run(run())


@pytest.mark.parametrize("path", ["read", "change"])
def test_requests_cut_off_while_waiting_or_running_free_the_gate(users, monkeypatch, path):  # noqa: F811
    administrator(users)
    first, second, third = sign_in(users, 3)
    hold = Hold(monkeypatch, *((users.directory, "contents") if path == "read" else (users.provider, "create_database")))

    def send(client):
        if path == "read":
            return client.get("/api/contents", params={"database": users.databases[0]})
        return client.post("/api/databases", json={"name": "fresh"})

    async def run():
        async with client_for(users.app, first) as a, client_for(users.app, second) as b, client_for(users.app, third) as c:
            running = asyncio.create_task(send(a))
            await until(lambda: hold.entered)
            waiting = asyncio.create_task(b.post("/api/databases", json={"name": "never"}))
            await settle()
            waiting.cancel()
            running.cancel()
            hold.release()
            await asyncio.gather(waiting, running, return_exceptions=True)
            async with asyncio.timeout(3):
                state = (await c.get("/api/workspace")).json()
                assert "never" not in {d["name"] for d in state["databases"]}
                assert (await b.post("/api/databases", json={"name": "after"})).status_code == 201

    asyncio.run(run())


# --- Reads that revoke what they find expired ---


def shares(users, count=1):  # noqa: F811 - pytest fixture
    """Shares of the third team's database, received by the user's first team."""
    p = users.provider
    creator = {"id": users.account["id"], "name": "alice"}
    return [
        p.create_share(ShareInput.model_validate({
            "database": users.databases[2], "name": f"share-{i}", "recipientTeam": users.teams[0], "external": False,
            "objects": [{"kind": "table", "namespace": ["analytics"], "name": "events"}],
        }), creator)["share"]["id"]
        for i in range(count)
    ]


def expire(users, id):  # noqa: F811 - pytest fixture
    users.provider.resources["principals"][id]["properties"]["portal.expires-at"] = PAST


def in_threads(work, count):
    results = []

    def run():
        try:
            results.append(work())
        except Exception as exc:  # noqa: BLE001 - Reported by the assertion.
            results.append(exc)

    threads = [threading.Thread(target=run) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    return results


def synchronise(monkeypatch, provider, path, count):
    """The first `count` reads of `path` all finish before any of them returns, so all act on the same list."""
    barrier, original, server = threading.Barrier(count), provider.management, threading.RLock()
    left = [count]

    def management(where, method="GET", body=None):
        with server:  # Polaris handles each call whole.
            result = original(where, method, body)
            wait = where == path and method == "GET" and left[0] > 0
            left[0] -= wait
        if wait:
            barrier.wait(5)
        return result

    monkeypatch.setattr(provider, "management", management)


@pytest.mark.parametrize("kind", ["share", "automation"])
def test_parallel_reads_revoke_an_expired_item_once(users, monkeypatch, kind):  # noqa: F811 - pytest fixture
    p = users.provider
    if kind == "share":
        id, = shares(users)
        expire(users, id)
        read, delete = (lambda: p.list_shares(drift=True)), "delete_share"
    else:
        id = p.create_automation(users.teams[0], "development", "dbt", {"id": "x", "name": "x"})[0]["id"]
        p.resources["principals"][id]["properties"]["portal.deleting"] = "true"
        read, delete = p.list_automation, "delete_automation"
    synchronise(monkeypatch, p, "/principals", 6)
    running, overlap, original = [], [], getattr(p, delete)

    def counted(id):
        running.append(id)
        overlap.append(len(running))
        time.sleep(0.02)
        try:
            return original(id)
        finally:
            running.pop()

    monkeypatch.setattr(p, delete, counted)
    assert in_threads(read, 6) == [[]] * 6
    assert max(overlap) == 1 and id not in p.resources["principals"] and p.revoking == {}


def test_parallel_requests_survive_an_expiring_share_and_stay_signed_in(users, monkeypatch):  # noqa: F811
    id, = shares(users)
    cookies = sign_in(users, 6)
    expire(users, id)
    synchronise(monkeypatch, users.provider, "/principals", 6)

    async def run():
        clients = [client_for(users.app, cookie) for cookie in cookies]
        for _ in range(2):
            answers = await asyncio.gather(*(c.get("/api/workspace") for c in clients))
            assert [a.status_code for a in answers] == [200] * 6, [a.text for a in answers]
            assert all(a.json()["sharedDatabases"] == [] for a in answers)
        await asyncio.gather(*(c.aclose() for c in clients))

    asyncio.run(run())
    assert id not in users.provider.resources["principals"]


def test_a_share_revoked_after_it_was_listed_is_left_out(users, monkeypatch):  # noqa: F811 - pytest fixture
    p = users.provider
    gone, kept = shares(users, 2)
    management, done = p.management, []

    def revoke_between(path, method="GET", body=None):
        if path.endswith(f"/{gone}/grants") and not done:
            done.append(True)
            p.delete_share(gone)  # What a parallel read does when the share expires in between.
        return management(path, method, body)

    monkeypatch.setattr(p, "management", revoke_between)
    assert [s["id"] for s in p.list_shares(drift=True)] == [kept]
    # A share that is still there and lost its role is a fault to report, not a share to hide.
    p.catalog_roles[users.databases[2]].pop(kept)
    with pytest.raises(ServiceError) as failed:
        p.list_shares(drift=True)
    assert failed.value.status == 404


def test_a_failed_revocation_fails_the_read_and_is_retried(users):  # noqa: F811 - pytest fixture
    p = users.provider
    id, = shares(users)
    expire(users, id)
    p.fail = lambda path, method, body: method == "DELETE"
    with pytest.raises(ServiceError):
        p.list_shares()
    p.fail = None
    assert p.revoking == {} and p.list_shares() == [] and id not in p.resources["principals"]


def test_a_token_cleared_by_a_parallel_request_is_not_sent():
    class Raced(PolarisProvider):
        @property
        def token_until(self):
            self.token = None  # A 401 of another request, between this one's check and its use.
            return time.monotonic() + 60

        @token_until.setter
        def token_until(self, value):
            pass

    provider = Raced({}, None)
    provider.token = "platform-token"
    assert provider.access_token() == "platform-token"
    provider.http.close()


# --- What runs beside other requests only reads ---


def sample_requests(users):  # noqa: F811 - pytest fixture
    """One request of each kind that a shared route answers."""
    db = {"database": users.databases[0]}
    table = {**db, "namespace": "analytics"}
    return {
        ("GET", "/api/session"): [{}],
        ("GET", "/api/workspace"): [{}],
        ("GET", "/api/team"): [{}],
        ("GET", "/api/contents"): [{"params": db}, {"params": table}, {"params": {"database": users.databases[2]}}],
        ("GET", "/api/details"): [
            {"params": {**db, "kind": "database"}}, {"params": {**table, "kind": "namespace"}},
            {"params": {**table, "kind": "table", "name": "events"}},
            {"params": {**table, "kind": "view", "name": "report"}},
            {"params": {**table, "kind": "semantic-model", "name": "revenue"}},
        ],
        ("GET", "/api/share-teams"): [{}],
        ("GET", "/api/received-shares"): [{}],
        ("GET", "/api/shares"): [{"params": db}],
        ("PATCH", "/api/environment"): [{"json": {"environment": "development"}}],
        ("PATCH", "/api/team"): [{"json": {"team": users.teams[0]}}],
        ("DELETE", "/api/session"): [{"json": {}}],
    }


def sample_reads(users):  # noqa: F811 - pytest fixture
    """The arguments of each directory method that MCP tools call beside other requests."""
    session = users.directory.login("alice", "correct-secret", "sample")
    session.all_teams = True
    model = (session, users.databases[0], ["analytics"], "revenue")
    table = (users.databases[0], ["analytics"], "events")
    profile = users.directory.profile(session)
    # The share of the user's own database; the received one belongs to another team.
    own = users.provider.create_share(ShareInput.model_validate({
        "database": users.databases[0], "name": "own", "recipientTeam": users.teams[2], "external": False,
        "objects": [{"kind": "table", "namespace": ["analytics"], "name": "events"}],
    }), {"id": users.account["id"], "name": "alice"})["share"]["id"]
    return {
        "contents": (session, users.databases[0], ["analytics"]),
        "details": (session, users.databases[0], ["analytics"], "table", "events"),
        "lineage_namespace": (session, users.databases[0], ["analytics"]),
        "lineage_table": (session, profile, *table),
        "list_semantic_models": model[:3],
        "load_semantic_model": model,
        "outgoing_shares": (session, users.databases[0]),
        "preview_request": (session, *table, None, 10),
        "profile": (session,),
        "received_shares": (session,),
        "semantic_query_guide": model,
        "semantic_query_job": (*model, QuerySpec(metrics=["event_count"])),
        "semantic_values_job": (*model, "EVENTS.user_id"),
        "share": (session, own),
        "share_teams": (session,),
    }


def writes(users):  # noqa: F811 - pytest fixture
    """Every change sent to Polaris since the lists were cleared, as the platform or as the user."""
    return [(method, path) for path, method, _ in users.provider.events if method not in ("GET", "HEAD")] + [
        (call.method, call.url.path) for call in users.calls
        if call.method not in ("GET", "HEAD") and not call.url.path.endswith("/oauth/tokens")]


@pytest.mark.parametrize("expired", [False, True])
@pytest.mark.parametrize("kind", ["routes", "mcp"])
def test_shared_requests_write_nothing_but_known_revocations(users, monkeypatch, kind, expired):  # noqa: F811
    administrator(users)
    document = SEMANTIC_MODEL["document"]  # Its relationship names a dataset it lacks, which no query accepts.
    monkeypatch.setitem(document, "semantic_model",
                        json.dumps({**json.loads(document["semantic_model"]), "relationships": []}))
    p, known = users.provider, []
    reads = sample_reads(users)
    # Whoever adds a route or a method to the shared ones has to add a request here.
    assert set(reads) == mcp_server.READS and set(sample_requests(users)) == SHARED_ROUTES
    storage = p.storage

    def check(name):
        assert users.provider.events or users.calls or name[1] == "/api/session", name
        # A revocation touches only the item that ended: its principal, its role, and its assignments.
        assert all(any(id in path for id in known) for _, path in writes(users)), (name, writes(users))
        assert bool(writes(users)) == bool(known), (name, writes(users))
        assert storage.method_calls == [], name

    def begin():
        known.clear()
        if expired:
            share, = shares(users)
            automation = p.create_automation(users.teams[0], "development", "dbt", {"id": "x", "name": "x"})[0]["id"]
            expire(users, share)
            p.resources["principals"][automation]["properties"]["portal.deleting"] = "true"
            known.extend((share, automation))
        p.events.clear()
        users.calls.clear()
        storage.reset_mock()

    if kind == "mcp":
        for name, arguments in reads.items():
            begin()
            getattr(users.directory, name)(*arguments)
            if name in ("lineage_namespace", "lineage_table"):
                known.clear()  # They read with the profile of the call before them.
            check(name)
        return
    client = users.client
    for route, samples in sample_requests(users).items():
        for sample in samples:
            login(client)
            assert client.patch("/api/team", json={"team": users.teams[0]}, headers=HEADERS).status_code == 200
            begin()
            answer = client.request(*route, headers=HEADERS, **sample)
            assert answer.status_code == (403 if users.databases[2] in sample.get("params", {}).values() else 200), route
            if route[1] == "/api/session":
                known.clear()  # Signing out and asking who is signed in read no share.
            check(route)


# --- MCP tools ---


def test_mcp_changes_are_not_listed_as_reads():
    source = Path(mcp_server.__file__).read_text()
    called = set(re.findall(r"query\(\s*(?:lambda: )?directory\.(\w+)", source))
    assert mcp_server.READS <= called
    assert called - mcp_server.READS == {
        "create_database", "rename_database", "delete_database", "publish_semantic_model", "delete_semantic_model",
        "create_share", "update_share", "rotate_share", "delete_share",
    }
    assert all(callable(getattr(UserDirectory, name)) for name in called)


async def tool(stack, token, name, arguments):  # noqa: F811 - pytest fixture
    access = await KeycloakVerifier(stack.oidc, "iceberg-user-mcp").verify_token(token)
    auth_context_var.set(AuthenticatedUser(access))
    async with Client(stack.app.state.mcp) as client:
        return await client.call_tool(name, arguments)


@pytest.fixture
def agents(stack):  # noqa: F811 - pytest fixture
    """Tokens of two users: alice, now an administrator, and bob."""
    p = stack.provider
    p.update_memberships(stack.account["id"], {stack.teams[0]: "admin"})
    bob = p.create_user(UserInput(name="bob", memberships=members(stack.teams[:1])))["user"]["id"]
    p.resources["principals"][bob]["properties"].update({"portal.oidc-subject": "subject-bob", "portal.oidc-issuer": ISSUER})
    return stack.token, sign(stack.state, bob, sub="subject-bob")


def test_mcp_calls_of_one_user_take_turns_and_hold_up_nobody_else(stack, agents, monkeypatch):  # noqa: F811
    alice, bob = agents
    hold = Hold(monkeypatch, stack.directory, "profile", lambda session: session.user_id == stack.account["id"])

    async def run():
        flood = [asyncio.create_task(tool(stack, alice, "list_databases", {})) for _ in range(user_app.READERS + 4)]
        await until(lambda: hold.entered)
        async with asyncio.timeout(3):
            assert not (await tool(stack, bob, "list_databases", {})).is_error
        hold.release()
        assert not any(r.is_error for r in await asyncio.gather(*flood))
        assert hold.peak == 1

    asyncio.run(run())


def test_an_mcp_change_runs_alone(stack, agents, monkeypatch):  # noqa: F811 - pytest fixture
    alice, bob = agents
    changing = Hold(monkeypatch, stack.provider, "rename_database")

    async def run():
        change = asyncio.create_task(tool(
            stack, alice, "rename_database", {"database": stack.databases[0], "name": "renamed"}))
        await until(lambda: changing.entered)
        read = asyncio.create_task(tool(stack, bob, "list_databases", {}))
        await settle()
        assert not read.done()
        changing.release()
        assert not (await change).is_error
        assert [d["name"] for d in (await read).structured_content["databases"]] == ["renamed"]

    asyncio.run(run())


def test_a_hanging_token_renewal_holds_up_only_that_user(stack, monkeypatch):  # noqa: F811 - pytest fixture
    stack.state["access_changes"] = {"polaris": {"principal_id": 0, "principal_name": stack.account["id"]}}
    stack.directory.http.close()
    stack.directory.http = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})))

    async def run():
        clients = [httpx.AsyncClient(transport=httpx.ASGITransport(app=stack.app), base_url="http://localhost:13000",
                                     headers=HEADERS) for _ in range(2)]
        for client in clients:
            begun = await client.get("/auth/login")
            stack.state["query"] = {k: [v] for k, v in httpx.URL(begun.headers["location"]).params.items()}
            answer = await client.get("/auth/callback", params={"code": "x", "state": stack.state["query"]["state"][0]})
            assert answer.status_code == 303
        renewals, go, fetch = [], asyncio.Event(), stack.oidc.client.fetch_access_token

        async def hang(**kwargs):
            renewals.append(kwargs)
            await go.wait()
            return await fetch(**kwargs)

        monkeypatch.setattr(stack.oidc.client, "fetch_access_token", hang)
        stack.state["sessions"][0].access_until = 0
        waiting = [asyncio.create_task(clients[0].get(path)) for path in ("/api/workspace", "/api/team", "/api/sql/queries")]
        await until(lambda: renewals)
        async with asyncio.timeout(3):
            assert (await clients[1].get("/api/workspace")).status_code == 200
        # The mock Keycloak only takes the refresh token it issued last, which is the second user's.
        stack.state["refresh_token"] = stack.state["sessions"][0].refresh_token
        go.set()
        assert [r.status_code for r in await asyncio.gather(*waiting)] == [200] * 3
        assert len(renewals) == 1
        for client in clients:
            await client.aclose()

    asyncio.run(run())
