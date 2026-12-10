"""Run orchestration: stage an ingestion, launch it in isolation, and keep its results and dlt state.

A run always executes as the team's automation principal for the ingestion's environment, with one
`write` catalog token from the Bridge. The platform sets the token's lifetime (POLARIS_TOKEN_LIFETIME,
one hour by default), and a run must end well within it. Source secrets are decrypted only to hand
them to the launcher, which puts them in the run container's environment.

dlt keeps its state (incremental cursors) and schemas in its pipelines folder. The run writes dlt's
own tables to its local disk, never to the team's namespace, so this extension keeps that folder
between runs: the state of the last successful run is staged into the next one.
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
from .errors import IngestionError

LOG = logging.getLogger(__name__)
RUNNER_UID = 10001
# A run ends this long before its token expires, so its last catalog calls and the metadata publish still work.
TOKEN_MARGIN = 900
MIN_RUN = 300
MAX_STATE = 8 * 1024 * 1024
# A preview fetches for at most PREVIEW_FETCH seconds; its container stops after PREVIEW_TIMEOUT.
PREVIEW_FETCH = 60
PREVIEW_TIMEOUT = 180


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
    """ING_RUN_TIMEOUT_SECONDS, but never past the token the platform issued for this run."""
    limit = min(settings.run_timeout, int(issued.get("expiresIn") or 3600) - TOKEN_MARGIN)
    if limit < MIN_RUN:
        raise IngestionError(503, "The platform's catalog tokens expire too soon for a run. Ask the platform "
                                  "administrator to raise POLARIS_TOKEN_LIFETIME.", "token_lifetime")
    return limit


def safe_members(tar):
    for member in tar.getmembers():
        path = Path(member.name)
        if path.is_absolute() or ".." in path.parts or not (member.isfile() or member.isdir()):
            continue
        yield member


def stage(job, state=None):
    """The launcher's /work: job.json and the dlt state of the previous successful run."""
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
    """state.json and schemas/ from a run's out/state, as a tar the next run gets back."""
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


def result_file(directory):
    path = Path(directory) / "out" / "result.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except ValueError:
        return {}


def text(value, limit=200):
    return str(value if value is not None else "")[:limit]


def written(table):
    """One table of the runner's result as the API shows it: its catalog address, rows, columns and warnings."""
    return {
        "database": text(table.get("database")), "namespace": text(table.get("namespace")),
        "table": text(table.get("table")), "rows": int(table.get("rows") or 0),
        "columns": [{"name": text(c.get("name")), "type": text(c.get("type"), 40)}
                    for c in (table.get("columns") or [])[:300] if isinstance(c, dict)],
        "warnings": [{"code": text(w.get("code"), 40), "message": text(w.get("message"), 1000),
                      "columns": [text(c) for c in (w.get("columns") or [])[:100]]}
                     for w in (table.get("warnings") or [])[:10] if isinstance(w, dict)],
    }


