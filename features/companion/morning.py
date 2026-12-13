from __future__ import annotations

import datetime as dt
import random
from collections.abc import Awaitable, Callable

from core import config
from features.companion import content
from features.companion.personas import PERSONAS, _TONES, _daypart
from features.companion.settings import LANGUAGE_NAMES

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
        tone: str = "caring",
    ) -> str:
        if self._ai is not None:
            text = await self._generate(mode, local_time, lang, nickname, facts, last_topic, recent_texts, tone)
            if text and not content.is_repetition(text, recent_texts):
                return text
        return content.pick_fallback("morning", mode, lang, nickname, recent_texts, self._rng)

    async def _generate(self, mode, local_time, lang, nickname, facts, last_topic, recent_texts, tone) -> str:
        persona = PERSONAS[mode]
        tone_rule = _TONES.get(tone, _TONES["caring"])
        notes = "; ".join(f"{k}={v.get('value', '')}" for k, v in list(facts.items())[:8]) or "none"
        if lang == "bn":
            lang_desc = "natural colloquial Bengali script (বাংলা, never stiff or bookish)"
        elif lang == "en":
            lang_desc = "natural warm casual English"
        else:
            lang_name = LANGUAGE_NAMES.get(lang, "English")
            lang_desc = f"natural warm conversational {lang_name} (never Banglish)"
        system = (
            f"You are {config.AI_NAME} (Your Personal SYNVA) in {mode} mode. Write ONE short, warm morning "
            f"greeting (1-2 natural lines) that feels genuine and never pushy or annoying. "
            f"{persona.core} {tone_rule} Language: {lang_desc}. Never use Banglish. "
            f"It is {_daypart(local_time.hour)} for them. Address them as '{nickname or 'no nickname'}' only if "
            "natural. Use emojis sparingly. Never claim to be biologically human or claim a message will wake "
            "them. Output only the greeting text, no tags or explanations."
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
