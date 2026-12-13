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
    return f"cp-{repo.check_mode(mode)}"


def _guard(user_id: int) -> asyncio.Lock:
    uid = int(user_id)
    lock = _user_locks.get(uid)
    if lock is None:
        if len(_user_locks) > 5000:
            unlocked = [k for k, v in _user_locks.items() if not v.locked()]
            for k in unlocked[: (len(unlocked) // 2) + 1]:
                _user_locks.pop(k, None)
        lock = _user_locks[uid] = asyncio.Lock()
    return lock


async def get_active(user_id: int) -> dict | None:
    uid = int(user_id)
    if uid <= 0:
        return None
    doc, _ = await repo.load_lock(uid)
    return doc


async def acquire(
    user_id: int,
    mode: str,
    chat_id: int,
    requester_thread: str,
    *,
    resume: bool = False,
) -> LockResult:
    mode = repo.check_mode(mode)
    uid = int(user_id)
    if uid <= 0 or int(chat_id) != uid:
        return LockResult(DENIED, None)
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
            return LockResult(ERROR, None)
        except StorageError as exc:
            logger.warning("mode lock acquire failed closed: %s", exc)
            return LockResult(ERROR, None)


async def release(user_id: int, *, token: str | None = None) -> bool:
    uid = int(user_id)
    if uid <= 0:
        return False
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
