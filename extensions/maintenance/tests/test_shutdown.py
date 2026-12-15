"""Shutdown must leave both the run status and in-flight table health writes intact."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from maintenance.runs import RunManager
from maintenance.store import Store
from tests.conftest import settings


def test_close_waits_for_table_health_transaction(tmp_path):
    store = Store(tmp_path / "state.sqlite")
    writing, finish, closing = Event(), Event(), Event()

    def results():
        yield {"name": "sales", "status": "ok"}
        writing.set()  # The insert is complete, but the transaction has not committed.
        assert finish.wait(5)

    def close():
        closing.set()
        store.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        write = pool.submit(store.record_tables, "db", {"kind": "inspect", "id": "run"}, results(), "inspect", True)
        assert writing.wait(5)
        shutdown = pool.submit(close)
        try:
            assert closing.wait(5)
            with pytest.raises(TimeoutError):
                shutdown.result(timeout=0.1)
        finally:
            finish.set()
        write.result()
        shutdown.result()

    reopened = Store(store.path)
    try:
        assert reopened.table("db", "sales")["last_run"] == "run"
    finally:
        reopened.close()


def test_shutdown_records_run_cancellation_before_returning(tmp_path):
    store = Store(tmp_path / "state.sqlite")

    async def run():
        manager = RunManager(settings(tmp_path, max_runs=1), store, None, None)
        async with manager.slots:
            # Hold the only slot so the run is waiting when shutdown starts.
            queued = manager.start(database="db", team="team", environment="dev", kind="inspect",
                                   dry_run=True, tables=[], principal={}, triggered_by="test")
            await asyncio.sleep(0)
            await manager.close()
            assert store.run(queued["id"])["status"] == "cancelled"

    try:
        asyncio.run(run())
    finally:
        store.close()
