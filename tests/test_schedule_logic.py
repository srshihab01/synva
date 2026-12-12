import datetime as dt
import random
import unittest
from zoneinfo import ZoneInfo

from tests import helpers  # noqa: F401

from features.companion import schedule_logic as sl
from features.companion import settings as cs

DHAKA, NYC = ZoneInfo("Asia/Dhaka"), ZoneInfo("America/New_York")


def ts(y, mo, d, h, mi, tz=DHAKA):
    return dt.datetime(y, mo, d, h, mi, tzinfo=tz).timestamp()


def on(**kw):
    s = cs.normalize({"proactive_enabled": True, **kw})
    return s


class SettingsTests(unittest.TestCase):
    def test_defaults_quiet_midnight_to_7(self):
        s = cs.normalize({})
        self.assertEqual((s.quiet_start, s.quiet_end), ("00:00", "07:00"))
        self.assertFalse(s.proactive_enabled)  # opt-in

    def test_invalid_values_fall_back(self):
        s = cs.normalize({"quiet_start": "25:99", "interval_min": "abc", "language": "klingon", "tone": 5})
        self.assertEqual(s.quiet_start, "00:00")
        self.assertEqual(s.language, "auto")

    def test_morning_never_before_quiet_end(self):
        self.assertEqual(cs.normalize({"morning_time": "05:00"}).morning_min, 7 * 60)
        self.assertEqual(cs.normalize({"morning_time": "08:30"}).morning_min, 8 * 60 + 30)

    def test_interval_clamped(self):
        self.assertEqual(cs.normalize({"interval_min": 1}).interval_min, 60)
        self.assertEqual(cs.normalize({"interval_min": 10**6}).interval_min, 1440)

    def test_timezone_validation(self):
        self.assertEqual(cs.valid_timezone("Asia/Dhaka"), "Asia/Dhaka")
        for bad in ("", "Mars/Base", "../etc/passwd", "A" * 100, "Asia/Dhaka;rm"):
            self.assertIsNone(cs.valid_timezone(bad))

    def test_companion_name_sanitised(self):
        self.assertNotIn("<", cs.normalize({"companion_name": "<b>Luna</b>"}).companion_name)


class QuietTests(unittest.TestCase):
    def test_default_window(self):
        s = on()
        self.assertTrue(sl.is_quiet_now(ts(2026, 12, 12, 0, 0), DHAKA, s))
        self.assertTrue(sl.is_quiet_now(ts(2026, 12, 12, 6, 59), DHAKA, s))
        self.assertFalse(sl.is_quiet_now(ts(2026, 12, 12, 7, 0), DHAKA, s))
        self.assertFalse(sl.is_quiet_now(ts(2026, 12, 12, 23, 59), DHAKA, s))

    def test_wrapping_window_night_key(self):
        s = on(quiet_start="23:00", quiet_end="07:00")
        late = sl.quiet_info(sl.local_dt(ts(2026, 12, 12, 23, 30), DHAKA), s)
        early = sl.quiet_info(sl.local_dt(ts(2026, 12, 13, 2, 0), DHAKA), s)
        self.assertTrue(late.in_quiet and early.in_quiet)
        self.assertEqual(late.night_key, early.night_key)  # same night -> one reminder only

    def test_disabled_when_start_equals_end(self):
        self.assertFalse(sl.is_quiet_now(ts(2026, 12, 12, 3, 0), DHAKA, on(quiet_start="00:00", quiet_end="00:00")))

    def test_individual_timezones(self):
        s = on()
        instant = ts(2026, 12, 12, 0, 30, DHAKA)  # 00:30 in Dhaka == 13:30 (prev day) in New York
        self.assertTrue(sl.is_quiet_now(instant, DHAKA, s))
        self.assertFalse(sl.is_quiet_now(instant, NYC, s))


