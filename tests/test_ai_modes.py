import asyncio
from unittest import mock

from tests.helpers import AsyncCase, FakeTelegram

from core import database, mode_lock, repository as repo
from core.storage import StorageError
from features.ai import chat
from features.companion import ui as cp_ui


class ChatFixture(AsyncCase):
    """Runs the REAL chat.py handlers with Telegram + Firebase replaced by fakes."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.tg = FakeTelegram()
        db = self.db

        async def get_strict(path):
            return (await db.get(path))[0]

        async def request(method, path, data=None):
            if method == "PUT":
                await db.put(path, data)
            elif method == "DELETE":
                await db.delete(path)
            elif method == "GET":
                return (await db.get(path))[0]
            return data

        patches = [
            mock.patch.object(database, "is_db_enabled", lambda: True),
            mock.patch.object(database, "fb_get_strict", get_strict),
            mock.patch.object(database, "fb_request", request),
            mock.patch.object(chat, "send_message", self.tg.send_message),
            mock.patch.object(chat, "edit_message_text", self.tg.edit_message_text),
            mock.patch.object(chat, "answer_callback_query", self.tg.answer_callback_query),
            mock.patch.object(chat, "send_chat_action", self.tg.noop),
            mock.patch.object(chat, "_hide_buttons", self.tg.noop),
            mock.patch.object(chat.limit, "get_usage", self._usage),
            mock.patch.object(chat.mode_manager, "clear_all_modes", self.tg.noop),
            mock.patch.object(chat, "_load_user_prefs", self._prefs),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        chat.ai_sessions.clear()
        chat.ai_threads_cache.clear()
        chat.ai_legacy_romantic.clear()
        mode_lock._user_locks.clear()

    async def _usage(self, uid):
        return {"is_admin": True, "ai_used": 0, "ai_limit": 30, "tts_used": 0, "tts_limit": 20}

    async def _prefs(self, uid):
        return {}

    def msg(self, uid, text="/x"):
        return {"message_id": 5, "chat": {"id": uid, "type": "private"}, "from": {"id": uid, "first_name": "T"}, "text": text}


class DefaultsAndExclusivity(ChatFixture):
    async def test_new_chat_is_assistant_even_when_companion_lock_exists(self):
        await mode_lock.acquire(1, "girlfriend", 1, "x")
        sess = await chat._init_session(1, 5, 1, mode="girlfriend", send_banner=False)   # asks for companion
        self.assertEqual(sess["mode"], "assistant")
        self.assertFalse(sess.get("companion"))

    async def test_first_activation_creates_companion_session(self):
        await chat.handle_mode_command(1, self.msg(1), 1, "/girlfriend")
        sess = chat.ai_sessions[(1, 1)]
        self.assertEqual((sess["mode"], sess["companion"], sess["thread_id"]), ("girlfriend", True, "cp-girlfriend"))
        self.assertEqual((await mode_lock.get_active(1))["mode"], "girlfriend")

    async def test_new_chat_cannot_activate_second_companion(self):
        await chat.handle_mode_command(1, self.msg(1), 1, "/girlfriend")
        await chat._init_session(1, 5, 1, send_banner=False)        # user opens a NEW assistant chat
        for cmd in ("/girlfriend", "/boyfriend"):
            self.tg.sent.clear()
            await chat.handle_mode_command(1, self.msg(1), 1, cmd)
            self.assertFalse(chat.ai_sessions[(1, 1)].get("companion"), cmd)
            self.assertEqual(chat.ai_sessions[(1, 1)]["mode"], "assistant")
            self.assertIn("Lock", self.tg.sent[-1]["text"])
        self.assertEqual((await mode_lock.get_active(1))["mode"], "girlfriend")

    async def test_boyfriend_blocks_girlfriend_from_inside_companion_chat(self):
        await chat.handle_mode_command(1, self.msg(1), 1, "/boyfriend")
        await chat.handle_mode_command(1, self.msg(1), 1, "/girlfriend")
        self.assertEqual(chat.ai_sessions[(1, 1)]["mode"], "boyfriend")
        self.assertEqual((await mode_lock.get_active(1))["mode"], "boyfriend")

    async def test_lock_survives_restart_and_new_chat_still_blocked(self):
        await chat.handle_mode_command(1, self.msg(1), 1, "/girlfriend")
        chat.ai_sessions.clear()                      # process restart: memory gone, DB remains
        mode_lock._user_locks.clear()
        await chat.handle_mode_command(1, self.msg(1), 1, "/boyfriend")
        self.assertNotIn((1, 1), chat.ai_sessions)    # nothing activated
        self.assertEqual((await mode_lock.get_active(1))["mode"], "girlfriend")

    async def test_resume_after_restart(self):
        await chat.handle_mode_command(1, self.msg(1), 1, "/girlfriend")
        chat.ai_sessions.clear()
        self.assertTrue(await chat.resume_companion(1, 5, 1))
        self.assertTrue(chat.ai_sessions[(1, 1)]["companion"])

    async def test_release_then_switch(self):
        await chat.handle_mode_command(1, self.msg(1), 1, "/girlfriend")
        await chat.handle_mode_command(1, self.msg(1), 1, "/assistant")        # releases + fresh assistant chat
        self.assertIsNone(await mode_lock.get_active(1))
        self.assertEqual(chat.ai_sessions[(1, 1)]["mode"], "assistant")
        await chat.handle_mode_command(1, self.msg(1), 1, "/boyfriend")
        self.assertEqual((await mode_lock.get_active(1))["mode"], "boyfriend")

    async def test_companions_refused_outside_private_chat(self):
        group_msg = {"message_id": 5, "chat": {"id": -100, "type": "supergroup"}, "from": {"id": 1}, "text": "/girlfriend"}
        await chat.handle_mode_command(-100, group_msg, 1, "/girlfriend")
        self.assertIsNone(await mode_lock.get_active(1))

    async def test_simultaneous_activation_from_two_chats(self):
        results = await asyncio.gather(*[chat.handle_mode_command(1, self.msg(1), 1, c) for c in ("/girlfriend", "/boyfriend") * 5])
        lock = await mode_lock.get_active(1)
        self.assertIsNotNone(lock)
        self.assertEqual(chat.ai_sessions[(1, 1)]["mode"], lock["mode"])

    async def test_separate_histories_and_settings_per_mode(self):
        await repo.save_history(1, "girlfriend", {"messages": [{"role": "user", "content": "gf-secret"}]})
        await repo.save_history(1, "boyfriend", {"messages": [{"role": "user", "content": "bf-secret"}]})
        gf = await repo.load_history(1, "girlfriend")
        bf = await repo.load_history(1, "boyfriend")
        self.assertNotEqual(gf["messages"], bf["messages"])
        from features.companion import settings as cs
        await cs.save(1, "girlfriend", cs.normalize({"proactive_enabled": True, "tone": "playful"}))
        self.assertFalse((await cs.load(1, "boyfriend")).proactive_enabled)


class DeletionSeparation(ChatFixture):
    async def seed(self, uid=1):
        await repo.save_history(uid, "girlfriend", {"messages": [{"role": "user", "content": "gf"}]})
        await repo.save_history(uid, "boyfriend", {"messages": [{"role": "user", "content": "bf"}]})
        await self.db.put(f"ai_chats/{uid}_{uid}", {"threads": [{"id": "a1", "title": "T", "mode": "assistant", "messages": [{"role": "user", "content": "q"}]}]})

    async def test_assistant_clear_never_touches_companion_history(self):
        await self.seed()
        await chat._clear_chat_threads(1, 1)
        self.assertIsNone((await self.db.get("ai_chats/1_1"))[0])
        self.assertEqual(len((await repo.load_history(1, "girlfriend"))["messages"]), 1)
        self.assertEqual(len((await repo.load_history(1, "boyfriend"))["messages"]), 1)

    async def test_clear_callback_end_to_end(self):
        await self.seed()
        await chat.handle_mode_command(1, self.msg(1), 1, "/assistant")
        cq = {"id": "c1", "from": {"id": 1}, "message": {"message_id": 9, "chat": {"id": 1}}}
        await chat.handle_callback(cq, 1, 9, 1, "ais_ai_clear_ok")
        self.assertEqual(len((await repo.load_history(1, "girlfriend"))["messages"]), 1)
        self.assertIsNone((await self.db.get("ai_chats/1_1"))[0])

    async def test_clear_preserves_unmigrated_legacy_romantic_thread(self):
        legacy = {"id": "g", "mode": "girlfriend", "messages": [{"role": "user", "content": "old love"}]}
        await self.db.put("ai_chats/1_1", {"threads": [{"id": "a", "mode": "assistant", "messages": []}, legacy]})
        await chat._load_chat_threads(1, 1)
        await chat._clear_chat_threads(1, 1)
        left, _ = await self.db.get("ai_chats/1_1")
        self.assertEqual([t["id"] for t in left["threads"]], ["g"])

    async def test_clear_preserves_legacy_even_without_prior_load(self):
        legacy = {"id": "g", "mode": "boyfriend", "messages": [{"role": "user", "content": "x"}]}
        await self.db.put("ai_chats/1_1", {"threads": [{"id": "a", "mode": "assistant", "messages": []}, legacy]})
        await chat._clear_chat_threads(1, 1)
        left, _ = await self.db.get("ai_chats/1_1")
        self.assertEqual([t["id"] for t in left["threads"]], ["g"])

    async def test_save_threads_never_writes_romantic_and_keeps_legacy(self):
        legacy = {"id": "g", "mode": "girlfriend", "messages": []}
        await self.db.put("ai_chats/1_1", {"threads": [legacy]})
        await chat._load_chat_threads(1, 1)
        await chat._save_chat_threads(1, 1, [{"id": "n1", "title": "x", "mode": "girlfriend", "messages": []}, {"id": "n2", "title": "y", "mode": "assistant", "messages": []}])
        saved, _ = await self.db.get("ai_chats/1_1")
        self.assertEqual(sorted(t["id"] for t in saved["threads"]), ["g", "n2"])

    async def test_outage_on_load_does_not_wipe_data(self):
        await self.seed()
        self.db.fail_next = 1
        with self.assertRaises(StorageError):
            await chat._load_chat_threads(1, 1)
        self.assertNotIn((1, 1), chat.ai_threads_cache)   # the failure was not cached as "empty"
        self.assertIsNotNone((await self.db.get("ai_chats/1_1"))[0])

    async def test_unauthorized_assistant_callback_cannot_reach_other_users_data(self):
        await self.seed(1)
        await self.seed(2)
        await chat._clear_chat_threads(2, 2)               # user 2 clears THEIR prompts
        self.assertIsNotNone((await self.db.get("ai_chats/1_1"))[0])
        self.assertEqual(len((await repo.load_history(1, "girlfriend"))["messages"]), 1)


class CompanionDeletionMenu(ChatFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ("send_message", "edit_message_text", "answer_callback_query"):
            p = mock.patch.object(cp_ui, name, getattr(self.tg, name))
            p.start()
            self.addCleanup(p.stop)
        cp_ui._pending.clear()
        await repo.save_history(1, "girlfriend", {"messages": [{"role": "user", "content": "gf"}]})
        await repo.save_history(1, "boyfriend", {"messages": [{"role": "user", "content": "bf"}]})
        self.hooks = chat.companion_hooks()

    async def cb(self, data, uid=1):
        await cp_ui.handle_callback({"id": "q"}, uid, 9, uid, data, self.hooks)

    def token(self):
        return cp_ui._pending[1]["token"]

    async def test_menu_alone_deletes_nothing(self):
        await self.cb("ais_cp_del")
        await self.cb("ais_cp_dh:girlfriend")
        self.assertEqual(len((await repo.load_history(1, "girlfriend"))["messages"]), 1)
        self.assertIn("Confirm", self.tg.edited[-1]["text"])

    async def test_confirmation_deletes_only_selected_history(self):
        await self.cb("ais_cp_dh:girlfriend")
        await self.cb(f"ais_cp_dc:h:girlfriend:{self.token()}")
        self.assertEqual((await repo.load_history(1, "girlfriend"))["messages"], [])
        self.assertEqual(len((await repo.load_history(1, "boyfriend"))["messages"]), 1)

    async def test_wrong_token_and_replay_do_nothing(self):
        await self.cb("ais_cp_dh:girlfriend")
        tok = self.token()
        await self.cb("ais_cp_dc:h:girlfriend:deadbe")
        self.assertEqual(len((await repo.load_history(1, "girlfriend"))["messages"]), 1)
        await self.cb("ais_cp_dh:girlfriend")
        tok = self.token()
        await self.cb(f"ais_cp_dc:h:girlfriend:{tok}")
        await repo.save_history(1, "girlfriend", {"messages": [{"role": "user", "content": "new"}]})
        await self.cb(f"ais_cp_dc:h:girlfriend:{tok}")      # replayed/duplicate tap
        self.assertEqual(len((await repo.load_history(1, "girlfriend"))["messages"]), 1)

    async def test_token_mismatch_between_mode_or_kind(self):
        await self.cb("ais_cp_dh:girlfriend")
        tok = self.token()
        await self.cb(f"ais_cp_dc:h:boyfriend:{tok}")
        await self.cb(f"ais_cp_dc:m:girlfriend:{tok}")
        self.assertEqual(len((await repo.load_history(1, "girlfriend"))["messages"]), 1)
        self.assertEqual(len((await repo.load_history(1, "boyfriend"))["messages"]), 1)

    async def test_expired_confirmation(self):
        await self.cb("ais_cp_dh:girlfriend")
        cp_ui._pending[1]["exp"] = 0
        await self.cb(f"ais_cp_dc:h:girlfriend:{self.token()}")
        self.assertEqual(len((await repo.load_history(1, "girlfriend"))["messages"]), 1)
        self.assertTrue(any(a[1] for a in self.tg.answers))   # user was told it expired

    async def test_other_users_cannot_use_my_confirmation(self):
        await self.cb("ais_cp_dh:girlfriend", uid=1)
        tok = self.token()
        await repo.save_history(2, "girlfriend", {"messages": [{"role": "user", "content": "theirs"}]})
        await self.cb(f"ais_cp_dc:h:girlfriend:{tok}", uid=2)
        self.assertEqual(len((await repo.load_history(2, "girlfriend"))["messages"]), 1)
        self.assertEqual(len((await repo.load_history(1, "girlfriend"))["messages"]), 1)

    async def test_memory_deletion_is_separate_from_history(self):
        from features.companion import memory
        await memory.apply_ops(1, "girlfriend", [memory.MemoryOp("remember", "food", "rice")])
        await self.cb("ais_cp_dm:girlfriend")
        await self.cb(f"ais_cp_dc:m:girlfriend:{self.token()}")
        self.assertEqual(await memory.load_facts(1, "girlfriend"), {})
        self.assertEqual(len((await repo.load_history(1, "girlfriend"))["messages"]), 1)

    async def test_companion_menu_refused_in_groups(self):
        await cp_ui.handle_callback({"id": "q"}, -100, 9, 1, "ais_cp_del", self.hooks)
        self.assertTrue(self.tg.answers[-1][1])
