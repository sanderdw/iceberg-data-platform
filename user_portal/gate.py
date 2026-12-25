"""Which requests of the user gateway may run at the same time."""

import asyncio
from contextlib import asynccontextmanager


class Gate:
    """A first-come reader/writer lock: reads run together, everything else runs alone.

    A waiting change holds the turn: it waits only for the reads already running, and later requests queue
    behind it. At most `readers` reads run at once, which leaves worker threads for health checks and SQL.
    """

    def __init__(self, readers):
        self._slots = asyncio.Semaphore(readers)
        self._turn = asyncio.Lock()
        self._idle = asyncio.Event()
        self._idle.set()
        self._reading = 0

    @asynccontextmanager
    async def shared(self):
        async with self._slots:
            async with self._turn:
                self._reading += 1
                self._idle.clear()
            try:
                yield
            finally:
                self._reading -= 1
                if not self._reading:
                    self._idle.set()

    @asynccontextmanager
    async def exclusive(self):
        async with self._turn:
            await self._idle.wait()
            yield
