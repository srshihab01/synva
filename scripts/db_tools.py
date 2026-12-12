"""Operator CLI for database migration / backup / restore.

    python scripts/db_tools.py status
    python scripts/db_tools.py migrate
    python scripts/db_tools.py backup [label]
    python scripts/db_tools.py list
    python scripts/db_tools.py restore <backup_id> [node ...]     # asks for confirmation

Reads the same environment as the bot (FIREBASE_DB_URL + credentials). Restore OVERWRITES the
live nodes with the snapshot, so it requires typing the backup id again to confirm.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from core import config, database, migrations, repository as repo  # noqa: E402
from core.telegram_api import close_session, init_session  # noqa: E402


async def run(argv: list[str]) -> int:
    if not database.is_db_enabled():
        print("Firebase is not configured (FIREBASE_DB_URL / credentials). Nothing to do.")
        return 2
    cmd = argv[0] if argv else "status"
    await init_session()
    try:
        if cmd == "status":
            meta = await repo.load_schema_meta()
            print(json.dumps({"schema_version": meta.get("version"), "target": config.SCHEMA_VERSION, "backups": len(await migrations.list_backups())}, indent=2))
        elif cmd == "migrate":
            print(json.dumps(await migrations.run_migrations(), indent=2, default=str))
        elif cmd == "backup":
            print(json.dumps(await migrations.create_backup(label=argv[1] if len(argv) > 1 else "cli"), indent=2))
        elif cmd == "list":
            for b in await migrations.list_backups():
                print(b["id"], b.get("label", ""), b.get("nodes", {}))
        elif cmd == "restore" and len(argv) > 1:
            bid, nodes = argv[1], tuple(argv[2:]) or None
            if input(f"This OVERWRITES live data from backup {bid}. Type the backup id to confirm: ").strip() != bid:
                print("Aborted.")
                return 1
            await migrations.create_backup(label=f"pre-restore-{bid}")   # always snapshot first
            print("restored:", await migrations.restore_backup(bid, nodes))
        else:
            print(__doc__)
            return 2
        return 0
    finally:
        await close_session()


if __name__ == "__main__":
    sys.exit(asyncio.run(run(sys.argv[1:])))
