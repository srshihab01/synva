"""Generate TELEGRAM_SESSION_STRING for the Pyrogram inspector. Run this LOCALLY, once.

    pip install kurigram tgcrypto
    API_ID=123456 API_HASH=xxxxxxxx python scripts/make_session.py

You will be asked for the phone number / login code / 2FA password of a DEDICATED secondary
Telegram account. The printed string is equivalent to a full login for that account:
put it only in your host's secret store (TELEGRAM_SESSION_STRING), never in git, chat or logs.
Nothing is written to disk (in_memory session).

NOTE: written against the documented Pyrogram API; it could not be executed in the sandbox
used to prepare this project (no network access), so verify it on your machine.
"""
import asyncio
import os
import sys


async def main() -> int:
    try:
        from pyrogram import Client
    except ImportError:
        print("Install first: pip install kurigram tgcrypto")
        return 2
    api_id, api_hash = os.environ.get("API_ID", ""), os.environ.get("API_HASH", "")
    if not api_id.isdigit() or not api_hash:
        print("Set API_ID and API_HASH (from https://my.telegram.org) in the environment first.")
        return 2
    async with Client("synva_session_gen", api_id=int(api_id), api_hash=api_hash, in_memory=True) as app:
        me = await app.get_me()
        print(f"\nLogged in as account id {me.id}. Session string (keep SECRET):\n")
        print(await app.export_session_string())
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
