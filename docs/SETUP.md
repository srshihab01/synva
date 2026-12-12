# Setup

## 1. Install & run
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # fill in values; NEVER commit .env
python main.py
```
Required: `BOT_TOKEN`. Recommended: `FIREBASE_DB_URL` + one credential (service-account JSON or DB secret), `ADMIN_ID`,
at least one AI key. Without Firebase the bot still runs but companion data lives in process memory (lost on restart).

**Admin is locked by default**: with `ADMIN_ID` empty, `/admin`, `/broadcast`, `/testapi` are refused. Only set
`ALLOW_OPEN_ADMIN=true` on a private dev machine.

## 2. Companion features
* `/girlfriend`, `/boyfriend`: private chat only; one companion at a time (database lock).
* `/assistant` or `/release`: release the lock (history is kept). `/companion`: hub/settings/delete menu.
* Proactive messages are **opt-in** (⚙️ Companion Settings → 🔔 Proactive, or `/checkin on`).
* Typed options: `/companion tz Asia/Dhaka`, `/companion quiet 00:00-07:00`, `/companion morning 07:30`,
  `/companion interval 180`, `/companion name Luna`.
* Defaults: quiet hours 12:00 AM-7:00 AM, sleep reminder at the start of quiet hours, morning greeting at 7:00 AM,
  max 3 check-ins/day, pause after 3 unanswered messages, default timezone `DEFAULT_TIMEZONE`.
* Messages are best-effort chat messages. The bot cannot make anyone sleep or wake up and does not claim to.

## 3. Pyrogram user session (Pyrogram-first `/id`)
Optional. Without it `/id` uses the original Bot-API + cache system.

1. Create a **dedicated secondary Telegram account** (not your main one). Automating a user account can violate
   Telegram's Terms of Service and can get the account limited or banned; that risk is yours.
2. Get `API_ID` / `API_HASH` at <https://my.telegram.org> -> API development tools.
3. Generate the session **on your own computer**:
   ```bash
   pip install kurigram tgcrypto
   API_ID=123456 API_HASH=xxxxxxxx python scripts/make_session.py
   ```
   (the script was written against the documented API but could not be executed where this project was prepared.)
4. Put the three values in your host's **secret store** as `API_ID`, `API_HASH`, `TELEGRAM_SESSION_STRING`.
5. Keep it secret: the string is a full login. If it leaks, revoke it in Telegram -> Settings -> Devices and generate a new one.
6. The client runs `in_memory=True`: nothing is written to disk. The bot validates the session at boot
   (the admin panel shows only `ready/failed/cooldown`, never the credentials).

Unregistered/invalid sessions never crash the bot: the provider disables itself and `/id` uses the fallback.

## 4. Verify after deploy
* `/admin` -> 🩺 System Status: schema version, Pyrogram state, scheduler running, TTS voice counts.
* `python scripts/db_tools.py status`
* Run the tests: `python -m unittest discover -s tests -t .` (see docs/TESTING_REPORT.md).
