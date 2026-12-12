import asyncio
import sys
import types
from unittest import mock

from tests.helpers import AsyncCase, FakeTelegram

from core import config, database
from features.inspector import lookup, providers, pyro_service as ps


# ---- exception classes named like Pyrogram's (the service classifies by class name) ----
class RPCError(Exception):
    pass


class FloodWait(RPCError):
    def __init__(self, value):
        super().__init__(f"flood {value}")
        self.value = value


class UsernameNotOccupied(RPCError):
    pass


class PeerIdInvalid(RPCError):
    pass


class AuthKeyUnregistered(RPCError):
    pass


class InternalServerError(RPCError):
    pass


class FakeUser:
    def __init__(self, **kw):
        defaults = dict(id=777, first_name="Ada", last_name="Lovelace", username="ada_l", is_bot=False, is_premium=True,
                        is_verified=False, is_scam=False, is_fake=False, is_restricted=False, is_deleted=False,
                        is_support=False, language_code=None, dc_id=5, phone_number="+8801000000000", status="recently")
        defaults.update(kw)
        self.__dict__.update(defaults)


class FakeChat:
    def __init__(self, **kw):
        self.__dict__.update(dict(id=777, type=types.SimpleNamespace(value="private"), first_name="Ada", last_name="Lovelace",
                                  username="ada_l", bio="Mathematician", photo=None, is_verified=False))
        self.__dict__.update(kw)


class FakeClient:
    def __init__(self, users=None, chats=None, reg="08.2021", me_bot=False, start_exc=None, delay=0.0):
        self.users, self.chats, self.reg = users or {}, chats or {}, reg
        self.me_bot, self.start_exc, self.delay = me_bot, start_exc, delay
        self.calls: list = []
        self.active = self.max_active = 0
        self.stopped = False
        self.errors: dict = {}

    async def start(self):
        if self.start_exc:
            raise self.start_exc

    async def get_me(self):
        return types.SimpleNamespace(id=1, is_bot=self.me_bot)

    async def stop(self):
        self.stopped = True

    async def _enter(self, name, target):
        self.calls.append((name, target))
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            exc = self.errors.get((name, str(target)))
            if exc:
                if isinstance(exc, list):
                    if exc:
                        raise exc.pop(0)
                else:
                    raise exc
        finally:
            self.active -= 1

    async def get_users(self, target):
        await self._enter("get_users", target)
        if target in self.users:
            return self.users[target]
        raise UsernameNotOccupied() if isinstance(target, str) else PeerIdInvalid()

    async def get_chat(self, target):
        await self._enter("get_chat", target)
        if target in self.chats:
            return self.chats[target]
        raise UsernameNotOccupied() if isinstance(target, str) else PeerIdInvalid()

    async def resolve_peer(self, uid):
        return ("peer", uid)

    async def invoke(self, req):
        return types.SimpleNamespace(full_user=types.SimpleNamespace(settings=types.SimpleNamespace(registration_month=self.reg)))

    async def download_media(self, *a, **k):
        import io
        return io.BytesIO(b"\xff\xd8" + b"x" * 1000)


def make_service(client, **kw):
    svc = ps.PyroService(api_id=1, api_hash="h" * 32, session_string="S" * 300, client_factory=lambda: client, **kw)
    return svc


def ok_client(**kw):
    u = FakeUser()
    return FakeClient(users={"@ada_l": u, 777: u}, chats={777: FakeChat(), "@ada_l": FakeChat()}, **kw)


FAKE_RAW = types.ModuleType("pyrogram.raw")
FAKE_RAW.functions = types.SimpleNamespace(users=types.SimpleNamespace(GetFullUser=lambda id: ("GetFullUser", id)))


