"""Companion conversation history (independent from assistant threads)."""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

from core import repository as repo

CONTEXT_MESSAGES = 16
SUMMARIZE_AT = 80      # when stored messages exceed this, fold the oldest into the summary
SUMMARIZE_CHUNK = 40

Summarizer = Callable[[str, list[dict]], Awaitable[str]]


async def load(user_id: int, mode: str) -> dict:
    return await repo.load_history(user_id, mode)


def context_window(doc: dict) -> list[dict]:
    return [{"role": m["role"], "content": m["content"]} for m in doc["messages"][-CONTEXT_MESSAGES:]]


async def append(user_id: int, mode: str, role: str, content: str, *, kind: str = "", summarizer: Summarizer | None = None) -> dict:
    doc = await repo.load_history(user_id, mode)
    entry = {"role": role, "content": str(content)[:3600], "ts": int(time.time())}
    if kind:
        entry["kind"] = kind
    doc["messages"].append(entry)
    if len(doc["messages"]) > SUMMARIZE_AT:
        old, doc["messages"] = doc["messages"][:SUMMARIZE_CHUNK], doc["messages"][SUMMARIZE_CHUNK:]
        if summarizer is not None:
            try:
                new_summary = await summarizer(doc.get("summary", ""), old)
                if new_summary:
                    doc["summary"] = new_summary[:2000]
            except Exception:  # summarisation is best-effort; trimming still happens
                pass
    await repo.save_history(user_id, mode, doc)
    return doc


def recent_assistant_texts(doc: dict, n: int = 8) -> list[str]:
    return [m["content"] for m in doc["messages"] if m["role"] == "assistant"][-n:]


async def delete(user_id: int, mode: str) -> None:
    await repo.delete_history(user_id, mode)


async def append_pair(user_id: int, mode: str, user_text: str, assistant_text: str, *, summarizer: Summarizer | None = None) -> dict:
    """Persist one exchange with a single read-modify-write."""
    doc = await repo.load_history(user_id, mode)
    now = int(time.time())
    doc["messages"].append({"role": "user", "content": str(user_text)[:3600], "ts": now})
    doc["messages"].append({"role": "assistant", "content": str(assistant_text)[:3600], "ts": now})
    if len(doc["messages"]) > SUMMARIZE_AT:
        old, doc["messages"] = doc["messages"][:SUMMARIZE_CHUNK], doc["messages"][SUMMARIZE_CHUNK:]
        if summarizer is not None:
            try:
                new_summary = await summarizer(doc.get("summary", ""), old)
                if new_summary:
                    doc["summary"] = new_summary[:2000]
            except Exception:
                pass
    await repo.save_history(user_id, mode, doc)
    return doc
