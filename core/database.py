import asyncio
import json
import logging
import re
import time
from urllib.parse import quote

from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import service_account

from core import config
from core.telegram_api import get_session, send_message

logger = logging.getLogger("synva")

_sa_token_cache = {
    "credentials": None,
    "token": "",
    "expires_at": 0.0,
}

_DROPPED_PROFILE_KEYS = ("est_reg", "est_registration", "estimated_registration")
_SYNC_FIELDS = (
    "first_name",
    "last_name",
    "username",
    "language_code",
    "is_premium",
    "is_verified",
    "is_scam",
    "is_fake",
    "is_restricted",
    "is_deleted",
    "bio",
    "photo_id",
    "registration_month",
    "dc_id",
)


def fb_key(raw: str) -> str:
    return re.sub(r"[.$#\[\]/]", "_", str(raw))


def is_db_enabled() -> bool:
    return bool(config.FIREBASE_DB_URL)


def _get_service_account_token() -> str:
    if not config.FIREBASE_SERVICE_ACCOUNT_JSON:
        return ""
    now = time.time()
    if _sa_token_cache["token"] and now < _sa_token_cache["expires_at"] - 120:
        return _sa_token_cache["token"]
    try:
        if _sa_token_cache["credentials"] is None:
            info = json.loads(config.FIREBASE_SERVICE_ACCOUNT_JSON)
            _sa_token_cache["credentials"] = service_account.Credentials.from_service_account_info(
                info,
                scopes=[
                    "https://www.googleapis.com/auth/userinfo.email",
                    "https://www.googleapis.com/auth/firebase.database",
                ],
            )
        creds = _sa_token_cache["credentials"]
        if not creds.valid:
            creds.refresh(GoogleAuthRequest())
        _sa_token_cache["token"] = creds.token or ""
        _sa_token_cache["expires_at"] = now + 3000
        return _sa_token_cache["token"]
    except Exception as exc:
        logger.warning("Service account auth error: %s", config.redact_secret(str(exc)))
        return ""


async def fb_url(path: str) -> str:
    base = f"{config.FIREBASE_DB_URL}/{path.lstrip('/')}.json"
    if config.FIREBASE_SERVICE_ACCOUNT_JSON:
        token = await asyncio.to_thread(_get_service_account_token)
        if token:
            return f"{base}?access_token={quote(token, safe='')}"
    if config.FIREBASE_DB_SECRET:
        return f"{base}?auth={quote(config.FIREBASE_DB_SECRET, safe='')}"
    return base


class StorageError(RuntimeError):
    """Raised by the strict helpers when the database could not be reached or refused us."""


_RETRYABLE = (429, 500, 502, 503, 504)


async def _fb_call(method: str, path: str, data=None, headers: dict | None = None):
    session = get_session()
    if not is_db_enabled():
        raise StorageError("database not configured")
    if session is None:
        raise StorageError("http session closed")
    last_exc: Exception | None = None
    attempts = 1 + max(0, config.FIREBASE_RETRIES)
    for attempt in range(attempts):
        try:
            url = await fb_url(path)
            async with session.request(method, url, json=data, headers=headers) as resp:
                status = resp.status
                if status in _RETRYABLE and attempt + 1 < attempts:
                    await asyncio.sleep(0.4 * (2**attempt))
                    continue
                body = None
                if status in (200, 201) and resp.content_length != 0:
                    try:
                        body = await resp.json(content_type=None)
                    except Exception:
                        body = None
                elif status == 412:
                    try:
                        body = await resp.json(content_type=None)
                    except Exception:
                        body = None
                return status, body, dict(resp.headers)
        except Exception as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                await asyncio.sleep(0.4 * (2**attempt))
    raise StorageError(config.redact_secret(f"{method} {path}: {last_exc!r}"))


async def fb_request(method: str, path: str, data=None):
    if not is_db_enabled() or get_session() is None:
        return None
    try:
        status, body, _ = await _fb_call(method, path, data)
    except StorageError as exc:
        logger.warning("Firebase %s error: %s", method, config.redact_secret(str(exc)))
        return None
    if status in (200, 201, 204):
        return body
    logger.warning("Firebase %s %s status %s", method, path, status)
    return None


async def fb_get_strict(path: str):
    status, body, _ = await _fb_call("GET", path)
    if status == 200:
        return body
    raise StorageError(f"GET {path} returned HTTP {status}")


