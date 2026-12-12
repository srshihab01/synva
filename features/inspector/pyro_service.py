"""Pyrogram (MTProto) user-session service for the inspector.

Security
--------
* Credentials come only from the environment (``API_ID``, ``API_HASH``,
  ``TELEGRAM_SESSION_STRING``). The client runs ``in_memory=True`` so Pyrogram never writes a
  ``.session`` file, and nothing here ever logs or returns a credential - every exception text
  passes through ``config.redact_secret``.
* Only fields Telegram already exposes to that account are read. Phone numbers and
  last-seen/online status are intentionally NOT surfaced.

Registration month
------------------
The ONLY legitimate source is the ``registration_month`` field of the ``PeerSettings``
returned inside ``users.getFullUser`` (it backs the "registered: <month year>" hint Telegram
shows for unknown senders). It exists only in recent TL layers and is only populated when
Telegram chooses to show that hint for the peer. Everything else is "Unavailable". See
``docs/REGISTRATION_DATE_RESEARCH.md``. Nothing is ever estimated from the user id.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from core import config

logger = logging.getLogger("synva")

READY, DISABLED, FAILED, STARTING = "ready", "disabled", "failed", "starting"

_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_AUTH_FATAL = {
    "AuthKeyUnregistered", "AuthKeyInvalid", "AuthKeyDuplicated", "SessionRevoked", "SessionExpired",
    "UserDeactivated", "UserDeactivatedBan", "Unauthorized", "SessionPasswordNeeded",
}
_NOT_FOUND = {"UsernameNotOccupied", "UsernameInvalid", "PeerIdInvalid", "UserIdInvalid", "ChannelInvalid", "ChannelPrivate", "ChatIdInvalid", "BotInvalid"}
_TRANSIENT = {"InternalServerError", "Timeout", "TimeoutError", "ServiceUnavailable", "RpcCallFail", "NetworkMigrate", "Connection"}
_REG_RE = re.compile(r"^\s*(\d{1,2})[./\-](\d{4})\s*$")
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def normalize_identifier(raw: str | int) -> tuple[str, str | int] | None:
    """Validate user input: ``@name`` / ``name`` / numeric id -> ``("username", name)`` or ``("id", int)``."""
    text = str(raw or "").strip()
    if not text or len(text) > 64:
        return None
    if text.startswith("https://t.me/") or text.startswith("t.me/"):
        text = text.rsplit("/", 1)[-1]
    text = text.lstrip("@")
    if text.lstrip("-").isdigit():
        value = int(text)
        return ("id", value) if 0 < value < 2**52 else None
    return ("username", text) if _USERNAME_RE.match(text) else None


def parse_registration_month(raw: Any) -> str | None:
    """``"08.2013"`` -> ``"Aug 2013"``; unknown shapes are rejected, never guessed."""
    if not raw:
        return None
    m = _REG_RE.match(str(raw))
    if not m:
        return None
    month, year = int(m.group(1)), int(m.group(2))
    if not (1 <= month <= 12 and 2013 <= year <= 2100):
        return None
    return f"{_MONTHS[month - 1]} {year}"


def _err_name(exc: BaseException) -> str:
    for cls in type(exc).__mro__:
        if cls.__name__ in _AUTH_FATAL or cls.__name__ in _NOT_FOUND or cls.__name__ in _TRANSIENT or cls.__name__.startswith("FloodWait") or cls.__name__ == "FloodPremiumWait":
            return cls.__name__
    return type(exc).__name__


def _flood_seconds(exc: BaseException) -> int:
    for attr in ("value", "x", "seconds"):
        v = getattr(exc, attr, None)
        if isinstance(v, (int, float)):
            return int(v)
    return 30


@dataclass
class PyroResult:
    ok: bool = False
    profile: dict = field(default_factory=dict)
    error: str = ""          # short machine-readable reason (never contains secrets)
    incomplete: bool = False
    attempts: int = 0


def is_complete(profile: dict) -> bool:
    return bool(profile.get("id")) and bool(profile.get("first_name") or profile.get("title") or profile.get("username"))


def _nz(value: Any) -> Any:
    return None if value in (None, "", [], {}) else value


def build_profile(user: Any, chat: Any = None, registration: str | None = None) -> dict:
    """Convert Pyrogram ``User``/``Chat`` objects to the bot's profile dict (only real, non-empty values)."""
    prof: dict[str, Any] = {}

    def put(key: str, value: Any) -> None:
        if value is not None and value != "":
            prof[key] = value

    for src in (chat, user):  # user fields win over chat fields
        if src is None:
            continue
        put("id", getattr(src, "id", None))
        put("first_name", getattr(src, "first_name", None))
        put("last_name", getattr(src, "last_name", None))
        put("username", getattr(src, "username", None))
        put("title", getattr(src, "title", None))
        put("is_verified", getattr(src, "is_verified", None))
        put("is_scam", getattr(src, "is_scam", None))
        put("is_fake", getattr(src, "is_fake", None))
        put("is_restricted", getattr(src, "is_restricted", None))
        put("dc_id", getattr(src, "dc_id", None))
    if user is not None:
        put("is_bot", getattr(user, "is_bot", None))
        put("is_premium", getattr(user, "is_premium", None))
        put("is_deleted", getattr(user, "is_deleted", None))
        put("is_support", getattr(user, "is_support", None))
        put("language_code", getattr(user, "language_code", None))
    if chat is not None:
        put("bio", getattr(chat, "bio", None) or getattr(chat, "description", None))
        ctype = getattr(chat, "type", None)
        put("type", str(getattr(ctype, "value", ctype) or "").lower() or None)
    prof.setdefault("type", "private")
    if prof.get("type") == "bot":
        prof["type"], prof["is_bot"] = "private", True
    # Never report a bare `False` for fields Telegram simply did not provide.
    prof = {k: v for k, v in prof.items() if v is not None}
    if registration:
        prof["registration_month"] = registration
        prof["registration_source"] = "telegram_peer_settings"
    return prof


