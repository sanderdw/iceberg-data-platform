"""Run orchestration: stage a job, launch it in isolation, and keep its result.

A run always executes as the team's automation principal for the environment, with one catalog
token from the Bridge: `read` for a profile, `write` for training and scoring. The platform sets the
token's lifetime (POLARIS_TOKEN_LIFETIME, one hour by default), and a run ends well within it.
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

from .errors import MlError

LOG = logging.getLogger(__name__)
RUNNER_UID = 10001
# A run ends this long before its token expires, so its last catalog calls still work.
TOKEN_MARGIN = 900
MIN_RUN = 300
MAX_RESULT = 32 * 1024 * 1024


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


def stage(job):
    """The launcher's /work: job.json and an empty out/."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as out:
        add(out, "out", directory=True)
        add(out, "job.json", json.dumps(job).encode())
    return buffer.getvalue()


def time_limit(settings, issued):
    """ML_RUN_TIMEOUT_SECONDS, but never past the token the platform issued for this run."""
    limit = min(settings.run_timeout, int(issued.get("expiresIn") or 3600) - TOKEN_MARGIN)
    if limit < MIN_RUN:
        raise MlError(503, "The platform's catalog tokens expire too soon for a run. Ask the platform administrator "
                           "to raise POLARIS_TOKEN_LIFETIME.", "token_lifetime")
    return limit


def outcome(directory):
    """The runner's result.json, or None."""
    path = Path(directory) / "out" / "result.json"
    if not path.exists() or path.stat().st_size > MAX_RESULT:
        return None
    try:
        return json.loads(path.read_text())
    except ValueError:
        return None


