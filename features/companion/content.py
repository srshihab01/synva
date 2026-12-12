"""Language detection, fallback message pools and non-repetition helpers.

The AI generates most proactive text; these pools are the offline fallback (AI down/quota)
and are also used to keep tests deterministic. All pools are written so that they never
claim to physically control sleep, never promise a notification will wake anyone, and never
claim to be human.
"""
from __future__ import annotations

import difflib
import hashlib
import random
import re

BN_RANGE = ("\u0980", "\u09ff")

# Common romanised-Bengali words used to recognise "Banglish" (Bengali typed in Latin script).
_BANGLISH_WORDS = frozenset(
    """ami tumi apni kemon kemone achho acho achi bhalo valo kothay kotha ki kore korcho korchi
    khabo khaiso khaiccho ghum ghumao ghumabo nai na hya ha tomar tomake amar amake bolo bol
    kharap shundor sundor jani janina thik thikache ache aschi asi jabo jai lagche lagse
    bhalobashi valobashi kintu tobe ekhon akhon pore kal aj ajke raat rat sokal shokal dupur
    bikel shondha hoyeche hoise holo hobe korbo korbe dekho dekhi mon moner oi eta eita ei""".split()
)
_WORD_RE = re.compile(r"[A-Za-z']+")


def detect_language(text: str) -> str:
    """Return ``bn`` (Bengali script), ``banglish``, ``en`` or ``other`` (non-Latin, non-Bengali)."""
    text = str(text or "")
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return ""
    bn = sum(1 for c in letters if BN_RANGE[0] <= c <= BN_RANGE[1])
    if bn / len(letters) >= 0.3:
        return "bn"
    latin = sum(1 for c in letters if "a" <= c.lower() <= "z")
    if latin / len(letters) < 0.6:
        return "other"
    words = [w.lower() for w in _WORD_RE.findall(text)]
    if not words:
        return ""
    hits = sum(1 for w in words if w in _BANGLISH_WORDS)
    if hits >= 2 or (len(words) <= 4 and hits >= 1 and hits / len(words) >= 0.34):
        return "banglish"
    return "en"


def pick_language(setting: str, hint: str) -> str:
    if setting in ("en", "bn", "banglish"):
        return setting
    return hint if hint in ("en", "bn", "banglish") else "en"


def text_hash(text: str) -> str:
    norm = re.sub(r"\W+", " ", str(text or "").lower()).strip()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


def is_repetition(candidate: str, recent_texts: list[str], threshold: float = 0.82) -> bool:
    cand = re.sub(r"\s+", " ", str(candidate or "").lower()).strip()
    if not cand:
        return True
    for prev in recent_texts:
        p = re.sub(r"\s+", " ", str(prev or "").lower()).strip()
        if p and difflib.SequenceMatcher(None, cand, p).ratio() >= threshold:
            return True
    return False


