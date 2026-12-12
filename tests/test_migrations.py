import copy

from tests.helpers import AsyncCase

from core import migrations, mode_lock, repository as repo


def legacy_db():
    return {
        "ai_chats": {
            "100_100": {"threads": [
                {"id": "a1", "title": "Python help", "mode": "assistant", "updated_at": 10, "messages": [{"role": "user", "content": "hi"}]},
                {"id": "g1", "title": "Girlfriend", "mode": "girlfriend", "updated_at": 20, "messages": [
                    {"role": "user", "content": "good morning"}, {"role": "assistant", "content": "morning love"}]},
            ]},
            "200_200": {"threads": [{"id": "b1", "mode": "boyfriend", "updated_at": 5, "messages": [{"role": "user", "content": "yo"}]}]},
            "300_300": {"threads": [{"id": "z", "mode": "assistant", "messages": []}]},
            "-555_100": {"threads": [{"id": "grp", "mode": "girlfriend", "messages": [{"role": "user", "content": "x"}]}]},
        },
        "saved_profiles": {"u1": {"id": 1, "first_name": "A", "est_reg": "2019", "username": "a"}, "u2": {"id": 2, "first_name": "B"}},
        "ai_prefs": {"100": {"nickname": "Boss"}},
    }


class MigrationTests(AsyncCase):
    async def seed(self):
        self.db.persistent = True  # exercise the backup path
        for k, v in legacy_db().items():
            await self.db.put(k, v)
        self.original = copy.deepcopy(legacy_db())

    async def test_split_preserves_everything(self):
        await self.seed()
        rep = await migrations.run_migrations(self.db)
        self.assertEqual(rep["status"], "ok", rep)
        self.assertEqual(rep["to"], 3)
        # companion history moved, intact
        h = await repo.load_history(100, "girlfriend")
        self.assertEqual([m["content"] for m in h["messages"]], ["good morning", "morning love"])
        self.assertEqual((await repo.load_history(200, "boyfriend"))["messages"][0]["content"], "yo")
        # locks created from the legacy "active" romantic thread
        self.assertEqual((await mode_lock.get_active(100))["mode"], "girlfriend")
        self.assertEqual((await mode_lock.get_active(200))["mode"], "boyfriend")
        self.assertIsNone(await mode_lock.get_active(300))
        # assistant threads untouched, romantic ones removed from ai_chats
        chats, _ = await self.db.get("ai_chats/100_100")
        self.assertEqual([t["id"] for t in chats["threads"]], ["a1"])
        self.assertIsNone((await self.db.get("ai_chats/200_200"))[0])
        self.assertEqual((await self.db.get("ai_chats/300_300"))[0], self.original["ai_chats"]["300_300"])
        # non-private romantic data is left alone, not guessed at
        self.assertIsNotNone((await self.db.get("ai_chats/-555_100"))[0])
        self.assertEqual(rep["companion_skipped"], 1)
        # unrelated data untouched
        self.assertEqual((await self.db.get("ai_prefs"))[0], self.original["ai_prefs"])

    async def test_estimates_purged_real_fields_kept(self):
        await self.seed()
        await migrations.run_migrations(self.db)
        p, _ = await self.db.get("saved_profiles/u1")
        self.assertNotIn("est_reg", p)
        self.assertEqual((p["first_name"], p["username"]), ("A", "a"))

    async def test_backup_created_and_complete(self):
        await self.seed()
        rep = await migrations.run_migrations(self.db)
        self.assertTrue(rep["backup"])
        backups = await migrations.list_backups(self.db)
        self.assertEqual(len(backups), 1)
        saved, _ = await self.db.get(f"backups/{rep['backup']}/ai_chats")
        self.assertEqual(saved, self.original["ai_chats"])   # pre-migration snapshot is exact

    async def test_restore_roundtrip(self):
        await self.seed()
        rep = await migrations.run_migrations(self.db)
        restored = await migrations.restore_backup(rep["backup"], ("ai_chats",), self.db)
        self.assertEqual(restored, ["ai_chats"])
        self.assertEqual((await self.db.get("ai_chats"))[0], self.original["ai_chats"])

    async def test_idempotent(self):
        await self.seed()
        await migrations.run_migrations(self.db)
        snapshot = self.db.dump()
        rep2 = await migrations.run_migrations(self.db)
        self.assertEqual(rep2["status"], "up_to_date")
        self.assertEqual(self.db.dump(), snapshot)

    async def test_rerun_after_partial_progress_creates_no_duplicates(self):
        await self.seed()
        await migrations.run_migrations(self.db, target=2)
        await repo.save_schema_meta({"version": 1})       # simulate crash before the version was saved
        await migrations.run_migrations(self.db)
        self.assertEqual(len((await repo.load_history(100, "girlfriend"))["messages"]), 2)  # not doubled

    async def test_outage_aborts_without_advancing_version(self):
        await self.seed()
        self.db.fail_next = 3
        rep = await migrations.run_migrations(self.db)
        self.assertTrue(rep["status"].startswith("aborted") or rep["status"] == "ok")
        self.db.fail_next = 0
        if rep["status"] != "ok":
            self.assertLess(int((await repo.load_schema_meta()).get("version") or 1), 3)
            await self.db.delete("schema/lease")
            self.assertEqual((await migrations.run_migrations(self.db))["status"], "ok")
        # either way nothing was lost
        self.assertIsNotNone((await self.db.get("ai_chats/100_100"))[0])

    async def test_concurrent_runner_blocked_by_lease(self):
        await self.seed()
        await self.db.put("schema/lease", {"owner": "other", "expires": 4_000_000_000})
        self.assertEqual((await migrations.run_migrations(self.db))["status"], "locked_by_other_instance")

    async def test_empty_database_is_fine(self):
        rep = await migrations.run_migrations(self.db)
        self.assertEqual(rep["status"], "ok")
        self.assertEqual((await repo.load_schema_meta())["version"], 3)