def summarize(directory):
    """The runner's result.json, reduced to what the API shows."""
    result = result_file(directory)
    if not result:
        return {}
    tables = [written(t) for t in result.get("tables", [])[:500] if isinstance(t, dict)]
    published = result.get("published") or {}
    return {
        "loadId": result.get("loadId"), "dltVersion": result.get("dltVersion"), "tables": tables,
        "rows": sum(t["rows"] for t in tables),
        "published": {"tables": len(published.get("tables") or []), "errors": (published.get("errors") or [])[:20]},
        "error": (result.get("error") or "")[:2000],
    }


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
                                  error="The Ingestion extension restarted while this run was in progress.")

    def start(self, *, ingestion, principal, triggered_by, agent="", schedule="", full_refresh=False, preview=0):
        """Queue a run, or with `preview` (rows per table) a preview. One ingestion never runs twice at once: the
        store refuses a second (409)."""
        run = self.store.create_run(
            ingestion=ingestion["id"], team=ingestion["team"], environment=ingestion["environment"],
            revision=ingestion["revision"], full_refresh=int(full_refresh), triggered_by=triggered_by, agent=agent,
            schedule=schedule, summary={"preview": preview} if preview else {})
        if run is None:
            raise IngestionError(409, "This ingestion is already running.", "run_in_progress")
        self.phase[run["id"]] = "waiting"
        self.tasks[run["id"]] = asyncio.create_task(self.execute(run, ingestion, principal))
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
                raise IngestionError(503, "The run launcher is unavailable. Try again shortly.", "unavailable") from exc

    async def wait(self, id, timeout):
        task = self.tasks.get(id)
        if task:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout)
            except TimeoutError:
                pass
        return self.store.run(id)

    async def execute(self, run, ingestion, principal):
        id = run["id"]
        team = self.team_slots.setdefault(
            ingestion["team"], asyncio.Semaphore(min(self.settings.max_runs_per_team, self.settings.max_runs)))
        try:
            # Wait in this order, so a waiting run never holds a slot another team could use.
            async with AsyncExitStack() as held:
                await held.enter_async_context(team)
                await held.enter_async_context(self.slots)
                await self.launch(run, ingestion, principal)
        except IngestionError as exc:
            self.store.update_run(id, status="error", finished_at=time.time(), error=str(exc)[:1000])
        except asyncio.CancelledError:
            self.store.update_run(id, status="cancelled", finished_at=time.time())
            raise
        except Exception as exc:
            LOG.exception("Run %s failed", id)
            self.store.update_run(id, status="error", finished_at=time.time(),
                                  error=f"The run failed unexpectedly ({type(exc).__name__}).")
        self.finished(ingestion["id"])

    def job(self, run, ingestion, discovery):
        preview = run["summary"].get("preview")
        return {
            "runId": run["id"], "ingestionId": ingestion["id"], "ingestionName": ingestion["name"],
            "url": f"{self.settings.origin}/#/ingestions/{ingestion['id']}", "extensionVersion": VERSION,
            "environment": ingestion["environment"], "warehouse": ingestion["database"],
            "namespace": ingestion["namespace"], "catalogUri": discovery["catalog"]["internalUri"],
            "storageEndpoint": discovery["storage"]["internalEndpoint"], "sourceType": ingestion["source_type"],
            "source": ingestion["source"], "resources": ingestion["resources"],
            "allowPrivate": self.settings.allow_private, "fullRefresh": bool(run["full_refresh"]),
            "maxDownload": self.settings.max_download,
            "preview": {"limit": preview, "seconds": PREVIEW_FETCH} if preview else None,
        }

    async def launch(self, run, ingestion, principal):
        id = run["id"]
        discovery = await self.bridge.discovery()
        scope = await self.bridge.scope(principal["id"])
        if ingestion["database"] not in {d.get("id") for d in scope.get("databases", [])}:
            raise IngestionError(409, "The ingestion's database is not in this team and environment any more.",
                                 "database_gone")
        preview = run["summary"].get("preview")
        # A preview writes nothing, so it gets a read token: the catalog itself refuses a write.
        access, what = ("read", "preview") if preview else ("write", "ingestion")
        issued = await self.bridge.catalog_token(principal["id"], access, f"{what} {ingestion['name']} {id}"[:120])
        limit = time_limit(self.settings, issued)
        if preview:
            limit = min(limit, PREVIEW_TIMEOUT)
        state = None if run["full_refresh"] else self.store.state(ingestion["id"])
        staged = await asyncio.to_thread(stage, self.job(run, ingestion, discovery), state)
        kept = {"principal": principal["id"], **({"preview": preview} if preview else {})}
        self.store.update_run(id, status="running", started_at=time.time(), summary=kept)
        # From here the launcher may start the container, so a stop waits until it runs (see cancel).
        self.phase[id] = "launching"
        response = await self.http.post("/runs", json={
            "id": id, "archive": base64.b64encode(staged).decode(), "token": issued["accessToken"],
            "secrets": self.secrets.reveal(ingestion["secrets"]), "timeout": limit,
        })
        if response.status_code != 202:
            raise IngestionError(503, "The run could not start. " + response.json().get("error", ""), "launch_failed")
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
        summary = await asyncio.to_thread(summarize, self.artifacts / id)
        summary = {**summary, **kept, "timedOut": launched.get("timedOut")}
        if id in self.stopping:
            status, error = "cancelled", "Stopped before it finished. Tables it already loaded keep their new rows."
        elif launched.get("state") != "finished" or launched.get("timedOut"):
            status, error = "error", f"The {'preview' if preview else 'run'} exceeded its time limit of " \
                                     f"{limit // 60} minutes."
        elif launched.get("exitCode") == 0:
            status, error = "success", ""
        elif launched.get("exitCode") == 137:  # SIGKILL; not stopped and not timed out, so out of memory
            status, error = "error", ("The run ran out of memory and was stopped. A platform administrator can "
                                      "raise RUN_MEMORY (runs.memory on Kubernetes).")
        else:
            status, error = "failed", summary.get("error") or "dlt reported an error. Read the run log."
        if status == "success" and not preview:
            packed = await asyncio.to_thread(pack_state, self.artifacts / id / "out" / "state")
            if packed:
                self.store.save_state(ingestion["id"], packed, id)
        self.store.update_run(id, status=status, finished_at=time.time(), exit_code=launched.get("exitCode"),
                              summary=summary, error=error[:2000])

    def finished(self, ingestion_id):
        """Schedules the cleanup of older runs' logs after a run of this ingestion."""
        task = asyncio.create_task(self.prune(ingestion_id))
        task.add_done_callback(lambda t: t.cancelled() or not t.exception() or
                               LOG.warning("Pruning %s failed: %s", ingestion_id, t.exception()))

    async def prune(self, ingestion_id):
        """Keeps the newest runs with their logs; older runs are removed with their artifacts."""
        for row in self.store.prune_runs(ingestion_id, self.settings.run_retention):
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
        ingestion = self.store.ingestion(run["ingestion"]) if run else None
        try:
            values = tuple(self.secrets.reveal(ingestion["secrets"]).values()) if ingestion else ()
        except IngestionError:
            values = ()
        return self.secrets.scrub_lines(lines, values)
