"""Keep asynchronous execution ownership until outstanding writes are settled."""

import asyncio
from collections.abc import Callable


async def finish_write[T, **P](write: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> T:
    """Propagate cancellation only after the blocking operation has actually returned.

    Cancelling the asyncio future does not stop a running worker thread. Releasing
    the run lock earlier lets a late write undo recovery, even after shutdown.
    """
    worker = asyncio.create_task(asyncio.to_thread(write, *args, **kwargs))
    cancelled = None
    while not worker.done():
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError as exc:
            # A second cancellation during server shutdown must also wait.
            cancelled = exc
    result = worker.result()
    if cancelled is not None:
        raise cancelled
    return result
