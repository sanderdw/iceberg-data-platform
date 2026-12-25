"""Internal HTTP RPC server for sql-worker: spawns & tracks disposable DuckDB query subprocesses."""

import asyncio
import json
import os
import secrets
import sys
import tempfile
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException

from user_portal.sql_worker.job import WorkerJob

ROOT = Path(__file__).resolve().parent.parent.parent


class Runner:
    """One runner process and its private directory. It runs one job at most, then ends."""

    def __init__(self, home: tempfile.TemporaryDirectory, proc: asyncio.subprocess.Process):
        self.home = home
        self.proc = proc
        self.started = time.monotonic()

    @classmethod
    async def start(cls, *args: str) -> Runner:
        home = tempfile.TemporaryDirectory(prefix="sql-runner-")
        env = {
            "PATH": os.defpath,
            "HOME": home.name,
            "PYTHONPATH": str(ROOT),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        if ext_dir := os.environ.get("DUCKDB_EXTENSION_DIRECTORY"):
            env["DUCKDB_EXTENSION_DIRECTORY"] = ext_dir
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "user_portal.sql_worker.runner",
                *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=home.name,
                env=env,
            )
        except BaseException:
            home.cleanup()
            raise
        return cls(home, proc)

    async def stop(self):
        try:
            with suppress(ProcessLookupError):
                self.proc.kill()
            await self.proc.wait()
        finally:
            self.home.cleanup()


class Spare:
    """At most one runner started ahead of the next query, to save that query the start-up time.

    It is started when the last running query ends and knows nothing about any query or user until `take` gives it
    away, once. So it never exists beside a query and takes no memory or CPU from one.
    Without a spare, or when it does not answer, the caller starts a runner for the query.
    """

    # Start-up takes about a second; a spare that takes longer than this is given up.
    START_SECONDS = 10.0
    # A spare that has started answers at once.
    ANSWER_SECONDS = 1.0

    def __init__(self, idle_seconds: float):
        # A spare that no query took ends after this long, so an unused worker holds no memory for it. 0: no spare.
        self._idle_seconds = idle_seconds
        self._runner: Runner | None = None
        self._task: asyncio.Task | None = None
        self._queries = 0
        self._closed = False

    def take(self) -> Runner | None:
        """The spare, for this query only: nothing is awaited between reading and clearing it."""
        self._queries += 1
        return self._remove()

    def query_ended(self):
        self._queries -= 1
        if self._queries == 0 and self._idle_seconds > 0 and not self._closed:
            self._task = asyncio.create_task(self._keep())

    def _remove(self) -> Runner | None:
        runner, self._runner = self._runner, None
        if self._task:
            self._task.cancel()
        return runner

    async def _keep(self):
        try:
            self._runner = runner = await Runner.start("--spare")
        except OSError:
            return
        await asyncio.sleep(self._idle_seconds)
        self._runner = None
        await runner.stop()

    async def answers(self, runner: Runner) -> bool:
        """Whether a taken spare is alive and ready. It has not received the job, so it can still be replaced."""
        wait = max(self.ANSWER_SECONDS, runner.started + self.START_SECONDS - time.monotonic())
        try:
            runner.proc.stdin.write(b"\n")
            return await asyncio.wait_for(runner.proc.stdout.readline(), wait) == b"ready\n"
        except (TimeoutError, OSError, RuntimeError):  # uvloop raises a RuntimeError for a process that has ended.
            return False

    async def close(self):
        self._closed = True
        if runner := self._remove():
            await runner.stop()
        if self._task:
            await asyncio.wait([self._task])


def create_worker_app(worker_token: str | None = None) -> FastAPI:
    token = worker_token if worker_token is not None else os.environ.get("SQL_WORKER_TOKEN", "")
    if len(token) < 32:
        raise RuntimeError("SQL_WORKER_TOKEN must be set to a secret of at least 32 characters.")
    active: dict[str, asyncio.subprocess.Process] = {}
    cancelled: set[str] = set()
    spare = Spare(float(os.environ.get("SQL_SPARE_SECONDS") or 900))

    @asynccontextmanager
    async def lifespan(app):
        yield
        await spare.close()

    app = FastAPI(title="Iceberg SQL Worker", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.spare = spare

    # A dependency, so a caller without the token is refused before its request body is read.
    def check_auth(x_worker_token: str | None = Header(default=None)):
        if not secrets.compare_digest(x_worker_token or "", token):
            raise HTTPException(status_code=403, detail="Forbidden")

    @app.get("/health")
    def health():
        return {"status": "ok", "active": len(active)}

    @app.post("/run", dependencies=[Depends(check_auth)])
    async def run_query(req: WorkerJob):
        runner, stdout = spare.take(), b""
        try:
            async with asyncio.timeout(req.timeout):
                if runner:
                    active[req.queryId] = runner.proc
                    if not await spare.answers(runner):
                        active.pop(req.queryId, None)
                        await runner.stop()
                        runner = None
                # A query cancelled while it waited for the spare has no process to run in and needs none.
                if req.queryId not in cancelled:
                    if runner is None:
                        runner = await Runner.start()
                        active[req.queryId] = runner.proc
                    stdout, _stderr = await runner.proc.communicate(json.dumps(req.model_dump()).encode("utf-8"))
        except TimeoutError:
            return {
                "ok": False,
                "error": f"Query exceeded {req.timeout} seconds and was stopped.",
                "errorCode": "query_timeout",
            }
        finally:
            active.pop(req.queryId, None)
            try:
                if runner:
                    await runner.stop()
            finally:
                spare.query_ended()

        if req.queryId in cancelled:
            cancelled.discard(req.queryId)
            return {"ok": False, "error": "Query was cancelled.", "errorCode": "cancelled"}

        if not stdout:
            return {
                "ok": False,
                "error": "Query worker ended without a result (out of memory or killed).",
                "errorCode": "worker_error",
            }
        try:
            return json.loads(stdout.decode("utf-8"))
        except ValueError:
            return {
                "ok": False,
                "error": "Query worker returned an unreadable response.",
                "errorCode": "worker_error",
            }

    @app.post("/cancel/{query_id}", dependencies=[Depends(check_auth)])
    async def cancel_query(query_id: str):
        proc = active.get(query_id)
        if not proc:
            return {"cancelled": False}
        cancelled.add(query_id)
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        return {"cancelled": True}

    return app
