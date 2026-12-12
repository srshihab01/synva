"""TTS voice catalog.

Every ``voice`` below is a real Microsoft Edge neural voice short-name as exposed by the
``edge-tts`` provider. Nothing is invented: a language lists exactly the distinct voices
that exist for it, so ``bn`` has 4 (2 female / 2 male), not 8. The 8 *delivery styles* are
prosody presets (rate/pitch/volume) that can be applied to any voice; they are NOT extra
speakers and are never counted as voices.

``validate_against_provider`` cross-checks this table with the provider's live voice list at
startup and prunes any ID the provider does not offer (so a retired voice can't break users).
"""
from __future__ import annotations

from dataclasses import dataclass

MIN_FULL_SET = 8  # 4 feminine + 4 masculine


@dataclass(frozen=True)
class Voice:
    id: str          # short stable key used in callback_data, e.g. "en_f1"
    voice: str       # provider voice id, e.g. "en-US-JennyNeural"
    gender: str      # "f" | "m" (presentation of the provider's voice)
    label: str       # human label (name + accent/region)
    featured: bool = False


@dataclass(frozen=True)
class Style:
    id: str
    label: str
    rate: int    # percent delta
    pitch: int   # Hz delta
    volume: int  # percent delta
    blurb: str


STYLES: tuple[Style, ...] = (
    Style("natural", "🗣️ Natural conversational", 0, 0, 0, "Everyday, relaxed delivery"),
    Style("soft", "🌸 Soft & gentle", -8, -2, -12, "Quieter, slower and warmer"),
    Style("narration", "🎙️ Professional narration", -4, -1, 0, "Measured, audiobook/news pacing"),
    Style("story", "📖 Expressive storytelling", -6, 3, 0, "Slower with more pitch lift"),
    Style("calm", "🌿 Calm", -12, -3, -8, "Slow, soothing"),
    Style("energy", "⚡ Energetic", 12, 4, 5, "Faster and brighter"),
    Style("deep", "🎚️ Deep", -5, -12, 0, "Lower pitch"),
    Style("clear", "🔎 Clear everyday speech", -2, 0, 3, "Slightly slower, easy to follow"),
)
STYLE_BY_ID = {s.id: s for s in STYLES}
DEFAULT_STYLE = "natural"


def _v(lang: str, n: int, g: str, voice: str, label: str, featured: bool = False) -> Voice:
    return Voice(f"{lang}_{g}{n}", voice, g, label, featured)


def _build(lang: str, items: list[tuple[str, str, str]]) -> list[Voice]:
    """items: (gender, provider_voice, label) in display order; ids are assigned per gender."""
    counters = {"f": 0, "m": 0}
    out = []
    for g, voice, label in items:
        counters[g] += 1
        out.append(_v(lang, counters[g], g, voice, label, featured=voice == "en-US-AvaMultilingualNeural"))
    return out


# lang -> (label, english name, gTTS fallback code)
LANG_META: dict[str, tuple[str, str, str]] = {
    "bn": ("🇧🇩 Bangla", "Bangla", "bn"), "en": ("🇺🇸 English", "English", "en"), "hi": ("🇮🇳 Hindi", "Hindi", "hi"),
    "ar": ("🇸🇦 Arabic", "Arabic", "ar"), "ur": ("🇵🇰 Urdu", "Urdu", "ur"), "es": ("🇪🇸 Spanish", "Spanish", "es"),
    "fr": ("🇫🇷 French", "French", "fr"), "de": ("🇩🇪 German", "German", "de"), "ja": ("🇯🇵 Japanese", "Japanese", "ja"),
    "ko": ("🇰🇷 Korean", "Korean", "ko"), "pt": ("🇵🇹 Portuguese", "Portuguese", "pt"), "ru": ("🇷🇺 Russian", "Russian", "ru"),
    "it": ("🇮🇹 Italian", "Italian", "it"), "tr": ("🇹🇷 Turkish", "Turkish", "tr"), "id": ("🇮🇩 Indonesian", "Indonesian", "id"),
    "th": ("🇹🇭 Thai", "Thai", "th"), "vi": ("🇻🇳 Vietnamese", "Vietnamese", "vi"), "fa": ("🇮🇷 Persian", "Persian", "fa"),
    "ms": ("🇲🇾 Malay", "Malay", "ms"),
}

