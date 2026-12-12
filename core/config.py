from collections import OrderedDict
import hashlib
import html
import os
import platform
import re
import time

def _int_env(name: str, default: int, lo: int | None = None, hi: int | None = None) -> int:
    """Read an integer env var; fall back to *default* on junk and clamp to [lo, hi]."""
    try:
        val = int(str(os.environ.get(name, default)).strip())
    except (TypeError, ValueError):
        val = default
    if lo is not None:
        val = max(lo, val)
    if hi is not None:
        val = min(hi, val)
    return val


def _bool_env(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
RENDER_EXTERNAL_URL = os.environ.get("RENDER_EXTERNAL_URL", "").strip()
APP_URL = os.environ.get("APP_URL", "").strip()
PORT = _int_env("PORT", 3000, 1, 65535)
USE_POLLING = os.environ.get("USE_POLLING", "false").lower() == "true"
VERIFY_CHANNEL = os.environ.get("VERIFY_CHANNEL", "@SRmodxPremium")
FIREBASE_DB_URL = os.environ.get("FIREBASE_DB_URL", "").strip().rstrip("/")
FIREBASE_DB_SECRET = os.environ.get("FIREBASE_DB_SECRET", "").strip()
FIREBASE_SERVICE_ACCOUNT_JSON = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()
YT_API_KEY = os.environ.get("YT_API_KEY", "").strip()
YT_COOKIES = os.environ.get("YT_COOKIES", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "").strip()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.environ.get("GROQ_MODEL", "").strip()
BACKUP_AI_KEY = os.environ.get("BACKUP_AI_KEY", "").strip()
BACKUP_AI_BASE_URL = os.environ.get("BACKUP_AI_BASE_URL", "https://api.groq.com/openai/v1").strip()
LOG_GROUP_ID = os.environ.get("LOG_GROUP_ID", "").strip()
AI_DAILY_LIMIT = _int_env("AI_DAILY_LIMIT", 30, 0)
TTS_DAILY_LIMIT = _int_env("TTS_DAILY_LIMIT", 20, 0)
ADMIN_IDS = {
    int(x.strip())
    for x in os.environ.get("ADMIN_ID", "").split(",")
    if x.strip().lstrip("-").isdigit()
}

# --- Telegram MTProto (Pyrogram) user session -------------------------------------
# All three must be set for the Pyrogram-first inspector to activate. They are read
# from the environment only and are never logged, stored in the DB or sent to users.
API_ID = _int_env("API_ID", 0, 0)
API_HASH = os.environ.get("API_HASH", "").strip()
TELEGRAM_SESSION_STRING = os.environ.get("TELEGRAM_SESSION_STRING", "").strip()
PYRO_START_TIMEOUT_SEC = _int_env("PYRO_START_TIMEOUT_SEC", 30, 5, 120)
PYRO_LOOKUP_TIMEOUT_SEC = _int_env("PYRO_LOOKUP_TIMEOUT_SEC", 12, 3, 60)
PYRO_MAX_RETRIES = _int_env("PYRO_MAX_RETRIES", 2, 1, 4)
PYRO_MAX_CONCURRENCY = _int_env("PYRO_MAX_CONCURRENCY", 3, 1, 10)
PYRO_FLOOD_SLEEP_MAX_SEC = _int_env("PYRO_FLOOD_SLEEP_MAX_SEC", 8, 0, 60)
PYRO_CACHE_TTL_SEC = _int_env("PYRO_CACHE_TTL_SEC", 600, 0, 86400)
LOOKUP_USER_LIMIT_PER_MIN = _int_env("LOOKUP_USER_LIMIT_PER_MIN", 6, 1, 60)

# --- Companion scheduler -----------------------------------------------------------
DEFAULT_TIMEZONE = os.environ.get("DEFAULT_TIMEZONE", "Asia/Dhaka").strip() or "Asia/Dhaka"
SCHEDULER_ENABLED = _bool_env("SCHEDULER_ENABLED", True)
SCHEDULER_TICK_SEC = _int_env("SCHEDULER_TICK_SEC", 60, 10, 600)
PROACTIVE_DEFAULT_INTERVAL_MIN = _int_env("PROACTIVE_DEFAULT_INTERVAL_MIN", 240, 60, 1440)
PROACTIVE_MIN_INTERVAL_MIN = _int_env("PROACTIVE_MIN_INTERVAL_MIN", 60, 15, 1440)
PROACTIVE_MAX_INTERVAL_MIN = _int_env("PROACTIVE_MAX_INTERVAL_MIN", 1440, 60, 10080)
PROACTIVE_DAILY_CAP = _int_env("PROACTIVE_DAILY_CAP", 3, 1, 12)
PROACTIVE_MAX_UNANSWERED = _int_env("PROACTIVE_MAX_UNANSWERED", 3, 1, 10)
QUIET_START_DEFAULT = os.environ.get("QUIET_START_DEFAULT", "00:00").strip() or "00:00"
QUIET_END_DEFAULT = os.environ.get("QUIET_END_DEFAULT", "07:00").strip() or "07:00"
MORNING_GRACE_MIN = _int_env("MORNING_GRACE_MIN", 240, 15, 720)
SLEEP_REMINDER_GRACE_MIN = _int_env("SLEEP_REMINDER_GRACE_MIN", 90, 5, 360)
SLEEP_NUDGE_COOLDOWN_MIN = _int_env("SLEEP_NUDGE_COOLDOWN_MIN", 45, 5, 360)
SLEEP_NUDGE_MAX_PER_NIGHT = _int_env("SLEEP_NUDGE_MAX_PER_NIGHT", 3, 0, 10)
SILENT_NIGHT_MESSAGES = _bool_env("SILENT_NIGHT_MESSAGES", True)

# --- TTS ------------------------------------------------------------------------
TTS_MAX_CHARS = _int_env("TTS_MAX_CHARS", 4000, 200, 20000)
TTS_CHUNK_CHARS = _int_env("TTS_CHUNK_CHARS", 900, 200, 2000)
TTS_VALIDATE_ON_START = _bool_env("TTS_VALIDATE_ON_START", True)

# --- Database / migration -----------------------------------------------------------
SCHEMA_VERSION = 3
MIGRATE_ON_START = _bool_env("MIGRATE_ON_START", True)
BACKUP_BEFORE_MIGRATE = _bool_env("BACKUP_BEFORE_MIGRATE", True)
FIREBASE_RETRIES = _int_env("FIREBASE_RETRIES", 2, 0, 5)

# --- Security -----------------------------------------------------------------------
# When ADMIN_ID is empty the admin surface is LOCKED unless this is explicitly enabled.
ALLOW_OPEN_ADMIN = _bool_env("ALLOW_OPEN_ADMIN", False)
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").strip().upper() or "INFO"
LOG_FORMAT = os.environ.get("LOG_FORMAT", "text").strip().lower() or "text"

BOT_NAME = "Synva"
AI_NAME = "Synva AI"
VOICE_NAME = "Synva Voice"
MAX_MEDIA_ITEMS = _int_env("MAX_MEDIA_ITEMS", 2000, 10)
MAX_UPLOAD_MB = 45
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024

WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "").strip() or (
    hashlib.sha256(f"synva:{BOT_TOKEN}".encode("utf-8")).hexdigest()[:48]
    if BOT_TOKEN
    else ""
)

