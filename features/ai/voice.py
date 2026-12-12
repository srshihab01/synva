import asyncio
import html
import logging
from dataclasses import dataclass
import io
import os
import subprocess
import tempfile

import edge_tts
from gtts import gTTS

from core import config, mode_manager
from core.telegram_api import (
    answer_callback_query,
    delete_message,
    edit_message_reply_markup,
    edit_message_text,
    send_chat_action,
    send_file_bytes,
    send_message,
)
from core import ui
from features.ai import limit
from features.ai import voice_catalog as vc
from features.ai.translator import translate_text_pro

tts_sessions = {}

logger = logging.getLogger("synva")

TTS_MAIN_KEYS = ("bn", "en", "hi", "ar")
LANGS_PER_PAGE = 8
VOICES_PER_PAGE = 6
AI_DISCLOSURE = "🤖 AI-generated synthetic voice"

TTS_LANGS: dict = {}


def _rebuild_tts_langs() -> None:
    """(Re)generate the backward-compatible ``TTS_LANGS`` view from the voice catalog."""
    TTS_LANGS.clear()
    for lang, (label, name, fallback) in vc.LANG_META.items():
        voices = vc.VOICES.get(lang) or []
        TTS_LANGS[lang] = {
            "label": label,
            "name": name,
            "fallback": fallback,
            "voices": [
                {
                    "id": v.id,
                    "label": f"{'👩' if v.gender == 'f' else '👨'} {v.label}",
                    "voice": v.voice,
                    "rate": "+0%",
                    "pitch": "+0Hz",
                    "style": "success" if v.gender == "f" else "primary",
                }
                for v in voices
            ],
        }


_rebuild_tts_langs()
def _lang_keys() -> list:
    return list(TTS_LANGS.keys())


ALL_LANG_KEYS = _lang_keys()


def _has_bengali(text: str) -> bool:
    return any("\u0980" <= ch <= "\u09FF" for ch in text)


def _has_hindi(text: str) -> bool:
    return any("\u0900" <= ch <= "\u097F" for ch in text)


def _has_arabic(text: str) -> bool:
    return any("\u0600" <= ch <= "\u06FF" for ch in text)


def _has_japanese(text: str) -> bool:
    return any(("\u3040" <= ch <= "\u30FF") or ("\u4E00" <= ch <= "\u9FFF") for ch in text)


def _has_korean(text: str) -> bool:
    return any("\uAC00" <= ch <= "\uD7AF" for ch in text)


def _has_chinese(text: str) -> bool:
    return any("\u4E00" <= ch <= "\u9FFF" for ch in text)


def _has_russian(text: str) -> bool:
    return any("\u0400" <= ch <= "\u04FF" for ch in text)


def _has_thai(text: str) -> bool:
    return any("\u0E00" <= ch <= "\u0E7F" for ch in text)


def _detect_text_lang(text: str, preferred_lang: str) -> str:
    if _has_bengali(text):
        return "bn"
    if _has_hindi(text):
        return "hi"
    if _has_arabic(text):
        return "ur" if preferred_lang == "ur" else ("fa" if preferred_lang == "fa" else "ar")
    if _has_korean(text):
        return "ko"
    if _has_japanese(text):
        return "ja"
    if _has_chinese(text):
        return "zh-CN"
    if _has_russian(text):
        return "ru"
    if _has_thai(text):
        return "th"
    return "en"


def _make_bar(pct: int, width: int = 10) -> str:
    filled = min(width, max(0, round((pct / 100) * width)))
    return f"[{'▓' * filled}{'░' * (width - filled)}]"


async def _hide_buttons(chat_id: int, message_id: int):
    if not message_id:
        return
    try:
        await edit_message_reply_markup(chat_id, message_id, {"inline_keyboard": []})
    except Exception:
        pass


