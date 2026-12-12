import copy
import re
from unittest import mock

from tests.helpers import AsyncCase, FakeTelegram

from core import config, ui
from features.ai import voice, voice_catalog as vc

VOICE_ID = re.compile(r"^[a-z]{2,3}-[A-Z]{2}-[A-Za-z]+Neural$")


class CatalogTests(AsyncCase):
    def test_voice_ids_look_genuine_and_unique(self):
        seen = set()
        for lang, items in vc.VOICES.items():
            for v in items:
                self.assertRegex(v.voice, VOICE_ID, v.voice)
                self.assertTrue(v.voice.startswith(lang + "-"), f"{v.voice} not in {lang}")
                self.assertNotIn(v.voice, seen)
                seen.add(v.voice)
                self.assertIn(v.gender, ("f", "m"))
            ids = [v.id for v in items]
            self.assertEqual(len(ids), len(set(ids)))

    def test_counts_are_honest(self):
        for lang in vc.VOICES:
            total, f, m = vc.counts(lang)
            self.assertEqual(total, f + m)
            self.assertEqual(vc.has_full_set(lang), f >= 4 and m >= 4, lang)
        for lang in ("en", "ar", "es", "fr", "de"):
            self.assertTrue(vc.has_full_set(lang), lang)
        for lang in ("bn", "hi", "ur", "ja", "ko", "ru", "tr", "id", "th", "vi", "fa", "ms", "it", "pt"):
            self.assertFalse(vc.has_full_set(lang), f"{lang} must not claim 8 voices")
        self.assertEqual(vc.counts("bn"), (4, 2, 2))

    def test_every_language_has_both_genders_where_provider_has_them(self):
        for lang in vc.VOICES:
            _, f, m = vc.counts(lang)
            self.assertGreaterEqual(f, 1, lang)
            self.assertGreaterEqual(m, 1 if lang != "it" else 1, lang)

    def test_eight_styles_with_valid_prosody(self):
        self.assertEqual(len(vc.STYLES), 8)
        self.assertEqual(len({s.id for s in vc.STYLES}), 8)
        for s in vc.STYLES:
            rate, pitch, vol = vc.prosody(s.id)
            self.assertRegex(rate, r"^[+-]\d+%$")
            self.assertRegex(pitch, r"^[+-]\d+Hz$")
            self.assertRegex(vol, r"^[+-]\d+%$")
        self.assertEqual(vc.prosody("nonsense"), vc.prosody("natural"))

    def test_styles_actually_change_prosody(self):
        self.assertGreater(len({vc.prosody(s.id) for s in vc.STYLES}), 6)

    def test_exactly_one_featured_voice(self):
        feats = [v for items in vc.VOICES.values() for v in items if v.featured]
        self.assertEqual([v.voice for v in feats], ["en-US-AvaMultilingualNeural"])

    def test_gender_filter(self):
        self.assertTrue(all(v.gender == "f" for v in vc.voices_for("en", "f")))
        self.assertTrue(all(v.gender == "m" for v in vc.voices_for("en", "m")))
        self.assertEqual(len(vc.voices_for("en", "a")), len(vc.VOICES["en"]))

    def test_validate_prunes_unknown_voices_but_never_empties_language(self):
        saved, saved_removed = copy.deepcopy(vc.VOICES), dict(vc.REMOVED)
        try:
            live = {v.voice for v in vc.VOICES["en"]} - {"en-US-GuyNeural"}
            rep = vc.validate_against_provider(live)
            self.assertNotIn("en-US-GuyNeural", [v.voice for v in vc.VOICES["en"]])
            self.assertIn("bn", rep["removed"])                  # nothing for bn in `live`...
            self.assertEqual(len(vc.VOICES["bn"]), 4)            # ...but the language keeps its voices
        finally:
            vc.VOICES.clear(); vc.VOICES.update(saved); vc.REMOVED.clear(); vc.REMOVED.update(saved_removed)

    def test_split_text(self):
        self.assertEqual(vc.split_text("", 100), [])
        self.assertEqual(vc.split_text("short.", 100), ["short."])
        text = " ".join(f"Sentence number {i} is here." for i in range(400))
        chunks = vc.split_text(text, 900)
        self.assertTrue(all(len(c) <= 900 for c in chunks))
        self.assertGreater(len(chunks), 5)
        self.assertEqual(" ".join(chunks).split(), text.split())      # nothing lost or reordered
        bn = "আমি ভালো আছি। " * 300
        self.assertTrue(all(len(c) <= 900 for c in vc.split_text(bn, 900)))
        self.assertTrue(all(len(c) <= 100 for c in vc.split_text("x" * 1000, 100)))  # no whitespace at all


