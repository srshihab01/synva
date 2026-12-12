"""Lookup orchestration: Pyrogram first, existing Bot-API/cache system second.

Order of attempts
-----------------
1. Pyrogram (MTProto user session) - authoritative when it returns a complete profile.
2. Existing system (Bot API ``getChat`` + saved-profile cache + any profile the caller already
   has, e.g. the replied-to user) - used when Pyrogram is unconfigured, fails, times out,
   is rate limited, cannot resolve the target, or returns incomplete data.

Merging never lets an empty/missing fallback value overwrite a real Pyrogram value; explicit
``False`` is a real value. Registration dates are NEVER estimated: the only possible source
is Pyrogram's ``registration_month`` (see ``pyro_service``); otherwise ``Unavailable``.
"""
from __future__ import annotations

import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any

from core import config, database
from core.tasks import spawn
from core.telegram_api import tg_api
from features.inspector import pyro_service as ps

logger = logging.getLogger("synva")

REGISTRATION_UNAVAILABLE = "Unavailable"
_DROPPED_KEYS = ("est_reg", "est_registration", "estimated_registration")


@dataclass
class InspectResult:
    profile: dict = field(default_factory=dict)
    sources: list[str] = field(default_factory=list)
    pyro_error: str = ""
    found: bool = False


def _empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def merge_profiles(primary: dict | None, fallback: dict | None) -> dict:
    """``primary`` wins for every non-empty value; ``fallback`` only fills the gaps."""
    out: dict = {k: v for k, v in (fallback or {}).items() if not _empty(v) and k not in _DROPPED_KEYS}
    for k, v in (primary or {}).items():
        if k in _DROPPED_KEYS or _empty(v):
            continue
        out[k] = v
    return out


def registration_text(profile: dict | None) -> str:
    """What to display for the registration date: a real Telegram-reported value or 'Unavailable'."""
    value = (profile or {}).get("registration_month")
    return str(value) if value else REGISTRATION_UNAVAILABLE


# ------------------------------------------------------------------ rate limit
_hits: dict[int, deque] = defaultdict(deque)


def allow_lookup(user_id: int, now: float | None = None) -> bool:
    """Sliding-window limiter so one user cannot burn the shared MTProto session."""
    now = time.monotonic() if now is None else now
    q = _hits[int(user_id)]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= config.LOOKUP_USER_LIMIT_PER_MIN:
        return False
    q.append(now)
    if len(_hits) > 5000:
        _hits.clear()
    return True


# ------------------------------------------------------------------ existing system
async def legacy_lookup(norm: tuple[str, str | int], seed: dict | None = None) -> dict:
    """The pre-existing lookup path, unchanged in behaviour: Bot API getChat + cache."""
    kind, value = norm
    cached: dict | None
    if kind == "username":
        target = f"@{value}"
        res = await tg_api("getChat", {"chat_id": target})
        cached = await database.lookup_user_by_username(target)
    else:
        res = await tg_api("getChat", {"chat_id": int(value)})
        cached = await database.lookup_user_by_id(int(value))
    merged: dict = {k: v for k, v in dict(cached or {}).items() if k not in _DROPPED_KEYS}
    for k, v in (seed or {}).items():
        if not _empty(v) and k not in _DROPPED_KEYS:
            merged[k] = v
    if res and res.get("ok"):
        merged.update({k: v for k, v in res["result"].items() if v is not None})
    return merged


# ------------------------------------------------------------------ orchestration
async def inspect(identifier: str | int, seed: dict | None = None, *, persist: bool = True) -> InspectResult:
    """Resolve *identifier* using Pyrogram first and the existing system as fallback."""
    out = InspectResult()
    norm = ps.normalize_identifier(identifier)
    if norm is None:
        return out

    pyro_profile: dict = {}
    service = ps.get_service()
    if service.configured:
        try:
            pr = await service.lookup(identifier)
        except Exception as exc:  # the provider must never break the command
            logger.warning("Pyrogram provider crashed: %s", config.redact_secret(repr(exc)))
            pr = ps.PyroResult(error="provider_exception")
        out.pyro_error = pr.error
        if pr.ok and pr.profile:
            pyro_profile = pr.profile
            out.sources.append("pyrogram")

    fallback_profile: dict = {}
    if not (pyro_profile and ps.is_complete(pyro_profile)):
        try:
            fallback_profile = await legacy_lookup(norm, seed)
        except Exception as exc:
            logger.warning("Fallback lookup failed: %s", config.redact_secret(repr(exc)))
        if fallback_profile:
            out.sources.append("bot_api_cache")

    merged = merge_profiles(pyro_profile, fallback_profile)
    # `registration_month` is only ever written by the Pyrogram path (a real Telegram field);
    # a cached copy from an earlier real lookup is therefore still genuine data.
    out.profile = merged
    out.found = bool(merged.get("id") or merged.get("user_id"))
    if out.found and persist:
        spawn(database.save_user(dict(merged)), name="save-inspected-user")
    return out
