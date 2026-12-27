"""Bound concurrent trials on one workstation, including independent CLI processes."""

import asyncio
import fcntl
from contextlib import asynccontextmanager
from pathlib import Path

HOST_SLOTS = 4


@asynccontextmanager
async def trial_slot(directory: Path, ready: asyncio.Event):
    """The OS releases the slot even if a worker dies. Never unlink live lock files."""
    delay = 0.02
    while True:
        await ready.wait()
        for index in range(HOST_SLOTS):
            with (directory / f"slot-{index}.lck").open("a") as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                yield
                return
        await asyncio.sleep(delay)
        delay = min(0.25, delay * 1.5)