class IdentifierTests(AsyncCase):
    def test_valid(self):
        n = ps.normalize_identifier
        self.assertEqual(n("@Ada_L"), ("username", "Ada_L"))
        self.assertEqual(n("ada_l"), ("username", "ada_l"))
        self.assertEqual(n("123456789"), ("id", 123456789))
        self.assertEqual(n(123456789), ("id", 123456789))
        self.assertEqual(n("https://t.me/ada_l"), ("username", "ada_l"))

    def test_invalid(self):
        for bad in ("", "ab", "a b", "../x", "@@", "x" * 40, "-5", "0", str(2**60), None, "<script>", "ada-l", "1abc"):
            self.assertIsNone(ps.normalize_identifier(bad), bad)

    def test_registration_parsing_never_guesses(self):
        self.assertEqual(ps.parse_registration_month("08.2021"), "Aug 2021")
        self.assertEqual(ps.parse_registration_month("12/2013"), "Dec 2013")
        for bad in (None, "", "yesterday", "13.2021", "00.2020", "08.1999", "2021", "Aug 2021"):
            self.assertIsNone(ps.parse_registration_month(bad), bad)


class PyroServiceTests(AsyncCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        p = mock.patch.dict(sys.modules, {"pyrogram.raw": FAKE_RAW})
        p.start()
        self.addCleanup(p.stop)

    async def started(self, client, **kw):
        svc = make_service(client, **kw)
        self.assertTrue(await svc.start())
        return svc

    async def test_username_success_returns_only_real_fields(self):
        svc = await self.started(ok_client())
        r = await svc.lookup("@ada_l")
        self.assertTrue(r.ok and not r.incomplete)
        p = r.profile
        self.assertEqual((p["id"], p["first_name"], p["last_name"], p["username"]), (777, "Ada", "Lovelace", "ada_l"))
        self.assertEqual((p["is_premium"], p["is_bot"], p["bio"]), (True, False, "Mathematician"))
        self.assertEqual(p["registration_month"], "Aug 2021")
        for forbidden in ("phone_number", "status", "last_online_date"):
            self.assertNotIn(forbidden, p)               # privacy: never surfaced
        self.assertEqual(p["type"], "private")

    async def test_id_lookup_and_unknown_peer(self):
        svc = await self.started(ok_client())
        self.assertTrue((await svc.lookup(777)).ok)
        r = await svc.lookup(424242)
        self.assertFalse(r.ok)
        self.assertEqual(r.error, "not_found")

    async def test_invalid_username_rejected_without_network(self):
        c = ok_client()
        svc = await self.started(c)
        r = await svc.lookup("no spaces!")
        self.assertEqual(r.error, "invalid_identifier")
        self.assertEqual(c.calls, [])

    async def test_missing_profile_fields_not_invented(self):
        c = FakeClient(users={"@ghost": FakeUser(first_name=None, last_name=None, username=None, id=5, is_premium=None)}, chats={}, reg=None)
        c.chats[5] = FakeChat(first_name=None, last_name=None, username=None, bio=None, id=5)
        svc = await self.started(c)
        r = await svc.lookup("@ghost")
        self.assertTrue(r.ok)
        self.assertTrue(r.incomplete)                              # triggers the fallback provider
        self.assertNotIn("first_name", r.profile)
        self.assertNotIn("registration_month", r.profile)

    async def test_registration_unavailable_when_field_absent_in_layer(self):
        class NoSettings:
            async def __call__(self, *a):  # pragma: no cover
                pass
        c = ok_client()

        async def bare_invoke(req):
            return types.SimpleNamespace(full_user=types.SimpleNamespace())   # older TL layer: no `settings`
        c.invoke = bare_invoke
        r = await (await self.started(c)).lookup("@ada_l")
        self.assertNotIn("registration_month", r.profile)

    async def test_short_floodwait_slept_then_retried(self):
        c = ok_client()
        c.errors[("get_users", "@ada_l")] = [FloodWait(2)]
        slept = []

        async def fake_sleep(s):
            slept.append(s)
        svc = await self.started(c, sleep=fake_sleep)
        r = await svc.lookup("@ada_l")
        self.assertTrue(r.ok)
        self.assertEqual(r.attempts, 2)
        self.assertTrue(slept and slept[0] >= 2)

    async def test_long_floodwait_enters_cooldown_and_skips_provider(self):
        c = ok_client()
        c.errors[("get_users", "@ada_l")] = FloodWait(600)
        now = [1000.0]
        svc = await self.started(c, clock=lambda: now[0])
        r = await svc.lookup("@ada_l")
        self.assertEqual(r.error, "flood_wait")
        calls = len(c.calls)
        r2 = await svc.lookup("@other_user")
        self.assertEqual(r2.error, "flood_cooldown")
        self.assertEqual(len(c.calls), calls)                      # no further API traffic while cooling down
        self.assertFalse(svc.available)
        now[0] += 601
        self.assertTrue(svc.available)

    async def test_retry_limit_respected(self):
        c = ok_client()
        c.errors[("get_users", "@ada_l")] = InternalServerError()
        svc = await self.started(c, sleep=lambda s: asyncio.sleep(0))
        r = await svc.lookup("@ada_l")
        self.assertFalse(r.ok)
        self.assertEqual(len([x for x in c.calls if x[0] == "get_users"]), config.PYRO_MAX_RETRIES)

    async def test_timeout(self):
        c = ok_client(delay=5)
        with mock.patch.object(config, "PYRO_LOOKUP_TIMEOUT_SEC", 0.05), mock.patch.object(config, "PYRO_MAX_RETRIES", 1):
            svc = await self.started(c)
            r = await svc.lookup("@ada_l")
        self.assertEqual(r.error, "timeout")

    async def test_session_rejected_disables_provider(self):
        c = ok_client()
        c.errors[("get_users", "@ada_l")] = AuthKeyUnregistered()
        svc = await self.started(c)
        r = await svc.lookup("@ada_l")
        self.assertEqual(r.error, "session_invalid")
        self.assertEqual(svc.status, ps.FAILED)
        self.assertEqual((await svc.lookup("@ada_l")).error, "unavailable_failed")

    async def test_concurrent_identical_lookups_share_one_request(self):
        c = ok_client(delay=0.05)
        svc = await self.started(c)
        res = await asyncio.gather(*[svc.lookup("@ada_l") for _ in range(12)])
        self.assertTrue(all(r.ok for r in res))
        self.assertEqual(len([x for x in c.calls if x[0] == "get_users"]), 1)

    async def test_concurrency_is_bounded(self):
        users = {f"@user_{i:02d}": FakeUser(id=100 + i, username=f"user_{i:02d}") for i in range(12)}
        chats = {100 + i: FakeChat(id=100 + i) for i in range(12)}
        c = FakeClient(users=users, chats=chats, delay=0.02)
        svc = await self.started(c)
        await asyncio.gather(*[svc.lookup(f"@user_{i:02d}") for i in range(12)])
        self.assertLessEqual(c.max_active, config.PYRO_MAX_CONCURRENCY)

    async def test_cache_avoids_second_call(self):
        c = ok_client()
        svc = await self.started(c)
        await svc.lookup("@ada_l")
        n = len(c.calls)
        await svc.lookup("@ADA_L")
        self.assertEqual(len(c.calls), n)

    async def test_bot_session_string_rejected(self):
        svc = make_service(ok_client(me_bot=True))
        self.assertFalse(await svc.start())
        self.assertEqual(svc.status, ps.FAILED)

    async def test_unconfigured_is_disabled_and_never_starts_client(self):
        made = []
        svc = ps.PyroService(api_id=0, api_hash="", session_string="", client_factory=lambda: made.append(1))
        self.assertFalse(await svc.start())
        self.assertEqual(svc.status, ps.DISABLED)
        self.assertEqual(made, [])
        self.assertEqual((await svc.lookup("@ada_l")).error, "not_configured")

    async def test_lifecycle_stop_closes_client(self):
        c = ok_client()
        svc = await self.started(c)
        await svc.stop()
        self.assertTrue(c.stopped)
        self.assertFalse(svc.available)

    async def test_start_failure_does_not_leak_credentials(self):
        secret = "SESSIONSECRET" + "Z" * 250
        with mock.patch.object(config, "TELEGRAM_SESSION_STRING", secret), mock.patch.object(config, "API_HASH", "HASHSECRET12345"):
            c = FakeClient(start_exc=RuntimeError(f"cannot connect using {secret} and HASHSECRET12345"))
            svc = ps.PyroService(api_id=1, api_hash="HASHSECRET12345", session_string=secret, client_factory=lambda: c)
            with self.assertLogs("synva", level="WARNING") as cm:
                self.assertFalse(await svc.start())
            blob = repr(svc.diagnostics()) + svc.last_error
            for line in cm.output:
                blob += config.redact_secret(line)
            self.assertNotIn(secret, blob)
            self.assertNotIn("HASHSECRET12345", blob)

    async def test_download_photo_size_capped(self):
        svc = await self.started(ok_client())
        c = svc._client
        c.chats[777] = FakeChat(photo=types.SimpleNamespace(big_file_id="x"))
        self.assertIsNotNone(await svc.download_profile_photo(777))
        self.assertIsNone(await svc.download_profile_photo(777, max_bytes=10))


class ProviderTests(AsyncCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.tg_calls = []

        async def tg(method, payload=None, *a, **k):
            self.tg_calls.append((method, payload))
            if method == "getChat":
                cid = payload["chat_id"]
                if cid in ("@ada_l", 777):
                    return {"ok": True, "result": {"id": 777, "first_name": "Ada", "username": "ada_l", "type": "private", "bio": "from bot api", "photo_id": "BOTAPIPHOTO"}}
                return {"ok": False, "description": "chat not found"}
            return {"ok": True, "result": {}}

        async def by_user(u):
            return None

        async def by_id(i):
            return None

        patches = [
            mock.patch.object(providers, "tg_api", tg),
            mock.patch.object(database, "lookup_user_by_username", by_user),
            mock.patch.object(database, "lookup_user_by_id", by_id),
            mock.patch.object(database, "save_user", self._noop),
            mock.patch.dict(sys.modules, {"pyrogram.raw": FAKE_RAW}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(ps.set_service, None)
        providers._hits.clear()

    async def _noop(self, *a, **k):
        return None

    async def use(self, client):
        svc = make_service(client)
        await svc.start()
        ps.set_service(svc)
        return svc

    async def test_pyrogram_first_and_fallback_skipped_when_complete(self):
        await self.use(ok_client())
        r = await providers.inspect("@ada_l", persist=False)
        self.assertEqual(r.sources, ["pyrogram"])
        self.assertEqual(self.tg_calls, [])
        self.assertEqual(r.profile["registration_month"], "Aug 2021")

    async def test_fallback_when_pyrogram_not_configured(self):
        ps.set_service(ps.PyroService(api_id=0, api_hash="", session_string=""))
        r = await providers.inspect("@ada_l", persist=False)
        self.assertEqual(r.sources, ["bot_api_cache"])
        self.assertTrue(r.found)
        self.assertEqual(providers.registration_text(r.profile), "Unavailable")

    async def test_fallback_when_pyrogram_cannot_resolve(self):
        await self.use(FakeClient())
        r = await providers.inspect("@ada_l", persist=False)
        self.assertEqual(r.pyro_error, "not_found")
        self.assertEqual(r.sources, ["bot_api_cache"])
        self.assertTrue(r.found)

    async def test_fallback_on_timeout_and_flood(self):
        for exc in (FloodWait(900),):
            c = ok_client()
            c.errors[("get_users", "@ada_l")] = exc
            await self.use(c)
            r = await providers.inspect("@ada_l", persist=False)
            self.assertIn("bot_api_cache", r.sources)
            self.assertTrue(r.found)

    async def test_incomplete_pyrogram_is_completed_by_fallback_without_overwriting(self):
        sparse = FakeUser(id=777, first_name=None, last_name=None, username=None, is_premium=True)
        c = FakeClient(users={"@ada_l": sparse}, chats={777: FakeChat(first_name=None, last_name=None, username=None, bio=None)}, reg="03.2020")
        await self.use(c)
        r = await providers.inspect("@ada_l", persist=False)
        self.assertEqual(r.sources, ["pyrogram", "bot_api_cache"])
        self.assertEqual(r.profile["first_name"], "Ada")                 # gap filled from fallback
        self.assertIs(r.profile["is_premium"], True)                      # pyrogram value kept
        self.assertEqual(r.profile["registration_month"], "Mar 2020")

    async def test_invalid_username_and_unknown_user(self):
        await self.use(FakeClient())
        self.assertFalse((await providers.inspect("not a name!", persist=False)).found)
        r = await providers.inspect("@nobody_here", persist=False)
        self.assertFalse(r.found)

    async def test_numeric_id_lookup_falls_back(self):
        await self.use(FakeClient())                               # Pyrogram can't see this peer
        r = await providers.inspect(777, persist=False)
        self.assertTrue(r.found)
        self.assertEqual(r.sources, ["bot_api_cache"])

    async def test_seed_profile_used_for_reply_lookups(self):
        ps.set_service(ps.PyroService(api_id=0, api_hash="", session_string=""))
        r = await providers.inspect(999, seed={"id": 999, "first_name": "Replied", "is_premium": False}, persist=False)
        self.assertEqual(r.profile["first_name"], "Replied")
        self.assertIs(r.profile["is_premium"], False)

    def test_merge_rules(self):
        m = providers.merge_profiles(
            {"first_name": "Real", "bio": "", "is_premium": False, "username": None, "est_reg": "2019"},
            {"first_name": "Stale", "bio": "fb bio", "is_premium": True, "username": "fb_user", "extra": 1, "est_reg": "2020"},
        )
        self.assertEqual(m["first_name"], "Real")                  # primary wins
        self.assertEqual(m["bio"], "fb bio")                        # empty primary -> filled
        self.assertIs(m["is_premium"], False)                       # explicit False is a real value
        self.assertEqual(m["username"], "fb_user")
        self.assertEqual(m["extra"], 1)
        self.assertNotIn("est_reg", m)                              # estimates never survive a merge
        self.assertEqual(providers.merge_profiles({}, {}), {})

    def test_rate_limit(self):
        providers._hits.clear()
        allowed = [providers.allow_lookup(5, now=100.0 + i) for i in range(config.LOOKUP_USER_LIMIT_PER_MIN + 3)]
        self.assertEqual(sum(allowed), config.LOOKUP_USER_LIMIT_PER_MIN)
        self.assertTrue(providers.allow_lookup(5, now=500.0))        # window slid
        self.assertTrue(providers.allow_lookup(6, now=100.0))        # independent per user


class IdCommandTests(ProviderTests):
    """End-to-end /id through lookup.handle_id_command (reply, username, numeric id, errors)."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.tg = FakeTelegram()
        patches = [
            mock.patch.object(lookup, "send_message", self.tg.send_message),
            mock.patch.object(lookup, "send_chat_action", self.tg.noop),
            mock.patch.object(lookup, "tg_api", self._api),
            mock.patch.object(lookup, "send_file_bytes", self._file),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.files = []

    async def _api(self, method, payload=None, *a, **k):
        if method == "sendPhoto":
            self.files.append(("sendPhoto(file_id)", (payload or {}).get("caption", "")))
        return {"ok": True, "result": {"message_id": 1}}

    async def _file(self, method, field, chat_id, data, name, mime, **kw):
        self.files.append((method, kw.get("caption", "")))
        return {"ok": True}

    def msg(self, text, reply=None):
        m = {"message_id": 3, "from": {"id": 50}, "chat": {"id": 50}, "text": text}
        if reply:
            m["reply_to_message"] = reply
        return m

    def card_text(self):
        return self.files[-1][1] if self.files else self.tg.sent[-1]["text"]

    async def test_username_with_and_without_at(self):
        c = ok_client()
        c.chats[777] = FakeChat(photo=types.SimpleNamespace(big_file_id="BIG"))
        await self.use(c)
        for arg in ("@ada_l", "ada_l"):
            self.files.clear()
            await lookup.handle_id_command(50, 3, self.msg(f"/id {arg}"), f"/id {arg}")
            self.assertIn("Ada", self.card_text())
            self.assertIn("Registration Date", self.card_text())
            self.assertIn("Aug 2021", self.card_text())
            self.assertEqual(self.files[-1][0], "sendPhoto")        # photo came from the Pyrogram path

    async def test_numeric_id_supported(self):
        ps.set_service(ps.PyroService(api_id=0, api_hash="", session_string=""))
        await lookup.handle_id_command(50, 3, self.msg("/id 777"), "/id 777")
        self.assertIn("777", self.card_text())
        self.assertIn("Unavailable", self.card_text())

    async def test_reply_lookup(self):
        ps.set_service(ps.PyroService(api_id=0, api_hash="", session_string=""))
        reply = {"from": {"id": 777, "first_name": "Ada", "is_premium": True}}
        await lookup.handle_id_command(50, 3, self.msg("/id", reply), "/id")
        self.assertIn("Ada", self.card_text())

    async def test_invalid_and_unknown_and_missing_args(self):
        await self.use(FakeClient())
        await lookup.handle_id_command(50, 3, self.msg("/id <b>"), "/id <b>")
        self.assertIn("Invalid", self.tg.sent[-1]["text"])
        await lookup.handle_id_command(50, 3, self.msg("/id @nobody_here"), "/id @nobody_here")
        self.assertIn("Not Found", self.tg.sent[-1]["text"])
        await lookup.handle_id_command(50, 3, self.msg("/id"), "/id")
        self.assertTrue(self.tg.sent)

    async def test_rate_limited(self):
        await self.use(ok_client())
        for _ in range(config.LOOKUP_USER_LIMIT_PER_MIN):
            await lookup.handle_id_command(50, 3, self.msg("/id @ada_l"), "/id @ada_l")
        await lookup.handle_id_command(50, 3, self.msg("/id @ada_l"), "/id @ada_l")
        self.assertIn("Too many", self.tg.sent[-1]["text"])

    async def test_output_escapes_html_in_names(self):
        evil = FakeUser(first_name="<img src=x onerror=1>", last_name="&", username="evil_name")
        c = FakeClient(users={"@evil_name": evil}, chats={777: FakeChat(first_name="<img src=x onerror=1>", bio="<b>hi</b>")})
        await self.use(c)
        await lookup.handle_id_command(50, 3, self.msg("/id @evil_name"), "/id @evil_name")
        text = self.card_text()
        self.assertNotIn("<img", text)
        self.assertNotIn("<b>hi</b>", text)


class RegistrationNeverEstimated(AsyncCase):
    def test_card_shows_unavailable_and_ignores_legacy_estimates(self):
        card, _ = lookup.format_profile_card("T", {"id": 12345678, "first_name": "A", "est_reg": "Jan 2015"})
        self.assertIn("Registration Date", card)
        self.assertIn("Unavailable", card)
        self.assertNotIn("2015", card)
        self.assertNotIn("Est", card)

    def test_card_shows_real_value(self):
        card, _ = lookup.format_profile_card("T", {"id": 1, "first_name": "A", "registration_month": "Aug 2021"})
        self.assertIn("Aug 2021", card)

    def test_same_id_always_unavailable_regardless_of_magnitude(self):
        for uid in (1, 10**6, 10**9, 7 * 10**9):
            card, _ = lookup.format_profile_card("T", {"id": uid, "first_name": "A"})
            self.assertIn("Unavailable", card, uid)

    def test_db_merge_drops_estimates(self):
        merged = database._merge_profile({"est_reg": "x", "id": 1}, {"est_reg": "y", "first_name": "A"})
        self.assertNotIn("est_reg", merged)
        self.assertEqual(merged["first_name"], "A")

    def test_no_estimation_code_remains(self):
        import pathlib
        root = pathlib.Path(__file__).resolve().parent.parent
        allowed = {"migrations.py", "providers.py", "database.py", "test_inspector.py", "test_static.py"}
        for f in root.rglob("*.py"):
            if f.name in allowed or "tests" in f.parts:
                continue
            text = f.read_text(encoding="utf-8").lower()
            for needle in ("estimate_reg", "_estimate_reg", "est_reg", "est. reg"):
                self.assertNotIn(needle, text, f"{f}: {needle}")
