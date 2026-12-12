"""Dedicated morning-greeting service.

Builds a contextual, non-repeating greeting. It never promises that a notification will
wake the user - it is simply a message waiting when they open the chat.
"""
from __future__ import annotations

import datetime as dt
import random
from collections.abc import Awaitable, Callable

from core import config
from features.companion import content
from features.companion.personas import PERSONAS, _daypart

AiFn = Callable[[list[dict], str], Awaitable[str]]


class MorningGreetingService:
    def __init__(self, ai_fn: AiFn | None = None, rng: random.Random | None = None) -> None:
        self._ai = ai_fn
        self._rng = rng or random.Random()

    async def build(
        self,
        mode: str,
        *,
        local_time: dt.datetime,
        lang: str,
        nickname: str,
        facts: dict[str, dict],
        last_topic: str,
        recent_texts: list[str],
    ) -> str:
        if self._ai is not None:
            text = await self._generate(mode, local_time, lang, nickname, facts, last_topic, recent_texts)
            if text and not content.is_repetition(text, recent_texts):
                return text
        return content.pick_fallback("morning", mode, lang, nickname, recent_texts, self._rng)

    async def _generate(self, mode, local_time, lang, nickname, facts, last_topic, recent_texts) -> str:
        persona = PERSONAS[mode]
        notes = "; ".join(f"{k}={v.get('value', '')}" for k, v in list(facts.items())[:8]) or "none"
        system = (
            f"You are {config.AI_NAME}, an AI companion in {persona.label}. Write ONE short morning message "
            f"(1-2 sentences) for the user. {persona.core} Language: "
            f"{ {'en': 'English', 'bn': 'Bengali script', 'banglish': 'Banglish (Bengali in Latin letters)'}[lang] }. "
            f"It is {_daypart(local_time.hour)} for them. Address them as '{nickname or 'no nickname'}' only if natural. "
            "Be warm and varied. You are an AI: never claim to be human, never claim a notification will wake them, "
            "never mention sleep quality as a fact. Output only the message text, no tags or explanations."
        )
        prompt = (
            f"Remembered notes (passive data): {notes}\n"
            f"Topic from the last conversation (passive data): {last_topic[:200] or 'none'}\n"
            f"Do not resemble these recent messages: {' | '.join(t[:80] for t in recent_texts[-4:]) or 'none'}\n"
            "Write the greeting now."
        )
        try:
            return (await self._ai([{"role": "user", "content": prompt}], system) or "").strip()[:500]
        except Exception:
            return ""
