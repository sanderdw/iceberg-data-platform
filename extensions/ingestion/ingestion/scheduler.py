"""Cron schedules in UTC. A due schedule starts a run unless the ingestion is still running."""

import asyncio
import logging
import time

from croniter import croniter

from .errors import IngestionError

LOG = logging.getLogger(__name__)


class Scheduler:
    def __init__(self, services, interval=20):
        self.services = services
        self.interval = interval

    async def tick(self, now=None):
        now = now or time.time()
        store = self.services.store
        started = []
        for schedule in store.due_schedules(now):
            next_run = croniter(schedule["cron"], now).get_next(float)
            ingestion = store.ingestion(schedule["ingestion"])
            if ingestion is None or store.active_run(ingestion["id"]):
                # Never overlap a run of the same ingestion: skip this time.
                store.update_schedule(schedule["ingestion"], next_run_at=next_run)
                continue
            try:
                run = await self.services.start_run(ingestion, triggered_by="schedule", schedule=schedule["cron"])
                store.update_schedule(schedule["ingestion"], next_run_at=next_run, last_run=run["id"])
                started.append(run["id"])
            except IngestionError as exc:
                # A revoked environment or a missing secret: try again at the next time, and say why.
                LOG.warning("The schedule of %s did not start: %s", schedule["ingestion"], exc.code)
                store.update_schedule(schedule["ingestion"], next_run_at=next_run)
        return started

    async def loop(self):
        while True:
            try:
                await self.tick()
            except Exception:
                LOG.exception("Scheduler tick failed")
            await asyncio.sleep(self.interval)