async def fb_get_etag(path: str):
    status, body, headers = await _fb_call("GET", path, headers={"X-Firebase-ETag": "true"})
    if status != 200:
        raise StorageError(f"GET {path} returned HTTP {status}")
    etag = headers.get("ETag") or headers.get("Etag") or headers.get("etag") or ""
    return body, etag


async def fb_put_conditional(path: str, value, etag: str):
    status, _, _ = await _fb_call("PUT", path, value, headers={"if-match": etag})
    if status in (200, 201):
        return True, False
    if status == 412:
        return False, True
    raise StorageError(f"conditional PUT {path} returned HTTP {status}")


async def fb_delete_conditional(path: str, etag: str):
    status, _, _ = await _fb_call("DELETE", path, headers={"if-match": etag})
    if status in (200, 204):
        return True, False
    if status == 412:
        return False, True
    raise StorageError(f"conditional DELETE {path} returned HTTP {status}")


async def test_db_connection() -> tuple:
    t0 = time.perf_counter()
    if not is_db_enabled():
        return False, 0, "Not Configured"
    session = get_session()
    if session is None:
        return False, 0, "Session Closed"
    try:
        url = await fb_url("stats/health")
        async with session.put(url, json={"ping": int(time.time())}) as resp:
            ms = round((time.perf_counter() - t0) * 1000)
            if resp.status in (200, 201, 204):
                return True, ms, "Connected"
            return False, ms, f"HTTP {resp.status}"
    except Exception as exc:
        ms = round((time.perf_counter() - t0) * 1000)
        return False, ms, config.redact_secret(str(exc))[:35]


def is_human_user(user_obj: dict | None) -> bool:
    if not isinstance(user_obj, dict):
        return False
    uid = user_obj.get("id") or user_obj.get("user_id")
    try:
        uid_int = int(uid)
    except (TypeError, ValueError):
        return False
    if uid_int <= 0:
        return False
    if user_obj.get("is_bot") is True:
        return False
    ctype = str(user_obj.get("type") or "private").strip().lower()
    return ctype == "private"


def _merge_profile(existing: dict, incoming: dict) -> dict:
    merged = {k: v for k, v in dict(existing or {}).items() if k not in _DROPPED_PROFILE_KEYS}
    for k, v in (incoming or {}).items():
        if k in _DROPPED_PROFILE_KEYS:
            continue
        if v is not None and v != "":
            merged[k] = v
    if "description" in merged and not merged.get("bio"):
        merged["bio"] = merged["description"]
    return merged


def cache_user_memory(user_obj: dict, is_registered: bool = False) -> dict:
    if not user_obj:
        return {}
    uid = user_obj.get("id") or user_obj.get("user_id")
    if uid:
        try:
            uid_int = int(uid)
        except Exception:
            return {}
        if not is_human_user({**user_obj, "id": uid_int}):
            return {}
        if is_registered:
            config.active_users.add(uid_int)
        existing = config.user_id_cache.get(uid_int, {})
        old_uname = str(existing.get("username") or "").lstrip("@").lower()
        merged = _merge_profile(existing, user_obj)
        merged["id"] = uid_int
        merged["type"] = "private"
        if len(config.user_id_cache) >= 10000 and uid_int not in config.user_id_cache:
            config.user_id_cache.pop(next(iter(config.user_id_cache)))
        config.user_id_cache[uid_int] = merged
        new_uname = str(merged.get("username") or "").lstrip("@").lower()
        if old_uname and old_uname != new_uname:
            config.username_cache.pop(f"@{old_uname}", None)
        if new_uname:
            key = f"@{new_uname}"
            if len(config.username_cache) >= 10000 and key not in config.username_cache:
                config.username_cache.pop(next(iter(config.username_cache)))
            config.username_cache[key] = merged
        return merged
    if user_obj.get("username") and not user_obj.get("is_bot"):
        key = f"@{str(user_obj['username']).lstrip('@').lower()}"
        existing = config.username_cache.get(key, {})
        merged = _merge_profile(existing, user_obj)
        config.username_cache[key] = merged
        return merged
    return {}


