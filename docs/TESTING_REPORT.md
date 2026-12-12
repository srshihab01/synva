# Testing report

Command: `python -m unittest discover -s tests -t .` (stdlib only; also runnable under pytest).
Result of the final run: **239 tests, 0 failures, 0 errors** (~3.4 s).

| Suite | Tests | Covers |
|---|---:|---|
| test_mode_lock | 13 | default Assistant, exclusivity (GF blocks BF and vice-versa), new chat blocked, resume, restart persistence, release keeps history, 40-way race, cross-process CAS race, fail-closed on outage |
| test_schedule_logic | 27 | midnight reminder + grace window, morning window/recovery, wrap-around quiet hours, user timezones, DST, duplicate keys, caps/gaps, disabled/blocked, settings validation |
| test_engine | 22 | engine tick end-to-end: single send, restart/two-instance duplicate prevention, 403 auto-disable, rollback vs keep-claim on failure, unanswered pause, history kind, non-repetition, AI-failure fallback, sleep-nudge limits, emergency exception, memory sanitisation |
| test_migrations | 9 | legacy split, est_reg purge, exact backup, restore round-trip, idempotence, crash/resume, outage abort, lease, empty DB |
| test_ai_modes | 25 | real `chat.py` handlers: defaults, exclusivity via commands, restart, release; deletion separation (assistant clear keeps companion + legacy), outage-on-load no wipe; companion delete menu confirmation/replay/expiry/cross-user |
| test_inspector | 52 | Pyrogram username/ID/reply, fallback on every failure type, FloodWait short/long, retry & timeout, session invalid, concurrency + dedupe, merge rules, no credential leakage, photo cap, HTML escaping, rate limit, registration never estimated |
| test_tts | 29 | catalog integrity/honest counts, 8 styles, chunking, provider fallback chain, long text, truncation, translation path, picker BFS over every button, filters, pagination, expired sessions |
| test_security | 26 | redaction (session/hash/token/private key/URL creds), log filter, admin/webhook fail-closed, admin callbacks, vault hashing (+legacy), throttling, DB path/ownership validation, injection, callback allow-lists |
| test_navigation | 18 | AST audit of every button style (Back=primary, Cancel/Exit/Close=danger), dead-button check (mutation-verified), companion menu walk, Back chains for Image Studio / PDF / companion |
| test_router | 6 | real `process_update`: commands, callbacks, admin denial, expired callbacks (asserts no error logs) |
| test_static | 12 | compile all, import all, no import cycles (mutation-verified), requirements coverage, `.env.example` completeness + loadable, no committed secrets, in-memory session, no bare `create_task` |

Other checks: `python -m compileall` clean; `scripts/lint.py` (offline unused-import/undefined-name check):
0 undefined names, 0 unused imports in source (2 intentional side-effect imports in tests).

## Two checks were mutation-tested
The dead-button check was first **vacuous** (namespace prefixes matched everything). It was tightened and verified by
injecting a dead button (detected) and a fake import cycle (detected), then reverting.

## What these tests are NOT
* **No live Telegram, Firebase, Pyrogram, edge-tts, gTTS, Gemini/Groq or yt-dlp calls were made.** The sandbox has no
  network. Tests use fakes: an in-memory Firebase emulation with ETag compare-and-set, a fake Pyrogram client, a fake
  edge-tts, and a fake Telegram transport.
* These third-party packages were not installed, so `tests/_stubs.py` installs inert stand-ins **only when the real
  package fails to import**: aiohttp, edge_tts, fpdf, google-auth, gtts, pyrogram, qrcode, uharfbuzz, yt_dlp. On a
  machine with real requirements installed the real libraries are used where importable (mocks still replace network).
* **Voice IDs were not checked against the live provider list.** The bot checks at startup (`TTS_VALIDATE_ON_START`)
  and prunes unknown IDs; the result shows under `/admin` -> System Status.
* **Not covered by tests:** audio quality, "especially natural" voice claim, AI answer quality (tone, Bangla/Banglish
  fluency), real notification delivery, downloader/GIF/Audio Studio/tools internals, PDF/Image rendering output,
  real Firebase behaviour (ETag semantics are emulated), Telegram's rendering of button colours.
* The in-memory backend initially mis-modelled Firebase (flat keys); it was rewritten as a true tree with content-hash
  ETags after two migration tests exposed it. Residual emulation differences are possible.

## Recommended before production
1. Install requirements and re-run the suite (no stubs needed for installed packages).
2. Run once against a **staging Firebase** and check `/admin` -> System Status.
3. Manually test: `/girlfriend` in two chats, the midnight reminder (set quiet start to a minute from now with
   `/companion quiet HH:MM-07:00`), `/id @username` with a real session, one TTS voice per language.
