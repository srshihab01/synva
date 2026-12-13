from __future__ import annotations

import asyncio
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
_PYRO_HARD_CAP_SEC = 8.0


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
    value = (profile or {}).get("registration_month")
    return str(value) if value else REGISTRATION_UNAVAILABLE


_hits: dict[int, deque] = defaultdict(deque)


def allow_lookup(user_id: int, now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    uid = int(user_id)
    q = _hits[uid]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= config.LOOKUP_USER_LIMIT_PER_MIN:
        return False
    q.append(now)
    if len(_hits) > 5000:
        stale = [k for k, dq in _hits.items() if not dq or (now - dq[-1] > 60)]
        for k in stale:
            _hits.pop(k, None)
    return True


async def _pyro_lookup_fast(service: ps.PyroService, target: str | int) -> ps.PyroResult:
    try:
        return await asyncio.wait_for(service.lookup(target), timeout=_PYRO_HARD_CAP_SEC)
    except asyncio.TimeoutError:
        return ps.PyroResult(error="timeout")
    except Exception as exc:
        logger.warning("Pyrogram provider error: %s", config.redact_secret(repr(exc)))
        return ps.PyroResult(error="provider_exception")


async def _bot_api_get_chat(norm: tuple[str, str | int]) -> dict:
    kind, value = norm
    target: Any = f"@{value}" if kind == "username" else int(value)
    res = await tg_api("getChat", {"chat_id": target})
    if res and res.get("ok") and isinstance(res.get("result"), dict):
        return {k: v for k, v in res["result"].items() if v is not None and k not in _DROPPED_KEYS}
    return {}


async def _db_backup_lookup(norm: tuple[str, str | int]) -> dict:
    kind, value = norm
    cached = (
        await database.lookup_user_by_username(f"@{value}")
        if kind == "username"
        else await database.lookup_user_by_id(int(value))
    )
    if not isinstance(cached, dict):
        return {}
    return {k: v for k, v in cached.items() if k not in _DROPPED_KEYS and not _empty(v)}


async def legacy_lookup(norm: tuple[str, str | int], seed: dict | None = None) -> dict:
    bot_prof, db_prof = await asyncio.gather(_bot_api_get_chat(norm), _db_backup_lookup(norm))
    merged = merge_profiles(seed, db_prof)
    return merge_profiles(bot_prof, merged)


async def inspect(
    identifier: str | int,
    seed: dict | None = None,
    *,
    persist: bool = True,
    use_pyro: bool = True,
    bot_api_done: bool = False,
    preloaded_db: dict | None = None,
) -> InspectResult:
    """Parallel 3-tier waterfall: Pyrogram (1) > Bot API + seed (2) > Database backup (3)."""
    out = InspectResult()
    norm = ps.normalize_identifier(identifier)
    if norm is None:
        return out

    service = ps.get_service()
    pyro_can_run = use_pyro and service.configured and service.available

    pyro_task = _pyro_lookup_fast(service, identifier) if pyro_can_run else None
    bot_task = None if bot_api_done else _bot_api_get_chat(norm)
    db_task = None if preloaded_db is not None else _db_backup_lookup(norm)

    coros: dict[str, Any] = {}
    if pyro_task is not None:
        coros["pyro"] = pyro_task
    if bot_task is not None:
        coros["bot"] = bot_task
    if db_task is not None:
        coros["db"] = db_task

    results_map: dict[str, Any] = {}
    if coros:
        keys = list(coros.keys())
        vals = await asyncio.gather(*(coros[k] for k in keys), return_exceptions=True)
        for k, v in zip(keys, vals):
            results_map[k] = None if isinstance(v, BaseException) else v

    pyro_profile: dict = {}
    pr = results_map.get("pyro")
    if isinstance(pr, ps.PyroResult):
        out.pyro_error = pr.error
        if pr.ok and pr.profile:
            pyro_profile = pr.profile
            out.sources.append("pyrogram")

    bot_profile: dict = results_map.get("bot") or {}
    if bot_profile:
        out.sources.append("bot_api")

    db_profile: dict = preloaded_db if preloaded_db is not None else (results_map.get("db") or {})
    if db_profile:
        out.sources.append("database")

    # If lookup was by numeric id and Pyrogram missed it, retry once if Bot API/DB gave a @username.
    if not pyro_profile and pyro_can_run and norm[0] == "id":
        resolved_uname = (bot_profile.get("username") or (seed or {}).get("username") or db_profile.get("username") or "").lstrip("@")
        if resolved_uname:
            pr2 = await _pyro_lookup_fast(service, f"@{resolved_uname}")
            if pr2.ok and pr2.profile:
                pyro_profile = pr2.profile
                out.pyro_error = ""
                out.sources.append("pyrogram")

    # Merge order: Database backup (base) < Seed < Bot API < Pyrogram (authoritative).
    merged = merge_profiles(seed, db_profile)
    merged = merge_profiles(bot_profile, merged)
    merged = merge_profiles(pyro_profile, merged)

    out.profile = merged
    out.found = bool(merged.get("id") or merged.get("user_id"))

    if out.found and persist and database.is_human_user(merged):
        spawn(database.save_user(dict(merged)), name="save-inspected-user")

    return out