bot_state = {
    "username": os.environ.get("BOT_USERNAME", "").strip(),
}


class LRUMediaStore(OrderedDict):
    def __init__(self, maxsize: int = MAX_MEDIA_ITEMS):
        super().__init__()
        self.maxsize = maxsize

    def get(self, key, default=None):
        if key in self:
            self.move_to_end(key)
            return super().get(key)
        return default

    def __setitem__(self, key, value):
        if key in self:
            self.move_to_end(key)
        super().__setitem__(key, value)
        while len(self) > self.maxsize:
            self.popitem(last=False)


media_store = LRUMediaStore(MAX_MEDIA_ITEMS)
yt_search_cache = LRUMediaStore(300)
tts_cache = LRUMediaStore(300)
active_users = set()
username_cache = {}
user_id_cache = {}
pdf_sessions = {}

bot_stats = {
    "start_time": time.time(),
    "requests": 0,
    "tiktok_downloads": 0,
    "media_generated": 0,
    "yt_searches": 0,
}

_SECRET_PATTERNS = (
    re.compile(r"AQ\.[A-Za-z0-9._-]+"),
    re.compile(r"gsk_[A-Za-z0-9_-]+"),
    re.compile(r"AIza[0-9A-Za-z_-]+"),
    re.compile(r"bot\d+:[A-Za-z0-9_-]+"),
    re.compile(r"(?i)(\b(?:access_token|refresh_token|id_token|auth|api_hash|api_key|session_string|session|secret)=)[^&\s\"']+"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"),
    # Pyrogram/Telethon-style session strings and similarly long opaque tokens.
    re.compile(r"[A-Za-z0-9_\-+/=]{200,}"),
)


def _secret_values() -> tuple:
    """Current secret values, resolved lazily so tests/rotations are honoured."""
    values = [
        BOT_TOKEN,
        WEBHOOK_SECRET,
        FIREBASE_DB_SECRET,
        FIREBASE_SERVICE_ACCOUNT_JSON,
        YT_API_KEY,
        YT_COOKIES,
        GEMINI_API_KEY,
        GROQ_API_KEY,
        BACKUP_AI_KEY,
        API_HASH,
        TELEGRAM_SESSION_STRING,
    ]
    # A service-account JSON also leaks piecewise (private key, key id).
    if FIREBASE_SERVICE_ACCOUNT_JSON:
        try:
            import json as _json

            info = _json.loads(FIREBASE_SERVICE_ACCOUNT_JSON)
            values.extend([info.get("private_key", ""), info.get("private_key_id", "")])
        except Exception:
            pass
    return tuple(v for v in values if v and len(v) >= 6)


def redact_secret(text: str) -> str:
    """Remove every known secret value and secret-shaped token from *text*."""
    if not text:
        return ""
    out = str(text)
    for secret in sorted(_secret_values(), key=len, reverse=True):
        out = out.replace(secret, "[REDACTED]")
    for pat in _SECRET_PATTERNS:
        if pat.groups:
            out = pat.sub(lambda m: f"{m.group(1)}[REDACTED]", out)
        else:
            out = pat.sub("[REDACTED]", out)
    return out


TTS_STYLES = [
    {"id": "bn_f", "label": "🇧🇩 Bangla Girl", "voice": "bn-BD-NabanitaNeural", "rate": "+0%", "pitch": "+0Hz", "fallback_lang": "bn", "style": "primary"},
    {"id": "bn_m", "label": "🇧🇩 Bangla Boy", "voice": "bn-BD-PradeepNeural", "rate": "+0%", "pitch": "+0Hz", "fallback_lang": "bn", "style": "primary"},
    {"id": "bn_in", "label": "🇮🇳 Bengali Soft", "voice": "bn-IN-TanishaaNeural", "rate": "+0%", "pitch": "+2Hz", "fallback_lang": "bn", "style": "primary"},
    {"id": "en_f", "label": "🇺🇸 English Girl", "voice": "en-US-JennyNeural", "rate": "+0%", "pitch": "+0Hz", "fallback_lang": "en", "style": "success"},
    {"id": "en_m", "label": "🇺🇸 English Boy", "voice": "en-US-AndrewMultilingualNeural", "rate": "+0%", "pitch": "+0Hz", "fallback_lang": "en", "style": "success"},
    {"id": "uk_f", "label": "🇬🇧 British Girl", "voice": "en-GB-SoniaNeural", "rate": "+0%", "pitch": "+0Hz", "fallback_lang": "en", "style": "success"},
    {"id": "deep", "label": "🎙️ Deep Heavy", "voice": "auto_male", "rate": "-8%", "pitch": "-18Hz", "fallback_lang": "auto", "style": "primary"},
    {"id": "fast", "label": "⚡ Fast Energy", "voice": "auto_female", "rate": "+28%", "pitch": "+6Hz", "fallback_lang": "auto", "style": "primary"},
    {"id": "cute", "label": "🧸 Sweet Pitch", "voice": "auto_female", "rate": "+5%", "pitch": "+20Hz", "fallback_lang": "auto", "style": "success"},
    {"id": "calm", "label": "🌙 Calm Story", "voice": "auto_male", "rate": "-18%", "pitch": "-6Hz", "fallback_lang": "auto", "style": "success"},
]


BOT_COMMANDS = [
    {"command": "start", "description": "🚀 Start Synva"},
    {"command": "ai", "description": "🤖 Chat with Synva AI"},
    {"command": "tts", "description": "🎙️ Synva Voice Studio"},
    {"command": "tr", "description": "🌐 Smart AI Translator"},
    {"command": "pdf", "description": "📄 Pro PDF Studio"},
    {"command": "gif", "description": "🎞️ Video to HD GIF"},
    {"command": "dl", "description": "📥 Download social video"},
    {"command": "companion", "description": "💞 Companion hub & settings"},
    {"command": "tools", "description": "🧰 All tools & commands"},
    {"command": "help", "description": "💡 Show help menu"},
]


STRINGS = {
    "welcome": lambda name: (
        f"<blockquote>👋 <b>Hello, {html.escape(name or 'User')}!</b></blockquote>\n"
        f"<blockquote>Welcome to <b>{BOT_NAME}</b> — your all-in-one <b>{AI_NAME}</b> ChatBox, Secure Media Vault, <b>{VOICE_NAME}</b>, Image &amp; Audio Studios, Pro PDF, Text-to-PDF/Pic, Translator &amp; Downloader Suite. ⚡</blockquote>"
    ),
    "help": (
        f"<blockquote>✨ <b>{BOT_NAME} • Command &amp; Feature Hub</b></blockquote>\n"
        f"<blockquote expandable>🤖 <b>{AI_NAME} &amp; Voice Studio:</b>\n"
        f" · /ai - Open {AI_NAME} ChatBox (Voice + Vision + Memory)\n"
        f" · /tts - {VOICE_NAME} (19 Languages · neural voices + styles)\n"
        f" · /tr - Interactive AI Translator (20 Languages)\n"
        f" · /gif - Convert video into HD GIF / Animation</blockquote>\n"
        f"<blockquote expandable>🧰 <b>Media &amp; Document Studios:</b>\n"
        f" · /tools - Open All Studios &amp; Tools Hub\n"
        f" · /img - Image Studio (Auto Optimize, Custom KB, Text→Pic)\n"
        f" · /av - Audio Studio (MP3, Slowed+Reverb, Mute Video)\n"
        f" · /pdf - Pro PDF (Photos, Merge, Lock/Unlock, Text→PDF)\n"
        f" · /tpdf - Direct Text/Markdown to PDF\n"
        f" · /tpic - Direct Stylish Text to Image Card\n"
        f" · /yt &lt;query&gt; - Search YouTube &amp; download\n"
        f" · /dl &lt;url&gt; - Download TikTok, IG, FB, X, YT\n"
        f" · /tiktok - Download TikTok video or slideshow\n"
        f" · /sticker - Convert photo to sticker\n"
        f" · /qr &lt;text&gt; - Generate a QR code image\n"
        f" · /font &lt;text&gt; - Generate stylish bio fonts</blockquote>\n"
        f"<blockquote expandable>📋 <b>Info &amp; Lookup Commands:</b>\n"
        f" · /my - View your own profile card\n"
        f" · /user - Select any user or bot\n"
        f" · /chat - Select any group or channel\n"
        f" · /info - Inspect replied message &amp; sender\n"
        f" · /id @username - Lookup profile by username\n"
        f" · /json - Inspect raw Telegram JSON\n"
        f" · /srmeta - Trigger media lookup via link\n"
        f" · /stat • /sup</blockquote>\n"
        f"<blockquote expandable>🔐 <b>Smart Auto-Action &amp; Vault:</b>\n"
        f" · Send any Photo/Video/Audio/PDF for instant links + quick studio buttons\n"
        f" · Set Password, Expiry, View Limits &amp; Access Lock\n"
        f" · Send TikTok / IG / FB / X / YT or short links directly\n"
        f" · Type @username or t.me/link for auto-lookup</blockquote>\n"
        f"<blockquote>🛡️ Support: @SRModxPremium • /sup\n"
        f"⚡ Powered by {BOT_NAME} • @sr_premiumApp</blockquote>"
    ),
    "tools_hub": (
        f"<blockquote>🧰 <b>{BOT_NAME} • Studios &amp; Tools (Page 2/3)</b></blockquote>\n"
        f"<blockquote>Choose any Media Studio, Text Converter, Downloader, or Utility below to launch it directly:</blockquote>"
    ),
    "stat": lambda media_count, lat, uptime_str, reqs, tt_count, users_count: (
        f"<blockquote>📊 <b>{BOT_NAME} • Live Telemetry</b></blockquote>\n"
        f"<blockquote>┌─ ⚡ API Latency: <code>{lat} ms</code>\n"
        f"├─ 🤖 Status: <b>Online &amp; Active</b>\n"
        f"├─ 🕒 Uptime: <code>{uptime_str}</code>\n"
        f"├─ 👥 Active Users: <code>{users_count}</code>\n"
        f"├─ 📨 Total Requests: <code>{reqs}</code>\n"
        f"├─ 🎬 Downloads: <code>{tt_count}</code>\n"
        f"├─ 📂 Stored Media: <code>{media_count} items</code>\n"
        f"└─ 🐍 Engine: <code>Python {platform.python_version()}</code></blockquote>"
    ),
    "id_err": (
        f"<blockquote>ℹ️ <b>Use This Command</b></blockquote>\n"
        f"<blockquote>┌─ /id @username\n"
        f"└─ Or reply to any message with /id</blockquote>"
    ),
    "guide": (
        f"<blockquote>ℹ️ <b>How to use {BOT_NAME}:</b></blockquote>\n"
        f"<blockquote>┌─ 🤖 Use /ai to chat with {AI_NAME}\n"
        f"├─ 📎 Send any file for protected links + quick tools\n"
        f"├─ 🎬 Use /yt or send TikTok/IG/FB/X/YT links\n"
        f"├─ 🔗 Send short links (bit.ly/tinyurl) to reveal URL\n"
        f"└─ 🔍 Type @username or t.me link for lookup</blockquote>"
    ),
}

USER_INFO_KEYBOARD = {
    "keyboard": [
        [
            {
                "text": "👤 Select User",
                "style": "primary",
                "request_users": {
                    "request_id": 101,
                    "user_is_bot": False,
                    "request_name": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
            {
                "text": "🤖 Select Bot",
                "style": "success",
                "request_users": {
                    "request_id": 102,
                    "user_is_bot": True,
                    "request_name": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
        ]
    ],
    "resize_keyboard": True,
    "one_time_keyboard": True,
}

CHAT_INFO_KEYBOARD = {
    "keyboard": [
        [
            {
                "text": "👥 Select Group",
                "style": "primary",
                "request_chat": {
                    "request_id": 201,
                    "chat_is_channel": False,
                    "request_title": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
            {
                "text": "📢 Select Channel",
                "style": "success",
                "request_chat": {
                    "request_id": 202,
                    "chat_is_channel": True,
                    "request_title": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
        ]
    ],
    "resize_keyboard": True,
    "one_time_keyboard": True,
}

HIDE_KEYBOARD = {"remove_keyboard": True}

CLOSE_BUTTON = {"text": "🗑️ Close", "callback_data": "close_msg", "style": "danger"}


def get_hub_page(page: int, name: str = "User") -> tuple:
    p = max(0, min(2, int(page)))
    if p == 0:
        text = STRINGS["welcome"](name)
        kb = {
            "inline_keyboard": [
                [
                    {"text": "🆔 My Info", "callback_data": "hub_go:my", "style": "success"},
                    {"text": "🤖 Synva AI", "callback_data": "hub_go:ai", "style": "primary"},
                ],
                [
                    {"text": "🎙️ Voice", "callback_data": "hub_go:tts", "style": "primary"},
                    {"text": "🌐 Translate", "callback_data": "hub_go:tr", "style": "primary"},
                ],
                [
                    {"text": "📄 Pro PDF", "callback_data": "hub_go:pdf", "style": "success"},
                    {"text": "🎞️ HD GIF", "callback_data": "hub_go:gif", "style": "success"},
                ],
                [
                    {"text": "✨ Explore All Tools", "callback_data": "hub_page:1", "style": "primary"},
                ],
            ]
        }
        return text, kb

    if p == 1:
        text = STRINGS["tools_hub"]
        kb = {
            "inline_keyboard": [
                [
                    {"text": "🖼️ Image", "callback_data": "hub_go:img", "style": "primary"},
                    {"text": "🎵 Audio", "callback_data": "hub_go:av", "style": "primary"},
                ],
                [
                    {"text": "📝 Text→PDF", "callback_data": "hub_go:tpdf", "style": "success"},
                    {"text": "🎨 Text→Pic", "callback_data": "hub_go:tpic", "style": "success"},
                ],
                [
                    {"text": "🎬 YouTube", "callback_data": "hub_go:yt", "style": "primary"},
                    {"text": "📥 Download", "callback_data": "hub_go:dl", "style": "primary"},
                ],
                [
                    {"text": "🎭 Sticker", "callback_data": "hub_go:sticker", "style": "primary"},
                    {"text": "📱 QR Code", "callback_data": "hub_go:qr", "style": "primary"},
                ],
                [
                    {"text": "✨ Fonts", "callback_data": "hub_go:font", "style": "primary"},
                    {"text": "🎵 TikTok", "callback_data": "hub_go:tiktok", "style": "primary"},
                ],
                [
                    {"text": "⬅️ Prev", "callback_data": "hub_page:0", "style": "primary"},
                    {"text": "➡️ Next", "callback_data": "hub_page:2", "style": "primary"},
                ],
                [CLOSE_BUTTON],
            ]
        }
        return text, kb

    text = (
        f"<blockquote>🔍 <b>{BOT_NAME} • Inspector &amp; Info (Page 3/3)</b></blockquote>\n"
        f"<blockquote>Tap any lookup tool, live server stats, help guide, or support option below:</blockquote>"
    )
    kb = {
        "inline_keyboard": [
            [
                {"text": "👤 User", "callback_data": "hub_go:user", "style": "primary"},
                {"text": "💬 Chat", "callback_data": "hub_go:chat", "style": "primary"},
            ],
            [
                {"text": "🔎 Msg Info", "callback_data": "hub_go:info", "style": "primary"},
                {"text": "🪪 Lookup", "callback_data": "hub_go:id", "style": "primary"},
            ],
            [
                {"text": "🧩 Raw JSON", "callback_data": "hub_go:json", "style": "primary"},
                {"text": "🔗 Vault", "callback_data": "hub_go:srmeta", "style": "primary"},
            ],
            [
                {"text": "📊 Stats", "callback_data": "hub_go:stat", "style": "success"},
                {"text": "💡 Help", "callback_data": "hub_go:help", "style": "primary"},
            ],
            [
                {"text": "🛡️ Support", "callback_data": "hub_go:sup", "style": "primary"},
            ],
            [
                {"text": "⬅️ Prev", "callback_data": "hub_page:1", "style": "primary"},
                {"text": "🏠 Home", "callback_data": "hub_page:0", "style": "success"},
            ],
            [CLOSE_BUTTON],
        ]
    }
    return text, kb
