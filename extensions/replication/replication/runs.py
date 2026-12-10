"""Run orchestration: stage a replication, launch it in isolation, and keep its results and OLake state.

A run always executes as the team's automation principal for the replication's environment, with
one `write` catalog token from the Bridge. The platform sets the token's lifetime
(POLARIS_TOKEN_LIFETIME, one hour by default), and a run must end well within it: the runner stops
OLake a few minutes before its time limit. OLake commits a first copy in chunks and records the
chunks still to do in its state, so a large first copy continues in the next run (status
"incomplete"). Source secrets are decrypted only to hand them to the launcher, which puts them in the
run container's environment.

OLake's state.json holds the position in the source's change log and unfinished chunks. This
extension keeps it between runs: the state of the last complete or incomplete run is staged into the
next one. A failed run keeps the previous state, and OLake then reads the same changes again; its
upserts make that safe.

A run of kind "check" only connects to the source: OLake's prerequisite checks and the tables it
can replicate.
"""

import asyncio
import base64
import io
import json
import logging
import tarfile
import time
from contextlib import AsyncExitStack, suppress
from pathlib import Path

import httpx

from .config import VERSION
from .errors import ReplicationError

LOG = logging.getLogger(__name__)
RUNNER_UID = 10001
# A run ends this long before its token expires, so its last catalog calls and the metadata publish still work.
TOKEN_MARGIN = 900
MIN_RUN = 300
MAX_STATE = 8 * 1024 * 1024
# OLake needs a little time after its stop to commit, save its state and publish the tables' properties.
STOP_MARGIN = 180
# A source check only connects and lists tables.
CHECK_LIMIT = 600


def add(tar, name, data=None, *, directory=False):
    info = tarfile.TarInfo(name)
    info.uid = info.gid = RUNNER_UID
    info.mtime = int(time.time())
    if directory:
        info.type, info.mode = tarfile.DIRTYPE, 0o755
        tar.addfile(info)
        return
    info.mode, info.size = 0o644, len(data)
    tar.addfile(info, io.BytesIO(data))


def time_limit(settings, issued):
    """REP_RUN_TIMEOUT_SECONDS, but never past the token the platform issued for this run."""
    limit = min(settings.run_timeout, int(issued.get("expiresIn") or 3600) - TOKEN_MARGIN)
    if limit < MIN_RUN:
        raise ReplicationError(503, "The platform's catalog tokens expire too soon for a run. Ask the platform "
                                  "administrator to raise POLARIS_TOKEN_LIFETIME.", "token_lifetime")
    return limit


def safe_members(tar):
    for member in tar.getmembers():
        path = Path(member.name)
        if path.is_absolute() or ".." in path.parts or not (member.isfile() or member.isdir()):
            continue
        yield member


def stage(job, state=None):
    """The launcher's /work: job.json and OLake's state of the previous run."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as out:
        for name in ("state", "out"):
            add(out, name, directory=True)
        if state:
            with tarfile.open(fileobj=io.BytesIO(state)) as source:
                for member in safe_members(source):
                    if member.isdir():
                        add(out, f"state/{member.name}", directory=True)
                    else:
                        add(out, f"state/{member.name}", source.extractfile(member).read())
        add(out, "job.json", json.dumps(job).encode())
    return buffer.getvalue()


def pack_state(directory):
    """state.json from a run's out/state, as a tar the next run gets back."""
    directory = Path(directory)
    if not (directory / "state.json").is_file():
        return None
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as out:
        for path in sorted(directory.rglob("*")):
            if path.is_symlink() or not (path.is_file() or path.is_dir()):
                continue
            out.add(path, arcname=str(path.relative_to(directory)), recursive=False)
    data = buffer.getvalue()
    return data if len(data) <= MAX_STATE else None