ClientFactory = Callable[[], Any]


class PyroService:
    def __init__(
        self,
        api_id: int | None = None,
        api_hash: str | None = None,
        session_string: str | None = None,
        client_factory: ClientFactory | None = None,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._api_id = config.API_ID if api_id is None else api_id
        self._api_hash = config.API_HASH if api_hash is None else api_hash
        self._session = config.TELEGRAM_SESSION_STRING if session_string is None else session_string
        self._factory = client_factory
        self._sleep, self._clock = sleep, clock
        self._client: Any = None
        self.status = DISABLED if not self.configured else STARTING
        self.last_error = ""
        self._cooldown_until = 0.0
        self._sem = asyncio.Semaphore(config.PYRO_MAX_CONCURRENCY)
        self._inflight: dict[tuple, asyncio.Future] = {}
        self._cache: dict[tuple, tuple[float, PyroResult]] = {}
        self._start_lock = asyncio.Lock()
        self.me_id: int | None = None

    @property
    def configured(self) -> bool:
        return bool(self._api_id and self._api_hash and self._session)

    @property
    def available(self) -> bool:
        return self.status == READY and self._clock() >= self._cooldown_until

    def diagnostics(self) -> dict:
        """Safe-to-display status (no credentials, no account identifiers)."""
        return {
            "configured": self.configured,
            "status": self.status,
            "cooldown_s": max(0, int(self._cooldown_until - self._clock())),
            "last_error": self.last_error[:120],
        }

    # ------------------------------------------------------------------ lifecycle
    def _make_client(self) -> Any:
        if self._factory is not None:
            return self._factory()
        from pyrogram import Client  # imported lazily: optional dependency

        return Client(
            name="synva_inspector",
            api_id=self._api_id,
            api_hash=self._api_hash,
            session_string=self._session,
            in_memory=True,   # no session file is ever written to disk
            no_updates=True,  # we only make requests
        )

    async def start(self) -> bool:
        """Connect and validate the session. Never raises; failure leaves the service disabled."""
        if not self.configured:
            self.status = DISABLED
            return False
        async with self._start_lock:
            if self.status == READY:
                return True
            self.status = STARTING
            client = None
            try:
                client = self._make_client()
                await asyncio.wait_for(client.start(), timeout=config.PYRO_START_TIMEOUT_SEC)
                me = await asyncio.wait_for(client.get_me(), timeout=config.PYRO_LOOKUP_TIMEOUT_SEC)
                if getattr(me, "is_bot", False):
                    raise RuntimeError("TELEGRAM_SESSION_STRING belongs to a bot; a user session is required")
                self.me_id = getattr(me, "id", None)
                self._client = client
                self.status = READY
                logger.info("Pyrogram inspector session validated")
                return True
            except Exception as exc:
                self.last_error = _err_name(exc) if _err_name(exc) in _AUTH_FATAL else config.redact_secret(f"{type(exc).__name__}: {exc}")[:160]
                self.status = FAILED
                logger.warning("Pyrogram session unavailable: %s", self.last_error)
                if client is not None:
                    try:
                        await asyncio.wait_for(client.stop(), timeout=5)
                    except Exception:
                        pass
                return False

    async def stop(self) -> None:
        client, self._client = self._client, None
        if self.status != DISABLED:
            self.status = DISABLED if not self.configured else FAILED
        if client is not None:
            try:
                await asyncio.wait_for(client.stop(), timeout=8)
            except Exception as exc:
                logger.info("Pyrogram stop: %s", config.redact_secret(repr(exc)))

    # ------------------------------------------------------------------ lookup
    async def lookup(self, identifier: str | int) -> PyroResult:
        norm = normalize_identifier(identifier)
        if norm is None:
            return PyroResult(error="invalid_identifier")
        if not self.configured:
            return PyroResult(error="not_configured")
        if self.status != READY:
            return PyroResult(error=f"unavailable_{self.status}")
        if self._clock() < self._cooldown_until:
            return PyroResult(error="flood_cooldown")
        key = (norm[0], str(norm[1]).lower())
        cached = self._cache.get(key)
        if cached and config.PYRO_CACHE_TTL_SEC and self._clock() - cached[0] < config.PYRO_CACHE_TTL_SEC and cached[1].ok:
            return cached[1]
        pending = self._inflight.get(key)
        if pending is not None:  # concurrent identical lookup: share the single in-flight request
            return await asyncio.shield(pending)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._inflight[key] = fut
        try:
            result = await self._lookup_with_retries(norm)
            if result.ok and not result.incomplete:
                if len(self._cache) > 500:
                    self._cache.clear()
                self._cache[key] = (self._clock(), result)
            fut.set_result(result)
            return result
        except BaseException as exc:
            if not fut.done():
                fut.set_result(PyroResult(error=_err_name(exc)))
            raise
        finally:
            self._inflight.pop(key, None)

    async def _lookup_with_retries(self, norm: tuple[str, str | int]) -> PyroResult:
        last = PyroResult(error="failed")
        for attempt in range(1, config.PYRO_MAX_RETRIES + 1):
            try:
                async with self._sem:
                    profile = await asyncio.wait_for(self._fetch(norm), timeout=config.PYRO_LOOKUP_TIMEOUT_SEC)
                res = PyroResult(ok=True, profile=profile, attempts=attempt, incomplete=not is_complete(profile))
                return res
            except asyncio.TimeoutError:
                last = PyroResult(error="timeout", attempts=attempt)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                name = _err_name(exc)
                if name.startswith("FloodWait") or name == "FloodPremiumWait":
                    wait = _flood_seconds(exc)
                    logger.warning("Pyrogram FloodWait %ss (attempt %s)", wait, attempt)
                    if wait <= config.PYRO_FLOOD_SLEEP_MAX_SEC and attempt < config.PYRO_MAX_RETRIES:
                        await self._sleep(wait + 0.5)
                        last = PyroResult(error="flood_wait", attempts=attempt)
                        continue
                    self._cooldown_until = self._clock() + min(wait, 900)
                    return PyroResult(error="flood_wait", attempts=attempt)
                if name in _AUTH_FATAL:
                    self.status, self.last_error = FAILED, name
                    logger.error("Pyrogram session rejected by Telegram (%s); disabling provider", name)
                    return PyroResult(error="session_invalid", attempts=attempt)
                if name in _NOT_FOUND:
                    return PyroResult(error="not_found", attempts=attempt)
                if isinstance(exc, (ConnectionError, OSError)) or name in _TRANSIENT:
                    last = PyroResult(error="network", attempts=attempt)
                    await self._sleep(0.5 * attempt)
                    continue
                logger.warning("Pyrogram lookup error: %s", config.redact_secret(f"{name}: {exc}")[:200])
                return PyroResult(error="rpc_error", attempts=attempt)
        return last

    async def _fetch(self, norm: tuple[str, str | int]) -> dict:
        client = self._client
        kind, value = norm
        target: Any = f"@{value}" if kind == "username" else int(value)
        user = chat = None
        try:
            user = await client.get_users(target)
            if isinstance(user, list):
                user = user[0] if user else None
        except Exception as exc:
            if _err_name(exc) not in _NOT_FOUND:
                raise
            user = None  # not a user (or unknown): fall through to get_chat
        if user is None:
            # Not a user: maybe a group/channel username. get_chat handles those.
            chat = await client.get_chat(target)
        else:
            try:  # bio / extra public fields live on the chat object of a user
                chat = await client.get_chat(user.id)
            except Exception as exc:
                if _err_name(exc).startswith("FloodWait") or _err_name(exc) in _AUTH_FATAL:
                    raise
                chat = None
        registration = await self._registration_month(user) if user is not None else None
        return build_profile(user, chat, registration)

    async def _registration_month(self, user: Any) -> str | None:
        """Read ``PeerSettings.registration_month`` from users.getFullUser, if this TL layer has it."""
        try:
            from pyrogram.raw import functions  # type: ignore

            peer = await self._client.resolve_peer(user.id)
            full = await self._client.invoke(functions.users.GetFullUser(id=peer))
            settings = getattr(getattr(full, "full_user", None), "settings", None)
            return parse_registration_month(getattr(settings, "registration_month", None))
        except Exception as exc:
            name = _err_name(exc)
            if name.startswith("FloodWait") or name in _AUTH_FATAL:
                raise
            return None  # field absent in this layer / not provided by Telegram -> Unavailable

    async def download_profile_photo(self, user_id: int, max_bytes: int = 2_000_000) -> bytes | None:
        """Best-effort profile photo download (size-capped)."""
        if not self.available:
            return None
        try:
            async with self._sem:
                chat = await asyncio.wait_for(self._client.get_chat(int(user_id)), timeout=config.PYRO_LOOKUP_TIMEOUT_SEC)
                photo = getattr(chat, "photo", None)
                if not photo:
                    return None
                buf = await asyncio.wait_for(self._client.download_media(photo.big_file_id, in_memory=True), timeout=config.PYRO_LOOKUP_TIMEOUT_SEC * 2)
            data = buf.getvalue() if hasattr(buf, "getvalue") else None
            return data if data and len(data) <= max_bytes else None
        except Exception:
            return None


_service: PyroService | None = None


def get_service() -> PyroService:
    global _service
    if _service is None:
        _service = PyroService()
    return _service


def set_service(service: PyroService | None) -> None:
    global _service
    _service = service
