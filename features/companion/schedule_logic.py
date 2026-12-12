"""Pure scheduling decisions (no I/O, no wall-clock access).

Everything takes ``now_ts`` (UTC epoch seconds) and a timezone, so the midnight/morning
transitions, DST, wrap-around quiet hours and restart recovery are all unit-testable.

State document (persisted per user+mode, see ``core.repository.load_schedule``)::

    last_user_ts, last_unsolicited_ts, next_due_ts, unanswered,
    day, day_count,                 # local date + proactive count that day
    morning_date, sleep_night,      # idempotency keys (already handled)
    nudge_night, nudge_count, nudge_last_ts,
    recent_hashes[], lang_hint
"""
from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from core import config
from features.companion.settings import CompanionSettings

SLEEP = "sleep"
MORNING = "morning"
MORNING_SKIP = "morning_skip"
PROACTIVE = "proactive"

MIN_GAP_AFTER_USER_MIN = 30      # never interrupt a live conversation
MIN_GAP_BETWEEN_UNSOLICITED_MIN = 60
STOP_BEFORE_QUIET_MIN = 30       # no ordinary pings right before quiet hours begin


@dataclass(frozen=True)
class Decision:
    kind: str
    key: str          # idempotency key, e.g. "2026-12-10" or "2026-12-09"
    silent: bool = False


@dataclass(frozen=True)
class QuietInfo:
    in_quiet: bool
    minutes_since_start: int
    night_key: str
    minutes_until_start: int


def local_dt(now_ts: float, tz: ZoneInfo) -> dt.datetime:
    return dt.datetime.fromtimestamp(now_ts, tz)


def minute_of_day(d: dt.datetime) -> int:
    return d.hour * 60 + d.minute


def quiet_info(local: dt.datetime, s: CompanionSettings) -> QuietInfo:
    start, end, m = s.quiet_start_min, s.quiet_end_min, minute_of_day(local)
    until_start = (start - m) % 1440
    if not s.quiet_enabled:
        return QuietInfo(False, 0, local.date().isoformat(), until_start)
    in_q = (start <= m < end) if start < end else (m >= start or m < end)
    if not in_q:
        return QuietInfo(False, 0, local.date().isoformat(), until_start)
    since = (m - start) % 1440
    night_date = local.date()
    if start > end and m < end:  # after-midnight part of a wrapping window
        night_date = night_date - dt.timedelta(days=1)
    return QuietInfo(True, since, night_date.isoformat(), 0)


def is_quiet_now(now_ts: float, tz: ZoneInfo, s: CompanionSettings) -> bool:
    return quiet_info(local_dt(now_ts, tz), s).in_quiet


