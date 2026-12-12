import asyncio

from tests.helpers import AsyncCase

from core import mode_lock, repository as repo
from core.storage import MemoryBackend, set_backend


class ModeLockTests(AsyncCase):
    async def test_no_lock_by_default_assistant_is_default(self):
        self.assertIsNone(await mode_lock.get_active(1))

    async def test_acquire_then_second_mode_denied(self):
        r1 = await mode_lock.acquire(1, "girlfriend", 1, "t-assistant-1")
        self.assertEqual(r1.status, mode_lock.ACQUIRED)
        # a NEW chat (different thread) cannot activate either companion mode
        for mode in ("girlfriend", "boyfriend"):
            r = await mode_lock.acquire(1, mode, 1, "brand-new-thread")
            self.assertEqual(r.status, mode_lock.DENIED, mode)
        self.assertEqual((await mode_lock.get_active(1))["mode"], "girlfriend")

    async def test_boyfriend_lock_blocks_girlfriend(self):
        await mode_lock.acquire(2, "boyfriend", 2, "x")
        r = await mode_lock.acquire(2, "girlfriend", 2, "y")
        self.assertEqual(r.status, mode_lock.DENIED)

    async def test_owner_thread_reactivation_is_noop_but_other_mode_denied(self):
        await mode_lock.acquire(3, "girlfriend", 3, "x")
        owner = mode_lock.companion_thread_id("girlfriend")
        self.assertEqual((await mode_lock.acquire(3, "girlfriend", 3, owner)).status, mode_lock.ALREADY_ACTIVE)
        self.assertEqual((await mode_lock.acquire(3, "boyfriend", 3, owner)).status, mode_lock.DENIED)

    async def test_resume_works_same_chat_only(self):
        await mode_lock.acquire(4, "girlfriend", 4, "x")
        self.assertEqual((await mode_lock.acquire(4, "girlfriend", 4, "", resume=True)).status, mode_lock.RESUMED)
        self.assertEqual((await mode_lock.acquire(4, "girlfriend", 999, "", resume=True)).status, mode_lock.DENIED)
        self.assertEqual((await mode_lock.acquire(4, "boyfriend", 4, "", resume=True)).status, mode_lock.DENIED)

    async def test_lock_survives_restart(self):
        await mode_lock.acquire(5, "boyfriend", 5, "x")
        # "restart": drop every in-process structure, keep only the database contents
        mode_lock._user_locks.clear()
        survivor = MemoryBackend()
        survivor.load(self.db.dump())
        set_backend(survivor)
        self.assertEqual((await mode_lock.get_active(5))["mode"], "boyfriend")
        self.assertEqual((await mode_lock.acquire(5, "girlfriend", 5, "new")).status, mode_lock.DENIED)

    async def test_release_then_other_mode_allowed_and_history_untouched(self):
        await mode_lock.acquire(6, "girlfriend", 6, "x")
        await repo.save_history(6, "girlfriend", {"messages": [{"role": "user", "content": "hi"}]})
        self.assertTrue(await mode_lock.release(6))
        self.assertIsNone(await mode_lock.get_active(6))
        self.assertEqual(len((await repo.load_history(6, "girlfriend"))["messages"]), 1)  # release deletes nothing
        self.assertEqual((await mode_lock.acquire(6, "boyfriend", 6, "n")).status, mode_lock.ACQUIRED)
        self.assertFalse(await mode_lock.release(999))

    async def test_release_with_wrong_token_refused(self):
        r = await mode_lock.acquire(7, "girlfriend", 7, "x")
        self.assertFalse(await mode_lock.release(7, token="nope"))
        self.assertTrue(await mode_lock.release(7, token=r.lock["token"]))

    async def test_race_exactly_one_winner(self):
        results = await asyncio.gather(*[
            mode_lock.acquire(8, "girlfriend" if i % 2 else "boyfriend", 8, f"thread-{i}") for i in range(40)
        ])
        self.assertEqual(sum(r.status == mode_lock.ACQUIRED for r in results), 1)
        self.assertEqual(sum(r.status == mode_lock.DENIED for r in results), 39)

    async def test_race_across_two_processes_cas(self):
        """Simulate two bot instances (no shared in-process asyncio lock) - CAS must still pick one."""
        async def other_process(mode):
            mode_lock._user_locks.pop(9, None)  # each "process" has its own lock table
            return await mode_lock.acquire(9, mode, 9, f"p-{mode}")

        res = await asyncio.gather(other_process("girlfriend"), other_process("boyfriend"), other_process("girlfriend"))
        self.assertEqual(sum(r.status == mode_lock.ACQUIRED for r in res), 1)

    async def test_fail_closed_on_storage_outage(self):
        self.db.fail_next = 10
        r = await mode_lock.acquire(10, "girlfriend", 10, "x")
        self.assertEqual(r.status, mode_lock.ERROR)
        self.assertFalse(r.ok)
        self.db.fail_next = 0
        self.assertIsNone(await mode_lock.get_active(10))  # nothing was written

    async def test_locks_are_per_user(self):
        await mode_lock.acquire(11, "girlfriend", 11, "x")
        self.assertEqual((await mode_lock.acquire(12, "boyfriend", 12, "x")).status, mode_lock.ACQUIRED)

    async def test_invalid_mode_rejected(self):
        with self.assertRaises(ValueError):
            await mode_lock.acquire(13, "assistant", 13, "x")
