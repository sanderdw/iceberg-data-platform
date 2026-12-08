"""Internal HTTP RPC server for sql-worker: spawns & tracks disposable DuckDB query subprocesses."""

import asyncio
import json
import os
import secrets
import sys
import tempfile
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException

from user_portal.sql_worker.job import WorkerJob

ROOT = Path(__file__).resolve().parent.parent.parent


def create_worker_app(worker_token: str | None = None) -> FastAPI:
    token = worker_token if worker_token is not None else os.environ.get("SQL_WORKER_TOKEN", "")
    if len(token) < 32:
        raise RuntimeError("SQL_WORKER_TOKEN must be set to a secret of at least 32 characters.")
    app = FastAPI(title="Iceberg SQL Worker", docs_url=None, redoc_url=None, openapi_url=None)
    active: dict[str, asyncio.subprocess.Process] = {}
    cancelled: set[str] = set()

    # A dependency, so a caller without the token is refused before its request body is read.
    def check_auth(x_worker_token: str | None = Header(default=None)):
        if not secrets.compare_digest(x_worker_token or "", token):
            raise HTTPException(status_code=403, detail="Forbidden")

    @app.get("/health")
    def health():
        return {"status": "ok", "active": len(active)}

    @app.post("/run", dependencies=[Depends(check_auth)])
    async def run_query(req: WorkerJob):
        with tempfile.TemporaryDirectory(prefix="sql-runner-") as home:
            env = {
                "PATH": os.defpath,
                "HOME": home,
                "PYTHONPATH": str(ROOT),
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            if ext_dir := os.environ.get("DUCKDB_EXTENSION_DIRECTORY"):
                env["DUCKDB_EXTENSION_DIRECTORY"] = ext_dir

            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "user_portal.sql_worker.runner",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=home,
                env=env,
            )
            active[req.queryId] = proc
            try:
                stdout, _stderr = await asyncio.wait_for(
                    proc.communicate(json.dumps(req.model_dump()).encode("utf-8")),
                    timeout=req.timeout,
                )
            except TimeoutError:
                proc.kill()
                await proc.wait()
                return {
                    "ok": False,
                    "error": f"Query exceeded {req.timeout} seconds and was stopped.",
                    "errorCode": "query_timeout",
                }
            finally:
                active.pop(req.queryId, None)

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