class FakeEdge:
    """Stand-in for the edge_tts module; behaviour configured per test."""

    def __init__(self):
        self.fail_voices: set[str] = set()
        self.calls: list[dict] = []

    def Communicate(self, text, voice_id, rate="+0%", pitch="+0Hz", volume="+0%"):
        outer = self
        outer.calls.append({"text": text, "voice": voice_id, "rate": rate, "pitch": pitch, "volume": volume})

        class C:
            async def stream(self_inner):
                if voice_id in outer.fail_voices:
                    raise RuntimeError("provider down")
                yield {"type": "WordBoundary", "data": b""}
                yield {"type": "audio", "data": b"A" * 2000}
        return C()


class SynthTests(AsyncCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.edge = FakeEdge()
        self.gtts_used = []

        class FakeGTTS:
            def __init__(inner, text, lang):
                outer.gtts_used.append((text, lang))

            def write_to_fp(inner, fp):
                fp.write(b"G" * 2000)
        outer = self
        for p in (
            mock.patch.object(voice, "edge_tts", self.edge),
            mock.patch.object(voice, "gTTS", FakeGTTS),
            mock.patch.object(voice, "_apply_studio_audio_mastering", lambda raw: raw),
            mock.patch.object(voice, "_detect_text_lang", lambda text, pref: pref),
        ):
            p.start()
            self.addCleanup(p.stop)

    async def test_success_uses_selected_voice_and_style(self):
        r = await voice.synthesize("Hello world.", "en", "en_f2", "energy")
        self.assertEqual(r.provider, "edge-tts")
        c = self.edge.calls[0]
        self.assertEqual(c["voice"], "en-US-JennyNeural")
        self.assertEqual((c["rate"], c["pitch"], c["volume"]), vc.prosody("energy"))
        self.assertGreater(len(r.audio), 500)

    async def test_bangla_voice_and_default(self):
        r = await voice.synthesize("আমি ভালো আছি।", "bn", None)
        self.assertEqual(self.edge.calls[0]["voice"], "bn-BD-NabanitaNeural")
        self.assertTrue(r.audio)

    async def test_long_text_is_chunked_with_one_consistent_voice(self):
        text = " ".join(f"This is sentence {i} of a long document." for i in range(300))
        r = await voice.synthesize(text, "en", "en_m1")
        self.assertGreater(len(self.edge.calls), 3)
        self.assertEqual({c["voice"] for c in self.edge.calls}, {"en-US-AndrewMultilingualNeural"})
        self.assertEqual(len(r.audio), 2000 * len(self.edge.calls))

    async def test_text_beyond_limit_is_truncated_and_flagged(self):
        r = await voice.synthesize("word " * 5000, "en", "en_f1")
        self.assertTrue(r.truncated)
        spoken = sum(len(c["text"]) for c in self.edge.calls)
        self.assertLessEqual(spoken, config.TTS_MAX_CHARS)

    async def test_selected_voice_failure_falls_back_to_same_gender_alternate(self):
        self.edge.fail_voices = {"en-US-JennyNeural"}
        r = await voice.synthesize("Hello there.", "en", "en_f2")
        self.assertEqual(r.provider, "edge-tts")
        used = [c["voice"] for c in self.edge.calls]
        self.assertEqual(used[0], "en-US-JennyNeural")
        alt = vc.alternates("en", vc.get_voice("en", "en_f2"))[0]
        self.assertEqual(alt.gender, "f")
        self.assertIn(alt.voice, used)
        self.assertEqual(self.gtts_used, [])

    async def test_all_edge_voices_fail_uses_gtts(self):
        self.edge.fail_voices = {v.voice for v in vc.VOICES["en"]}
        r = await voice.synthesize("Hello there.", "en", "en_f1")
        self.assertEqual(r.provider, "gtts")
        self.assertEqual(self.gtts_used[0][1], "en")
        self.assertIn("fallback", r.voice_label.lower())

    async def test_every_provider_failing_returns_none_not_exception(self):
        self.edge.fail_voices = {v.voice for v in vc.VOICES["en"]}

        class Boom:
            def __init__(*a, **k):
                raise RuntimeError("gtts down")
        with mock.patch.object(voice, "gTTS", Boom):
            r = await voice.synthesize("Hello there.", "en", "en_f1")
        self.assertIsNone(r.audio)

    async def test_empty_text(self):
        self.assertIsNone((await voice.synthesize("   ", "en", None)).audio)

    async def test_unknown_language_and_voice_id_fall_back_safely(self):
        r = await voice.synthesize("hi", "zz", "nope")
        self.assertTrue(r.audio)
        r = await voice.synthesize("hi", "en", "en_x99")
        self.assertTrue(r.audio)

    async def test_translation_path(self):
        async def fake_translate(text, lang):
            return "Hola mundo.", "en"
        with mock.patch.object(voice, "_detect_text_lang", lambda t, p: "en"), mock.patch.object(voice, "translate_text_pro", fake_translate):
            r = await voice.synthesize("Hello world.", "es", "es_f1")
        self.assertEqual(self.edge.calls[0]["text"], "Hola mundo.")
        self.assertEqual(self.edge.calls[0]["voice"], "es-ES-ElviraNeural")

    async def test_translation_failure_speaks_detected_language_with_same_gender(self):
        async def no_translate(text, lang):
            return "", ""
        with mock.patch.object(voice, "_detect_text_lang", lambda t, p: "en"), mock.patch.object(voice, "translate_text_pro", no_translate):
            await voice.synthesize("Hello world.", "bn", "bn_m1")
        v = vc.get_voice("en", [x for x in vc.VOICES["en"] if x.voice == self.edge.calls[0]["voice"]][0].id)
        self.assertEqual(v.gender, "m")

    async def test_backward_compatible_wrapper(self):
        audio, label, lang = await voice.synthesize_voice("Hello.", "en", 1)
        self.assertTrue(audio)
        self.assertEqual(lang, "English")

    async def test_provider_catalog_validation_handles_offline(self):
        async def boom():
            raise OSError("offline")
        self.edge.list_voices = boom
        rep = await voice.validate_provider_catalog()
        self.assertFalse(rep["checked"])
        self.assertEqual(len(vc.VOICES["en"]), 12)             # nothing pruned when the check can't run


class PickerNavigation(AsyncCase):
    """Walk the real callback handler by tapping every button reachable from /tts."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.tg = FakeTelegram()
        for name in ("edit_message_text", "answer_callback_query", "send_message"):
            p = mock.patch.object(voice, name, getattr(self.tg, name)); p.start(); self.addCleanup(p.stop)
        for name, fn in (("delete_message", self.tg.noop), ("_hide_buttons", self.tg.noop)):
            p = mock.patch.object(voice, name, fn); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(voice.limit, "get_usage", self._usage); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(voice.mode_manager, "clear_all_modes", self.tg.noop); p.start(); self.addCleanup(p.stop)
        voice.tts_sessions.clear()

    async def _usage(self, uid):
        return {"is_admin": True, "tts_used": 0, "tts_limit": 20}

    async def tap(self, data, uid=1):
        before = len(self.tg.edited)
        ok = await voice.handle_callback({"id": "q"}, uid, 9, uid, data)
        return ok, (self.tg.edited[-1]["reply_markup"] if len(self.tg.edited) > before else None)

    async def test_start_screen_and_every_reachable_button(self):
        await voice.start_tts_studio(1, 5, 1)
        frontier = [b["callback_data"] for b in ui.iter_buttons(self.tg.sent[-1]["reply_markup"])]
        seen, closing = set(), {"ais_tts_cancel", "ais_tts_voice_cancel", "ais_tts_restart"}
        while frontier and len(seen) < 400:
            data = frontier.pop()
            if data in seen:
                continue
            seen.add(data)
            ok, markup = await self.tap(data)
            self.assertTrue(ok, data)
            if data in closing:
                continue
            for b in ui.iter_buttons(markup):
                self.assertLessEqual(len(b["callback_data"].encode()), 64)
                self.assertIn(b["style"], ui.VALID_STYLES)
                frontier.append(b["callback_data"])
        self.assertGreater(len(seen), 60)

    async def test_every_screen_has_back_or_close_and_back_goes_somewhere_valid(self):
        await self.tap("ais_tts_lang:en")
        m = self.tg.edited[-1]["reply_markup"]
        labels = [b["text"] for b in ui.iter_buttons(m)]
        self.assertTrue(any("Back" in l for l in labels) and any("Cancel" in l for l in labels))
        await self.tap("ais_tts_pick:en:en_f2")
        ready = [b for b in ui.iter_buttons(self.tg.edited[-1]["reply_markup"])]
        back = next(b for b in ready if "Back" in b["text"])
        ok, markup = await self.tap(back["callback_data"])
        self.assertTrue(ok)
        self.assertIn("Choose a Voice", self.tg.edited[-1]["text"])         # Back returned to the voice list
        ok, _ = await self.tap("ais_tts_home")
        self.assertIn("Languages", self.tg.edited[-1]["text"])

    async def test_filters_and_pagination(self):
        await self.tap("ais_tts_lang:en")
        _, m = await self.tap("ais_tts_vf:en:f")
        voices = [b["callback_data"] for b in ui.iter_buttons(m) if b["callback_data"].startswith("ais_tts_pick")]
        self.assertTrue(voices and all(":en_f" in v for v in voices))
        _, m = await self.tap("ais_tts_vf:en:m")
        self.assertTrue(all(":en_m" in b["callback_data"] for b in ui.iter_buttons(m) if b["callback_data"].startswith("ais_tts_pick")))
        _, m = await self.tap("ais_tts_vf:en:a")
        self.assertTrue(any("Next" in b["text"] for b in ui.iter_buttons(m)))   # 12 voices > one page of 6
        _, m2 = await self.tap("ais_tts_vpage:en:1")
        self.assertTrue(any("Prev" in b["text"] for b in ui.iter_buttons(m2)))
        _, m3 = await self.tap("ais_tts_vpage:en:99")                              # out-of-range page is clamped
        self.assertIsNotNone(m3)

    async def test_style_selection_persists_into_synthesis_session(self):
        await self.tap("ais_tts_lang:de")
        await self.tap("ais_tts_ss:de:calm")
        await self.tap("ais_tts_pick:de:de_m2")
        s = voice.tts_sessions[1]
        self.assertEqual((s["lang"], s["voice_id"], s["style_id"]), ("de", "de_m2", "calm"))

    async def test_expired_session_and_bad_input_do_not_crash(self):
        voice.tts_sessions.clear()
        for data in ("ais_tts_pick:en:en_f1", "ais_tts_vf:en:f", "ais_tts_ss:en:calm", "ais_tts_vpage:en:2", "ais_tts_styles:en"):
            ok, _ = await self.tap(data)
            self.assertTrue(ok, data)
        for bad in ("ais_tts_pick:zz:x", "ais_tts_pick:en", "ais_tts_ss:en:nonsense", "ais_tts_vf:en:z", "ais_tts_lang:", "ais_tts_all:abc", "ais_tts_garbage"):
            ok, _ = await self.tap(bad)
            self.assertTrue(ok, bad)
        self.assertTrue(self.tg.answers[-1][1])  # user got an alert, not a stack trace

    async def test_short_language_note_is_shown_instead_of_fake_eight(self):
        await self.tap("ais_tts_lang:bn")
        self.assertIn("only 4 distinct voices", self.tg.edited[-1]["text"])
        await self.tap("ais_tts_lang:en")
        self.assertNotIn("only", self.tg.edited[-1]["text"])

    async def test_ai_disclosure_in_ready_screen_and_caption(self):
        await self.tap("ais_tts_lang:en")
        await self.tap("ais_tts_pick:en:en_f1")
        self.assertIn("AI-generated", self.tg.edited[-1]["text"])
        self.assertIn("AI-generated", voice.AI_DISCLOSURE)