async def _update_username_index(uid_int: int, old_uname: str, new_uname: str) -> None:
    if not is_db_enabled():
        return
    old_clean = old_uname.lstrip("@").lower()
    new_clean = new_uname.lstrip("@").lower()
    tasks = []
    if old_clean and old_clean != new_clean:
        tasks.append(fb_request("DELETE", f"usernames/{fb_key(old_clean)}"))
    if new_clean and new_clean != old_clean:
        tasks.append(fb_request("PUT", f"usernames/{fb_key(new_clean)}", uid_int))
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def save_registered_user(user_obj: dict):
    if not is_human_user(user_obj):
        return
    uid = user_obj.get("id") or user_obj.get("user_id")
    uid_int = int(uid)

    was_registered = uid_int in config.active_users
    prev = dict(config.user_id_cache.get(uid_int, {}))
    merged = cache_user_memory(user_obj, is_registered=True)
    if not merged:
        return

    changed = not was_registered or any(
        prev.get(k) != merged.get(k)
        for k in ("first_name", "last_name", "username", "language_code", "is_premium")
    )
    if not changed or not is_db_enabled():
        return

    now_ts = int(time.time())
    payload = {
        "id": uid_int,
        "first_name": merged.get("first_name", ""),
        "last_name": merged.get("last_name", ""),
        "username": merged.get("username", ""),
        "language_code": merged.get("language_code", ""),
        "is_premium": merged.get("is_premium"),
        "type": "private",
        "updated_at": now_ts,
    }
    if not prev.get("joined_at"):
        payload["joined_at"] = now_ts
        merged["joined_at"] = now_ts
    clean_payload = {k: v for k, v in payload.items() if v is not None and v != ""}
    await fb_request("PATCH", f"bot_users/{fb_key(uid_int)}", clean_payload)
    await _update_username_index(uid_int, str(prev.get("username") or ""), str(merged.get("username") or ""))


def _append_history(existing_list: list | None, old_val: str, limit: int = 5) -> list:
    items = [str(x) for x in (existing_list or []) if x]
    if old_val and old_val not in items:
        items.append(old_val)
    return items[-limit:]


async def save_user(user_obj: dict, log_to_group_text: str = ""):
    if not is_human_user(user_obj):
        return

    uid_int = int(user_obj.get("id") or user_obj.get("user_id"))
    existing = dict(config.user_id_cache.get(uid_int) or {})

    if not existing and is_db_enabled():
        fetched = await fb_request("GET", f"saved_profiles/{fb_key(uid_int)}")
        if isinstance(fetched, dict):
            existing = dict(fetched)
            cache_user_memory(existing, is_registered=False)

    if existing.get("is_bot") is True:
        return

    old_uname = str(existing.get("username") or "").lstrip("@")
    old_full_name = f"{existing.get('first_name', '')} {existing.get('last_name', '')}".strip()

    merged = cache_user_memory({**existing, **user_obj, "id": uid_int, "type": "private"}, is_registered=False)
    if not merged:
        return

    changed_fields = {
        k: merged[k]
        for k in _SYNC_FIELDS
        if merged.get(k) not in (None, "") and existing.get(k) != merged.get(k)
    }

    if is_db_enabled() and (changed_fields or not existing):
        patch_payload: dict = dict(changed_fields)
        patch_payload["id"] = uid_int
        patch_payload["type"] = "private"
        patch_payload["updated_at"] = int(time.time())
        if not existing.get("first_seen_at"):
            patch_payload["first_seen_at"] = patch_payload["updated_at"]

        new_uname = str(merged.get("username") or "").lstrip("@")
        if old_uname and new_uname and old_uname.lower() != new_uname.lower():
            old_u_hist = _append_history(existing.get("old_usernames"), old_uname)
            patch_payload["old_usernames"] = old_u_hist
            merged["old_usernames"] = old_u_hist

        new_full_name = f"{merged.get('first_name', '')} {merged.get('last_name', '')}".strip()
        if old_full_name and new_full_name and old_full_name != new_full_name:
            old_n_hist = _append_history(existing.get("old_names"), old_full_name)
            patch_payload["old_names"] = old_n_hist
            merged["old_names"] = old_n_hist

        await fb_request("PATCH", f"saved_profiles/{fb_key(uid_int)}", patch_payload)
        await _update_username_index(uid_int, old_uname, new_uname)

    if log_to_group_text and config.LOG_GROUP_ID:
        try:
            group_id = int(config.LOG_GROUP_ID) if config.LOG_GROUP_ID.lstrip("-").isdigit() else config.LOG_GROUP_ID
            await send_message(group_id, log_to_group_text, parse_mode="HTML")
        except Exception:
            pass


