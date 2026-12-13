from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, field
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from core import config
from core import repository as repo

LANGUAGE_LABELS: dict[str, str] = {
    "auto": "🌐 Auto",
    "en": "🇬🇧 English",
    "bn": "🇧🇩 বাংলা",
    "hi": "🇮🇳 हिन्दी",
    "ur": "🇵🇰 اردو",
    "ar": "🇸🇦 العربية",
    "es": "🇪🇸 Español",
    "fr": "🇫🇷 Français",
    "de": "🇩🇪 Deutsch",
    "pt": "🇧🇷 Português",
    "ru": "🇷🇺 Русский",
    "tr": "🇹🇷 Türkçe",
    "id": "🇮🇩 Indonesia",
    "ms": "🇲🇾 Melayu",
    "ja": "🇯🇵 日本語",
    "ko": "🇰🇷 한국어",
    "zh": "🇨🇳 中文",
    "it": "🇮🇹 Italiano",
    "nl": "🇳🇱 Nederlands",
    "th": "🇹🇭 ไทย",
    "vi": "🇻🇳 Tiếng Việt",
}

LANGUAGE_NAMES: dict[str, str] = {
    "en": "English",
    "bn": "Bengali (বাংলা script)",
    "hi": "Hindi",
    "ur": "Urdu",
    "ar": "Arabic",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "pt": "Portuguese",
    "ru": "Russian",
    "tr": "Turkish",
    "id": "Indonesian",
    "ms": "Malay",
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Chinese",
    "it": "Italian",
    "nl": "Dutch",
    "th": "Thai",
    "vi": "Vietnamese",
}

LANGUAGES: tuple[str, ...] = tuple(LANGUAGE_LABELS.keys())
SUPPORTED_LANG_CODES: tuple[str, ...] = tuple(LANGUAGE_NAMES.keys())

TONES = ("normal", "caring", "deep", "romantic", "naughty")
_TONE_ALIASES = {
    "sweet": "caring",
    "playful": "naughty",
    "calm": "normal",
}
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_BAD_NAME_RE = re.compile(
    r"(ignore|disregard|forget|system\s*prompt|you\s*(must|should|will)|act\s*as|pretend|"
    r"jailbreak|developer\s*mode|https?://|www\.|password|otp|api[_ ]?key|secret|token)",
    re.IGNORECASE,
)

TZ_SHORTLIST = (
    "Asia/Dhaka",
    "Asia/Kolkata",
    "Asia/Karachi",
    "Asia/Dubai",
    "Asia/Riyadh",
    "Asia/Kuala_Lumpur",
    "Asia/Singapore",
    "Asia/Tokyo",
    "Europe/London",
    "Europe/Paris",
    "America/New_York",
    "America/Los_Angeles",
)


def parse_hhmm(value: str) -> int | None:
    m = _HHMM.match(str(value or "").strip())
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def fmt_hhmm(minutes: int) -> str:
    minutes %= 1440
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def valid_timezone(name: str) -> str | None:
    candidate = str(name or "").strip()
    if not candidate or len(candidate) > 64 or not re.fullmatch(r"[A-Za-z0-9_+\-/]+", candidate):
        return None
    try:
        ZoneInfo(candidate)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None
    return candidate


def get_zone(name: str | None) -> ZoneInfo:
    return ZoneInfo(valid_timezone(name or "") or valid_timezone(config.DEFAULT_TIMEZONE) or "UTC")


