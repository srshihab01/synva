"""Chat-time sleep encouragement + emergency detection.

When the user keeps chatting during quiet hours the companion may *gently* suggest rest.
Limits: at most ``SLEEP_NUDGE_MAX_PER_NIGHT`` per night and one per cooldown window, never
when the message looks like an emergency, and it can be disabled in settings.
This never claims to control sleep - it only influences the wording of a chat reply.
"""
from __future__ import annotations

import re
from zoneinfo import ZoneInfo

from core import config
from features.companion.schedule_logic import local_dt, quiet_info
from features.companion.settings import CompanionSettings

# Deliberately conservative keyword screen (English / Bengali / Banglish). A match only
# switches OFF the sleep nudge and tells the model to respond carefully - it does not
# replace a human or emergency service and is not a classifier.
_EMERGENCY = re.compile(
    r"suicid|kill myself|end my life|want to die|self[- ]?harm|hurt myself|overdose|emergency|ambulance|"
    r"heart attack|can'?t breathe|bleeding|accident|being attacked|someone is hurting|fire in|"
    r"আত্মহত্যা|মরে যেতে চাই|মরতে চাই|জরুরি|বাঁচাও|অ্যাম্বুলেন্স|দুর্ঘটনা|"
    r"atmohotta|morte chai|moray jete chai|jaruri|bachao|ambulance lagbe",
    re.IGNORECASE,
)


def is_emergency(text: str) -> bool:
    return bool(_EMERGENCY.search(str(text or "")))


def should_nudge(now_ts: float, tz: ZoneInfo, s: CompanionSettings, state: dict, text: str) -> bool:
    if not s.sleep_reminder_enabled or config.SLEEP_NUDGE_MAX_PER_NIGHT <= 0:
        return False
    if is_emergency(text):
        return False
    q = quiet_info(local_dt(now_ts, tz), s)
    if not q.in_quiet:
        return False
    count = int(state.get("nudge_count") or 0) if state.get("nudge_night") == q.night_key else 0
    if count >= config.SLEEP_NUDGE_MAX_PER_NIGHT:
        return False
    last = float(state.get("nudge_last_ts") or 0)
    return now_ts - last >= config.SLEEP_NUDGE_COOLDOWN_MIN * 60


def record_nudge(state: dict, now_ts: float, tz: ZoneInfo, s: CompanionSettings) -> dict:
    q = quiet_info(local_dt(now_ts, tz), s)
    new = dict(state)
    count = int(new.get("nudge_count") or 0) if new.get("nudge_night") == q.night_key else 0
    new.update({"nudge_night": q.night_key, "nudge_count": count + 1, "nudge_last_ts": int(now_ts)})
    return new