def _apply_studio_audio_mastering(raw_audio: bytes) -> bytes:
    try:
        import imageio_ffmpeg
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        if not ffmpeg_exe or not os.path.exists(ffmpeg_exe):
            return raw_audio
    except Exception:
        return raw_audio

    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as in_f, \
         tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as out_f:
        in_path = in_f.name
        out_path = out_f.name
        in_f.write(raw_audio)

    try:
        cmd = [
            ffmpeg_exe, "-y", "-threads", "2", "-i", in_path,
            "-af", "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,alimiter=limit=0.96",
            "-acodec", "libmp3lame", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            out_path,
        ]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
        if proc.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 1000:
            with open(out_path, "rb") as f:
                return f.read()
    except Exception:
        pass
    finally:
        for p in (in_path, out_path):
            try:
                os.remove(p)
            except Exception:
                pass
    return raw_audio


@dataclass
class SynthResult:
    audio: bytes | None
    voice_label: str
    lang_name: str
    provider: str = ""
    truncated: bool = False


async def _edge_synth(chunks: list, voice: "vc.Voice", style_id: str) -> bytes | None:
    """Synthesize every chunk with ONE voice (consistent speaker); None if any chunk fails."""
    rate, pitch, volume = vc.prosody(style_id)
    parts = []
    for chunk in chunks:
        data = b""
        for attempt in range(2):
            try:
                comm = edge_tts.Communicate(chunk, voice.voice, rate=rate, pitch=pitch, volume=volume)

                async def _collect() -> bytes:
                    buf = []
                    async for part in comm.stream():
                        if part.get("type") == "audio" and part.get("data"):
                            buf.append(part["data"])
                    return b"".join(buf)

                data = await asyncio.wait_for(_collect(), timeout=45)
                if len(data) > 500:
                    break
            except Exception as exc:
                logger.info("edge-tts %s attempt %s failed: %s", voice.voice, attempt + 1, config.redact_secret(repr(exc))[:120])
                data = b""
        if len(data) <= 500:
            return None
        parts.append(data)
    raw = b"".join(parts)
    return await asyncio.to_thread(_apply_studio_audio_mastering, raw)


async def synthesize(text: str, preferred_lang: str, voice_id: str | None = None, style_id: str = vc.DEFAULT_STYLE) -> SynthResult:
    """Text -> speech with long-text chunking and provider fallback.

    Order: selected voice -> up to two other genuine voices of the same language ->
    gTTS (Google). The caller is told which provider produced the audio.
    """
    pref_key = preferred_lang if preferred_lang in TTS_LANGS else "bn"
    pref_voices = vc.VOICES.get(pref_key) or []
    voice = (vc.get_voice(pref_key, voice_id) if voice_id else None) or (pref_voices[0] if pref_voices else None)
    lang_cfg = TTS_LANGS[pref_key]
    fallback_lang, spoken_lang_name = lang_cfg["fallback"], lang_cfg["name"]

    clean = str(text or "").strip()
    truncated = len(clean) > config.TTS_MAX_CHARS
    spoken_text = clean[: config.TTS_MAX_CHARS]
    detected = _detect_text_lang(spoken_text, pref_key)
    if detected != pref_key:
        translated, _ = await translate_text_pro(spoken_text[:3000], fallback_lang)
        if translated:
            spoken_text = translated
        else:  # speak in the language the text is actually written in
            det_key = detected if detected in TTS_LANGS else "en"
            det_voices = vc.VOICES.get(det_key) or []
            same_gender = [v for v in det_voices if voice and v.gender == voice.gender]
            voice = (same_gender or det_voices or [voice])[0]
            fallback_lang, spoken_lang_name, pref_key = TTS_LANGS[det_key]["fallback"], TTS_LANGS[det_key]["name"], det_key

    label = f"{'👩' if voice and voice.gender == 'f' else '👨'} {voice.label}" if voice else "AI voice"
    chunks = vc.split_text(spoken_text, config.TTS_CHUNK_CHARS)
    if not chunks:
        return SynthResult(None, label, spoken_lang_name)

    if voice is not None:
        for cand in [voice] + vc.alternates(pref_key, voice)[:2]:
            audio = await _edge_synth(chunks, cand, style_id)
            if audio:
                cl = label if cand.voice == voice.voice else f"{'👩' if cand.gender == 'f' else '👨'} {cand.label}"
                return SynthResult(audio, cl, spoken_lang_name, "edge-tts", truncated)

    try:
        def _gtts() -> bytes:
            buf = io.BytesIO()
            gTTS(text=spoken_text[:3000], lang=fallback_lang).write_to_fp(buf)
            return buf.getvalue()

        audio = await asyncio.to_thread(_gtts)
        if audio and len(audio) > 500:
            return SynthResult(audio, "Google TTS (fallback voice)", spoken_lang_name, "gtts", truncated)
    except Exception as exc:
        logger.info("gTTS fallback failed: %s", config.redact_secret(repr(exc))[:120])
    return SynthResult(None, label, spoken_lang_name, "", truncated)