class RunManager:
    def __init__(self, settings, store, bridge, http=None):
        self.settings = settings
        self.store = store
        self.bridge = bridge
        self.http = http or httpx.AsyncClient(base_url=settings.launcher_url, timeout=60, trust_env=False,
                                              headers={"X-Launcher-Token": settings.launcher_token})
        self.slots = asyncio.Semaphore(settings.max_runs)
        self.team_slots = {}
        self.tasks = {}
        self.phase = {}
        self.stopping = set()
        self.artifacts = settings.state_dir / "artifacts"
        # Called with (run, result) after a run succeeded, before it is marked so: services create the model.
        self.on_success = {}

    async def close(self):
        for task in self.tasks.values():
            task.cancel()
        await self.http.aclose()

    def recover(self):
        """Runs that were in flight when the extension stopped cannot be followed any more."""
        for run in self.store.unfinished_runs():
            self.store.update_run(run["id"], status="error", finished_at=time.time(),
                                  error="The Machine Learning extension restarted while this run was in progress.")

    def start(self, run, principal, job, access):
        """Launch a queued run (already in the store) in the background."""
        self.phase[run["id"]] = "waiting"
        self.tasks[run["id"]] = asyncio.create_task(self.execute(run, principal, job, access))
        self.tasks[run["id"]].add_done_callback(lambda _: self.forget(run["id"]))
        return run

    def forget(self, id):
        self.tasks.pop(id, None)
        self.phase.pop(id, None)
        self.stopping.discard(id)

    async def cancel(self, id):
        self.stopping.add(id)
        phase = self.phase.get(id)
        if phase == "waiting" and id in self.tasks:
            self.tasks[id].cancel()
        elif phase == "running":
            try:
                await self.http.delete(f"/runs/{id}")
            except httpx.HTTPError as exc:
                raise MlError(503, "The run launcher is unavailable. Try again shortly.", "unavailable") from exc

    async def wait(self, id, timeout):
        task = self.tasks.get(id)
        if task:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout)
            except TimeoutError:
                pass
        return self.store.run(id)

    async def execute(self, run, principal, job, access):
        id = run["id"]
        team = self.team_slots.setdefault(
            run["team"], asyncio.Semaphore(min(self.settings.max_runs_per_team, self.settings.max_runs)))
        try:
            # Wait in this order, so a waiting run never holds a slot another team could use.
            async with AsyncExitStack() as held:
                await held.enter_async_context(team)
                await held.enter_async_context(self.slots)
                await self.launch(run, principal, job, access)
        except MlError as exc:
            self.store.update_run(id, status="error", finished_at=time.time(), error=str(exc)[:1000])
        except asyncio.CancelledError:
            self.store.update_run(id, status="cancelled", finished_at=time.time())
            raise
        except Exception as exc:
            LOG.exception("Run %s failed", id)
            self.store.update_run(id, status="error", finished_at=time.time(),
                                  error=f"The run failed unexpectedly ({type(exc).__name__}).")
        await self.prune(run["team"])

    async def prune(self, team):
        """Removes the artifacts (the log and the runner's output) of the team's runs past its newest
        `run_retention`. Their rows, results and models stay; get_run_logs then returns no lines."""
        for row in self.store.logged_runs_beyond(team, self.settings.run_retention):
            try:
                response = await self.http.delete(f"/runs/{row['id']}/artifacts")
                if response.status_code not in (200, 404):
                    LOG.warning("The artifacts of %s could not be removed (%s).", row["id"], response.status_code)
            except httpx.HTTPError as exc:
                LOG.warning("The artifacts of %s could not be removed: %s", row["id"], exc)
                return

    async def launch(self, run, principal, job, access):
        id = run["id"]
        discovery = await self.bridge.discovery()
        issued = await self.bridge.catalog_token(principal["id"], access, f"ml {run['kind']} {id}"[:120])
        limit = time_limit(self.settings, issued)
        job = {**job, "runId": id, "catalogUri": discovery["catalog"]["internalUri"],
               "storageEndpoint": discovery["storage"]["internalEndpoint"]}
        staged = await asyncio.to_thread(stage, job)
        self.store.update_run(id, status="running", started_at=time.time())
        self.phase[id] = "launching"
        response = await self.http.post("/runs", json={
            "id": id, "archive": base64.b64encode(staged).decode(), "token": issued["accessToken"], "timeout": limit})
        if response.status_code != 202:
            raise MlError(503, "The run could not start. " + response.json().get("error", ""), "launch_failed")
        self.phase[id] = "running"
        if id in self.stopping:
            await self.http.delete(f"/runs/{id}")
        deadline = time.monotonic() + limit + 120
        launched = {}
        while time.monotonic() < deadline:
            await asyncio.sleep(1.0)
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
        found = await asyncio.to_thread(outcome, self.artifacts / id) or {}
        summary = {**(self.store.run(id)["summary"] or {}), "timedOut": bool(launched.get("timedOut"))}
        if id in self.stopping:
            status, error = "cancelled", "Stopped before it finished."
        elif launched.get("state") != "finished" or launched.get("timedOut"):
            status, error = "error", f"The run exceeded its time limit of {limit // 60} minutes."
        elif launched.get("exitCode") == 0 and found.get("status") == "success":
            status, error = "success", ""
        elif launched.get("exitCode") == 137:
            status, error = "error", ("The run ran out of memory and was stopped. A platform administrator can raise "
                                      "RUN_MEMORY (runs.memory on Kubernetes), or train on fewer rows (ML_MAX_ROWS).")
        else:
            status, error = "failed", found.get("error") or "The run failed. Read its log."
            summary["errorCode"] = found.get("errorCode")
        if status == "success":
            result = found.get("result") or {}
            self.store.save_result(id, result)
            summary.update(result.get("summary") or {})
            hook = self.on_success.get(run["kind"])
            if hook:
                summary.update(await hook(self.store.run(id), result) or {})
        self.store.update_run(id, status=status, finished_at=time.time(), exit_code=launched.get("exitCode"),
                              summary=summary, error=error[:2000])

    async def logs(self, id, limit=500):
        path = self.artifacts / id / "out" / "run.log"
        if path.exists():
            return path.read_text(errors="replace").splitlines()[-limit:]
        response = await self.http.get(f"/runs/{id}/logs", params={"tail": limit})
        return response.text.splitlines()[-limit:] if response.status_code == 200 else []