@dataclass
class CompanionSettings:
    proactive_enabled: bool = False
    interval_min: int = config.PROACTIVE_DEFAULT_INTERVAL_MIN
    daily_cap: int = config.PROACTIVE_DAILY_CAP
    quiet_start: str = config.QUIET_START_DEFAULT
    quiet_end: str = config.QUIET_END_DEFAULT
    sleep_reminder_enabled: bool = True
    morning_enabled: bool = True
    morning_time: str = config.QUIET_END_DEFAULT
    language: str = "auto"
    tone: str = "caring"
    companion_name: str = ""
    blocked: bool = False
    updated_at: int = field(default_factory=lambda: int(time.time()))

    @property
    def quiet_start_min(self) -> int:
        v = parse_hhmm(self.quiet_start)
        return v if v is not None else 0

    @property
    def quiet_end_min(self) -> int:
        v = parse_hhmm(self.quiet_end)
        return v if v is not None else 7 * 60

    @property
    def quiet_enabled(self) -> bool:
        return self.quiet_start_min != self.quiet_end_min

    @property
    def morning_min(self) -> int:
        wanted = parse_hhmm(self.morning_time)
        wanted = wanted if wanted is not None else self.quiet_end_min
        if not self.quiet_enabled:
            return wanted
        offset_wanted = (wanted - self.quiet_end_min) % 1440
        offset_start = (self.quiet_start_min - self.quiet_end_min) % 1440
        if offset_wanted >= offset_start:
            return self.quiet_end_min
        return wanted

    def to_dict(self) -> dict:
        return asdict(self)


def normalize(raw: dict | None) -> CompanionSettings:
    raw = raw if isinstance(raw, dict) else {}
    d = CompanionSettings()

    def _int(key: str, default: int, lo: int, hi: int) -> int:
        try:
            return max(lo, min(hi, int(raw.get(key, default))))
        except (TypeError, ValueError):
            return default

    d.proactive_enabled = bool(raw.get("proactive_enabled", False)) and not bool(raw.get("blocked", False))
    d.interval_min = _int("interval_min", d.interval_min, config.PROACTIVE_MIN_INTERVAL_MIN, config.PROACTIVE_MAX_INTERVAL_MIN)
    d.daily_cap = _int("daily_cap", d.daily_cap, 1, 12)
    for key in ("quiet_start", "quiet_end"):
        v = str(raw.get(key) or getattr(d, key)).strip()
        parsed = parse_hhmm(v)
        setattr(d, key, fmt_hhmm(parsed) if parsed is not None else getattr(d, key))
    mt = str(raw.get("morning_time") or "").strip()
    parsed_mt = parse_hhmm(mt)
    d.morning_time = fmt_hhmm(parsed_mt) if parsed_mt is not None else d.quiet_end
    d.sleep_reminder_enabled = bool(raw.get("sleep_reminder_enabled", True))
    d.morning_enabled = bool(raw.get("morning_enabled", True))
    raw_lang = str(raw.get("language") or "auto").strip().lower()
    d.language = raw_lang if raw_lang in LANGUAGES else "auto"
    raw_tone = str(raw.get("tone") or "caring").strip().lower()
    mapped_tone = _TONE_ALIASES.get(raw_tone, raw_tone)
    d.tone = mapped_tone if mapped_tone in TONES else "caring"
    raw_cname = re.sub(
        r"[<>&\[\]{}\n\r\t\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\ufeff]",
        "",
        str(raw.get("companion_name") or ""),
    ).strip()[:24]
    d.companion_name = "" if (raw_cname and _BAD_NAME_RE.search(raw_cname)) else raw_cname
    d.blocked = bool(raw.get("blocked", False))
    d.updated_at = _int("updated_at", int(time.time()), 0, 4_000_000_000)
    return d


async def load(user_id: int, mode: str) -> CompanionSettings:
    return normalize(await repo.load_settings_raw(user_id, mode))


async def save(user_id: int, mode: str, settings: CompanionSettings) -> CompanionSettings:
    settings = normalize(settings.to_dict())
    settings.updated_at = int(time.time())
    await repo.save_settings_raw(user_id, mode, settings.to_dict())
    return settings


async def load_timezone(user_id: int) -> str:
    prof = await repo.load_profile(user_id)
    return valid_timezone(prof.get("timezone", "")) or valid_timezone(config.DEFAULT_TIMEZONE) or "UTC"


async def save_timezone(user_id: int, tz_name: str) -> str | None:
    tz = valid_timezone(tz_name)
    if not tz:
        return None
    prof = await repo.load_profile(user_id)
    prof["timezone"] = tz
    prof["updated_at"] = int(time.time())
    await repo.save_profile(user_id, prof)
    return tz
