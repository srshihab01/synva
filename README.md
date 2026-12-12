# SYNVA - Telegram AI Assistant (professional upgrade)

Everything from the original project is kept. This release adds an exclusive, database-locked companion system
(Girlfriend/Boyfriend with separate personalities, memory, history and settings), a persistent scheduler (sleep
reminder, morning greeting, check-ins), a Pyrogram-first user inspector with the original lookup as fallback, a
catalog-driven TTS studio, a unified three-style button system with Back navigation, migrations/backup and
hardening. Registration dates are **never estimated**.

* Setup: `docs/SETUP.md` · Migration: `docs/MIGRATION.md` · Security: `docs/SECURITY.md`
* Tests: `docs/TESTING_REPORT.md` · Registration research: `docs/REGISTRATION_DATE_RESEARCH.md`
* Change report: `docs/CHANGE_REPORT.md` · Config reference: `.env.example`

## Layout (new parts)
```
core/       config, database, storage (backends+CAS), repository (paths), mode_lock, migrations, ui (buttons), tasks, logging_setup
features/companion/   settings, schedule_logic (pure), engine, morning, sleep_guard, personas, memory, history, content, ui
features/inspector/   pyro_service (MTProto), providers (Pyrogram-first + fallback), lookup (commands/cards)
features/ai/          chat, voice (+ voice_catalog), translator, ...
scripts/    db_tools.py, make_session.py, lint.py        tests/  239 tests
```
