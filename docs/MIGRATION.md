# Database migration

Schema versions (stored at `schema/meta`):

| v | Change |
|---|---|
| 1 | Baseline (legacy layout) |
| 2 | Girlfriend/Boyfriend threads move out of `ai_chats` into `companion_history/{uid}/{mode}`; a `companion_lock/{uid}` is created for users who had a companion thread |
| 3 | Stored registration-date estimates (`est_reg`) are deleted from `saved_profiles` |

## What happens on boot
`MIGRATE_ON_START=true` (default) runs `core.migrations.run_migrations()` once, guarded by a lease so two deploys
cannot migrate simultaneously. With `BACKUP_BEFORE_MIGRATE=true` it first snapshots `ai_chats, ai_prefs, ai_limits,
saved_profiles, bot_users, usernames, stats, vault` to `backups/<id>/` and verifies the copy.

Safety properties (covered by `tests/test_migrations.py`):
* Nothing is reset. Users, settings, histories, admin config, vault records are preserved.
* A romantic thread is removed from `ai_chats` **only after** the companion copy was written and read back.
* Re-running is a no-op; a crash mid-way never advances the version, and the next boot resumes without duplicating messages.
* Romantic data found outside a private chat (`chat_id != user_id`) is left untouched.
* A storage outage aborts the migration (no partial guess).
* Legacy-safe at runtime too: until migration succeeds, assistant "clear" and "save" preserve any legacy romantic thread.

## Behaviour changes to be aware of
1. **Proactive messages are now opt-in.** The old loop was on by default (`ai_prefs.proactive_opt_out`). After the
   upgrade nobody receives unsolicited messages until they enable it. Old `ai_followups/*` records are no longer used
   (left in place; delete manually when you are happy).
2. Quiet hours were fixed 1-7 AM UTC+6; now configurable per user, default 12-7 AM in the user's timezone.
3. Vault passwords: existing SHA-256 hashes still verify; new/changed passwords use salted PBKDF2.
4. Webhook/admin now **fail closed** when their secret/ID is not configured.

## Operator tools
```bash
python scripts/db_tools.py status
python scripts/db_tools.py backup before-upgrade
python scripts/db_tools.py list
python scripts/db_tools.py restore <backup_id> [node ...]   # overwrites live nodes, snapshots first, asks to confirm
```
Rollback: restore `ai_chats` (and any other node) from the pre-migration backup, then set `schema/meta.version` back to 1.
Old code ignores the new `companion_*` / `schema` / `backups` nodes, so they are harmless if you roll back the code.

## Not done / caveat
The migration and restore were tested against an in-memory Firebase emulation that mimics ETag compare-and-set.
They have **not** been run against a real Firebase database. Take a manual export from the Firebase console before
the first production boot anyway.
