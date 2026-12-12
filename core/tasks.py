"""Fire-and-forget task helper that keeps strong references.

``asyncio.create_task`` only keeps a weak reference to the task, so un-referenced
background work can be garbage-collected mid-flight. ``spawn`` fixes that and logs
(redacted) failures instead of silently dropping them.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

from core import config

logger = logging.getLogger("synva")
_live: set[asyncio.Task] = set()


def spawn(coro: Coroutine[Any, Any, Any], *, name: str | None = None) -> asyncio.Task:
    task = asyncio.create_task(coro, name=name)
    _live.add(task)
    task.add_done_callback(_done)
    return task


def _done(task: asyncio.Task) -> None:
    _live.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("Background task %s failed: %s", task.get_name(), config.redact_secret(repr(exc)))


async def cancel_all(timeout: float = 5.0) -> None:
    pending = [t for t in _live if not t.done()]
    for t in pending:
        t.cancel()
    if pending:
        await asyncio.wait(pending, timeout=timeout)
