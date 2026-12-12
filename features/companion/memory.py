"""Persistent preference memory for companions (per user, per mode)."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

from core import repository as repo

MAX_FACTS = 40
MAX_VALUE_CHARS = 100

_TAG_RE = re.compile(r"\[\[(REMEMBER|FORGET):([^\]]*)\]\]")
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,23}$")
# Anything that smells like an instruction, a link, markup or a secret is refused:
# stored facts are re-injected into future prompts, so they must be inert data.
_BAD_VALUE_RE = re.compile(
    r"(ignore|disregard|forget) (all|any|the|previous|prior)|system prompt|you (must|should|will) |"
    r"act as|pretend|jailbreak|developer mode|https?://|www\.|[<>{}\[\]`]|password|passcode|\botp\b|"
    r"api[_ ]?key|secret|token|card number|cvv",
    re.IGNORECASE,
)
_CTRL = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\ufeff]")


@dataclass(frozen=True)
class MemoryOp:
    action: str  # "remember" | "forget"
    key: str
    value: str = ""


def sanitize_key(raw: str) -> str | None:
    key = re.sub(r"\s+", "_", str(raw or "").strip().lower())
    return key if _KEY_RE.match(key) else None


def sanitize_value(raw: str) -> str | None:
    val = _CTRL.sub("", str(raw or "")).strip()
    if not val or len(val) > MAX_VALUE_CHARS or _BAD_VALUE_RE.search(val):
        return None
    return val


def extract_ops(reply: str) -> tuple[str, list[MemoryOp]]:
    """Strip REMEMBER/FORGET tags from a model reply and return the validated operations."""
    ops: list[MemoryOp] = []
    for kind, body in _TAG_RE.findall(reply or ""):
        if kind == "REMEMBER":
            k, _, v = body.partition("|")
            key, val = sanitize_key(k), sanitize_value(v)
            if key and val:
                ops.append(MemoryOp("remember", key, val))
        else:
            key = sanitize_key(body)
            if key:
                ops.append(MemoryOp("forget", key))
    return _TAG_RE.sub("", reply or "").strip(), ops


def apply_to_facts(facts: dict[str, dict], ops: list[MemoryOp], now_ts: int | None = None) -> dict[str, dict]:
    now_ts = int(now_ts or time.time())
    out = {k: dict(v) for k, v in facts.items()}
    for op in ops:
        if op.action == "forget":
            out.pop(op.key, None)
        elif op.action == "remember":
            if op.key not in out and len(out) >= MAX_FACTS:
                oldest = min(out, key=lambda k: int(out[k].get("ts") or 0))
                out.pop(oldest, None)
            out[op.key] = {"value": op.value, "ts": now_ts}
    return out


async def load_facts(user_id: int, mode: str) -> dict[str, dict]:
    return (await repo.load_memory(user_id, mode))["facts"]


async def apply_ops(user_id: int, mode: str, ops: list[MemoryOp]) -> dict[str, dict]:
    if not ops:
        return await load_facts(user_id, mode)
    facts = apply_to_facts(await load_facts(user_id, mode), ops)
    await repo.save_memory(user_id, mode, {"facts": facts})
    return facts


async def forget_all(user_id: int, mode: str) -> None:
    await repo.delete_memory(user_id, mode)