class DecideTests(unittest.TestCase):
    def setUp(self):
        self.s = on()
        self.rng = random.Random(1)

    def test_sleep_reminder_at_midnight_once(self):
        now = ts(2026, 12, 12, 0, 1)
        d = sl.decide(now, DHAKA, self.s, {})
        self.assertEqual(d.kind, sl.SLEEP)
        self.assertTrue(d.silent)
        state = sl.apply_claim({}, d, now, DHAKA, self.s, self.rng)
        self.assertIsNone(sl.decide(now + 60, DHAKA, self.s, state))  # duplicate prevented
        self.assertIsNone(sl.decide(ts(2026, 12, 12, 0, 50), DHAKA, self.s, state))

    def test_no_ordinary_messages_in_quiet_hours(self):
        state = {"next_due_ts": 1, "morning_date": "x", "sleep_night": sl.quiet_info(sl.local_dt(ts(2026, 12, 12, 3, 0), DHAKA), self.s).night_key}
        self.assertIsNone(sl.decide(ts(2026, 12, 12, 3, 0), DHAKA, self.s, state))

    def test_sleep_reminder_not_sent_at_dawn_after_long_outage(self):
        self.assertIsNone(sl.decide(ts(2026, 12, 12, 5, 0), DHAKA, self.s, {}))

    def test_sleep_reminder_recovered_shortly_after_restart(self):
        self.assertEqual(sl.decide(ts(2026, 12, 12, 0, 40), DHAKA, self.s, {}).kind, sl.SLEEP)

    def test_morning_after_quiet_hours(self):
        d = sl.decide(ts(2026, 12, 12, 7, 5), DHAKA, self.s, {})
        self.assertEqual(d.kind, sl.MORNING)

    def test_morning_not_before_user_time(self):
        s = on(morning_time="09:00")
        self.assertIsNone(sl.decide(ts(2026, 12, 12, 8, 0), DHAKA, s, {"next_due_ts": 10**12}))
        self.assertEqual(sl.decide(ts(2026, 12, 12, 9, 1), DHAKA, s, {}).kind, sl.MORNING)

    def test_morning_duplicate_prevented_and_restart_recovery(self):
        now = ts(2026, 12, 12, 8, 0)
        d = sl.decide(now, DHAKA, self.s, {})
        st = sl.apply_claim({}, d, now, DHAKA, self.s, self.rng)
        self.assertIsNone(sl.decide(now + 600, DHAKA, self.s, {**st, "next_due_ts": 10**12}))
        # next day it fires again
        self.assertEqual(sl.decide(ts(2026, 12, 13, 7, 30), DHAKA, self.s, st).kind, sl.MORNING)

    def test_missed_morning_outside_grace_is_skipped(self):
        self.assertIsNone(sl.decide(ts(2026, 12, 12, 13, 0), DHAKA, self.s, {"next_due_ts": 10**12}))

    def test_morning_skipped_if_user_already_chatting(self):
        st = {"last_user_ts": ts(2026, 12, 12, 7, 10)}
        d = sl.decide(ts(2026, 12, 12, 7, 20), DHAKA, self.s, st)
        self.assertEqual(d.kind, sl.MORNING_SKIP)

    def test_disabled_sends_nothing(self):
        off = cs.normalize({"proactive_enabled": False})
        for h in (0, 7, 12, 15):
            self.assertIsNone(sl.decide(ts(2026, 12, 12, h, 5), DHAKA, off, {}))

    def test_blocked_user_never_contacted(self):
        blocked = cs.normalize({"proactive_enabled": True, "blocked": True})
        self.assertIsNone(sl.decide(ts(2026, 12, 12, 0, 5), DHAKA, blocked, {}))

    def test_individual_switches(self):
        s = on(sleep_reminder_enabled=False, morning_enabled=False)
        self.assertIsNone(sl.decide(ts(2026, 12, 12, 0, 5), DHAKA, s, {}))
        self.assertIsNone(sl.decide(ts(2026, 12, 12, 8, 0), DHAKA, s, {"next_due_ts": 10**12}))

    def test_no_active_mode_no_messages(self):
        self.assertIsNone(sl.decide(ts(2026, 12, 12, 0, 5), DHAKA, self.s, {}, has_active_mode=False))

    def test_proactive_daytime_respects_interval_cap_gaps(self):
        now = ts(2026, 12, 12, 14, 0)
        base = {"morning_date": "2026-12-12", "next_due_ts": now - 1, "last_user_ts": now - 3 * 3600, "last_unsolicited_ts": now - 3 * 3600}
        self.assertEqual(sl.decide(now, DHAKA, self.s, base).kind, sl.PROACTIVE)
        self.assertIsNone(sl.decide(now, DHAKA, self.s, {**base, "next_due_ts": now + 600}))             # not due
        self.assertIsNone(sl.decide(now, DHAKA, self.s, {**base, "last_user_ts": now - 60}))             # user active now
        self.assertIsNone(sl.decide(now, DHAKA, self.s, {**base, "day": "2026-12-12", "day_count": 3}))  # daily cap
        self.assertIsNone(sl.decide(now, DHAKA, self.s, {**base, "unanswered": 3}))                      # unanswered streak
        self.assertIsNone(sl.decide(now, DHAKA, self.s, {**base, "last_unsolicited_ts": now - 600}))     # too soon after last

    def test_no_proactive_right_before_quiet_hours(self):
        now = ts(2026, 12, 12, 23, 45)
        st = {"morning_date": "2026-12-12", "next_due_ts": now - 1, "last_user_ts": 0, "last_unsolicited_ts": 0}
        self.assertIsNone(sl.decide(now, DHAKA, self.s, st))

    def test_user_activity_resets_streak_and_reschedules(self):
        st = sl.apply_user_activity({"unanswered": 3}, 1000, self.s, "banglish", self.rng)
        self.assertEqual(st["unanswered"], 0)
        self.assertEqual(st["lang_hint"], "banglish")
        self.assertGreater(st["next_due_ts"], 1000 + 60 * 60)

    def test_dst_transition_keeps_local_wall_clock(self):
        ny = on()
        # 2026-03-08 US spring-forward: midnight local still counts as quiet, 07:05 still morning
        self.assertEqual(sl.decide(ts(2026, 3, 8, 0, 10, NYC), NYC, ny, {}).kind, sl.SLEEP)
        self.assertEqual(sl.decide(ts(2026, 3, 8, 7, 5, NYC), NYC, ny, {}).kind, sl.MORNING)
