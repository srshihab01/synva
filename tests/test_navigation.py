import ast
import pathlib
import re
from unittest import mock

from tests.helpers import AsyncCase, FakeTelegram

from core import mode_lock, ui
from features.ai import chat
from features.companion import ui as cp_ui
from features.media import image_studio as img, pdf_maker as pdf

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = [f for f in ROOT.rglob("*.py") if "tests" not in f.parts]
BUILDER = ROOT / "core" / "ui.py"


def _button_dicts():
    for f in SRC:
        if f == BUILDER:
            continue
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if isinstance(n, ast.Dict):
                d = {k.value: v for k, v in zip(n.keys, n.values) if isinstance(k, ast.Constant)}
                if "text" in d and "callback_data" in d:
                    yield f, n.lineno, d


def _literal(node):
    """Constant string, or the constant prefix of an f-string."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, True
    if isinstance(node, ast.JoinedStr):
        prefix = ""
        for part in node.values:
            if isinstance(part, ast.Constant):
                prefix += part.value
            else:
                break
        return prefix, False
    return None, False



def style_values(node):
    """Possible literal style values of a button's ``style`` expression (handles `a if c else b`)."""
    if isinstance(node, ast.Constant):
        return {node.value}
    if isinstance(node, ast.IfExp):
        return style_values(node.body) | style_values(node.orelse)
    return set()


def latest(tg, e0, s0):
    """Most recent Telegram call that happened after the (edited, sent) counters e0/s0."""
    if len(tg.edited) > e0:
        return tg.edited[-1]
    if len(tg.sent) > s0:
        return tg.sent[-1]
    return None


class StaticButtonAudit(AsyncCase):
    def test_every_literal_button_has_a_valid_style(self):
        count = 0
        for f, line, d in _button_dicts():
            count += 1
            values = style_values(d["style"]) if "style" in d else set()
            self.assertTrue(values, f"{f.name}:{line} button without a literal style")
            self.assertTrue(values <= set(ui.VALID_STYLES), f"{f.name}:{line} {values}")
        self.assertGreater(count, 100)

    def test_back_is_primary_and_cancel_exit_close_delete_are_danger(self):
        for f, line, d in _button_dicts():
            text, _ = _literal(d["text"])
            styles = style_values(d["style"])
            low = (text or "").lower()
            if "back" in low and "feedback" not in low:
                self.assertEqual(styles, {"primary"}, f"{f.name}:{line} '{text}'")
            if re.search(r"\b(cancel|exit|close)\b", low):
                self.assertEqual(styles, {"danger"}, f"{f.name}:{line} '{text}'")

    def test_no_dead_buttons(self):
        """Every callback_data literal must match a handler comparison/startswith somewhere."""
        handlers = set()
        for f in SRC:
            for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if isinstance(n, ast.Compare):
                    for c in [n.left, *n.comparators]:
                        if isinstance(c, ast.Constant) and isinstance(c.value, str):
                            handlers.add(c.value)
                        if isinstance(c, (ast.Tuple, ast.List, ast.Set)):
                            handlers.update(e.value for e in c.elts if isinstance(e, ast.Constant) and isinstance(e.value, str))
                if isinstance(n, ast.Dict):          # dict-key dispatch, e.g. `if data in picks`
                    handlers.update(k.value for k in n.keys if isinstance(k, ast.Constant) and isinstance(k.value, str))
                if isinstance(n, ast.Call) and getattr(n.func, "attr", "") in ("startswith", "get", "split", "partition") and n.args:
                    a = n.args[0]
                    if isinstance(a, ast.Constant) and isinstance(a.value, str):
                        handlers.add(a.value)
                    if isinstance(a, ast.Tuple):
                        handlers.update(e.value for e in a.elts if isinstance(e, ast.Constant) and isinstance(e.value, str))
        # callbacks built through ui.* helpers
        buttons = []
        for f in SRC:
            for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")) in ("primary", "success", "danger", "back", "cancel", "exit_button", "confirm", "button"):
                    if len(n.args) >= 2:
                        lit, _ = _literal(n.args[1] if getattr(n.func, "attr", "") != "back" and getattr(n.func, "attr", "") != "cancel" and getattr(n.func, "attr", "") != "exit_button" and getattr(n.func, "attr", "") != "confirm" else n.args[0])
                        if lit:
                            buttons.append((f, n.lineno, lit))
                    elif n.args and getattr(n.func, "attr", "") in ("back", "cancel", "exit_button", "confirm"):
                        lit, _ = _literal(n.args[0])
                        if lit:
                            buttons.append((f, n.lineno, lit))
        for f, line, d in _button_dicts():
            lit, _ = _literal(d["callback_data"])
            if lit:
                buttons.append((f, line, lit))
        self.assertGreater(len(buttons), 150)
        # Namespace gates such as startswith("img_") would match every button and make this check
        # vacuous, so only SPECIFIC handlers count: exact names, or prefixes ending in ":".
        specific = {h for h in handlers if len(h) >= 3 and not h.endswith("_")}
        norm = lambda x: x.rstrip(":")  # noqa: E731
        dead = []
        for f, line, lit in buttons:
            if not any(norm(lit) == norm(h) or (h.endswith(":") and lit.startswith(h)) for h in specific):
                dead.append((f.name, line, lit))
        self.assertEqual(dead, [], f"buttons without a handler: {dead}")

    def test_callback_data_size_limit_in_literals(self):
        for f, line, d in _button_dicts():
            lit, const = _literal(d["callback_data"])
            if lit and const:
                self.assertLessEqual(len(lit.encode()), 64, f"{f.name}:{line}")

    def test_ui_helpers(self):
        self.assertEqual(ui.back("x")["style"], "primary")
        self.assertEqual(ui.cancel("x")["style"], "danger")
        self.assertEqual(ui.confirm("x")["style"], "success")
        self.assertEqual(ui.keyboard([ui.back("a")], None, [])["inline_keyboard"], [[ui.back("a")]])
        with self.assertRaises(ValueError):
            ui.button("t", "x" * 65)
        with self.assertRaises(ValueError):
            ui.button("t", "x", "rainbow")