async def synthesize_voice(text: str, preferred_lang: str, style_idx: int = 0) -> tuple:
    """Backward-compatible wrapper: ``(audio, voice_label, lang_name)`` by voice index."""
    pref_key = preferred_lang if preferred_lang in TTS_LANGS else "bn"
    voices = vc.VOICES.get(pref_key) or []
    vid = voices[style_idx % len(voices)].id if voices else None
    res = await synthesize(text, pref_key, vid, vc.DEFAULT_STYLE)
    return res.audio, res.voice_label, res.lang_name


async def validate_provider_catalog() -> dict:
    """Cross-check the catalog with the provider's live voice list and prune unknown IDs."""
    try:
        live = await asyncio.wait_for(edge_tts.list_voices(), timeout=25)
        names = {v.get("ShortName") for v in live if v.get("ShortName")}
        if not names:
            return {"checked": False, "reason": "empty provider list"}
        report = vc.validate_against_provider(names)
        _rebuild_tts_langs()
        report["checked"] = True
        return report
    except Exception as exc:  # offline / provider down: keep the catalog as-is
        return {"checked": False, "reason": config.redact_secret(repr(exc))[:120]}


def _gender_icon(g: str) -> str:
    return {"f": "👩", "m": "👨"}.get(g, "🎙️")


def _tts_main_lang_markup() -> dict:
    def b(code: str, style: str = "primary") -> dict:
        total, _, _ = vc.counts(code)
        return ui.button(f"{TTS_LANGS[code]['label']} · {total}", f"ais_tts_lang:{code}", style)

    return ui.keyboard(
        [b("bn", "success"), b("en")],
        [b("hi"), b("ar")],
        [ui.primary(f"🌐 All {len(TTS_LANGS)} Languages", "ais_tts_all:0")],
        [ui.cancel("ais_tts_cancel")],
    )


