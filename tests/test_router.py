"""Router-level smoke tests: real dispatcher.process_update with fake Telegram + storage."""
from unittest import mock

from tests import test_ai_modes as base

from core import config, mode_lock
from features.admin import panel
from features.companion import ui as cp_ui
from features.inspector import lookup
from router import dispatcher
from security import guard


class RouterTests(base.ChatFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.calls = []

        async def verified(*a, **k):
            return True

        async def allow(uid):
            return True

        async def nothing(*a, **k):
            return None

        async def record_id(chat_id, msg_id, msg, text):
            self.calls.append(("id", text))

        patches = [
            mock.patch.object(guard, "require_verification", verified),
            mock.patch.object(guard, "check_rate_limit", lambda uid: (True, 0)),
            mock.patch.object(guard, "send_message", self.tg.send_message),
            mock.patch.object(dispatcher.database, "save_registered_user", nothing),
            mock.patch.object(dispatcher.database, "save_user", nothing),
            mock.patch.object(dispatcher, "send_message", self.tg.send_message),
            mock.patch.object(dispatcher, "answer_callback_query", self.tg.answer_callback_query),
            mock.patch.object(dispatcher, "delete_message", self.tg.noop),
            mock.patch.object(dispatcher.mode_manager, "clear_all_modes", self.tg.noop),
            mock.patch.object(cp_ui, "send_message", self.tg.send_message),
            mock.patch.object(cp_ui, "edit_message_text", self.tg.edit_message_text),
            mock.patch.object(cp_ui, "answer_callback_query", self.tg.answer_callback_query),
            mock.patch.object(panel, "send_message", self.tg.send_message),
            mock.patch.object(panel, "edit_message_text", self.tg.edit_message_text),
            mock.patch("core.telegram_api.answer_callback_query", self.tg.answer_callback_query),
            mock.patch.object(lookup, "handle_id_command", record_id),
            mock.patch.object(config, "ADMIN_IDS", {7}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def message(self, uid, text):
        return {"message": {"message_id": 11, "chat": {"id": uid, "type": "private"}, "from": {"id": uid, "first_name": "T"}, "text": text}}

    def callback(self, uid, data):
        return {"callback_query": {"id": "cq", "from": {"id": uid, "first_name": "T"}, "data": data,
                                   "message": {"message_id": 9, "chat": {"id": uid, "type": "private"}}}}

    async def send(self, update):
        await dispatcher.process_update(update, "https://example.test")

    async def test_companion_commands_end_to_end(self):
        await self.send(self.message(5, "/girlfriend"))
        self.assertEqual((await mode_lock.get_active(5))["mode"], "girlfriend")
        await self.send(self.message(5, "/boyfriend"))
        self.assertEqual((await mode_lock.get_active(5))["mode"], "girlfriend")        # still exclusive via the router
        await self.send(self.message(5, "/companion"))
        self.assertIn("Companion Hub", self.tg.sent[-1]["text"])
        await self.send(self.message(5, "/release"))
        self.assertIsNone(await mode_lock.get_active(5))

    async def test_companion_callbacks_route_to_menu(self):
        await self.send(self.message(5, "/girlfriend"))
        await self.send(self.callback(5, "ais_cp_menu"))
        self.assertIn("Settings", self.tg.edited[-1]["text"])
        await self.send(self.callback(5, "ais_cp_tg:pro"))
        await self.send(self.callback(5, "ais_cp_hub"))
        self.assertIn("Companion Hub", self.tg.edited[-1]["text"])

    async def test_id_command_is_routed(self):
        await self.send(self.message(5, "/id @someone"))
        self.assertEqual(self.calls, [("id", "/id @someone")])

    async def test_non_admin_cannot_use_admin_surface(self):
        await self.send(self.message(5, "/admin"))
        self.assertIn("Admin", self.tg.sent[-1]["text"])
        self.assertNotIn("Admin Panel", self.tg.sent[-1]["text"])
        self.db.persistent = True
        await self.send(self.callback(5, "adm_bak_new"))
        self.assertIsNone((await self.db.get("backups"))[0])
        self.assertTrue(self.tg.answers[-1][1])

    async def test_admin_unset_locks_admin_commands(self):
        with mock.patch.object(config, "ADMIN_IDS", set()):
            await self.send(self.message(5, "/broadcast hello everyone"))
            self.assertIn("Admin", self.tg.sent[-1]["text"])

    async def test_expired_callbacks_are_answered_not_crashing(self):
        with self.assertNoLogs(level="ERROR"):      # process_update swallows exceptions; they would be logged as errors
            for data in ("ais_ai_open:9", "ais_ai_back_panel", "ais_cp_dc:h:girlfriend:abcdef", "ais_tts_pick:en:en_f1", "img_menu_back:zzz", "pdf_pro_menu"):
                await self.send(self.callback(5, data))
