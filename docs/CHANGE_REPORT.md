# Change report - SYNVA professional upgrade

## 1. Files inspected
**35** files in the original archive (12,708 Python lines).
Be aware of the real depth of the audit (the brief asked for every line of every file):

| Depth | Files | Lines |
|---|---|---:|
| Read in full, line by line | core/config, database, mode_manager, telegram_api; web/server; security/crypto, guard, sanitizer; router/dispatcher; features/ai/chat, voice, limit; features/inspector/lookup; features/admin/panel | ~6,158 (48%) |
| Read in the parts that were changed + every button/callback/menu listing | ai/translator, media/image_studio, media/pdf_maker, vault/manager, vault/web_views | ~3,500 |
| Structure-level only (function/button/callback inventory via grep) + compile/import/AST checks | media/downloader (1,987), media/audio_studio, ai/gif, media/tools | ~3,000 |

So bugs in the unread regions (downloader internals, GIF, Audio Studio, tools) may remain. Their behaviour was not
changed except: 3 untracked tasks in the downloader now use the tracked `spawn()` helper.

## 2-5. Counts
| | |
|---|---:|
| Files modified | **17** |
| Files added | **48** (22 code modules, 14 test files, 7 docs incl. README, 3 scripts, `.env.example`, `.gitignore`) |
| Files removed | **0** (functions removed: registration estimator, old follow-up loop) |
| Lines | ~12.7k original -> ~16.5k source + ~2.7k tests |

Modified: core/config, database, telegram_api; features/admin/panel; ai/chat, ai/voice; inspector/lookup;
media/downloader, image_studio, pdf_maker; vault/manager, web_views; router/dispatcher; security/crypto, guard;
web/server; requirements.txt.

## 6. Existing features preserved
All commands and callbacks remain registered (static dead-button + router tests). Assistant mode and its 3 saved
threads, AI providers/quota, image generation, GIF, translator, PDF Maker/Pro, Image Studio, Audio Studio, video
downloader, media tools, Secure Vault (old password hashes still verify), admin broadcast/testapi, Firebase layer
(`fb_request` keeps its contract), verification, web server. Legacy `/id` Bot-API+cache path is the fallback.
Not exercised live (see TESTING_REPORT): downloader, GIF, Audio Studio, tools.

## 7. New features
* **Exclusive companion mode lock** (Firebase ETag CAS; survives restarts; fail-closed; resume/release).
* **Separate storage + deletion**: assistant threads vs `companion_history/{uid}/{mode}`; 2-step single-use deletion
  menu; assistant "clear" cannot touch companions (also protects un-migrated legacy data).
* **Companions**: distinct Girlfriend/Boyfriend personas, per-mode settings/history/memory, rolling summary,
  Bengali/Banglish/English detection, non-repetition, AI-transparency rules, tone/name settings.
* **Persistent scheduler**: sleep reminder (default 12 AM), quiet hours (default 12-7 AM), dedicated morning greeting
  (configurable time), daytime check-ins; per-user timezone; CAS claim-then-send duplicate prevention; restart recovery
  windows; unanswered-streak pause; auto-disable when the user blocks the bot; chat-time sleep nudges (capped) with an
  emergency exception.
* **Pyrogram-first inspector** with lifecycle, session validation, FloodWait/timeout/retry limits, concurrency
  protection, per-user rate limit, careful merge with the original provider, numeric-ID support.
* **Registration date**: estimation removed everywhere; real value only from Telegram's `registration_month`
  (if the library layer and Telegram provide it); otherwise "Unavailable". Stored estimates are purged.
* **Button design system** (`core/ui.py`) + Back buttons added to Image Studio, PDF flows, TTS, companion and admin menus.
* **TTS**: catalog-driven genuine voice IDs, 8 delivery styles, gender filter, pagination, long-text chunking,
  voice -> same-language alternates -> gTTS fallback, AI-generated disclosure, startup validation against the provider.
* **Admin panel menu** with system status and manual backups.
* **Schema versioning, backup, restore, `scripts/db_tools.py`**, structured/redacting logging, tracked tasks.

