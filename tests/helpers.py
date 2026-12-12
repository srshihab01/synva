"""Shared test helpers: stubs, fake Telegram transport, in-memory storage fixtures."""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests import _stubs  # noqa: E402,F401  (installs stubs before project imports)

from core import storage  # noqa: E402


class AsyncCase(unittest.IsolatedAsyncioTestCase):
    """Each test gets a fresh MemoryBackend injected as the storage backend."""

    async def asyncSetUp(self):
        self.db = storage.MemoryBackend()
        storage.set_backend(self.db)

    async def asyncTearDown(self):
        storage.set_backend(None)


class FakeTelegram:
    """Records outgoing Telegram calls made through patched ``send_message`` style functions."""

    def __init__(self):
        self.sent: list[dict] = []
        self.edited: list[dict] = []
        self.answers: list[tuple] = []
        self._id = 1000

    async def send_message(self, chat_id, text, *a, **kw):
        self._id += 1
        self.sent.append({"chat_id": chat_id, "text": text, **kw})
        return {"ok": True, "result": {"message_id": self._id}}

    async def edit_message_text(self, chat_id, msg_id, text, *a, **kw):
        self.edited.append({"chat_id": chat_id, "msg_id": msg_id, "text": text, **kw})
        return {"ok": True, "result": {"message_id": msg_id}}

    async def answer_callback_query(self, cq_id, text="", show_alert=False, *a, **kw):
        self.answers.append((text, show_alert))
        return {"ok": True}

    async def noop(self, *a, **kw):
        return {"ok": True, "result": {"message_id": 1}}

    @property
    def last_markup(self):
        for rec in (self.edited[-1:] or self.sent[-1:]):
            return rec.get("reply_markup")
        return None
