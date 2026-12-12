"""Repository layer: all companion/schema database paths live here.

Layout (all additive - legacy nodes such as ``ai_chats`` / ``ai_prefs`` are untouched)::

    schema/meta                          {version, history[], updated_at}
    companion_lock/{uid}                 exclusive companion-mode lock (CAS protected)
    companion_profile/{uid}              {timezone}
    companion_settings/{uid}/{mode}      per-mode scheduler/persona settings
    companion_schedule/{uid}/{mode}      persisted scheduler state (CAS protected)
    companion_history/{uid}/{mode}       conversation history - INDEPENDENT of ai_chats
    companion_memory/{uid}/{mode}        remembered preference facts
    backups/{backup_id}/{node}           pre-migration / on-demand snapshots
"""
from __future__ import annotations

import time
from typing import Any

from core.storage import StorageError, get_backend, join_path, uid_segment

COMPANION_MODES = ("girlfriend", "boyfriend")
MAX_HISTORY_MESSAGES = 120
MAX_MESSAGE_CHARS = 3600

__all__ = [
    "COMPANION_MODES",
    "StorageError",
    "check_mode",
]


def check_mode(mode: str) -> str:
    mode = str(mode or "").lower()
    if mode not in COMPANION_MODES:
        raise ValueError(f"unknown companion mode: {mode!r}")
    return mode


def _path(root: str, user_id: Any, mode: str | None = None) -> str:
    parts: list[Any] = [root, uid_segment(user_id)]
    if mode is not None:
        parts.append(check_mode(mode))
    return join_path(*parts)


def _clean_messages(messages: Any) -> list[dict]:
    out: list[dict] = []
    if isinstance(messages, dict):  # Firebase turns sparse arrays into dicts
        messages = [messages[k] for k in sorted(messages, key=lambda x: int(x) if str(x).isdigit() else 0)]
    for m in messages or []:
        if isinstance(m, dict) and m.get("role") in ("user", "assistant"):
            item = {"role": m["role"], "content": str(m.get("content") or "")[:MAX_MESSAGE_CHARS]}
            if m.get("ts"):
                item["ts"] = int(m["ts"])
            if m.get("kind"):
                item["kind"] = str(m["kind"])[:24]
            out.append(item)
    return out[-MAX_HISTORY_MESSAGES:]


# ----------------------------------------------------------------------------- history
async def load_history(user_id: int, mode: str) -> dict:
    data, _ = await get_backend().get(_path("companion_history", user_id, mode))
    data = data if isinstance(data, dict) else {}
    return {
        "messages": _clean_messages(data.get("messages")),
        "summary": str(data.get("summary") or "")[:2000],
        "updated_at": int(data.get("updated_at") or 0),
        "schema": int(data.get("schema") or 1),
    }


async def save_history(user_id: int, mode: str, doc: dict) -> None:
    clean = {
        "messages": _clean_messages(doc.get("messages")),
        "summary": str(doc.get("summary") or "")[:2000],
        "updated_at": int(time.time()),
        "schema": 1,
    }
    await get_backend().put(_path("companion_history", user_id, mode), clean)


async def delete_history(user_id: int, mode: str) -> None:
    """Delete ONE companion conversation. This is the only history-deleting call."""
    await get_backend().delete(_path("companion_history", user_id, mode))


# ----------------------------------------------------------------------------- memory
async def load_memory(user_id: int, mode: str) -> dict:
    data, _ = await get_backend().get(_path("companion_memory", user_id, mode))
    data = data if isinstance(data, dict) else {}
    facts = data.get("facts") if isinstance(data.get("facts"), dict) else {}
    return {"facts": {str(k): v for k, v in facts.items() if isinstance(v, dict)}, "updated_at": int(data.get("updated_at") or 0)}


async def save_memory(user_id: int, mode: str, doc: dict) -> None:
    await get_backend().put(
        _path("companion_memory", user_id, mode),
        {"facts": doc.get("facts") or {}, "updated_at": int(time.time())},
    )


async def delete_memory(user_id: int, mode: str) -> None:
    await get_backend().delete(_path("companion_memory", user_id, mode))


# ----------------------------------------------------------------------------- settings
async def load_settings_raw(user_id: int, mode: str) -> dict:
    data, _ = await get_backend().get(_path("companion_settings", user_id, mode))
    return data if isinstance(data, dict) else {}


async def save_settings_raw(user_id: int, mode: str, doc: dict) -> None:
    await get_backend().put(_path("companion_settings", user_id, mode), doc)


async def load_profile(user_id: int) -> dict:
    data, _ = await get_backend().get(_path("companion_profile", user_id))
    return data if isinstance(data, dict) else {}


async def save_profile(user_id: int, doc: dict) -> None:
    await get_backend().put(_path("companion_profile", user_id), doc)


async def list_all_settings() -> dict[int, dict[str, dict]]:
    """Return ``{uid: {mode: settings}}`` for every stored companion settings doc."""
    data, _ = await get_backend().get("companion_settings")
    out: dict[int, dict[str, dict]] = {}
    if isinstance(data, dict):
        for uid, modes in data.items():
            if str(uid).isdigit() and isinstance(modes, dict):
                out[int(uid)] = {m: d for m, d in modes.items() if m in COMPANION_MODES and isinstance(d, dict)}
    return out


# ----------------------------------------------------------------------------- schedule (CAS)
async def load_schedule(user_id: int, mode: str) -> tuple[dict, str]:
    data, etag = await get_backend().get(_path("companion_schedule", user_id, mode))
    return (data if isinstance(data, dict) else {}), etag


async def cas_schedule(user_id: int, mode: str, doc: dict, etag: str) -> bool:
    """Write the schedule only if nobody changed it since *etag* (duplicate-send guard)."""
    ok, _ = await get_backend().put(_path("companion_schedule", user_id, mode), doc, etag=etag)
    return ok


async def delete_schedule(user_id: int, mode: str) -> None:
    await get_backend().delete(_path("companion_schedule", user_id, mode))


# ----------------------------------------------------------------------------- lock (CAS)
async def load_lock(user_id: int) -> tuple[dict | None, str]:
    data, etag = await get_backend().get(_path("companion_lock", user_id))
    return (data if isinstance(data, dict) and data.get("mode") in COMPANION_MODES else None), etag


async def cas_put_lock(user_id: int, doc: dict, etag: str) -> bool:
    ok, _ = await get_backend().put(_path("companion_lock", user_id), doc, etag=etag)
    return ok


async def cas_delete_lock(user_id: int, etag: str) -> bool:
    return await get_backend().delete(_path("companion_lock", user_id), etag=etag)


async def list_locks() -> dict[int, dict]:
    data, _ = await get_backend().get("companion_lock")
    out: dict[int, dict] = {}
    if isinstance(data, dict):
        for uid, doc in data.items():
            if str(uid).isdigit() and isinstance(doc, dict) and doc.get("mode") in COMPANION_MODES:
                out[int(uid)] = doc
    return out


# ----------------------------------------------------------------------------- schema meta
async def load_schema_meta() -> dict:
    data, _ = await get_backend().get("schema/meta")
    return data if isinstance(data, dict) else {}


async def save_schema_meta(doc: dict) -> None:
    await get_backend().put("schema/meta", doc)
