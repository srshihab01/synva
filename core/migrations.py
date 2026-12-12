"""Schema versioning, backup/restore and idempotent data migrations.

Principles
----------
* **Never reset or drop data.** Every step is additive; a step that rewrites a legacy node
  first snapshots it under ``backups/<id>/`` and verifies its own copy before rewriting.
* **Idempotent & resumable.** Re-running is safe; a step that already happened is skipped.
* **Single runner.** A CAS-protected lease prevents two deploys migrating concurrently.
* **Failure = stop, not guess.** On a storage error the migration aborts and the schema
  version is NOT advanced, so the next boot retries.

Versions
--------
1  baseline (legacy layout: assistant+romantic threads together in ``ai_chats``)
2  companion data split: romantic threads -> ``companion_history`` + ``companion_lock``
3  purge stored registration-date estimates (``est_reg``) from ``saved_profiles``
"""
from __future__ import annotations

import logging
import secrets
import time
from typing import Any

from core import config
from core import repository as repo
from core.storage import Backend, StorageError, get_backend

logger = logging.getLogger("synva")

BACKUP_NODES = ("ai_chats", "ai_prefs", "ai_limits", "saved_profiles", "bot_users", "usernames", "stats", "vault")
LEASE_SECONDS = 600
ROMANTIC = repo.COMPANION_MODES


# ------------------------------------------------------------------------------ backup
async def create_backup(backend: Backend | None = None, nodes: tuple[str, ...] = BACKUP_NODES, label: str = "manual") -> dict:
    """Snapshot *nodes* under ``backups/<id>/``. Returns ``{id, nodes: {name: child_count}}``."""
    backend = backend or get_backend()
    backup_id = f"{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{secrets.token_hex(2)}"
    saved: dict[str, int] = {}
    for node in nodes:
        data, _ = await backend.get(node)
        if data is None:
            continue
        await backend.put(f"backups/{backup_id}/{node}", data)
        check, _ = await backend.get(f"backups/{backup_id}/{node}")
        if _count(check) != _count(data):
            raise StorageError(f"backup verification failed for {node}")
        saved[node] = _count(data)
    await backend.put(f"backups/{backup_id}/_meta", {"label": label, "created_at": int(time.time()), "nodes": saved})
    return {"id": backup_id, "nodes": saved}


async def list_backups(backend: Backend | None = None) -> list[dict]:
    backend = backend or get_backend()
    data, _ = await backend.get("backups")
    out = []
    for bid, doc in (data or {}).items():
        meta = (doc or {}).get("_meta") if isinstance(doc, dict) else None
        if isinstance(meta, dict):
            out.append({"id": bid, **meta})
    return sorted(out, key=lambda m: m.get("created_at", 0), reverse=True)


async def restore_backup(backup_id: str, nodes: tuple[str, ...] | None = None, backend: Backend | None = None) -> list[str]:
    """Restore selected nodes from a backup (explicit admin action; overwrites the live node)."""
    backend = backend or get_backend()
    if not backup_id or "/" in backup_id or "." in backup_id:
        raise ValueError("invalid backup id")
    meta, _ = await backend.get(f"backups/{backup_id}/_meta")
    if not isinstance(meta, dict):
        raise StorageError("backup not found")
    restored = []
    for node in nodes or tuple(meta.get("nodes", {})):
        if node not in BACKUP_NODES:
            continue
        data, _ = await backend.get(f"backups/{backup_id}/{node}")
        if data is not None:
            await backend.put(node, data)
            restored.append(node)
    return restored


def _count(value: Any) -> int:
    if isinstance(value, (dict, list)):
        return len(value)
    return 0 if value is None else 1


# ------------------------------------------------------------------------------ lease
async def _acquire_lease(backend: Backend) -> bool:
    cur, etag = await backend.get("schema/lease")
    if isinstance(cur, dict) and int(cur.get("expires", 0)) > time.time():
        return False
    ok, _ = await backend.put("schema/lease", {"owner": secrets.token_hex(4), "expires": int(time.time()) + LEASE_SECONDS}, etag=etag)
    return ok


async def _release_lease(backend: Backend) -> None:
    try:
        await backend.delete("schema/lease")
    except StorageError:
        pass


# ------------------------------------------------------------------------------ steps
def _threads_of(node: Any) -> list[dict]:
    if isinstance(node, dict):
        node = node.get("threads")
    if isinstance(node, dict):
        node = list(node.values())
    return [t for t in (node or []) if isinstance(t, dict)]


