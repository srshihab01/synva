"""Persistent proactive-message engine (sleep reminder, morning greeting, daytime check-ins).

Design
------
* **Stateless between ticks**: all scheduling state lives in the database
  (``companion_schedule/{uid}/{mode}``), so a restart simply resumes. Missed morning /
  sleep slots are recovered inside their bounded grace windows; older ones are skipped.
* **Claim-then-send**: a decision is first *claimed* with an atomic compare-and-set write.
  Only the process that wins the CAS sends, so duplicates are prevented even across two
  overlapping deployments. If Telegram definitively rejects the send the claim is rolled
  back (retry later); if the outcome is unknown (network error) the claim is kept - we
  prefer a missed message to a duplicate one.
* Only users who explicitly enabled proactive messages AND hold an active companion lock
  are ever contacted. A user who blocks the bot is auto-disabled.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from core import config
from core import repository as repo
from features.companion import content, history, memory, schedule_logic as sl, settings as cs
from features.companion.morning import MorningGreetingService
from features.companion.personas import build_system_prompt
from features.companion.sleep_guard import is_emergency, record_nudge, should_nudge

logger = logging.getLogger("synva")

SendFn = Callable[..., Awaitable[dict | None]]
AiFn = Callable[[list[dict], str], Awaitable[str]]


@dataclass
class ChatContext:
    settings: cs.CompanionSettings
    tz: ZoneInfo
    local_time: object
    sleep_nudge: bool
    emergency: bool
    lang_hint: str


class CompanionEngine:
    def __init__(
        self,
        send: SendFn,
        ai_fn: AiFn | None = None,
        clock: Callable[[], float] = time.time,
        rng: random.Random | None = None,
    ) -> None:
        self._send = send
        self._ai = ai_fn
        self._clock = clock
        self._rng = rng or random.Random()
        self._morning = MorningGreetingService(ai_fn, self._rng)
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="companion-engine")
        logger.info("Companion engine started (tick=%ss)", config.SCHEDULER_TICK_SEC)

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(3)  # let the web server settle after boot
        while not self._stop.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("companion tick failed: %s", config.redact_secret(repr(exc)))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=config.SCHEDULER_TICK_SEC)
            except asyncio.TimeoutError:
                pass

    # ------------------------------------------------------------------ one tick
    async def tick(self, now_ts: float | None = None) -> int:
        """Process every user with an active companion lock. Returns messages sent."""
        now_ts = self._clock() if now_ts is None else now_ts
        locks = await repo.list_locks()
        sent = 0
        for uid, lock in locks.items():
            try:
                if await self.process_user(uid, lock["mode"], now_ts):
                    sent += 1
            except Exception as exc:
                logger.warning("companion user %s failed: %s", uid, config.redact_secret(repr(exc)))
        return sent

    async def process_user(self, uid: int, mode: str, now_ts: float) -> bool:
        s = await cs.load(uid, mode)
        if not s.proactive_enabled or s.blocked:
            return False
        tz = cs.get_zone(await cs.load_timezone(uid))
        state, etag = await repo.load_schedule(uid, mode)
        if not state.get("next_due_ts"):
            # First time (or after enabling): schedule the first check-in; send nothing yet.
            state["next_due_ts"] = sl.compute_next_due(now_ts, s, self._rng)
            if not await repo.cas_schedule(uid, mode, state, etag):
                return False
            state, etag = await repo.load_schedule(uid, mode)
        decision = sl.decide(now_ts, tz, s, state)
        if decision is None:
            return False
        claimed = sl.apply_claim(state, decision, now_ts, tz, s, self._rng)
        if not await repo.cas_schedule(uid, mode, claimed, etag):
            return False  # another worker claimed it first
        if decision.kind == sl.MORNING_SKIP:
            return False

        text = await self.compose(uid, mode, decision.kind, s, tz, claimed, now_ts)
        res = await self._send(uid, text, silent=decision.silent)
        if res is None:
            logger.warning("send outcome unknown for %s/%s; claim kept to avoid duplicates", uid, decision.kind)
            return False
        if res.get("ok"):
            await history.append(uid, mode, "assistant", text, kind=decision.kind)
            await self.mutate_state(uid, mode, lambda st: {**st, "recent_hashes": ((st.get("recent_hashes") or []) + [content.text_hash(text)])[-12:]})
            return True
        await self._handle_send_failure(uid, mode, s, state, decision, res)
        return False

    async def _handle_send_failure(self, uid, mode, s, before, decision, res) -> None:
        code = int(res.get("error_code") or 0)
        if code == 403:  # user blocked the bot / deactivated account
            logger.info("user %s unreachable (%s); disabling proactive messages", uid, code)
            s.blocked, s.proactive_enabled = True, False
            await cs.save(uid, mode, s)
            return
        await self.mutate_state(uid, mode, lambda st: sl.revert_claim(before, st, decision))

    # ------------------------------------------------------------------ composing
    async def compose(self, uid, mode, kind, s: cs.CompanionSettings, tz: ZoneInfo, state: dict, now_ts: float) -> str:
        doc = await history.load(uid, mode)
        facts = await memory.load_facts(uid, mode)
        recent = history.recent_assistant_texts(doc)
        lang = content.pick_language(s.language, state.get("lang_hint", ""))
        nick = (facts.get("nickname") or {}).get("value", "")
        local = sl.local_dt(now_ts, tz)
        last_user = next((m["content"] for m in reversed(doc["messages"]) if m["role"] == "user"), "")
        if kind == sl.MORNING:
            return await self._morning.build(mode, local_time=local, lang=lang, nickname=nick, facts=facts, last_topic=last_user, recent_texts=recent)
        text = ""
        if self._ai is not None:
            try:
                system = build_system_prompt(
                    mode, tone=s.tone, companion_name=s.companion_name, nickname=nick, facts=facts,
                    summary=doc.get("summary", ""), lang_setting=s.language, lang_hint=state.get("lang_hint", ""),
                    local_time=local, avoid_openers=[r.split(".")[0] for r in recent],
                )
                goal = (
                    "Write ONE short midnight message (1-2 sentences) gently suggesting the user rest; do not claim you can "
                    "make them sleep and do not pressure them." if kind == sl.SLEEP else
                    "Write ONE short, natural check-in (1-2 sentences). Refer to something from the recent conversation if "
                    "there is one; do not ask more than one question."
                )
                recent_user = history.context_window(doc)[-6:]
                raw = await self._ai(recent_user + [{"role": "user", "content": f"[internal instruction, not from the user] {goal}"}], system)
                text, _ = memory.extract_ops(raw or "")
                text = text.strip()[:600]
            except Exception as exc:
                logger.info("AI generation failed, using fallback: %s", config.redact_secret(repr(exc)))
                text = ""
        if not text or content.is_repetition(text, recent):
            text = content.pick_fallback(kind, mode, lang, nick, recent, self._rng)
        return text

    # ------------------------------------------------------------------ state mutation
    async def mutate_state(self, uid: int, mode: str, fn: Callable[[dict], dict]) -> dict:
        """Read-modify-write the schedule with CAS retries (safe against concurrent writers)."""
        for _ in range(6):
            state, etag = await repo.load_schedule(uid, mode)
            new = fn(dict(state))
            if await repo.cas_schedule(uid, mode, new, etag):
                return new
            await asyncio.sleep(0.02)
        return {}

    async def on_user_message(self, uid: int, mode: str, text: str) -> ChatContext:
        """Hook for the chat handler: records activity and decides on a sleep nudge."""
        s = await cs.load(uid, mode)
        tz = cs.get_zone(await cs.load_timezone(uid))
        now_ts = self._clock()
        hint = content.detect_language(text)
        hint = hint if hint in ("en", "bn", "banglish") else ""
        result: dict = {}

        def _update(st: dict) -> dict:
            nudge = should_nudge(now_ts, tz, s, st, text)
            result["nudge"] = nudge
            new = sl.apply_user_activity(st, now_ts, s, hint, self._rng)
            return record_nudge(new, now_ts, tz, s) if nudge else new

        await self.mutate_state(uid, mode, _update)
        state, _ = await repo.load_schedule(uid, mode)
        return ChatContext(
            settings=s, tz=tz, local_time=sl.local_dt(now_ts, tz),
            sleep_nudge=bool(result.get("nudge")), emergency=is_emergency(text),
            lang_hint=hint or state.get("lang_hint", ""),
        )


# Module-level singleton wired at startup (see web.server) -----------------------------
_engine: CompanionEngine | None = None


def configure(send: SendFn, ai_fn: AiFn | None) -> CompanionEngine:
    global _engine
    _engine = CompanionEngine(send, ai_fn)
    return _engine


def get_engine() -> CompanionEngine | None:
    return _engine
