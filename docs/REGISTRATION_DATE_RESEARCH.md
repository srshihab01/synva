# Registration date: research and decision

## Decision
* All **estimation** of registration dates is removed (`estimate_reg_date`, `_estimate_reg_date`, `est_reg`,
  "Est. Reg", every output in `/id`, `/info`, `/my`, profile cards, shared-user inspection, media inspection and the
  AI identity context). A migration also deletes previously stored `est_reg` values from `saved_profiles`.
* The UI shows **`Registration Date: Unavailable`** unless Telegram itself supplies a value.
* A user id does **not** encode a creation date. Any id-to-date table is a guess and is never used.

## What the official protocol offers
| Source | Contains a registration date? |
|---|---|
| Bot API (`getChat`, `User`, `ChatFullInfo`) | No |
| MTProto `User` / `UserFull` (`users.getFullUser`) fields (name, username, about, photo, premium, dc, ...) | No |
| MTProto `messages.getPeerSettings` / `UserFull.settings` (**`PeerSettings`**) | **Maybe: `registration_month`** |

### `PeerSettings.registration_month`
To the best of my knowledge `PeerSettings` gained optional fields `registration_month` (string),
`phone_country`, `name_change_date`, `photo_change_date` in recent TL layers. They back the hint that official
Telegram apps show about an unknown sender ("registered: month year"). Properties that matter:

1. **Month + year only**, never a day.
2. **Only populated when Telegram decides to show that hint** (typically a non-contact the account has not talked
   to). For contacts or established chats the field is absent. So "Unavailable" is a normal, expected outcome.
3. **Needs a TL layer that has the field.** Original Pyrogram 2.0.106 (old layer) does not. `requirements.txt`
   therefore ships `kurigram` (maintained fork, same `pyrogram` import). The code reads it with `getattr`, so an
   older layer simply yields "Unavailable" instead of an error.
4. Pyrogram's high-level `get_users` / `get_chat` do not expose it, so the service calls the raw
   `users.getFullUser` and reads `full_user.settings.registration_month`.
5. The string format is not documented in the sources I could consult. The parser accepts `MM.YYYY` / `MM/YYYY` /
   `MM-YYYY` with a sane year range and rejects anything else. **If Telegram uses a different format you will see
   "Unavailable" rather than a wrong value.**

## Honesty note: what I could and could not verify
This project was prepared in a sandbox with **no network access** and without Pyrogram installed. I therefore could
**not** confirm against the live API or the installed schema that the field exists in your Kurigram version, nor its
exact string format. The implementation is safe either way (never guesses). To verify on your machine:

```bash
python - <<'PY'
from pyrogram.raw.types import PeerSettings
print("registration_month" in PeerSettings.__slots__)   # True => your layer supports it
PY
```
Then run `/id @someone_you_have_not_contacted` with a configured session and see whether a month appears.

## Other limits worth knowing
* Pyrogram resolves **usernames** freely, but a **numeric id** only if the session account has already "seen" that
  peer (access hash). Unknown ids fall back to the Bot-API/cache provider, which may also fail; the bot then reports
  "Not Found" rather than inventing data.
* Phone numbers and last-seen/online status are intentionally **not** shown even when visible to the account.