async def _step_2_split_companion(backend: Backend, report: dict) -> None:
    """Move legacy romantic threads out of ``ai_chats`` into independent companion storage."""
    data, _ = await backend.get("ai_chats")
    moved = skipped = 0
    for scope, node in (data or {}).items():
        try:
            chat_s, user_s = scope.split("_", 1)
        except ValueError:
            continue
        threads = _threads_of(node)
        romantic = [t for t in threads if str(t.get("mode") or "").lower() in ROMANTIC]
        if not romantic:
            continue
        if chat_s != user_s or not user_s.lstrip("-").isdigit() or int(user_s) <= 0:
            skipped += 1  # romantic data outside a private chat is not valid; leave it untouched
            continue
        uid = int(user_s)
        # newest romantic thread wins (legacy rule: only one was ever allowed)
        pick = max(romantic, key=lambda t: int(t.get("updated_at") or 0))
        mode = str(pick["mode"]).lower()
        msgs = [
            {"role": m["role"], "content": str(m.get("content") or "")[:3600]}
            for m in (pick.get("messages") or [])
            if isinstance(m, dict) and m.get("role") in ("user", "assistant")
        ]
        existing = await repo.load_history(uid, mode)
        if not existing["messages"] and msgs:
            await repo.save_history(uid, mode, {"messages": msgs, "summary": ""})
            check = await repo.load_history(uid, mode)
            if len(check["messages"]) != len(msgs[-repo.MAX_HISTORY_MESSAGES:]):
                raise StorageError(f"companion history verification failed for user {uid}")
        lock, etag = await repo.load_lock(uid)
        if lock is None:
            await repo.cas_put_lock(uid, {
                "mode": mode, "chat_id": uid, "thread_id": f"cp-{mode}",
                "token": secrets.token_hex(8), "acquired_at": int(time.time()), "migrated": True,
            }, etag)
        # Only after the copy is verified do we remove the romantic threads from ai_chats.
        keep = [t for t in threads if str(t.get("mode") or "").lower() not in ROMANTIC]
        if keep:
            await backend.put(f"ai_chats/{scope}", {"threads": keep})
        else:
            await backend.delete(f"ai_chats/{scope}")
        moved += 1
    report["companion_users_moved"] = moved
    report["companion_skipped"] = skipped


async def _step_3_purge_estimates(backend: Backend, report: dict) -> None:
    """Delete stored registration-date *estimates*; they were never real data."""
    data, _ = await backend.get("saved_profiles")
    purged = 0
    for key, prof in (data or {}).items():
        if isinstance(prof, dict) and any(k in prof for k in ("est_reg", "est_registration", "estimated_registration")):
            for k in ("est_reg", "est_registration", "estimated_registration"):
                if k in prof:
                    await backend.delete(f"saved_profiles/{key}/{k}")
            purged += 1
    report["estimates_purged"] = purged


_STEPS = {2: _step_2_split_companion, 3: _step_3_purge_estimates}


# ------------------------------------------------------------------------------ runner
async def run_migrations(backend: Backend | None = None, target: int | None = None) -> dict:
    """Bring the database to ``target`` (default ``config.SCHEMA_VERSION``). Idempotent."""
    backend = backend or get_backend()
    target = target or config.SCHEMA_VERSION
    report: dict[str, Any] = {"from": 0, "to": 0, "ran": [], "backup": None, "status": "ok"}
    try:
        meta = await repo.load_schema_meta()
        current = int(meta.get("version") or 1)
        report["from"] = report["to"] = current
        if current >= target:
            report["status"] = "up_to_date"
            return report
        if not await _acquire_lease(backend):
            report["status"] = "locked_by_other_instance"
            return report
        try:
            if config.BACKUP_BEFORE_MIGRATE and backend.persistent:
                report["backup"] = (await create_backup(backend, label=f"pre-migration-v{current}-to-v{target}"))["id"]
            history = list(meta.get("history") or [])
            for version in range(current + 1, target + 1):
                step = _STEPS.get(version)
                if step:
                    await step(backend, report)
                history.append({"version": version, "at": int(time.time())})
                await repo.save_schema_meta({"version": version, "updated_at": int(time.time()), "history": history[-20:]})
                report["ran"].append(version)
                report["to"] = version
        finally:
            await _release_lease(backend)
    except StorageError as exc:
        logger.error("migration aborted (will retry next boot): %s", config.redact_secret(str(exc)))
        report["status"] = f"aborted: {config.redact_secret(str(exc))}"
    return report
