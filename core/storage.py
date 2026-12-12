"""Storage backends: one interface, Firebase for production and memory for fallback/tests.

``get`` returns ``(value, etag)``; ``put``/``delete`` accept ``etag=`` for atomic
compare-and-set (Firebase honours ``If-Match``; the memory backend emulates it with a
per-path version counter). Failures raise :class:`StorageError` - never ``None`` - so
callers cannot mistake an outage for an empty node.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any, Protocol

from core import config, database
from core.database import StorageError

NULL_ETAG = "null_etag"
_BAD_SEGMENT = re.compile(r"[.$#\[\]/]")


def join_path(*parts: Any) -> str:
    """Join path segments, rejecting anything Firebase would treat as structure."""
    clean: list[str] = []
    for part in parts:
        seg = str(part).strip()
        if not seg or _BAD_SEGMENT.search(seg):
            raise ValueError(f"illegal database path segment: {seg!r}")
        clean.append(seg)
    return "/".join(clean)


def uid_segment(user_id: Any) -> str:
    """Validate and render a Telegram user id as a path segment (ints only)."""
    try:
        uid = int(user_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("user id must be an integer") from exc
    if uid <= 0:
        raise ValueError("user id must be positive")
    return str(uid)


class Backend(Protocol):
    persistent: bool

    async def get(self, path: str) -> tuple[Any, str]: ...
    async def put(self, path: str, value: Any, *, etag: str | None = None) -> tuple[bool, str]: ...
    async def delete(self, path: str, *, etag: str | None = None) -> bool: ...
    async def patch(self, path: str, value: dict) -> None: ...


class MemoryBackend:
    """In-process tree store with Firebase-compatible semantics.

    Paths address a JSON tree (writing ``a`` then reading ``a/b`` works, deleting ``a/b`` prunes
    empty parents), and the ETag of a node is a hash of its current value - exactly how a
    compare-and-set behaves on the real Realtime Database.
    """

    persistent = False

    def __init__(self) -> None:
        self._root: dict[str, Any] = {}
        self.fail_next: int = 0  # test hook: raise StorageError for the next N calls

    def _maybe_fail(self) -> None:
        if self.fail_next > 0:
            self.fail_next -= 1
            raise StorageError("simulated outage")

    @staticmethod
    def _parts(path: str) -> list[str]:
        return [p for p in path.strip("/").split("/") if p]

    def _node(self, parts: list[str]) -> Any:
        cur: Any = self._root
        for p in parts:
            if not isinstance(cur, dict) or p not in cur:
                return None
            cur = cur[p]
        return cur

    @staticmethod
    def _hash(value: Any) -> str:
        if value is None:
            return NULL_ETAG
        return "h" + hashlib.sha1(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:16]

    def _set(self, parts: list[str], value: Any) -> None:
        if not parts:
            self._root = copy.deepcopy(value) if isinstance(value, dict) else {}
            return
        cur = self._root
        for p in parts[:-1]:
            nxt = cur.get(p)
            if not isinstance(nxt, dict):
                nxt = cur[p] = {}
            cur = nxt
        if value is None:
            cur.pop(parts[-1], None)
            self._prune(parts[:-1])
        else:
            cur[parts[-1]] = copy.deepcopy(value)

    def _prune(self, parts: list[str]) -> None:
        while parts:
            node = self._node(parts)
            if isinstance(node, dict) and not node:
                parent = self._node(parts[:-1]) if len(parts) > 1 else self._root
                parent.pop(parts[-1], None)
                parts = parts[:-1]
            else:
                break

    async def get(self, path: str) -> tuple[Any, str]:
        self._maybe_fail()
        node = self._node(self._parts(path))
        return copy.deepcopy(node), self._hash(node)

    async def put(self, path: str, value: Any, *, etag: str | None = None) -> tuple[bool, str]:
        self._maybe_fail()
        parts = self._parts(path)
        if etag is not None and etag != self._hash(self._node(parts)):
            return False, self._hash(self._node(parts))
        self._set(parts, value)
        return True, self._hash(self._node(parts))

    async def delete(self, path: str, *, etag: str | None = None) -> bool:
        self._maybe_fail()
        parts = self._parts(path)
        if etag is not None and etag != self._hash(self._node(parts)):
            return False
        self._set(parts, None)
        return True

    async def patch(self, path: str, value: dict) -> None:
        self._maybe_fail()
        parts = self._parts(path)
        for k, v in value.items():
            self._set(parts + [k], v)

    def dump(self) -> dict[str, Any]:
        return copy.deepcopy(self._root)

    def load(self, tree: dict[str, Any]) -> None:
        self._root = copy.deepcopy(tree)


class FirebaseBackend:
    """Realtime Database over REST (ETag-based atomic compare-and-set)."""

    persistent = True

    async def get(self, path: str) -> tuple[Any, str]:
        return await database.fb_get_etag(path.strip("/"))

    async def put(self, path: str, value: Any, *, etag: str | None = None) -> tuple[bool, str]:
        path = path.strip("/")
        if etag is None:
            status, _, headers = await database._fb_call("PUT", path, value)
            if status not in (200, 201):
                raise StorageError(f"PUT {path} returned HTTP {status}")
            return True, headers.get("ETag", "")
        ok, conflict = await database.fb_put_conditional(path, value, etag)
        if conflict:
            return False, ""
        return ok, ""

    async def delete(self, path: str, *, etag: str | None = None) -> bool:
        path = path.strip("/")
        if etag is not None:
            ok, _ = await database.fb_delete_conditional(path, etag)
            return ok
        status, _, _ = await database._fb_call("DELETE", path)
        if status not in (200, 204):
            raise StorageError(f"DELETE {path} returned HTTP {status}")
        return True

    async def patch(self, path: str, value: dict) -> None:
        path = path.strip("/")
        status, _, _ = await database._fb_call("PATCH", path, value)
        if status not in (200, 201):
            raise StorageError(f"PATCH {path} returned HTTP {status}")


_backend: Backend | None = None
_memory_fallback = MemoryBackend()


def get_backend() -> Backend:
    """Active backend: injected (tests) > Firebase when configured > process memory."""
    if _backend is not None:
        return _backend
    if config.FIREBASE_DB_URL:
        return FirebaseBackend()
    return _memory_fallback


def set_backend(backend: Backend | None) -> None:
    global _backend
    _backend = backend


def reset_memory_fallback() -> MemoryBackend:
    global _memory_fallback
    _memory_fallback = MemoryBackend()
    return _memory_fallback
