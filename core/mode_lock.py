"""Exclusive companion-mode lock (database-backed, atomic).

Rules enforced here
-------------------
* A user may have **at most one** active companion mode (Girlfriend *or* Boyfriend).
* The lock is owned by one specific companion chat - ``(chat_id, thread_id)``. A different
  chat/thread (including a brand-new one) can never activate any companion mode while the
  lock exists; it must resume the owner or release first.
* The lock lives in the database, so it survives restarts. Writes use compare-and-set
  (Firebase ``If-Match`` ETag), so two simultaneous activations cannot both succeed - not
  even from two bot processes. An in-process per-user ``asyncio.Lock`` is only an
  optimisation to reduce CAS contention.
* If the lock cannot be verified (storage outage) activation FAILS CLOSED.

Assistant mode needs no lock: it is the default for every new chat.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass

from core import repository as repo
from core.storage import StorageError

logger = logging.getLogger("synva")

ACQUIRED = "acquired"
ALREADY_ACTIVE = "already_active"
RESUMED = "resumed"
DENIED = "denied"
ERROR = "error"

_CAS_ATTEMPTS = 6
_user_locks: dict[int, asyncio.Lock] = {}


@dataclass(frozen=True)
class LockResult:
    status: str
    lock: dict | None = None

    @property
    def ok(self) -> bool:
        return self.status in (ACQUIRED, ALREADY_ACTIVE, RESUMED)


def companion_thread_id(mode: str) -> str:
    """Stable id of the single persisted conversation belonging to *mode*."""
    return f"cp-{repo.check_mode(mode)}"


def _guard(user_id: int) -> asyncio.Lock:
    uid = int(user_id)
    lock = _user_locks.get(uid)
    if lock is None:
        if len(_user_locks) > 5000:
            _user_locks.clear()
        lock = _user_locks[uid] = asyncio.Lock()
    return lock


async def get_active(user_id: int) -> dict | None:
    """Return the persisted lock document, or None when no companion mode is active."""
    doc, _ = await repo.load_lock(int(user_id))
    return doc


async def acquire(
    user_id: int,
    mode: str,
    chat_id: int,
    requester_thread: str,
    *,
    resume: bool = False,
) -> LockResult:
    """Try to activate *mode* for the requesting chat.

    ``requester_thread`` is the thread id of the session asking. Activation succeeds only
    when no lock exists, or when the requester *is* the lock owner. ``resume=True`` is the
    explicit "go back to my active companion chat" path and succeeds for the same mode in
    the same Telegram chat.
    """
    mode = repo.check_mode(mode)
    uid = int(user_id)
    async with _guard(uid):
        try:
            for _ in range(_CAS_ATTEMPTS):
                current, etag = await repo.load_lock(uid)
                if current is not None:
                    owner_ok = (
                        current.get("mode") == mode
                        and int(current.get("chat_id") or 0) == int(chat_id)
                        and (resume or current.get("thread_id") == requester_thread)
                    )
                    if owner_ok:
                        return LockResult(RESUMED if resume else ALREADY_ACTIVE, current)
                    return LockResult(DENIED, current)
                doc = {
                    "mode": mode,
                    "chat_id": int(chat_id),
                    "thread_id": companion_thread_id(mode),
                    "token": secrets.token_hex(8),
                    "acquired_at": int(time.time()),
                }
                if await repo.cas_put_lock(uid, doc, etag):
                    return LockResult(ACQUIRED, doc)
                # lost the race: another writer created/changed it; re-read and decide
            return LockResult(ERROR, None)
        except StorageError as exc:
            logger.warning("mode lock acquire failed closed: %s", exc)
            return LockResult(ERROR, None)


async def release(user_id: int, *, token: str | None = None) -> bool:
    """Release the user's companion lock. Returns True if a lock was removed.

    The conversation history is deliberately NOT touched - releasing a mode never
    deletes anything.
    """
    uid = int(user_id)
    async with _guard(uid):
        try:
            for _ in range(_CAS_ATTEMPTS):
                current, etag = await repo.load_lock(uid)
                if current is None:
                    return False
                if token is not None and current.get("token") != token:
                    return False
                if await repo.cas_delete_lock(uid, etag):
                    return True
            return False
        except StorageError as exc:
            logger.warning("mode lock release failed: %s", exc)
            return False