## 8. Bugs fixed
1. `require_admin` allowed everyone when `ADMIN_ID` was empty (open `/broadcast`). Now fails closed.
2. Webhook secret check returned True when no secret was set. Now fails closed.
3. A Firebase outage was indistinguishable from an empty node, so the next save could overwrite a user's chats. Strict reads added.
4. "Clear chat memory" deleted the shared node that also held Girlfriend/Boyfriend history.
5. Companion exclusivity was an in-memory/per-chat check, not atomic or restart-safe.
6. `/id 123456789` (numeric) was turned into `@123456789` and failed.
7. Registration dates were guessed from the user id and shown as fact.
8. Fire-and-forget tasks without references (could be garbage-collected mid-flight).
9. TTS: pitch ignored (`+0Hz` hard-coded), text cut at 1400 chars, Bangla "8 voices" were 4 real voices with altered speed, header said 20 languages (there are 19), 20 s mastering timeout too short for long audio.
10. Vault passwords: single-round SHA-256 (salted only with the vault id) and no brute-force limit (bot and web).
11. Button style inconsistencies (Back styled red, Cancel styled blue, in the AI panel and 3 vault buttons).
12. Blank numeric env values (`PORT=`) crashed config parsing.
13. Redaction gaps (`access_token=` outside a query string, session strings, service-account pieces).
14. Quiet hours hard-coded to UTC+6 and one-hour offsets; proactive messages were on by default.

## 9-10. Tests
239 run, **239 passed, 0 failed** (details and limits in TESTING_REPORT.md). All against mocks/emulation.

## 11. Features needing external credentials
Bot (`BOT_TOKEN`); Firebase (`FIREBASE_DB_URL` + service account or secret); Pyrogram inspector (`API_ID`,
`API_HASH`, `TELEGRAM_SESSION_STRING`); AI chat (Gemini/Groq/backup key); YouTube search (`YT_API_KEY`, cookies
optional); admin features (`ADMIN_ID`). TTS needs no key (edge-tts/gTTS need internet).

## 12. Not implemented / limits, with exact reasons
1. **Live verification of anything.** The build sandbox had no network access and Pyrogram/aiohttp/edge-tts etc. were
   not installable, so nothing was run against Telegram, Firebase, Pyrogram or TTS providers.
2. **Real registration month is implemented but unverified.** It relies on a recent TL field
   (`PeerSettings.registration_month`) that I believe exists but could not confirm; Telegram only returns it for some
   peers; format parsing is conservative. Expect "Unavailable" often. See REGISTRATION_DATE_RESEARCH.md.
3. **Pyrogram numeric-ID lookups** only work for peers the session account has already seen; otherwise the original
   provider is used.
4. **"8 voices (4F+4M)" exist only for English (12), Arabic, Spanish, French, German.** Bangla has 4 provider voices
   (2F/2M); Hindi, Japanese, Korean, Russian, Turkish, Indonesian, Thai, Vietnamese, Persian, Malay have 2; Urdu 4;
   Portuguese 5; Italian 3. The 8 "styles" are rate/pitch/volume presets, not extra speakers, and are labelled so.
5. **"Especially natural" voice**: `en-US-AvaMultilingualNeural` is flagged ⭐ because it belongs to the provider's
   newer multilingual neural family. I did not audition it, so this is a recommendation, not a measurement.
6. **Telegram button colours**: only the three Bot API `style` values exist (primary/success/danger), which is what
   the project already used. Rendering was not visually verified.
7. **Safe file uploads and download-URL handling were not re-audited** beyond the existing size/URL checks; the
   downloader, GIF, Audio Studio and tools internals were not read line by line.
8. **Callback ownership** is per-user-session isolation, not a per-message owner registry (documented in SECURITY.md).
9. Behaviour change: proactive messages are now **opt-in**; legacy `ai_followups` data is ignored.
10. Pyrogram dependency is `kurigram` (fork with the same import name), not the unmaintained original; `make_session.py`
    could not be executed here.