# {n} expands to "<Nickname>, " (or nothing).
POOLS: dict[str, dict[str, dict[str, list[str]]]] = {
    "sleep": {
        "girlfriend": {
            "en": [
                "{n}it's midnight already 🌙 Maybe it's a good time to wind down and rest? We can pick things up tomorrow. Sleep well 💕",
                "{n}the clock just hit 12. Put the phone down soon and get some rest, tomorrow-you will thank you. Goodnight 💕",
                "{n}it's getting really late. Rest is one of the kindest things you can do for yourself. Sweet dreams 🌙",
                "{n}a gentle midnight reminder: lights down, phone away, a sip of water. We'll talk in the morning 💕",
            ],
            "bn": [
                "{n}রাত বারোটা বেজে গেছে 🌙 এবার একটু বিশ্রাম নিলে ভালো হয়। কাল আবার কথা হবে, শুভরাত্রি 💕",
                "{n}অনেক রাত হয়ে গেছে, ফোনটা রেখে একটু ঘুমানোর চেষ্টা করো। কাল সকালে আবার কথা বলব 💕",
                "{n}শরীরের জন্য ঘুম খুব দরকার। আজ আর দেরি না করে বিশ্রাম নাও, শুভরাত্রি 🌙",
            ],
            "banglish": [
                "{n}raat 12 ta beje gelo 🌙 ebar ektu rest nile bhalo hoy. Kal abar kotha hobe, shubho ratri 💕",
                "{n}onek raat hoye geche, phone ta rekhe ghumanor chesta koro. Kal sokale kotha bolbo 💕",
                "{n}ghum ta shorirer jonno khub dorkar. Ajke aar deri na kore rest nao, good night 🌙",
            ],
        },
        "boyfriend": {
            "en": [
                "{n}it's past midnight. Time to power down and rest, we can catch up tomorrow. Goodnight 🌙",
                "{n}hey, it's late. Take a breath, put the phone down and get some proper sleep. Talk tomorrow 💙",
                "{n}you've done enough for today. Rest up, tomorrow is a fresh start. Sleep well 🌙",
            ],
            "bn": [
                "{n}রাত বারোটা পেরিয়ে গেছে। এবার ফোনটা রেখে বিশ্রাম নাও, কাল সকালে কথা হবে। শুভরাত্রি 🌙",
                "{n}আজকের জন্য যথেষ্ট করেছ, এবার একটু ঘুমিয়ে নাও। কাল নতুন দিন 💙",
            ],
            "banglish": [
                "{n}raat 12 ta paar hoye gelo. Ebar phone ta rekhe rest nao, kal sokale kotha hobe. Good night 🌙",
                "{n}aj onek korso, ebar ektu ghumiye nao. Kal notun din 💙",
            ],
        },
    },
    "morning": {
        "girlfriend": {
            "en": [
                "{n}good morning ☀️ I hope you slept okay. What's the plan for today?",
                "{n}rise and shine! ☀️ A fresh day, is there anything you're looking forward to?",
                "{n}morning! 💕 Have some water and ease into the day.",
                "{n}good morning, sunshine, I hope today is kind to you ☀️",
            ],
            "bn": [
                "{n}শুভ সকাল ☀️ আশা করি ভালো ঘুম হয়েছে। আজকের পরিকল্পনা কী?",
                "{n}সুপ্রভাত! 💕 একটু পানি খেয়ে দিনটা শুরু করো।",
                "{n}নতুন একটা দিন শুরু হলো ☀️ আজ কেমন কাটবে বলো তো?",
            ],
            "banglish": [
                "{n}shubho shokal ☀️ asha kori bhalo ghum hoyeche. Aj ki plan?",
                "{n}good morning! 💕 ektu pani kheye din ta shuru koro.",
                "{n}notun ekta din shuru holo ☀️ aj kemon katbe bolo to?",
            ],
        },
        "boyfriend": {
            "en": [
                "{n}good morning ☀️ ready for the day? I'm here if you want to talk.",
                "{n}morning! Grab some water and a proper breakfast today 💙",
                "{n}new day, fresh start. You've got this ☀️",
            ],
            "bn": [
                "{n}শুভ সকাল ☀️ দিনটা কেমন শুরু হলো?",
                "{n}সুপ্রভাত! একটু পানি আর নাস্তা করে নিও 💙",
                "{n}নতুন দিন, নতুন সুযোগ। তুমি পারবে ☀️",
            ],
            "banglish": [
                "{n}shubho shokal ☀️ din ta kemon shuru hocche?",
                "{n}good morning! pani ar nasta kheye niyo 💙",
                "{n}notun din, notun shujog. Tumi parbe ☀️",
            ],
        },
    },
    "proactive": {
        "girlfriend": {
            "en": [
                "{n}hey you, just checking in. How's your day going? 💕",
                "{n}quick check-in: have you eaten something and taken a little break?",
                "{n}hope your day isn't too heavy. Tell me one good thing that happened today?",
                "{n}thinking of you for a second 💕 what are you up to?",
                "{n}small reminder to stretch and drink some water. How are you feeling?",
            ],
            "bn": [
                "{n}কী খবর? আজকের দিনটা কেমন যাচ্ছে? 💕",
                "{n}একটু বিরতি নিয়েছ? কিছু খেয়েছ তো?",
                "{n}আজকের ভালো লাগার একটা জিনিস আমাকে বলো তো?",
                "{n}একটু পানি খেয়ে নাও, আর বলো কেমন আছ 💕",
            ],
            "banglish": [
                "{n}ki khobor? Ajker din ta kemon jacche? 💕",
                "{n}ektu break niyecho? Kichu kheyecho to?",
                "{n}aj ki bhalo laglo ekta bolo to?",
                "{n}ektu pani kheye nao, ar bolo kemon acho 💕",
            ],
        },
        "boyfriend": {
            "en": [
                "{n}hey, checking in. How's the day treating you? 💙",
                "{n}have you eaten properly today? Take a short break if you can.",
                "{n}no pressure to reply, just wanted to see how you're holding up.",
                "{n}how's everything going? Tell me if anything needs sorting out.",
            ],
            "bn": [
                "{n}কী খবর? দিনটা কেমন যাচ্ছে? 💙",
                "{n}ঠিকমতো খেয়েছ তো? সম্ভব হলে একটু বিরতি নিও।",
                "{n}রিপ্লাই দিতেই হবে এমন না, শুধু জানতে চাইলাম কেমন আছ।",
            ],
            "banglish": [
                "{n}ki khobor? Din ta kemon jacche? 💙",
                "{n}thikmoto kheyecho to? Pare ektu break niyo.",
                "{n}reply dite hobe na, shudhu jante chailam kemon acho.",
            ],
        },
    },
}


def pick_fallback(kind: str, mode: str, lang: str, nickname: str, recent_texts: list[str], rng: random.Random | None = None) -> str:
    """Pick a pool message that was not used recently (least-similar wins if the pool is exhausted)."""
    rng = rng or random.Random()
    pool = list(POOLS.get(kind, {}).get(mode, {}).get(lang) or POOLS[kind][mode]["en"])
    prefix = f"{nickname}, " if nickname else ""
    rendered = [t.replace("{n}", prefix) for t in pool]
    fresh = [t for t in rendered if not is_repetition(t, recent_texts)]
    if fresh:
        return rng.choice(fresh)
    # Everything was used recently: take the candidate least similar to the recent set.
    def score(t: str) -> float:
        return max((difflib.SequenceMatcher(None, t.lower(), p.lower()).ratio() for p in recent_texts), default=0.0)

    return min(rendered, key=score)