def _local_midnight_ts(local: dt.datetime) -> float:
    return local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def decide(now_ts: float, tz: ZoneInfo, s: CompanionSettings, state: dict, *, has_active_mode: bool = True) -> Decision | None:
    """Return the single action due *right now*, or None. Pure and idempotent."""
    if not has_active_mode or s.blocked or not s.proactive_enabled:
        return None
    unanswered = int(state.get("unanswered") or 0)
    last_user = float(state.get("last_user_ts") or 0)
    last_unsol = float(state.get("last_unsolicited_ts") or 0)
    local = local_dt(now_ts, tz)
    q = quiet_info(local, s)
    today = local.date().isoformat()
    m = minute_of_day(local)

    # 1) Sleep reminder at the START of quiet hours (with a bounded catch-up window so a
    #    restart at 00:20 still sends it, but a restart at 05:00 does not nag at dawn).
    if q.in_quiet:
        if (
            s.sleep_reminder_enabled
            and state.get("sleep_night") != q.night_key
            and q.minutes_since_start <= config.SLEEP_REMINDER_GRACE_MIN
            and unanswered < config.PROACTIVE_MAX_UNANSWERED
        ):
            return Decision(SLEEP, q.night_key, silent=config.SILENT_NIGHT_MESSAGES)
        return None  # ordinary proactive messages are suppressed during quiet hours

    # 2) Morning greeting after quiet hours, at the user's preferred wake-up time.
    wake = s.morning_min
    if s.morning_enabled and state.get("morning_date") != today and wake <= m < wake + config.MORNING_GRACE_MIN:
        wake_ts = _local_midnight_ts(local) + wake * 60
        if last_user >= wake_ts:
            # The user is already chatting this morning: a "good morning" would be stale.
            return Decision(MORNING_SKIP, today)
        if unanswered < config.PROACTIVE_MAX_UNANSWERED:
            return Decision(MORNING, today)

    # 3) Occasional daytime check-in.
    if m < wake:
        return None  # before the wake-up time: stay quiet
    if q.minutes_until_start < STOP_BEFORE_QUIET_MIN and s.quiet_enabled:
        return None
    day_count = int(state.get("day_count") or 0) if state.get("day") == today else 0
    next_due = float(state.get("next_due_ts") or 0)
    gap_min = max(MIN_GAP_BETWEEN_UNSOLICITED_MIN, s.interval_min // 4)
    if (
        day_count < s.daily_cap
        and unanswered < config.PROACTIVE_MAX_UNANSWERED
        and next_due > 0
        and now_ts >= next_due
        and now_ts - last_user >= MIN_GAP_AFTER_USER_MIN * 60
        and now_ts - last_unsol >= gap_min * 60
    ):
        return Decision(PROACTIVE, today)
    return None


def compute_next_due(now_ts: float, s: CompanionSettings, rng: random.Random | None = None) -> int:
    """Next ordinary check-in time: interval with +-15% jitter so it never feels robotic."""
    rng = rng or random.Random()
    jitter = rng.uniform(0.85, 1.15)
    return int(now_ts + s.interval_min * 60 * jitter)


def apply_claim(state: dict, decision: Decision, now_ts: float, tz: ZoneInfo, s: CompanionSettings, rng: random.Random | None = None) -> dict:
    """Return a NEW state with *decision* recorded as handled (the CAS payload)."""
    new = dict(state)
    today = local_dt(now_ts, tz).date().isoformat()
    if new.get("day") != today:
        new["day"], new["day_count"] = today, 0
    if decision.kind == SLEEP:
        new["sleep_night"] = decision.key
    elif decision.kind in (MORNING, MORNING_SKIP):
        new["morning_date"] = decision.key
    if decision.kind in (SLEEP, MORNING, PROACTIVE):
        new["last_unsolicited_ts"] = int(now_ts)
        new["unanswered"] = int(new.get("unanswered") or 0) + 1
    if decision.kind == PROACTIVE:
        new["day_count"] = int(new.get("day_count") or 0) + 1
    if decision.kind in (MORNING, PROACTIVE):
        new["next_due_ts"] = compute_next_due(now_ts, s, rng)
    return new


def apply_user_activity(state: dict, now_ts: float, s: CompanionSettings, lang_hint: str = "", rng: random.Random | None = None) -> dict:
    """User wrote something: reset the unanswered streak and push the next check-in out."""
    new = dict(state)
    new["last_user_ts"] = int(now_ts)
    new["unanswered"] = 0
    new["next_due_ts"] = compute_next_due(now_ts, s, rng)
    if lang_hint:
        new["lang_hint"] = lang_hint
    return new


def revert_claim(before: dict, latest: dict, decision: Decision) -> dict:
    """Undo a claim after a *definitive* delivery failure so it can be retried.

    ``latest`` is the freshly re-read state (it may already contain newer user activity),
    so only the keys this claim touched are rolled back and ``unanswered`` is decremented
    rather than restored.
    """
    new = dict(latest)
    touched = ["sleep_night"] if decision.kind == SLEEP else ["morning_date"] if decision.kind == MORNING else []
    if decision.kind == PROACTIVE:
        touched += ["day_count", "next_due_ts"]
    if decision.kind == MORNING:
        touched += ["next_due_ts"]
    touched += ["last_unsolicited_ts"]
    for key in touched:
        if key in before:
            new[key] = before[key]
        else:
            new.pop(key, None)
    new["unanswered"] = max(0, int(new.get("unanswered") or 0) - 1)
    return new
