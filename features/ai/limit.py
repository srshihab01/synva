import asyncio
import datetime

from core import config, database
from core.storage import StorageError
from security.guard import is_admin

_BD_TZ = datetime.timezone(datetime.timedelta(hours=6))
_usage_cache: dict[str, dict] = {}
_user_locks: dict[int, asyncio.Lock] = {}


def _today_key() -> str:
    return datetime.datetime.now(_BD_TZ).strftime("%Y-%m-%d")


def _get_lock(user_id: int) -> asyncio.Lock:
    uid = int(user_id)
    lock = _user_locks.get(uid)
    if lock is None:
        if len(_user_locks) > 5000:
            unlocked = [k for k, v in _user_locks.items() if not v.locked()]
            for k in unlocked[: (len(unlocked) // 2) + 1]:
                _user_locks.pop(k, None)
        lock = _user_locks[uid] = asyncio.Lock()
    return lock


def _prune_old_cache(today: str) -> None:
    if len(_usage_cache) <= 5000:
        return
    prefix = f"{today}:"
    stale = [k for k in _usage_cache if not k.startswith(prefix)]
    for k in stale:
        _usage_cache.pop(k, None)
    if len(_usage_cache) > 5000:
        for k in list(_usage_cache.keys())[: len(_usage_cache) // 2]:
            _usage_cache.pop(k, None)


async def _load_user_usage(user_id: int, date_key: str) -> dict | None:
    mem_key = f"{date_key}:{int(user_id)}"
    if mem_key in _usage_cache:
        return dict(_usage_cache[mem_key])

    data = {"ai": 0, "tts": 0}
    if database.is_db_enabled():
        try:
            fetched = await database.fb_get_strict(f"ai_limits/{date_key}/{database.fb_key(user_id)}")
        except StorageError:
            return None
        if isinstance(fetched, dict):
            data["ai"] = max(0, int(fetched.get("ai") or 0))
            data["tts"] = max(0, int(fetched.get("tts") or 0))

    _prune_old_cache(date_key)
    _usage_cache[mem_key] = dict(data)
    return data


async def _save_user_usage(user_id: int, date_key: str, data: dict) -> bool:
    clean = {"ai": max(0, int(data.get("ai") or 0)), "tts": max(0, int(data.get("tts") or 0))}
    if database.is_db_enabled():
        res = await database.fb_request("PUT", f"ai_limits/{date_key}/{database.fb_key(user_id)}", clean)
        if res is None:
            return False
    _prune_old_cache(date_key)
    _usage_cache[f"{date_key}:{int(user_id)}"] = dict(clean)
    return True


async def get_usage(user_id: int) -> dict:
    if is_admin(user_id):
        return {
            "is_admin": True,
            "ai_used": 0,
            "ai_limit": 0,
            "tts_used": 0,
            "tts_limit": 0,
        }
    date_key = _today_key()
    async with _get_lock(user_id):
        data = await _load_user_usage(user_id, date_key)
    if data is None:
        data = {"ai": 0, "tts": 0}
    return {
        "is_admin": False,
        "ai_used": data["ai"],
        "ai_limit": config.AI_DAILY_LIMIT,
        "tts_used": data["tts"],
        "tts_limit": config.TTS_DAILY_LIMIT,
    }


async def check_and_consume(user_id: int, kind: str) -> tuple:
    if is_admin(user_id):
        return True, 0, 9999

    field = "ai" if kind == "ai" else "tts"
    daily_limit = config.AI_DAILY_LIMIT if field == "ai" else config.TTS_DAILY_LIMIT
    date_key = _today_key()

    async with _get_lock(user_id):
        data = await _load_user_usage(user_id, date_key)
        if data is None:
            return False, daily_limit, daily_limit
        used = int(data.get(field) or 0)
        if used >= daily_limit:
            return False, used, daily_limit
        data[field] = used + 1
        if not await _save_user_usage(user_id, date_key, data):
            return False, used, daily_limit
        return True, data[field], daily_limit