class CompanionMenuWalk(AsyncCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.tg = FakeTelegram()
        for name in ("send_message", "edit_message_text", "answer_callback_query"):
            p = mock.patch.object(cp_ui, name, getattr(self.tg, name)); p.start(); self.addCleanup(p.stop)
        self.released = []

        async def release(chat_id, uid):
            self.released.append(uid)
            return await mode_lock.release(uid)

        async def resume(chat_id, msg_id, uid):
            return True

        async def init_assistant(chat_id, msg_id, uid):
            return None
        self.hooks = {"resume": resume, "release": release, "init_assistant": init_assistant, "sessions": {}}
        await mode_lock.acquire(1, "girlfriend", 1, "x")
        cp_ui._pending.clear()

    async def tap(self, data):
        e0, s0 = len(self.tg.edited), len(self.tg.sent)
        await cp_ui.handle_callback({"id": "q"}, 1, 9, 1, data, self.hooks)
        return latest(self.tg, e0, s0)

    async def test_walk_every_reachable_button_without_error(self):
        frontier = ["ais_cp_menu", "ais_cp_hub", "ais_cp_del"]
        seen = set()
        skip_destructive = ("ais_cp_dc:", "ais_cp_release")
        while frontier and len(seen) < 300:
            data = frontier.pop()
            if data in seen or data.startswith(skip_destructive):
                continue
            seen.add(data)
            rec = await self.tap(data)
            if data in ("ais_cp_resume", "ais_cp_assistant"):
                continue                      # handled by chat.py hooks (banner is sent there)
            self.assertIsNotNone(rec, data)
            for b in ui.iter_buttons(rec.get("reply_markup")):
                self.assertIn(b["style"], ui.VALID_STYLES)
                self.assertLessEqual(len(b["callback_data"].encode()), 64)
                if b["callback_data"] != "close_msg":
                    frontier.append(b["callback_data"])
        self.assertGreater(len(seen), 40)

    async def test_back_buttons_return_to_the_previous_screen(self):
        rec = await self.tap("ais_cp_menu")
        self.assertIn("Settings", rec["text"])
        for picker in ("ais_cp_int", "ais_cp_cap", "ais_cp_q", "ais_cp_mt", "ais_cp_tz", "ais_cp_lang", "ais_cp_tone"):
            rec = await self.tap(picker)
            back = next(b for b in ui.iter_buttons(rec["reply_markup"]) if "Back" in b["text"])
            self.assertEqual(back["callback_data"], "ais_cp_menu")
            rec = await self.tap(back["callback_data"])
            self.assertIn("Settings", rec["text"])
        rec = await self.tap("ais_cp_del")
        back = next(b for b in ui.iter_buttons(rec["reply_markup"]) if "Back" in b["text"])
        self.assertEqual(back["callback_data"], "ais_cp_hub")
        rec = await self.tap("ais_cp_dh:girlfriend")
        cancel = next(b for b in ui.iter_buttons(rec["reply_markup"]) if "Cancel" in b["text"])
        self.assertEqual(cancel["callback_data"], "ais_cp_del")
        self.assertEqual(cancel["style"], "danger")

    async def test_settings_toggles_and_choices_persist(self):
        from features.companion import settings as cs
        await self.tap("ais_cp_tg:pro")
        await self.tap("ais_cp_int_set:120")
        await self.tap("ais_cp_q_set:2300-0700")
        await self.tap("ais_cp_mt_set:0900")
        await self.tap("ais_cp_tz_set:7")
        await self.tap("ais_cp_lang_set:banglish")
        s = await cs.load(1, "girlfriend")
        self.assertTrue(s.proactive_enabled)
        self.assertEqual((s.interval_min, s.quiet_start, s.quiet_end, s.morning_time, s.language), (120, "23:00", "07:00", "09:00", "banglish"))
        self.assertEqual(await cs.load_timezone(1), "Asia/Tokyo")
        self.assertFalse((await cs.load(1, "boyfriend")).proactive_enabled)         # separate per-mode settings

    async def test_release_button_releases_lock_and_keeps_data(self):
        from core import repository as repo
        await repo.save_history(1, "girlfriend", {"messages": [{"role": "user", "content": "keep"}]})
        await self.tap("ais_cp_release")
        self.assertIsNone(await mode_lock.get_active(1))
        self.assertEqual(len((await repo.load_history(1, "girlfriend"))["messages"]), 1)

    async def test_menus_after_release_are_expired_not_broken(self):
        await mode_lock.release(1)
        rec = await self.tap("ais_cp_menu")
        self.assertIn("Companion Hub", rec["text"])
        self.assertTrue(self.tg.answers[-1][1])


class StudioNavigation(AsyncCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.tg = FakeTelegram()
        for mod in (img, pdf):
            for name in ("send_message", "edit_message_text", "answer_callback_query", "send_chat_action"):
                if hasattr(mod, name):
                    src = getattr(self.tg, name, self.tg.noop)
                    p = mock.patch.object(mod, name, src); p.start(); self.addCleanup(p.stop)
            p = mock.patch.object(mod, "delete_message", self.tg.noop); p.start(); self.addCleanup(p.stop)
            p = mock.patch.object(mod.mode_manager, "clear_all_modes", self.tg.noop); p.start(); self.addCleanup(p.stop)
        img.img_sessions.clear()
        pdf.pdf_pro_sessions.clear()

        async def resolve(key):
            return "FILEID"
        p = mock.patch.object(img, "_resolve_file_id", resolve); p.start(); self.addCleanup(p.stop)

    def labels(self, markup):
        return [b["text"] for b in ui.iter_buttons(markup)]

    async def img_tap(self, data):
        e0, s0 = len(self.tg.edited), len(self.tg.sent)
        ok = await img.handle_callback({"id": "q"}, 1, 9, 1, data)
        self.assertTrue(ok, data)
        return latest(self.tg, e0, s0)

    async def test_image_studio_text_to_pic_back_chain(self):
        await img.start_image_studio(1, 5, 1)
        home = self.tg.sent[-1]["reply_markup"]
        self.assertFalse(any("Back" in l for l in self.labels(home)))            # home has no previous screen
        await img.handle_callback({"id": "q"}, 1, 9, 1, "img_tpic_open")
        picker = self.tg.sent[-1]
        self.assertTrue(any("Back" in l for l in self.labels(picker["reply_markup"])))
        rec = await self.img_tap("img_home")
        self.assertIn("Image Studio", rec["text"])
        await self.img_tap("img_tpic_back")
        rec = await self.img_tap("img_tpic_st:quote")
        back = next(b for b in ui.iter_buttons(rec["reply_markup"]) if "Back" in b["text"])
        rec = await self.img_tap(back["callback_data"])
        self.assertIn("Text to Pic", rec["text"])
        self.assertEqual(img.img_sessions[1]["mode"], "awaiting_tpic_style")

    async def test_direct_tpic_command_has_no_pointless_back(self):
        await img.start_text_to_pic(1, 5, 1)
        self.assertFalse(any("Back" in l for l in self.labels(self.tg.sent[-1]["reply_markup"])))

    async def test_custom_kb_back_returns_to_options(self):
        rec = await self.img_tap("img_kb_ask:abc")
        back = next(b for b in ui.iter_buttons(rec["reply_markup"]) if "Back" in b["text"])
        self.assertEqual(back["callback_data"], "img_menu_back:abc")
        rec = await self.img_tap(back["callback_data"])
        self.assertTrue(any("Custom KB" in l for l in self.labels(rec["reply_markup"])))
        self.assertNotIn(1, img.img_sessions)                                   # awaiting_kb state cleared

    async def test_pdf_menu_subflows_all_have_back_to_menu(self):
        await pdf.start_pdf_mode(1, 5, 1)
        menu = self.tg.sent[-1]
        self.assertIn("Pro PDF Studio", menu["text"])
        for sub in ("merge", "lock", "unlock", "photos"):
            before = len(self.tg.sent)
            await pdf.handle_callback({"id": "q"}, 1, 9, 1, f"pdf_pro_mode:{sub}")
            rec = self.tg.sent[-1]
            self.assertGreater(len(self.tg.sent), before, sub)
            back = [b for b in ui.iter_buttons(rec["reply_markup"]) if "Back" in b["text"]]
            self.assertEqual([b["callback_data"] for b in back], ["pdf_pro_menu"], sub)
            await pdf.handle_callback({"id": "q"}, 1, 9, 1, "pdf_pro_menu")
            self.assertIn("Pro PDF Studio", self.tg.edited[-1]["text"], sub)
            self.assertEqual(pdf.pdf_pro_sessions[1]["mode"], "menu")

    async def test_pdf_text_flow_back_chain(self):
        await pdf.handle_callback({"id": "q"}, 1, 9, 1, "pdf_pro_mode:tpdf")
        picker = self.tg.sent[-1]
        self.assertTrue(any("Back" in l for l in self.labels(picker["reply_markup"])))
        await pdf.handle_callback({"id": "q"}, 1, 9, 1, "pdf_pro_tpdf_th:dark")
        prompt = self.tg.edited[-1]
        back = next(b for b in ui.iter_buttons(prompt["reply_markup"]) if "Back" in b["text"])
        await pdf.handle_callback({"id": "q"}, 1, 9, 1, back["callback_data"])
        self.assertIn("Text to PDF", self.tg.edited[-1]["text"])
        self.assertEqual(pdf.pdf_pro_sessions[1]["mode"], "awaiting_tpdf_theme")

    async def test_direct_tpdf_command_has_no_pointless_back(self):
        await pdf.start_text_to_pdf(1, 5, 1)
        self.assertFalse(any("Back" in l for l in self.labels(self.tg.sent[-1]["reply_markup"])))

    async def test_cancel_clears_state(self):
        await pdf.start_pdf_mode(1, 5, 1)
        await pdf.handle_callback({"id": "q"}, 1, 9, 1, "pdf_pro_cancel")
        self.assertNotIn(1, pdf.pdf_pro_sessions)
        await img.start_image_studio(1, 5, 1)
        await img.handle_callback({"id": "q"}, 1, 9, 1, "img_cancel")
        self.assertNotIn(1, img.img_sessions)


class AiPanelNavigation(AsyncCase):
    def test_assistant_panel_buttons(self):
        m = chat._ai_three_buttons()
        self.assertEqual([b["callback_data"] for b in ui.iter_buttons(m)], ["ais_ai_prompts", "ais_ai_clear_ask", "ais_ai_exit"])
        cm = chat._ai_three_buttons({"companion": True})
        self.assertEqual([b["callback_data"] for b in ui.iter_buttons(cm)], ["ais_cp_menu", "ais_cp_release", "ais_ai_exit"])
        exit_btn = [b for b in ui.iter_buttons(m) if b["callback_data"] == "ais_ai_exit"][0]
        self.assertEqual(exit_btn["style"], "danger")