_RAW: dict[str, list[tuple[str, str, str]]] = {
    "bn": [
        ("f", "bn-BD-NabanitaNeural", "নবনিতা · বাংলাদেশ"), ("m", "bn-BD-PradeepNeural", "প্রদীপ · বাংলাদেশ"),
        ("f", "bn-IN-TanishaaNeural", "তানিশা · ভারত"), ("m", "bn-IN-BashkarNeural", "ভাস্কর · ভারত"),
    ],
    "en": [
        ("f", "en-US-AvaMultilingualNeural", "Ava · US (multilingual neural)"), ("f", "en-US-JennyNeural", "Jenny · US"),
        ("f", "en-US-AriaNeural", "Aria · US"), ("f", "en-GB-SoniaNeural", "Sonia · UK"),
        ("f", "en-AU-NatashaNeural", "Natasha · Australia"), ("f", "en-IN-NeerjaNeural", "Neerja · India"),
        ("m", "en-US-AndrewMultilingualNeural", "Andrew · US (multilingual neural)"), ("m", "en-US-GuyNeural", "Guy · US"),
        ("m", "en-US-ChristopherNeural", "Christopher · US"), ("m", "en-GB-RyanNeural", "Ryan · UK"),
        ("m", "en-US-EricNeural", "Eric · US"), ("m", "en-IN-PrabhatNeural", "Prabhat · India"),
    ],
    "hi": [("f", "hi-IN-SwaraNeural", "Swara · India"), ("m", "hi-IN-MadhurNeural", "Madhur · India")],
    "ar": [
        ("f", "ar-SA-ZariyahNeural", "Zariyah · Saudi"), ("f", "ar-EG-SalmaNeural", "Salma · Egypt"),
        ("f", "ar-AE-FatimaNeural", "Fatima · UAE"), ("f", "ar-JO-SanaNeural", "Sana · Jordan"),
        ("m", "ar-SA-HamedNeural", "Hamed · Saudi"), ("m", "ar-EG-ShakirNeural", "Shakir · Egypt"),
        ("m", "ar-AE-HamdanNeural", "Hamdan · UAE"), ("m", "ar-JO-TaimNeural", "Taim · Jordan"),
    ],
    "ur": [
        ("f", "ur-PK-UzmaNeural", "Uzma · Pakistan"), ("m", "ur-PK-AsadNeural", "Asad · Pakistan"),
        ("f", "ur-IN-GulNeural", "Gul · India"), ("m", "ur-IN-SalmanNeural", "Salman · India"),
    ],
    "es": [
        ("f", "es-ES-ElviraNeural", "Elvira · Spain"), ("f", "es-MX-DaliaNeural", "Dalia · Mexico"),
        ("f", "es-AR-ElenaNeural", "Elena · Argentina"), ("f", "es-CO-SalomeNeural", "Salomé · Colombia"),
        ("m", "es-ES-AlvaroNeural", "Álvaro · Spain"), ("m", "es-MX-JorgeNeural", "Jorge · Mexico"),
        ("m", "es-AR-TomasNeural", "Tomás · Argentina"), ("m", "es-CO-GonzaloNeural", "Gonzalo · Colombia"),
    ],
    "fr": [
        ("f", "fr-FR-DeniseNeural", "Denise · France"), ("f", "fr-FR-EloiseNeural", "Éloïse · France"),
        ("f", "fr-CA-SylvieNeural", "Sylvie · Canada"), ("f", "fr-CH-ArianeNeural", "Ariane · Switzerland"),
        ("m", "fr-FR-HenriNeural", "Henri · France"), ("m", "fr-CA-JeanNeural", "Jean · Canada"),
        ("m", "fr-CA-AntoineNeural", "Antoine · Canada"), ("m", "fr-CH-FabriceNeural", "Fabrice · Switzerland"),
    ],
    "de": [
        ("f", "de-DE-KatjaNeural", "Katja · Germany"), ("f", "de-DE-AmalaNeural", "Amala · Germany"),
        ("f", "de-AT-IngridNeural", "Ingrid · Austria"), ("f", "de-CH-LeniNeural", "Leni · Switzerland"),
        ("m", "de-DE-ConradNeural", "Conrad · Germany"), ("m", "de-DE-KillianNeural", "Killian · Germany"),
        ("m", "de-AT-JonasNeural", "Jonas · Austria"), ("m", "de-CH-JanNeural", "Jan · Switzerland"),
    ],
    "ja": [("f", "ja-JP-NanamiNeural", "Nanami"), ("m", "ja-JP-KeitaNeural", "Keita")],
    "ko": [("f", "ko-KR-SunHiNeural", "SunHi"), ("m", "ko-KR-InJoonNeural", "InJoon")],
    "pt": [
        ("f", "pt-BR-FranciscaNeural", "Francisca · Brazil"), ("f", "pt-BR-ThalitaNeural", "Thalita · Brazil"),
        ("f", "pt-PT-RaquelNeural", "Raquel · Portugal"), ("m", "pt-BR-AntonioNeural", "Antônio · Brazil"),
        ("m", "pt-PT-DuarteNeural", "Duarte · Portugal"),
    ],
    "ru": [("f", "ru-RU-SvetlanaNeural", "Svetlana"), ("m", "ru-RU-DmitryNeural", "Dmitry")],
    "it": [("f", "it-IT-ElsaNeural", "Elsa"), ("f", "it-IT-IsabellaNeural", "Isabella"), ("m", "it-IT-DiegoNeural", "Diego")],
    "tr": [("f", "tr-TR-EmelNeural", "Emel"), ("m", "tr-TR-AhmetNeural", "Ahmet")],
    "id": [("f", "id-ID-GadisNeural", "Gadis"), ("m", "id-ID-ArdiNeural", "Ardi")],
    "th": [("f", "th-TH-PremwadeeNeural", "Premwadee"), ("m", "th-TH-NiwatNeural", "Niwat")],
    "vi": [("f", "vi-VN-HoaiMyNeural", "HoaiMy"), ("m", "vi-VN-NamMinhNeural", "NamMinh")],
    "fa": [("f", "fa-IR-DilaraNeural", "Dilara"), ("m", "fa-IR-FaridNeural", "Farid")],
    "ms": [("f", "ms-MY-YasminNeural", "Yasmin"), ("m", "ms-MY-OsmanNeural", "Osman")],
}