async def lookup_user_by_id(uid: int) -> dict | None:
    try:
        uid_int = int(uid)
    except (TypeError, ValueError):
        return None
    if uid_int <= 0:
        return None
    if uid_int in config.user_id_cache:
        return dict(config.user_id_cache[uid_int])
    if not is_db_enabled():
        return None

    bot_data, saved_data = await asyncio.gather(
        fb_request("GET", f"bot_users/{fb_key(uid_int)}"),
        fb_request("GET", f"saved_profiles/{fb_key(uid_int)}"),
    )
    merged: dict = {}
    if isinstance(bot_data, dict) and is_human_user({**bot_data, "id": uid_int}):
        merged = _merge_profile(merged, bot_data)
    if isinstance(saved_data, dict) and is_human_user({**saved_data, "id": uid_int}):
        merged = _merge_profile(merged, saved_data)
    if not merged:
        return None
    return cache_user_memory(merged, is_registered=isinstance(bot_data, dict))


async def lookup_user_by_username(target: str) -> dict | None:
    clean = str(target or "").lstrip("@").strip().lower()
    if not clean:
        return None
    key = f"@{clean}"
    if key in config.username_cache:
        return dict(config.username_cache[key])
    if not is_db_enabled():
        return None
    uid = await fb_request("GET", f"usernames/{fb_key(clean)}")
    if not uid:
        return None
    prof = await lookup_user_by_id(int(uid))
    if prof and str(prof.get("username") or "").lstrip("@").lower() == clean:
        return prof
    return prof


async def save_media(key: str, media_obj: dict):
    config.media_store[key] = media_obj
    if is_db_enabled():
        user = media_obj.get("user") or {}
        compact_user = {
            "id": user.get("id"),
            "first_name": user.get("first_name", ""),
            "username": user.get("username", ""),
        }
        db_obj = {
            "type": media_obj.get("type", "media"),
            "filePath": media_obj.get("filePath", ""),
            "fileId": media_obj.get("fileId", ""),
            "fileType": media_obj.get("fileType", "file"),
            "size": media_obj.get("size", "N/A"),
            "user": compact_user,
            "vaultId": media_obj.get("vaultId", ""),
            "browserKey": media_obj.get("browserKey", ""),
            "shareKey": media_obj.get("shareKey", ""),
            "created_at": int(time.time()),
        }
        await fb_request("PUT", f"media/{fb_key(key)}", db_obj)


async def get_media(key: str) -> dict:
    item = config.media_store.get(key)
    if item:
        return item
    if not is_db_enabled():
        return None
    data = await fb_request("GET", f"media/{fb_key(key)}")
    if isinstance(data, dict) and data.get("fileId"):
        config.media_store[key] = data
        return data
    return None


async def sync_stats():
    if not is_db_enabled():
        return
    await fb_request(
        "PATCH",
        "stats/counters",
        {
            "requests": config.bot_stats["requests"],
            "tiktok_downloads": config.bot_stats["tiktok_downloads"],
            "media_generated": config.bot_stats["media_generated"],
            "yt_searches": config.bot_stats["yt_searches"],
            "updated_at": int(time.time()),
        },
    )


async def load_initial_state():
    if not is_db_enabled():
        logger.info("FIREBASE_DB_URL not set; running with in-memory storage")
        return

    bot_users_data, saved_data, stats_data = await asyncio.gather(
        fb_request("GET", "bot_users"),
        fb_request("GET", "saved_profiles"),
        fb_request("GET", "stats/counters"),
    )

    if isinstance(bot_users_data, dict):
        for _, u_obj in bot_users_data.items():
            if isinstance(u_obj, dict) and is_human_user(u_obj):
                cache_user_memory(u_obj, is_registered=True)

    if isinstance(saved_data, dict):
        for _, p_obj in saved_data.items():
            if isinstance(p_obj, dict) and is_human_user(p_obj):
                cache_user_memory(p_obj, is_registered=False)

    logger.info(
        "Loaded %d registered users and %d total human cached profiles",
        len(config.active_users),
        len(config.user_id_cache),
    )

    if isinstance(stats_data, dict):
        config.bot_stats["requests"] = max(config.bot_stats["requests"], int(stats_data.get("requests", 0)))
        config.bot_stats["tiktok_downloads"] = max(
            config.bot_stats["tiktok_downloads"], int(stats_data.get("tiktok_downloads", 0))
        )
        config.bot_stats["media_generated"] = max(
            config.bot_stats["media_generated"], int(stats_data.get("media_generated", 0))
        )
        config.bot_stats["yt_searches"] = max(
            config.bot_stats["yt_searches"], int(stats_data.get("yt_searches", 0))
        )
