from __future__ import annotations

import difflib
import hashlib
import re

from features.companion.settings import SUPPORTED_LANG_CODES

BN_RANGE = ("\u0980", "\u09ff")

_BANGLISH_WORDS = frozenset(
    """ami tumi apni kemon kemone achho acho achi bhalo valo kothay kotha ki kore korcho korchi
    khabo khaiso khaiccho ghum ghumao ghumabo nai na hya ha tomar tomake amar amake bolo bol
    kharap shundor sundor jani janina thik thikache ache aschi asi jabo jai lagche lagse
    bhalobashi valobashi kintu tobe ekhon akhon pore kal aj ajke raat rat sokal shokal dupur
    bikel shondha hoyeche hoise holo hobe korbo korbe dekho dekhi mon moner oi eta eita ei""".split()
)
_WORD_RE = re.compile(r"[A-Za-z']+")


def detect_language(text: str) -> str:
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
    s = str(setting or "").strip().lower()
    if s in SUPPORTED_LANG_CODES:
        return s
    h = str(hint or "").strip().lower()
    if h == "banglish":
        return "bn"
    if h in SUPPORTED_LANG_CODES:
        return h
    return "en"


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