VOICES: dict[str, list[Voice]] = {lang: _build(lang, items) for lang, items in _RAW.items()}
REMOVED: dict[str, list[str]] = {}  # voices pruned by validate_against_provider (for diagnostics)


def voices_for(lang: str, gender: str | None = None) -> list[Voice]:
    items = VOICES.get(lang, [])
    return [v for v in items if gender in (None, "a", "") or v.gender == gender]


def counts(lang: str) -> tuple[int, int, int]:
    """(total, feminine, masculine) distinct provider voices."""
    items = VOICES.get(lang, [])
    f = sum(1 for v in items if v.gender == "f")
    return len(items), f, len(items) - f


def has_full_set(lang: str) -> bool:
    total, f, m = counts(lang)
    return f >= MIN_FULL_SET // 2 and m >= MIN_FULL_SET // 2


def get_voice(lang: str, voice_id: str) -> Voice | None:
    return next((v for v in VOICES.get(lang, []) if v.id == voice_id), None)


def alternates(lang: str, voice: Voice) -> list[Voice]:
    """Same-language fallback voices, same presentation first."""
    others = [v for v in VOICES.get(lang, []) if v.voice != voice.voice]
    return sorted(others, key=lambda v: v.gender != voice.gender)


def prosody(style_id: str) -> tuple[str, str, str]:
    """edge-tts ``(rate, pitch, volume)`` strings for a style (clamped to safe ranges)."""
    st = STYLE_BY_ID.get(style_id, STYLE_BY_ID[DEFAULT_STYLE])
    rate = max(-50, min(50, st.rate))
    pitch = max(-50, min(50, st.pitch))
    vol = max(-50, min(50, st.volume))
    return f"{rate:+d}%", f"{pitch:+d}Hz", f"{vol:+d}%"


def validate_against_provider(provider_short_names: set[str]) -> dict:
    """Drop catalog voices missing from the provider's live list. Returns a report."""
    removed: dict[str, list[str]] = {}
    for lang, items in list(VOICES.items()):
        keep = [v for v in items if v.voice in provider_short_names]
        gone = [v.voice for v in items if v.voice not in provider_short_names]
        if gone:
            removed[lang] = gone
            if keep:  # never leave a language with zero voices (gTTS fallback still works)
                VOICES[lang] = keep
    REMOVED.update(removed)
    return {"removed": removed, "languages": len(VOICES), "voices": sum(len(v) for v in VOICES.values())}


def split_text(text: str, limit: int) -> list[str]:
    """Split on sentence boundaries into chunks <= limit characters (long-text support)."""
    import re

    text = re.sub(r"[ \t]+", " ", str(text or "")).strip()
    if len(text) <= limit:
        return [text] if text else []
    sentences = re.split(r"(?<=[.!?।؟。！？\n])\s+", text)
    chunks: list[str] = []
    cur = ""
    for sent in sentences:
        while len(sent) > limit:  # a single over-long sentence: hard-split on spaces
            cut = sent.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(sent[:cut].strip())
            sent = sent[cut:].strip()
        if len(cur) + len(sent) + 1 <= limit:
            cur = f"{cur} {sent}".strip()
        else:
            chunks.append(cur)
            cur = sent
    if cur:
        chunks.append(cur)
    return [c for c in chunks if c]