def number(value):
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def summarize(directory, database="", namespace=""):
    """The runner's result.json, reduced to what the API shows. Each table carries its catalog address: the
    database and namespace the run wrote to, as it was staged, so a later change of the replication's database or
    namespace does not move the results of earlier runs."""
    path = Path(directory) / "out" / "result.json"
    if not path.exists():
        return {}
    try:
        result = json.loads(path.read_text())
    except ValueError:
        return {}
    summary = {"status": result.get("status"), "olakeVersion": str(result.get("olakeVersion") or "")[:40],
               "error": (result.get("error") or "")[:2000]}
    if result.get("kind") == "check":
        checks = [{"name": str(c.get("name", ""))[:200], "required": bool(c.get("required")),
                   "passed": bool(c.get("passed")), "currentValue": str(c.get("currentValue") or "")[:500],
                   "recommendedValue": str(c.get("recommendedValue") or "")[:500],
                   "description": str(c.get("description") or "")[:1000]}
                  for c in (result.get("checks") or [])[:50] if isinstance(c, dict)]
        streams = [{"name": str(s.get("name", ""))[:127],
                    "primaryKey": [str(k)[:128] for k in s.get("primaryKey") or []],
                    "cursorFields": [str(k)[:128] for k in s.get("cursorFields") or []][:200],
                    "modes": [str(m)[:20] for m in s.get("modes") or []][:6], "columns": number(s.get("columns"))}
                   for s in (result.get("streams") or [])[:1000] if isinstance(s, dict)]
        return {**summary, "connected": bool(result.get("connected")), "ready": bool(result.get("ready")),
                "message": str(result.get("message") or "")[:2000], "checks": checks, "streams": streams}
    tables = [{"name": str(t.get("name", ""))[:127], "database": database, "namespace": namespace,
               "table": str(t.get("table", ""))[:64], "records": number(t.get("records")),
               "replaced": number(t.get("replaced")), "deleteFiles": number(t.get("deleteFiles"))}
              for t in (result.get("tables") or [])[:500] if isinstance(t, dict)]
    published = result.get("published") or {}
    return {**summary, "tables": tables, "recordsRead": number(result.get("recordsRead")),
            "recordsWritten": sum(t["records"] for t in tables),
            "readUpTo": str(result.get("readUpTo") or "")[:64] or None,
            "firstCopyComplete": result.get("firstCopyComplete"),
            "published": {"tables": len(published.get("tables") or []), "errors": (published.get("errors") or [])[:20]}}


