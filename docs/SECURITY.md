# Security notes

## Implemented
| Area | Measure |
|---|---|
| Secrets | Env-only config. `redact_secret` scrubs BOT_TOKEN, WEBHOOK_SECRET, Firebase secret/service-account (incl. private key), API keys, YT cookies, `API_HASH`, `TELEGRAM_SESSION_STRING`, bearer/`auth=`/`access_token=` values and any opaque 200+ char token. A logging filter applies it to every record, args and tracebacks. |
| Pyrogram session | Env only, `in_memory=True` (no file), never logged/returned; admin status shows state only; errors are redacted. `.gitignore` excludes `.env`/`*.session`. |
| Admin | `require_admin` **fails closed** if `ADMIN_ID` is empty (opt-in `ALLOW_OPEN_ADMIN`). Admin callbacks (`adm_*`) re-check authorization on every press. |
| Webhook | Secret required; constant-time compare; fails closed. |
| Ownership / isolation | Every callback acts on the **presser's** id taken from Telegram, never from `callback_data`; sessions are keyed per `(chat,user)`. DB paths are built only from validated integer ids (`storage.uid_segment`, `join_path` rejects `. $ # [ ] /`). Companion data is namespaced per user and per mode. |
| Atomicity | Companion lock and scheduler claims use Firebase ETag compare-and-set, safe across processes. |
| Destructive actions | Companion deletion: separate menu, 2-step, single-use random token, 2-minute expiry, bound to user+mode+kind. |
| Rate limits | Existing global limiter + per-user lookup limiter (default 6/min) + FailureThrottle for vault passwords (bot and web, per IP/user). |
| Input validation | Username/ID regex and range, timezone via zoneinfo allow-list pattern, HH:MM parsing, interval/cap clamps, callback values validated against allow-lists. |
| Prompt injection | Existing hidden-tag stripping on user input; memory facts rejected if they look like instructions, links, markup or secrets, and re-injected only as "passive data"; the history store accepts only `user`/`assistant` roles. |
| Output | HTML-escaped names/bios in cards; AI output sanitized. |
| Vault | Salted PBKDF2-SHA256 (legacy hashes still verify); unlock throttling. |
| Reliability | Strict DB reads (an outage can no longer be mistaken for "empty" and overwrite data); tracked background tasks. |
| Transparency | Companion prompt forbids claiming to be human; banner and TTS captions say AI. |

## Known limits (be realistic)
* No independent penetration test. Tests are unit/integration with mocks.
* A user-session account is a powerful credential; Telegram may restrict automated user accounts.
* The Pyrogram provider can reveal anything the session account can see about a target (name, username, bio, premium,
  flags). Phone/last-seen are suppressed in code, but you are responsible for lawful use and Telegram's ToS.
* Emergency detection is a short multilingual keyword screen, not a classifier. It only disables sleep nudges and
  switches the model to a careful tone; it is not a substitute for crisis services.
* `is_safe_public_url` (pre-existing) does blocking DNS resolution; unchanged.
* The stream/vault token HMAC key is derived from `BOT_TOKEN`/`WEBHOOK_SECRET`; rotating them invalidates links.
* Callback ownership relies on per-user session keys, not a per-message owner registry. A different user pressing a
  button in a shared chat acts on their own (empty) state and gets an "expired" answer.