def _tts_all_langs_markup(page: int = 0) -> dict:
    keys = _lang_keys()
    pages = max(1, -(-len(keys) // LANGS_PER_PAGE))
    page = max(0, min(page, pages - 1))
    chunk = keys[page * LANGS_PER_PAGE : (page + 1) * LANGS_PER_PAGE]
    buttons = [ui.primary(f"{TTS_LANGS[k]['label']} · {vc.counts(k)[0]}", f"ais_tts_lang:{k}") for k in chunk]
    nav = []
    if page > 0:
        nav.append(ui.primary("⬅️ Prev", f"ais_tts_all:{page - 1}"))
    nav.append(ui.back("ais_tts_home"))
    if page + 1 < pages:
        nav.append(ui.primary("Next ➡️", f"ais_tts_all:{page + 1}"))
    return ui.keyboard(*ui.grid(buttons, 2), nav, [ui.cancel("ais_tts_cancel")])


def _tts_voice_text(lang: str, gender: str, style_id: str, page: int, pages: int) -> str:
    cfg = TTS_LANGS[lang]
    total, f, m = vc.counts(lang)
    st = vc.STYLE_BY_ID[style_id]
    filt = {"a": "All", "f": "Women", "m": "Men"}[gender]
    note = ""
    if not vc.has_full_set(lang):
        note = (
            f"\n<i>ℹ️ The provider offers only {total} distinct voices for {html.escape(cfg['name'])}. "
            f"Use 🎭 styles to vary delivery.</i>"
        )
    return (
        f"<blockquote>🎙️ <b>{cfg['label']} • Choose a Voice</b></blockquote>\n"
        f"<blockquote>┌─ 🎚️ Voices: <code>{total}</code> (👩 {f} · 👨 {m})\n"
        f"├─ 🔎 Filter: <code>{filt}</code> · Page <code>{page + 1}/{pages}</code>\n"
        f"└─ 🎭 Style: <code>{html.escape(st.label)}</code>{note}</blockquote>"
    )


def _tts_voice_list(lang: str, gender: str, page: int) -> tuple[list, int, int]:
    items = vc.voices_for(lang, gender)
    pages = max(1, -(-len(items) // VOICES_PER_PAGE))
    page = max(0, min(page, pages - 1))
    return items[page * VOICES_PER_PAGE : (page + 1) * VOICES_PER_PAGE], page, pages


def _tts_styles_markup(lang_code: str, page: int = 0, gender: str = "a") -> dict:
    """Voice list with gender filter, style button and pagination."""
    gender = gender if gender in ("a", "f", "m") else "a"
    shown, page, pages = _tts_voice_list(lang_code, gender, page)
    voice_buttons = [
        ui.button(("⭐ " if v.featured else "") + f"{_gender_icon(v.gender)} {v.label}"[:60], f"ais_tts_pick:{lang_code}:{v.id}", "success" if v.gender == "f" else "primary")
        for v in shown
    ]
    mark = lambda g, text: ui.button(("• " if g == gender else "") + text, f"ais_tts_vf:{lang_code}:{g}", "success" if g == gender else "primary")  # noqa: E731
    rows = [
        [mark("a", "All"), mark("f", "👩 Women"), mark("m", "👨 Men")],
        [ui.primary("🎭 Voice Style", f"ais_tts_sty:{lang_code}")],
        *ui.grid(voice_buttons, 2),
    ]
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(ui.primary("⬅️ Prev", f"ais_tts_vpage:{lang_code}:{page - 1}"))
        nav.append(ui.primary(f"{page + 1}/{pages}", f"ais_tts_vpage:{lang_code}:{page}"))
        if page + 1 < pages:
            nav.append(ui.primary("Next ➡️", f"ais_tts_vpage:{lang_code}:{page + 1}"))
        rows.append(nav)
    rows.append([ui.back("ais_tts_home")])
    rows.append([ui.cancel("ais_tts_cancel")])
    return ui.keyboard(*rows)


def _tts_style_picker_markup(lang_code: str, current: str) -> dict:
    buttons = [ui.button(("✅ " if st.id == current else "") + st.label, f"ais_tts_ss:{lang_code}:{st.id}", "success" if st.id == current else "primary") for st in vc.STYLES]
    return ui.keyboard(*ui.grid(buttons, 2), [ui.back(f"ais_tts_styles:{lang_code}")], [ui.cancel("ais_tts_cancel")])


def _tts_ready_markup(lang_code: str) -> dict:
    return ui.keyboard(
        [ui.primary("🎭 Change Style", f"ais_tts_sty:{lang_code}")],
        [ui.back(f"ais_tts_styles:{lang_code}")],
        [ui.cancel("ais_tts_cancel")],
    )


def _tts_audio_done_markup() -> dict:
    return ui.keyboard(
        [ui.primary("🔄 New Voice", "ais_tts_restart")],
        [ui.cancel("ais_tts_voice_cancel", "❌ Close Studio")],
    )


async def start_tts_studio(chat_id: int, msg_id: int, user_id: int):
    await mode_manager.clear_all_modes(chat_id, user_id)

    u = await limit.get_usage(user_id)
    limit_line = ""
    if not u["is_admin"]:
        limit_line = f"\n├─ 📊 Daily Voice Limit: <code>{u['tts_used']}/{u['tts_limit']}</code>"

    text = (
        f"<blockquote>🎙️ <b>{config.VOICE_NAME} Studio • {len(TTS_LANGS)} Languages</b></blockquote>\n"
        f"<blockquote>┌─ ⚡ Engine: <code>Human Neural Voices (Zero Distortion)</code>\n"
        f"├─ 🌐 Available: <code>{len(TTS_LANGS)} Languages &amp; Native Accents</code>{limit_line}\n"
        f"└─ 💡 Select your target voice language below to get started:</blockquote>"
    )
    res = await send_message(
        chat_id,
        text,
        parse_mode="HTML",
        reply_markup=_tts_main_lang_markup(),
        reply_to_message_id=msg_id,
    )
    if res and res.get("ok"):
        tts_sessions[user_id] = _new_sess(res["result"]["message_id"])


def _new_sess(prompt_msg_id: int | None = None) -> dict:
    return {"lang": "", "voice_id": "", "gender": "a", "page": 0, "style_id": vc.DEFAULT_STYLE, "voice_label": "", "prompt_msg_id": prompt_msg_id}


def _get_sess(user_id: int, msg_id: int | None = None) -> dict:
    sess = tts_sessions.get(user_id)
    if sess is None:  # expired / restarted: recreate defaults instead of breaking navigation
        sess = tts_sessions[user_id] = _new_sess(msg_id)
    for k, v in _new_sess().items():
        sess.setdefault(k, v)
    return sess


async def _show_voice_list(chat_id: int, msg_id: int, user_id: int, lang_code: str) -> None:
    sess = _get_sess(user_id, msg_id)
    sess.update({"lang": "", "prompt_msg_id": msg_id})  # picking a voice re-arms text input
    items, page, pages = _tts_voice_list(lang_code, sess["gender"], sess["page"])
    sess["page"] = page
    await edit_message_text(
        chat_id,
        msg_id,
        _tts_voice_text(lang_code, sess["gender"], sess["style_id"], page, pages),
        parse_mode="HTML",
        reply_markup=_tts_styles_markup(lang_code, page, sess["gender"]),
    )


async def _close_studio(cq: dict, chat_id: int, msg_id: int, user_id: int, delete: bool) -> None:
    tts_sessions.pop(user_id, None)
    await answer_callback_query(cq["id"], "❌ Voice Studio Closed", show_alert=False)
    if delete:
        try:
            await delete_message(chat_id, msg_id)
        except Exception:
            pass
    else:
        await _hide_buttons(chat_id, msg_id)
    await send_message(
        chat_id,
        f"<blockquote>👋 <b>Exited {config.VOICE_NAME}.</b>\nSend <code>/tts</code> anytime to start again!</blockquote>",
        parse_mode="HTML",
        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
    )


async def handle_callback(cq: dict, chat_id: int, msg_id: int, user_id: int, data: str) -> bool:
    if not data.startswith("ais_tts_"):
        return False
    ans = lambda text="": answer_callback_query(cq["id"], text, show_alert=False)  # noqa: E731

    if data == "ais_tts_cancel":
        await _close_studio(cq, chat_id, msg_id, user_id, delete=True)
        return True
    if data == "ais_tts_voice_cancel":
        await _close_studio(cq, chat_id, msg_id, user_id, delete=False)
        return True
    if data == "ais_tts_restart":
        tts_sessions.pop(user_id, None)
        await ans()
        await _hide_buttons(chat_id, msg_id)
        await start_tts_studio(chat_id, None, user_id)
        return True

    if data == "ais_tts_home":
        tts_sessions[user_id] = _new_sess(msg_id)
        await ans()
        await edit_message_text(
            chat_id, msg_id,
            (
                f"<blockquote>🎙️ <b>{config.VOICE_NAME} Studio • {len(TTS_LANGS)} Languages</b></blockquote>\n"
                f"<blockquote>Select your target voice language below to get started:</blockquote>"
            ),
            parse_mode="HTML", reply_markup=_tts_main_lang_markup(),
        )
        return True

    if data.startswith("ais_tts_all:"):
        page_str = data.split(":", 1)[1]
        page = int(page_str) if page_str.isdigit() else 0
        pages = max(1, -(-len(TTS_LANGS) // LANGS_PER_PAGE))
        page = max(0, min(page, pages - 1))
        await ans()
        await edit_message_text(
            chat_id, msg_id,
            (
                f"<blockquote>🌐 <b>All Supported Voice Languages ({page + 1}/{pages})</b></blockquote>\n"
                f"<blockquote>The number is how many distinct neural voices exist for that language.</blockquote>"
            ),
            parse_mode="HTML", reply_markup=_tts_all_langs_markup(page=page),
        )
        return True

    # ---- everything below needs a valid language code in the callback
    parts = data.split(":")
    action, lang_code = parts[0], (parts[1] if len(parts) > 1 else "")
    if lang_code not in TTS_LANGS:
        await answer_callback_query(cq["id"], "⌛ That menu expired. Start again with /tts.", show_alert=True)
        return True
    cfg = TTS_LANGS[lang_code]
    sess = _get_sess(user_id, msg_id)

    if action == "ais_tts_lang":
        tts_sessions[user_id] = _new_sess(msg_id)
        await ans(f"✅ {cfg['name']}")
        await _show_voice_list(chat_id, msg_id, user_id, lang_code)
        return True

    if action == "ais_tts_styles":  # Back target from the ready screen / style picker
        await ans()
        await _show_voice_list(chat_id, msg_id, user_id, lang_code)
        return True

    if action == "ais_tts_vf" and len(parts) == 3 and parts[2] in ("a", "f", "m"):
        sess["gender"], sess["page"] = parts[2], 0
        await ans()
        await _show_voice_list(chat_id, msg_id, user_id, lang_code)
        return True

    if action == "ais_tts_vpage" and len(parts) == 3:
        sess["page"] = int(parts[2]) if parts[2].isdigit() else 0
        await ans()
        await _show_voice_list(chat_id, msg_id, user_id, lang_code)
        return True

    if action == "ais_tts_sty":
        await ans()
        lines = "\n".join(f"• {st.label} - {st.blurb}" for st in vc.STYLES)
        await edit_message_text(
            chat_id, msg_id,
            (
                f"<blockquote>🎭 <b>Voice Style</b></blockquote>\n<blockquote>{html.escape(lines)}</blockquote>\n"
                f"<blockquote><i>Styles adjust speed, pitch and volume of the chosen voice. They are not different speakers.</i></blockquote>"
            ),
            parse_mode="HTML", reply_markup=_tts_style_picker_markup(lang_code, sess["style_id"]),
        )
        return True

    if action == "ais_tts_ss" and len(parts) == 3 and parts[2] in vc.STYLE_BY_ID:
        sess["style_id"] = parts[2]
        await ans("🎭 Style saved")
        if sess.get("voice_id"):  # came from the ready screen: go back to it
            await _show_ready(chat_id, msg_id, user_id, lang_code)
        else:
            await _show_voice_list(chat_id, msg_id, user_id, lang_code)
        return True

    if action == "ais_tts_pick" and len(parts) == 3:
        v_obj = vc.get_voice(lang_code, parts[2])
        if v_obj is None:
            await answer_callback_query(cq["id"], "⌛ That voice is no longer available.", show_alert=True)
            return True
        sess.update({"voice_id": v_obj.id, "voice_label": v_obj.label})
        await ans(f"🎭 {v_obj.label}")
        await _show_ready(chat_id, msg_id, user_id, lang_code)
        return True

    await answer_callback_query(cq["id"], "⌛ That option isn't valid anymore.", show_alert=True)
    return True


async def _show_ready(chat_id: int, msg_id: int, user_id: int, lang_code: str) -> None:
    sess = _get_sess(user_id, msg_id)
    cfg = TTS_LANGS[lang_code]
    v_obj = vc.get_voice(lang_code, sess["voice_id"])
    if v_obj is None:
        await _show_voice_list(chat_id, msg_id, user_id, lang_code)
        return
    st = vc.STYLE_BY_ID[sess["style_id"]]
    sess.update({"lang": lang_code, "prompt_msg_id": msg_id})
    await edit_message_text(
        chat_id, msg_id,
        (
            f"<blockquote>🎙️ <b>{config.VOICE_NAME} • Ready to Speak</b></blockquote>\n"
            f"<blockquote>┌─ 🌐 Language: <code>{html.escape(cfg['name'])}</code>\n"
            f"├─ 🎭 Voice: <code>{html.escape(v_obj.label)}</code>\n"
            f"├─ 🎚️ Style: <code>{html.escape(st.label)}</code>\n"
            f"├─ 🤖 Output is AI-generated synthetic speech\n"
            f"└─ ✍️ Send any text now (long text is supported up to {config.TTS_MAX_CHARS} characters).</blockquote>"
        ),
        parse_mode="HTML", reply_markup=_tts_ready_markup(lang_code),
    )


async def handle_message(chat_id: int, msg: dict, user_id: int, text: str) -> bool:
    if user_id not in tts_sessions or not tts_sessions[user_id].get("lang") or not text:
        return False

    msg_id = msg["message_id"]
    sess = tts_sessions[user_id]

    allowed, used, lim = await limit.check_and_consume(user_id, "tts")
    if not allowed:
        await send_message(
            chat_id,
            f"<blockquote>⚠️ <b>Daily Voice Limit Reached ({used}/{lim})</b></blockquote>\n<blockquote>Please come back tomorrow!</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [_tts_audio_done_markup()["inline_keyboard"][1]]},
            reply_to_message_id=msg_id,
        )
        return True

    old_prompt_id = sess.get("prompt_msg_id")
    sess["prompt_msg_id"] = None
    if old_prompt_id:
        try:
            await delete_message(chat_id, old_prompt_id)
        except Exception:
            pass

    stop_anim = asyncio.Event()
    prog_res = await send_message(
        chat_id,
        (
            f"<blockquote>🎙️ <b>Synthesizing Voice Note...</b></blockquote>\n"
            f"<blockquote><code>⠋</code> <code>{_make_bar(20)}</code> <b>20%</b></blockquote>"
        ),
        parse_mode="HTML",
        reply_to_message_id=msg_id,
    )
    prog_id = prog_res["result"]["message_id"] if (prog_res and prog_res.get("ok")) else None

    async def _animate_tts():
        frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
        pcts = [35, 55, 75, 90]
        i = 0
        while not stop_anim.is_set() and prog_id:
            try:
                await asyncio.wait_for(stop_anim.wait(), timeout=0.9)
                break
            except asyncio.TimeoutError:
                p = pcts[min(i, len(pcts) - 1)]
                f = frames[i % len(frames)]
                i += 1
                try:
                    await edit_message_text(
                        chat_id,
                        prog_id,
                        (
                            f"<blockquote>🎙️ <b>Synthesizing Voice Note...</b></blockquote>\n"
                            f"<blockquote><code>{f}</code> <code>{_make_bar(p)}</code> <b>{p}%</b></blockquote>"
                        ),
                        parse_mode="HTML",
                    )
                except Exception:
                    pass

    anim_task = asyncio.create_task(_animate_tts())  # awaited below, reference kept
    try:
        await send_chat_action(chat_id, "record_voice")
        result = await synthesize(text, sess["lang"], sess.get("voice_id") or None, sess.get("style_id", vc.DEFAULT_STYLE))
        audio_bytes, style_lbl, spoken_lang = result.audio, result.voice_label, result.lang_name
    finally:
        stop_anim.set()
        await anim_task

    if not audio_bytes:
        err_t = "<blockquote>❌ Could not generate voice for this text. Please try again.</blockquote>"
        if prog_id:
            await edit_message_text(chat_id, prog_id, err_t, parse_mode="HTML", reply_markup=_tts_audio_done_markup())
        else:
            await send_message(chat_id, err_t, parse_mode="HTML", reply_markup=_tts_audio_done_markup(), reply_to_message_id=msg_id)
        return True

    if prog_id:
        try:
            await edit_message_text(
                chat_id,
                prog_id,
                (
                    f"<blockquote>🎙️ <b>Voice Note Ready</b></blockquote>\n"
                    f"<blockquote><code>✓</code> <code>{_make_bar(100)}</code> <b>100%</b></blockquote>"
                ),
                parse_mode="HTML",
            )
            await asyncio.sleep(0.25)
            await delete_message(chat_id, prog_id)
        except Exception:
            pass

    await send_chat_action(chat_id, "upload_voice")
    await send_file_bytes(
        "sendVoice",
        "voice",
        chat_id,
        audio_bytes,
        "synva_voice.mp3",
        "audio/mpeg",
        caption=(
            f"<blockquote>🔊 <b>{config.VOICE_NAME}</b></blockquote>\n"
            f"<blockquote>┌─ 🌐 Language: <code>{html.escape(spoken_lang)}</code>\n"
            f"├─ 🎭 Voice: <code>{html.escape(style_lbl)}</code>\n"
            f"└─ {AI_DISCLOSURE}</blockquote>"
            + ("\n<blockquote>✂️ Text was shortened to the maximum length.</blockquote>" if result.truncated else "")
        ),
        reply_to_message_id=msg_id,
        reply_markup=_tts_audio_done_markup(),
    )
    return True