class RunManager:
    def __init__(self, settings, store, bridge, secrets, http=None):
        self.settings = settings
        self.store = store
        self.bridge = bridge
        self.secrets = secrets
        self.http = http or httpx.AsyncClient(base_url=settings.launcher_url, timeout=60, trust_env=False,
                                              headers={"X-Launcher-Token": settings.launcher_token})
        self.slots = asyncio.Semaphore(settings.max_runs)
        self.team_slots = {}
        self.tasks = {}
        # Where each unfinished run is ("waiting", "launching" or "running"), and which ones to stop.
        self.phase = {}
        self.stopping = set()
        self.artifacts = settings.state_dir / "artifacts"

    async def close(self):
        for task in self.tasks.values():
            task.cancel()
        await self.http.aclose()

    def recover(self):
        """Runs that were in flight when the extension stopped cannot be followed any more."""
        for run in self.store.unfinished_runs():
            self.store.update_run(run["id"], status="error", finished_at=time.time(),
                                  error="The Replication extension restarted while this run was in progress.")

    def start(self, *, replication, principal, triggered_by, agent="", schedule="", full_refresh=False, kind="sync",
              hosts=None):
        """Queue a run. One replication never runs twice at once: the store refuses a second (409)."""
        run = self.store.create_run(
            replication=replication["id"], team=replication["team"], environment=replication["environment"],
            revision=replication["revision"], full_refresh=int(full_refresh), triggered_by=triggered_by, agent=agent,
            schedule=schedule, kind=kind)
        if run is None:
            raise ReplicationError(409, "This replication is already running.", "run_in_progress")
        self.phase[run["id"]] = "waiting"
        self.tasks[run["id"]] = asyncio.create_task(self.execute(run, replication, principal, hosts or {}))
        self.tasks[run["id"]].add_done_callback(lambda _: self.forget(run["id"]))
        return run

    def forget(self, id):
        self.tasks.pop(id, None)
        self.phase.pop(id, None)
        self.stopping.discard(id)

    async def cancel(self, id):
        """Stop a run in any phase. Waiting, it never reaches the launcher; while the launcher starts it, the
        stop follows as soon as it runs; running, its container is killed."""
        self.stopping.add(id)
        phase = self.phase.get(id)
        if phase == "waiting" and id in self.tasks:
            self.tasks[id].cancel()
        elif phase == "running":
            try:
                await self.http.delete(f"/runs/{id}")
            except httpx.HTTPError as exc:
                raise ReplicationError(503, "The run launcher is unavailable. Try again shortly.",
                                       "unavailable") from exc

    async def wait(self, id, timeout):
        task = self.tasks.get(id)
        if task:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout)
            except TimeoutError:
                pass
        return self.store.run(id)

    async def execute(self, run, replication, principal, hosts):
        id = run["id"]
        team = self.team_slots.setdefault(
            replication["team"], asyncio.Semaphore(min(self.settings.max_runs_per_team, self.settings.max_runs)))
        try:
            # Wait in this order, so a waiting run never holds a slot another team could use.
            async with AsyncExitStack() as held:
                await held.enter_async_context(team)
                await held.enter_async_context(self.slots)
                await self.launch(run, replication, principal, hosts)
        except ReplicationError as exc:
            self.store.update_run(id, status="error", finished_at=time.time(), error=str(exc)[:1000])
        except asyncio.CancelledError:
            self.store.update_run(id, status="cancelled", finished_at=time.time())
            raise
        except Exception as exc:
            LOG.exception("Run %s failed", id)
            self.store.update_run(id, status="error", finished_at=time.time(),
                                  error=f"The run failed unexpectedly ({type(exc).__name__}).")
        self.finished(replication["id"])

    def job(self, run, replication, discovery, limit):
        return {
            "runId": run["id"], "kind": run["kind"], "replicationId": replication["id"],
            "replicationName": replication["name"], "url": f"{self.settings.origin}/#/replications/{replication['id']}",
            "extensionVersion": VERSION, "environment": replication["environment"],
            "warehouse": replication["database"], "namespace": replication["namespace"],
            "catalogUri": discovery["catalog"]["internalUri"],
            "storageEndpoint": discovery["storage"]["internalEndpoint"],
            "publicStorageEndpoint": discovery["storage"].get("endpoint", ""),
            "sourceType": replication["source_type"], "source": replication["source"],
            "tables": replication["tables"], "options": replication["options"],
            "fullRefresh": bool(run["full_refresh"]),
            # The runner stops OLake this many seconds after it starts, so it can save the state and publish.
            "deadline": max(60, limit - STOP_MARGIN),
        }

    async def launch(self, run, replication, principal, hosts):
        id = run["id"]
        discovery = await self.bridge.discovery()
        scope = await self.bridge.scope(principal["id"])
        if replication["database"] not in {d.get("id") for d in scope.get("databases", [])}:
            raise ReplicationError(409, "The replication's database is not in this team and environment any more.",
                                   "database_gone")
        issued = await self.bridge.catalog_token(principal["id"], "write",
                                                 f"replication {replication['name']} {id}"[:120])
        limit = CHECK_LIMIT if run["kind"] == "check" else time_limit(self.settings, issued)
        state = None if run["full_refresh"] or run["kind"] == "check" else self.store.state(replication["id"])
        staged = await asyncio.to_thread(stage, self.job(run, replication, discovery, limit), state)
        self.store.update_run(id, status="running", started_at=time.time(), summary={"principal": principal["id"]})
        # From here the launcher may start the container, so a stop waits until it runs (see cancel).
        self.phase[id] = "launching"
        response = await self.http.post("/runs", json={
            "id": id, "archive": base64.b64encode(staged).decode(), "token": issued["accessToken"],
            "secrets": self.secrets.reveal(replication["secrets"]), "timeout": limit, "hosts": hosts,
        })
        if response.status_code != 202:
            raise ReplicationError(503, "The run could not start. " + response.json().get("error", ""),
                                   "launch_failed")
        self.phase[id] = "running"
        if id in self.stopping:  # stopped while the launcher was starting it
            await self.http.delete(f"/runs/{id}")
        deadline = time.monotonic() + limit + 120
        launched = {}
        while time.monotonic() < deadline:
            await asyncio.sleep(1.5)
            try:
                launched = (await self.http.get(f"/runs/{id}")).json()
            except (httpx.HTTPError, ValueError):
                # A launcher restart or a slow answer: the run's container goes on, so keep asking until the deadline.
                continue
            if launched.get("state") == "finished":
                break
        if launched.get("state") != "finished":
            # Out of time, or the launcher lost track of it: make sure its container stops.
            with suppress(httpx.HTTPError):
                await self.http.delete(f"/runs/{id}")
        summary = await asyncio.to_thread(summarize, self.artifacts / id, replication["database"],
                                          replication["namespace"])
        summary = {**summary, "principal": principal["id"], "timedOut": launched.get("timedOut")}
        reported = summary.get("status")
        if id in self.stopping:
            status, error = "cancelled", "Stopped before it finished. Changes it already committed stay."
        elif launched.get("state") != "finished" or launched.get("timedOut"):
            status, error = "error", f"The run exceeded its time limit of {limit // 60} minutes."
        elif launched.get("exitCode") == 0 and reported in ("success", "incomplete"):
            status, error = reported, ""
        else:
            status = "failed"
            error = summary.get("error") or "OLake reported an error. Read the run log."
        if status in ("success", "incomplete") and run["kind"] == "sync":
            packed = await asyncio.to_thread(pack_state, self.artifacts / id / "out" / "state")
            if packed:
                self.store.save_state(replication["id"], packed, id)
        self.store.update_run(id, status=status, finished_at=time.time(), exit_code=launched.get("exitCode"),
                              summary=summary, error=error[:2000])

    def finished(self, replication_id):
        """Schedules the cleanup of older runs' logs after a run of this replication."""
        task = asyncio.create_task(self.prune(replication_id))
        task.add_done_callback(lambda t: t.cancelled() or not t.exception() or
                               LOG.warning("Pruning %s failed: %s", replication_id, t.exception()))

    async def prune(self, replication_id):
        """Keeps the newest runs with their logs; older runs are removed with their artifacts."""
        for row in self.store.prune_runs(replication_id, self.settings.run_retention):
            await self.discard(row["id"])
            self.store.delete_run(row["id"])

    async def discard(self, id):
        response = await self.http.delete(f"/runs/{id}/artifacts")
        if response.status_code not in (200, 404):
            LOG.warning("The artifacts of %s could not be removed (%s).", id, response.status_code)

    async def logs(self, id, limit=500):
        """The last `limit` lines of a run's log."""
        path = self.artifacts / id / "out" / "run.log"
        if path.exists():
            lines = path.read_text(errors="replace").splitlines()[-limit:]
        else:
            response = await self.http.get(f"/runs/{id}/logs", params={"tail": limit})
            lines = response.text.splitlines() if response.status_code == 200 else []
        # The runner already masks its secrets; this second pass uses the values stored now.
        run = self.store.run(id)
        replication = self.store.replication(run["replication"]) if run else None
        try:
            values = tuple(self.secrets.reveal(replication["secrets"]).values()) if replication else ()
        except ReplicationError:
            values = ()
        return self.secrets.scrub_lines(lines, values)
