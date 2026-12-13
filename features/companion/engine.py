from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from core import config, database
from core import repository as repo
from features.companion import content, history, memory, schedule_logic as sl, settings as cs
from features.companion.morning import MorningGreetingService
from features.companion.personas import build_system_prompt
from features.companion.sleep_guard import is_emergency, record_nudge, should_nudge
from security.sanitizer import sanitize_ai_output

logger = logging.getLogger("synva")

SendFn = Callable[..., Awaitable[dict | None]]
AiFn = Callable[[list[dict], str], Awaitable[str]]
_ANY_TAG_RE = re.compile(r"\[\[[A-Z0-9_]+(?::[^\]]*)?\]\]")


@dataclass
class ChatContext:
    settings: cs.CompanionSettings
    tz: ZoneInfo
    local_time: object
    sleep_nudge: bool
    emergency: bool
    lang_hint: str


def _elapsed_label(now_ts: float, last_user_ts: float) -> str:
    if not last_user_ts or last_user_ts <= 0 or now_ts <= last_user_ts:
        return "recently"
    mins = int((now_ts - last_user_ts) // 60)
    if mins < 60:
        return f"{mins} minutes ago"
    hours, rem = divmod(mins, 60)
    if hours < 24:
        return f"{hours}h {rem}m ago" if rem else f"{hours} hours ago"
    days, rhours = divmod(hours, 24)
    return f"{days}d {rhours}h ago" if rhours else f"{days} days ago"


async def _resolve_nickname(uid: int, facts: dict[str, dict]) -> str:
    nick = str((facts.get("nickname") or {}).get("value") or "").strip()
    if nick:
        return nick
    if database.is_db_enabled():
        prefs = await database.fb_request("GET", f"ai_prefs/{database.fb_key(uid)}")
        if isinstance(prefs, dict):
            return str(prefs.get("nickname") or "").strip()
    return ""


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
        await asyncio.sleep(3)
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

    async def tick(self, now_ts: float | None = None) -> int:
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
        if int(uid) <= 0:
            return False
        s, tz_name = await asyncio.gather(cs.load(uid, mode), cs.load_timezone(uid))
        if not s.proactive_enabled or s.blocked:
            return False
        tz = cs.get_zone(tz_name)
        state, etag = await repo.load_schedule(uid, mode)
        if not state.get("next_due_ts"):
            state["next_due_ts"] = sl.compute_next_due(now_ts, s, self._rng)
            if not await repo.cas_schedule(uid, mode, state, etag):
                return False
            state, etag = await repo.load_schedule(uid, mode)
        decision = sl.decide(now_ts, tz, s, state)
        if decision is None:
            return False
        claimed = sl.apply_claim(state, decision, now_ts, tz, s, self._rng)
        if not await repo.cas_schedule(uid, mode, claimed, etag):
            return False
        if decision.kind == sl.MORNING_SKIP:
            return False

        text = await self.compose(uid, mode, decision.kind, s, tz, claimed, now_ts)
        if not text:
            await self.mutate_state(uid, mode, lambda st: sl.revert_claim(state, st, decision))
            return False

        res = await self._send(uid, text, silent=decision.silent)
        if res is None:
            logger.warning("send outcome unknown for %s/%s; claim kept to avoid duplicates", uid, decision.kind)
            return False
        if res.get("ok"):
            await history.append(uid, mode, "assistant", text, kind=decision.kind)
            await self.mutate_state(
                uid,
                mode,
                lambda st: {**st, "recent_hashes": ((st.get("recent_hashes") or []) + [content.text_hash(text)])[-12:]},
            )
            return True
        await self._handle_send_failure(uid, mode, s, state, decision, res)
        return False

    async def _handle_send_failure(self, uid, mode, s, before, decision, res) -> None:
        code = int(res.get("error_code") or 0)
        if code == 403:
            logger.info("user %s unreachable (%s); disabling proactive messages", uid, code)
            s.blocked, s.proactive_enabled = True, False
            await cs.save(uid, mode, s)
            return
        await self.mutate_state(uid, mode, lambda st: sl.revert_claim(before, st, decision))

    async def compose(
        self, uid: int, mode: str, kind: str, s: cs.CompanionSettings, tz: ZoneInfo, state: dict, now_ts: float
    ) -> str:
        if self._ai is None:
            return ""
        doc, facts = await asyncio.gather(history.load(uid, mode), memory.load_facts(uid, mode))
        recent = history.recent_assistant_texts(doc)
        lang = content.pick_language(s.language, state.get("lang_hint", ""))
        nick = await _resolve_nickname(uid, facts)
        local = sl.local_dt(now_ts, tz)
        recent_chat = history.context_window(doc)[-10:]
        last_user = next((m["content"] for m in reversed(doc["messages"]) if m["role"] == "user"), "")

        if kind == sl.MORNING:
            return await self._morning.build(
                mode,
                local_time=local,
                lang=lang,
                nickname=nick,
                facts=facts,
                last_topic=last_user,
                recent_texts=recent,
                tone=s.tone,
                companion_name=s.companion_name,
                summary=doc.get("summary", ""),
                recent_chat=recent_chat,
            )

        elapsed = _elapsed_label(now_ts, float(state.get("last_user_ts") or 0))
        time_str = local.strftime("%I:%M %p").lstrip("0")
        system = build_system_prompt(
            mode,
            tone=s.tone,
            companion_name=s.companion_name,
            nickname=nick,
            facts=facts,
            summary=doc.get("summary", ""),
            lang_setting=s.language,
            lang_hint=lang,
            local_time=local,
            avoid_openers=[r.split(".")[0] for r in recent],
        )
        base_goal = (
            f"User local time is {time_str}. Last user message was {elapsed}. "
            "Write ONE short late-night message (1-2 natural lines) gently suggesting the user rest with warmth "
            "based on our recent conversation; never claim you can make them sleep and never pressure them."
            if kind == sl.SLEEP
            else f"User local time is {time_str}. Last user message was {elapsed}. "
            "Write ONE short, natural, affectionate check-in (1-2 lines) continuing naturally from the previous "
            "conversation or remembered topics like a real loving partner texting. Avoid robotic or repetitive questions."
        )

        for attempt in range(2):
            extra = (
                " Your previous draft sounded too similar to recent messages; write a fresh, distinct message."
                if attempt > 0
                else ""
            )
            prompt = f"[internal instruction, not from the user] {base_goal}{extra}"
            try:
                raw = await self._ai(recent_chat + [{"role": "user", "content": prompt}], system)
                text, _ = memory.extract_ops(raw or "")
                text = sanitize_ai_output(_ANY_TAG_RE.sub("", text)).strip()[:600]
                if text and not content.is_repetition(text, recent):
                    return text
            except Exception as exc:
                logger.info("AI generation failed (attempt %d): %s", attempt + 1, config.redact_secret(repr(exc)))
        return ""

    async def mutate_state(self, uid: int, mode: str, fn: Callable[[dict], dict]) -> dict:
        for _ in range(6):
            state, etag = await repo.load_schedule(uid, mode)
            new = fn(dict(state))
            if await repo.cas_schedule(uid, mode, new, etag):
                return new
            await asyncio.sleep(0.02)
        return {}

    async def on_user_message(self, uid: int, mode: str, text: str) -> ChatContext:
        s, tz_name = await asyncio.gather(cs.load(uid, mode), cs.load_timezone(uid))
        tz = cs.get_zone(tz_name)
        now_ts = self._clock()
        raw_hint = content.detect_language(text)
        if raw_hint == "banglish":
            hint = "bn"
        elif raw_hint in ("en", "bn"):
            hint = raw_hint
        else:
            hint = ""
        result: dict = {}

        def _update(st: dict) -> dict:
            nudge = should_nudge(now_ts, tz, s, st, text)
            result["nudge"] = nudge
            new = sl.apply_user_activity(st, now_ts, s, hint, self._rng)
            return record_nudge(new, now_ts, tz, s) if nudge else new

        await self.mutate_state(uid, mode, _update)
        state, _ = await repo.load_schedule(uid, mode)
        return ChatContext(
            settings=s,
            tz=tz,
            local_time=sl.local_dt(now_ts, tz),
            sleep_nudge=bool(result.get("nudge")),
            emergency=is_emergency(text),
            lang_hint=hint or state.get("lang_hint", ""),
        )


_engine: CompanionEngine | None = None


def configure(send: SendFn, ai_fn: AiFn | None) -> CompanionEngine:
    global _engine
    _engine = CompanionEngine(send, ai_fn)
    return _engine


def get_engine() -> CompanionEngine | None:
    return _engine
