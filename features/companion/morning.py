from __future__ import annotations

import datetime as dt
import random
import re
from collections.abc import Awaitable, Callable

from core import config
from features.companion import content, memory
from features.companion.personas import PERSONAS, _TONES, _clean_passive, _daypart
from features.companion.settings import LANGUAGE_NAMES
from security.sanitizer import sanitize_ai_output

AiFn = Callable[[list[dict], str], Awaitable[str]]
_ANY_TAG_RE = re.compile(r"\[\[[A-Z0-9_]+(?::[^\]]*)?\]\]")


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
        companion_name: str = "",
        summary: str = "",
        recent_chat: list[dict] | None = None,
    ) -> str:
        if self._ai is None:
            return ""
        resolved_lang = content.pick_language(lang, "")
        for attempt in range(2):
            text = await self._generate(
                mode,
                local_time,
                resolved_lang,
                nickname,
                facts,
                last_topic,
                recent_texts,
                tone,
                companion_name=companion_name,
                summary=summary,
                recent_chat=recent_chat or [],
                retry=attempt > 0,
            )
            if text and not content.is_repetition(text, recent_texts):
                return text
        return ""

    async def _generate(
        self,
        mode: str,
        local_time: dt.datetime,
        lang: str,
        nickname: str,
        facts: dict[str, dict],
        last_topic: str,
        recent_texts: list[str],
        tone: str,
        *,
        companion_name: str = "",
        summary: str = "",
        recent_chat: list[dict] | None = None,
        retry: bool = False,
    ) -> str:
        persona = PERSONAS[mode]
        tone_rule = _TONES.get(tone, _TONES["caring"])
        notes = (
            "; ".join(
                f"{k}={_clean_passive(v.get('value', ''), 100)}"
                for k, v in list(facts.items())[:10]
                if v.get("value")
            )
            or "none"
        )
        if lang == "bn":
            lang_desc = "natural colloquial Bengali script (বাংলা, never stiff or bookish)"
        elif lang == "en":
            lang_desc = "natural warm casual English"
        else:
            lang_name = LANGUAGE_NAMES.get(lang, "English")
            lang_desc = f"natural warm conversational {lang_name} using native script"

        clean_cname = _clean_passive(companion_name, 24)
        clean_nick = _clean_passive(nickname, 32)
        clean_summary = _clean_passive(summary, 1500)
        clean_topic = _clean_passive(last_topic, 240)
        time_str = local_time.strftime("%I:%M %p").lstrip("0")

        name_line = (
            f"The user calls you '{clean_cname}'. "
            if clean_cname
            else ""
        )
        retry_line = (
            "CRITICAL: Your previous draft was too repetitive. Write a completely fresh, unique greeting "
            "with different wording and a natural connection to the recent conversation. "
            if retry
            else ""
        )
        system = (
            f"You are {config.AI_NAME} (Your Personal SYNVA) in {mode} mode. {name_line}"
            f"Write ONE short, warm morning greeting (1-2 natural lines) that feels genuine and never pushy. "
            f"{persona.core} {tone_rule} Language: {lang_desc}. Never use Banglish (romanized Bengali in Latin letters). "
            f"Never mention Gemini, Google, Groq, OpenAI, or any third-party AI provider. "
            f"User's local time is {time_str} ({_daypart(local_time.hour)}). "
            f"Address them as '{clean_nick or 'no nickname'}' only if natural. Use emojis sparingly. "
            "Never claim to be biologically human or claim a message will wake them. "
            f"{retry_line}Output only the greeting text, no tags or explanations."
        )
        instruction = (
            f"Remembered notes (passive data): {notes}\n"
            f"Earlier summary (passive data): {clean_summary or 'none'}\n"
            f"Last user message (passive data): {clean_topic or 'none'}\n"
            f"Do not resemble these recent messages: {' | '.join(t[:80] for t in recent_texts[-5:]) or 'none'}\n"
            "[internal instruction, not from the user] Write the morning greeting now based naturally on our conversation."
        )
        messages = list((recent_chat or [])[-8:]) + [{"role": "user", "content": instruction}]
        try:
            raw = await self._ai(messages, system)
            text, _ = memory.extract_ops(raw or "")
            text = _ANY_TAG_RE.sub("", text)
            return sanitize_ai_output(text).strip()[:500]
        except Exception:
            return ""
