import asyncio
import html
import re
import secrets
import time

from core import config, database
from core.telegram_api import (
    answer_callback_query,
    delete_message,
    edit_message_text,
    handle_media_payload,
    send_message,
    tg_api,
)
from security.crypto import hash_vault_password, verify_vault_password
from security.guard import is_vault_owner
from security.throttle import vault_throttle

vault_cache: dict[str, dict] = {}
vault_locks: dict[str, asyncio.Lock] = {}
pending_inputs: dict[int, dict] = {}
pending_pw_unlock: dict[int, dict] = {}
_rev_pending: dict[str, tuple[str, float]] = {}


def get_lock(vault_id: str) -> asyncio.Lock:
    if len(vault_locks) > 2000:
        unlocked = [k for k, v in vault_locks.items() if not v.locked()]
        for k in unlocked[:1000]:
            vault_locks.pop(k, None)
    if vault_id not in vault_locks:
        vault_locks[vault_id] = asyncio.Lock()
    return vault_locks[vault_id]


def parse_duration(raw: str) -> int:
    text = (raw or "").strip().lower()
    m = re.match(r"^(\d+)\s*([smhdw]?)$", text)
    if not m:
        return 0
    val = int(m.group(1))
    unit = m.group(2) or "m"
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[unit]
    secs = val * mult
    if secs < 10:
        return 0
    return min(secs, 365 * 86400)


def format_remaining(expires_at: int) -> str:
    if not expires_at:
        return "♾️ Permanent"
    rem = int(expires_at) - int(time.time())
    if rem <= 0:
        return "⌛ Expired (Purged)"
    days, r = divmod(rem, 86400)
    hours, r = divmod(r, 3600)
    mins, secs = divmod(r, 60)
    if days > 0:
        return f"{days}d {hours}h left"
    if hours > 0:
        return f"{hours}h {mins}m left"
    if mins > 0:
        return f"{mins}m {secs}s left"
    return f"{secs}s left"


def _normalize_rule(rule: dict) -> dict:
    vu = rule.get("viewed_users")
    if not isinstance(vu, dict):
        rule["viewed_users"] = {}
    rule["owner_id"] = int(rule.get("owner_id") or 0)
    rule["expires_at"] = int(rule.get("expires_at") or 0)
    rule["max_views"] = int(rule.get("max_views") or 0)
    rule["view_count"] = int(rule.get("view_count") or 0)
    rule["allowed_user_id"] = int(rule.get("allowed_user_id") or 0)
    rule["revoked"] = bool(rule.get("revoked", False))
    rule["access_mode"] = rule.get("access_mode") or "public"
    rule["password_hash"] = rule.get("password_hash") or ""
    rule["allowed_username"] = rule.get("allowed_username") or ""
    return rule


async def purge_vault_completely(vault_id: str, rule: dict | None = None) -> None:
    r = rule or vault_cache.get(vault_id) or {}
    vid = r.get("vault_id") or vault_id
    b_key = r.get("browser_key")
    s_key = r.get("share_key")
    keys_to_del = {k for k in (vid, b_key, s_key) if k}
    for k in keys_to_del:
        config.media_store.pop(k, None)
        if database.is_db_enabled():
            await database.fb_request("DELETE", f"media/{database.fb_key(k)}")
    vault_cache.pop(vid, None)
    vault_locks.pop(vid, None)
    if database.is_db_enabled():
        await database.fb_request("DELETE", f"vault/{database.fb_key(vid)}")


async def register_media_vault(vault_id: str, browser_key: str, share_key: str, owner_id: int, file_type: str):
    rule = _normalize_rule(
        {
            "vault_id": vault_id,
            "browser_key": browser_key,
            "share_key": share_key,
            "owner_id": owner_id or 0,
            "file_type": file_type or "file",
            "password_hash": "",
            "expires_at": 0,
            "max_views": 0,
            "view_count": 0,
            "viewed_users": {},
            "access_mode": "public",
            "allowed_user_id": 0,
            "allowed_username": "",
            "revoked": False,
            "created_at": int(time.time()),
        }
    )
    if len(vault_cache) > 2000:
        for k in list(vault_cache.keys())[:1000]:
            vault_cache.pop(k, None)
    vault_cache[vault_id] = rule
    if database.is_db_enabled():
        await database.fb_request("PUT", f"vault/{database.fb_key(vault_id)}", rule)
    return rule


async def get_vault(vault_id: str, media_data: dict = None) -> dict | None:
    if not vault_id:
        return None
    rule = None
    if vault_id in vault_cache:
        rule = _normalize_rule(vault_cache[vault_id])
    elif database.is_db_enabled():
        fetched = await database.fb_request("GET", f"vault/{database.fb_key(vault_id)}")
        if isinstance(fetched, dict):
            rule = _normalize_rule(fetched)
            vault_cache[vault_id] = rule
    if not rule and media_data:
        owner_id = (media_data.get("user") or {}).get("id") or 0
        b_key = media_data.get("browserKey") or (vault_id if vault_id.startswith("sr-") else "")
        s_key = media_data.get("shareKey") or (vault_id if (vault_id.startswith("srmeta_") or vault_id.startswith("synva_")) else vault_id)
        rule = await register_media_vault(vault_id, b_key, s_key, owner_id, media_data.get("fileType", "file"))

    if rule and rule["expires_at"] > 0 and time.time() > rule["expires_at"]:
        await purge_vault_completely(vault_id, rule)
        return None
    return rule


async def save_vault(rule: dict):
    _normalize_rule(rule)
    vid = rule["vault_id"]
    if rule["expires_at"] > 0 and time.time() > rule["expires_at"]:
        await purge_vault_completely(vid, rule)
        return
    vault_cache[vid] = rule
    if database.is_db_enabled():
        await database.fb_request("PUT", f"vault/{database.fb_key(vid)}", rule)


async def revoke_vault(rule: dict):
    await purge_vault_completely(rule["vault_id"], rule)


async def resolve_media_and_vault(key: str):
    if not key:
        return None, None
    media_data = await database.get_media(key)
    vault_id = (media_data.get("vaultId") if media_data else None) or key
    rule = await get_vault(vault_id, media_data)
    if not media_data and rule:
        for alt in (rule.get("share_key"), rule.get("browser_key")):
            if alt and alt != key:
                media_data = await database.get_media(alt)
                if media_data:
                    break
    if rule and rule["expires_at"] > 0 and time.time() > rule["expires_at"]:
        await purge_vault_completely(rule["vault_id"], rule)
        return None, None
    return media_data, rule


async def is_media_restricted(key: str, media_item: dict = None) -> bool:
    vault_id = (media_item.get("vaultId") if media_item else None) or key
    rule = await get_vault(vault_id, media_item)
    if not rule or rule.get("revoked"):
        return True
    if rule["password_hash"]:
        return True
    if rule["expires_at"] > 0:
        return True
    if rule["max_views"] > 0:
        return True
    if rule["access_mode"] != "public":
        return True
    return False


def _panel_text(rule: dict, host_url: str = "") -> str:
    ftype = str(rule.get("file_type") or "file").title()
    has_password = bool(rule["password_hash"])
    pw_status = "🔒 Protected" if has_password else "🔓 None"
    exp_status = format_remaining(rule["expires_at"])
    view_status = f"{rule['view_count']} / {rule['max_views']}" if rule["max_views"] > 0 else f"{rule['view_count']} / ♾️"

    mode = rule["access_mode"]
    if mode == "only_me":
        acc_status = "👤 Only Creator"
    elif mode == "specific":
        lbl = f"@{rule['allowed_username']}" if rule["allowed_username"] else str(rule["allowed_user_id"])
        acc_status = f"🎯 Specific ({lbl})"
    else:
        acc_status = "🌍 Universal (All Browsers)"

    if rule["revoked"]:
        status_str = "🔴 Destroyed"
    elif rule["expires_at"] > 0 and time.time() > rule["expires_at"]:
        status_str = "🟡 Expired (Purged)"
    elif rule["max_views"] > 0 and rule["view_count"] >= rule["max_views"]:
        status_str = "🟡 View Limit Reached"
    else:
        status_str = "🟢 Active"

    b_key = rule.get("browser_key")
    s_key = rule.get("share_key")
    bot_u = config.bot_state.get("username") or ""
    lines = []
    if host_url and b_key:
        lines.append(f"🌐 <b>Web Link:</b> <code>{html.escape(host_url)}/sr/{html.escape(b_key)}</code>")
    if not has_password and bot_u and s_key:
        lines.append(f"🤖 <b>Bot Link:</b> <code>https://t.me/{html.escape(bot_u)}?start={html.escape(s_key)}</code>")

    links_block = ("\n<blockquote>" + "\n".join(lines) + "</blockquote>") if lines else ""
    pw_note = "\n<blockquote>🛡️ <i>Password is active: Telegram Chat Link is hidden. Accessible via secure Web Link only.</i></blockquote>" if has_password else ""

    return (
        f"<blockquote>🔐 <b>{config.BOT_NAME} • Secure Vault</b></blockquote>\n"
        f"<blockquote>┌─ 📁 Media: <code>{html.escape(ftype)}</code>\n"
        f"├─ 🔑 Password: <code>{pw_status}</code>\n"
        f"├─ ⏳ Expiry: <code>{html.escape(exp_status)}</code>\n"
        f"├─ 👁️ Views: <code>{view_status}</code>\n"
        f"├─ 🛡️ Access: <code>{html.escape(acc_status)}</code>\n"
        f"└─ 📡 Status: <code>{status_str}</code></blockquote>"
        f"{links_block}{pw_note}"
    )


def _panel_markup(rule: dict, host_url: str = "") -> dict:
    vid = rule["vault_id"]
    b_key = rule.get("browser_key") or vid
    preview_url = f"{host_url.rstrip('/')}/sr/{b_key}" if host_url else ""

    if rule["password_hash"]:
        pw_row = [
            {"text": "🔑 Change Pass", "callback_data": f"vault_pw_ask:{vid}", "style": "primary"},
            {"text": "🔓 Remove Pass", "callback_data": f"vault_pw_del:{vid}", "style": "danger"},
        ]
    else:
        pw_row = [
            {"text": "🔒 Set Password", "callback_data": f"vault_pw_ask:{vid}", "style": "primary"},
        ]

    rows = [
        pw_row,
        [
            {"text": "⏳ Expiry", "callback_data": f"vault_exp_menu:{vid}", "style": "primary"},
            {"text": "👁️ Views", "callback_data": f"vault_view_menu:{vid}", "style": "primary"},
        ],
        [
            {"text": "🛡️ Access", "callback_data": f"vault_acc_menu:{vid}", "style": "primary"},
        ],
    ]
    if preview_url:
        rows[-1].append({"text": "🌐 Open Preview", "url": preview_url, "style": "success"})
    else:
        rows[-1].append({"text": "👁️ Preview", "callback_data": f"vault_preview:{vid}", "style": "success"})

    rows.append([
        {"text": "🗑️ Delete Link & Media", "callback_data": f"vault_rev_ask:{vid}", "style": "danger"},
        config.CLOSE_BUTTON,
    ])
    return {"inline_keyboard": rows}


def _expiry_markup(vid: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "⏱️ 15 Mins", "callback_data": f"vault_exp_set:{vid}:900", "style": "primary"},
                {"text": "⏱️ 1 Hour", "callback_data": f"vault_exp_set:{vid}:3600", "style": "primary"},
            ],
            [
                {"text": "⏱️ 6 Hours", "callback_data": f"vault_exp_set:{vid}:21600", "style": "primary"},
                {"text": "📅 24 Hours", "callback_data": f"vault_exp_set:{vid}:86400", "style": "primary"},
            ],
            [
                {"text": "✏️ Custom Time", "callback_data": f"vault_exp_ask:{vid}", "style": "success"},
                {"text": "♾️ Permanent", "callback_data": f"vault_exp_set:{vid}:0", "style": "success"},
            ],
            [
                {"text": "⬅️ Back", "callback_data": f"vault_menu:{vid}", "style": "primary"},
            ],
        ]
    }


def _view_markup(vid: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "🔥 1-Time View", "callback_data": f"vault_view_set:{vid}:1", "style": "danger"},
                {"text": "👁️ 5 Views", "callback_data": f"vault_view_set:{vid}:5", "style": "primary"},
            ],
            [
                {"text": "👁️ 10 Views", "callback_data": f"vault_view_set:{vid}:10", "style": "primary"},
                {"text": "👁️ 25 Views", "callback_data": f"vault_view_set:{vid}:25", "style": "primary"},
            ],
            [
                {"text": "✏️ Custom Limit", "callback_data": f"vault_view_ask:{vid}", "style": "success"},
                {"text": "♾️ Unlimited", "callback_data": f"vault_view_set:{vid}:0", "style": "success"},
            ],
            [
                {"text": "🔄 Reset Views", "callback_data": f"vault_view_rst:{vid}", "style": "danger"},
                {"text": "⬅️ Back", "callback_data": f"vault_menu:{vid}", "style": "primary"},
            ],
        ]
    }


def _access_markup(vid: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "🌍 Universal (All)", "callback_data": f"vault_acc_set:{vid}:public", "style": "success"},
                {"text": "👤 Only Creator", "callback_data": f"vault_acc_set:{vid}:only_me", "style": "primary"},
            ],
            [
                {"text": "🎯 Specific User", "callback_data": f"vault_acc_ask:{vid}", "style": "primary"},
            ],
            [
                {"text": "⬅️ Back", "callback_data": f"vault_menu:{vid}", "style": "primary"},
            ],
        ]
    }


async def open_owner_panel(chat_id: int, reply_to_msg_id: int, rule: dict, host_url: str):
    await send_message(
        chat_id,
        _panel_text(rule, host_url),
        parse_mode="HTML",
        reply_markup=_panel_markup(rule, host_url),
        reply_to_message_id=reply_to_msg_id,
    )


async def handle_callback(cq: dict, chat_id: int, msg_id: int, user_id: int, data: str, host_url: str) -> bool:
    if not data.startswith("vault_"):
        return False

    if data == "vault_guest_cancel":
        pending_pw_unlock.pop(user_id, None)
        pending_inputs.pop(user_id, None)
        await answer_callback_query(cq["id"], "❌ Cancelled", show_alert=False)
        await delete_message(chat_id, msg_id)
        return True

    parts = data.split(":", 2)
    action = parts[0]
    vid = parts[1] if len(parts) > 1 else ""
    extra = parts[2] if len(parts) > 2 else ""

    _, rule = await resolve_media_and_vault(vid)
    if not rule:
        await answer_callback_query(cq["id"], "❌ Link expired or completely purged.", show_alert=True)
        return True

    if not is_vault_owner(rule, user_id):
        await answer_callback_query(cq["id"], "🔒 Only the media creator can manage this vault!", show_alert=True)
        return True

    if action == "vault_cancel_in":
        pending_inputs.pop(user_id, None)
        await answer_callback_query(cq["id"], "Cancelled", show_alert=False)
        await edit_message_text(chat_id, msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule, host_url))
        return True

    if action == "vault_menu":
        pending_inputs.pop(user_id, None)
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(chat_id, msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule, host_url))
        return True

    if action == "vault_pw_ask":
        pending_inputs[user_id] = {"action": "set_pw", "vault_id": vid, "chat_id": chat_id, "panel_msg_id": msg_id}
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>🔑 <b>Set Password Protection</b></blockquote>\n"
            "<blockquote>Send the password in chat now. When set, Telegram direct link will be locked and media will only open via secure Web Link.</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": f"vault_cancel_in:{vid}", "style": "danger"}]]},
        )
        return True

    if action == "vault_pw_del":
        rule["password_hash"] = ""
        await save_vault(rule)
        await answer_callback_query(cq["id"], "🔓 Password removed!", show_alert=False)
        await edit_message_text(chat_id, msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule, host_url))
        return True

    if action == "vault_exp_menu":
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            f"<blockquote>⏳ <b>Link Expiry Settings</b></blockquote>\n"
            f"<blockquote>Current: <code>{html.escape(format_remaining(rule['expires_at']))}</code>\n"
            f"When time expires, the media and database records are permanently purged.</blockquote>",
            parse_mode="HTML",
            reply_markup=_expiry_markup(vid),
        )
        return True

    if action == "vault_exp_set":
        secs = int(extra) if extra.isdigit() else 0
        rule["expires_at"] = (int(time.time()) + secs) if secs > 0 else 0
        await save_vault(rule)
        await answer_callback_query(cq["id"], "✅ Expiry updated!", show_alert=False)
        await edit_message_text(chat_id, msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule, host_url))
        return True

    if action == "vault_exp_ask":
        pending_inputs[user_id] = {"action": "set_exp", "vault_id": vid, "chat_id": chat_id, "panel_msg_id": msg_id}
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>✏️ <b>Custom Expiry Time</b></blockquote>\n<blockquote>Send duration like <code>10m</code>, <code>2h</code>, <code>3d</code>:</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": f"vault_cancel_in:{vid}", "style": "danger"}]]},
        )
        return True

    if action == "vault_view_menu":
        await answer_callback_query(cq["id"], "", show_alert=False)
        lim = str(rule["max_views"]) if rule["max_views"] > 0 else "♾️ Unlimited"
        await edit_message_text(
            chat_id,
            msg_id,
            f"<blockquote>👁️ <b>View Limit Settings</b></blockquote>\n<blockquote>Used: <code>{rule['view_count']}</code> • Limit: <code>{lim}</code></blockquote>",
            parse_mode="HTML",
            reply_markup=_view_markup(vid),
        )
        return True

    if action == "vault_view_set":
        limit_val = int(extra) if extra.isdigit() else 0
        rule["max_views"] = limit_val
        await save_vault(rule)
        await answer_callback_query(cq["id"], "✅ View limit updated!", show_alert=False)
        await edit_message_text(chat_id, msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule, host_url))
        return True

    if action == "vault_view_rst":
        rule["view_count"] = 0
        rule["viewed_users"] = {}
        await save_vault(rule)
        await answer_callback_query(cq["id"], "🔄 View counter reset!", show_alert=False)
        await edit_message_text(chat_id, msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule, host_url))
        return True

    if action == "vault_view_ask":
        pending_inputs[user_id] = {"action": "set_view", "vault_id": vid, "chat_id": chat_id, "panel_msg_id": msg_id}
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>✏️ <b>Custom View Limit</b></blockquote>\n<blockquote>Send maximum views allowed (e.g. <code>1</code>, <code>5</code>, <code>20</code>):</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": f"vault_cancel_in:{vid}", "style": "danger"}]]},
        )
        return True

    if action == "vault_acc_menu":
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>🛡️ <b>Access Permission</b></blockquote>\n<blockquote>Choose who can unlock or view this media:</blockquote>",
            parse_mode="HTML",
            reply_markup=_access_markup(vid),
        )
        return True

    if action == "vault_acc_set":
        if extra in ("public", "only_me"):
            rule["access_mode"] = extra
            rule["allowed_user_id"] = 0
            rule["allowed_username"] = ""
            await save_vault(rule)
            await answer_callback_query(cq["id"], "✅ Access updated!", show_alert=False)
            await edit_message_text(chat_id, msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule, host_url))
        return True

    if action == "vault_acc_ask":
        pending_inputs[user_id] = {"action": "set_acc", "vault_id": vid, "chat_id": chat_id, "panel_msg_id": msg_id}
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>🎯 <b>Specific User Access</b></blockquote>\n<blockquote>Send allowed <code>@username</code> or numeric <code>User ID</code>:</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": f"vault_cancel_in:{vid}", "style": "danger"}]]},
        )
        return True

    if action == "vault_preview":
        media_data, _ = await resolve_media_and_vault(vid)
        if not media_data:
            await answer_callback_query(cq["id"], "❌ Media expired or not found.", show_alert=True)
            return True
        await answer_callback_query(cq["id"], "👁️ Sending preview...", show_alert=False)
        await handle_media_payload(chat_id, media_data, reply_to_message_id=msg_id)
        return True

    if action == "vault_rev_ask":
        await answer_callback_query(cq["id"], "", show_alert=False)
        token = secrets.token_hex(4)
        _rev_pending[vid] = (token, time.time() + 120)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>⚠️ <b>Permanently Purge Media & Link?</b></blockquote>\n"
            "<blockquote>This will immediately and irreversibly delete all files and database records. Neither you nor anyone else will ever be able to access it again.</blockquote>",
            parse_mode="HTML",
            reply_markup={
                "inline_keyboard": [
                    [{"text": "🗑️ Yes, Purge Permanently", "callback_data": f"vault_rev_ok:{vid}:{token}", "style": "danger"}],
                    [{"text": "⬅️ Cancel", "callback_data": f"vault_menu:{vid}", "style": "primary"}],
                ]
            },
        )
        return True

    if action == "vault_rev_ok":
        token = extra
        stored = _rev_pending.pop(vid, None)
        if not stored or stored[0] != token or stored[1] < time.time():
            await answer_callback_query(cq["id"], "⌛ Confirmation expired. Please try again.", show_alert=True)
            await edit_message_text(chat_id, msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule, host_url))
            return True

        await purge_vault_completely(vid, rule)
        await answer_callback_query(cq["id"], "🗑️ Purged permanently!", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>🗑️ <b>Media & Vault Purged</b></blockquote>\n<blockquote>All database records and media files for this link have been permanently erased.</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
        )
        return True

    return False


async def _deliver_with_view_check(chat_id: int, msg_id: int, user_id: int, media_data: dict, rule: dict) -> bool:
    lock = get_lock(rule["vault_id"])
    async with lock:
        fresh = await get_vault(rule["vault_id"], media_data)
        if not fresh or fresh.get("revoked"):
            await send_message(
                chat_id,
                "<blockquote>🗑️ <b>Media Expired & Deleted</b></blockquote>\n<blockquote>This media has expired and was purged from the database.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return False

        if fresh["expires_at"] > 0 and time.time() > fresh["expires_at"]:
            await purge_vault_completely(fresh["vault_id"], fresh)
            await send_message(
                chat_id,
                "<blockquote>⌛ <b>Media Expired</b></blockquote>\n<blockquote>This media passed its expiration time and was permanently deleted.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return False

        if not is_vault_owner(fresh, user_id):
            if fresh["max_views"] > 0:
                uid_str = str(user_id)
                if uid_str in fresh["viewed_users"]:
                    await send_message(
                        chat_id,
                        "<blockquote>👁️ <b>Already Viewed</b></blockquote>\n<blockquote>You have already accessed this one-time link.</blockquote>",
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                        reply_to_message_id=msg_id,
                    )
                    return False
                if fresh["view_count"] >= fresh["max_views"]:
                    await purge_vault_completely(fresh["vault_id"], fresh)
                    await send_message(
                        chat_id,
                        f"<blockquote>🚫 <b>View Limit Reached ({fresh['view_count']}/{fresh['max_views']})</b></blockquote>\n<blockquote>Media view limit exhausted and data purged.</blockquote>",
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                        reply_to_message_id=msg_id,
                    )
                    return False
                fresh["viewed_users"][uid_str] = 1
                fresh["view_count"] += 1
            else:
                fresh["view_count"] += 1
            await save_vault(fresh)

    return await handle_media_payload(chat_id, media_data, reply_to_message_id=msg_id)


async def handle_text_input(chat_id: int, msg_id: int, user_id: int, text: str, host_url: str) -> bool:
    if user_id in pending_inputs:
        ctx = pending_inputs[user_id]
        vid = ctx["vault_id"]
        panel_msg_id = ctx["panel_msg_id"]
        action = ctx["action"]
        _, rule = await resolve_media_and_vault(vid)
        if not rule or not is_vault_owner(rule, user_id):
            pending_inputs.pop(user_id, None)
            return False

        val = text.strip()
        if action == "set_pw":
            if len(val) > 64:
                await send_message(chat_id, "<blockquote>⚠️ Password too long (max 64 characters).</blockquote>", parse_mode="HTML", reply_to_message_id=msg_id)
                return True
            rule["password_hash"] = hash_vault_password(vid, val)
            pending_inputs.pop(user_id, None)
            await save_vault(rule)
            try:
                await delete_message(chat_id, msg_id)
            except Exception:
                pass
            await edit_message_text(ctx["chat_id"], panel_msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule, host_url))
            return True

        if action == "set_exp":
            secs = parse_duration(val)
            if secs <= 0:
                await send_message(
                    chat_id,
                    "<blockquote>⚠️ Invalid duration. Example: <code>15m</code>, <code>2h</code>, or <code>3d</code>.</blockquote>",
                    parse_mode="HTML",
                    reply_to_message_id=msg_id,
                )
                return True
            rule["expires_at"] = int(time.time()) + secs
            pending_inputs.pop(user_id, None)
            await save_vault(rule)
            await edit_message_text(ctx["chat_id"], panel_msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule, host_url))
            return True

        if action == "set_view":
            if not val.isdigit() or int(val) < 1 or int(val) > 10000:
                await send_message(
                    chat_id,
                    "<blockquote>⚠️ Enter a valid number between <code>1</code> and <code>10000</code>.</blockquote>",
                    parse_mode="HTML",
                    reply_to_message_id=msg_id,
                )
                return True
            rule["max_views"] = int(val)
            pending_inputs.pop(user_id, None)
            await save_vault(rule)
            await edit_message_text(ctx["chat_id"], panel_msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule, host_url))
            return True

        if action == "set_acc":
            target_uid = 0
            target_uname = ""
            if val.lstrip("-").isdigit():
                target_uid = int(val)
            else:
                handle = val if val.startswith("@") else f"@{val}"
                cached = await database.lookup_user_by_username(handle)
                if cached and (cached.get("id") or cached.get("user_id")):
                    target_uid = int(cached.get("id") or cached.get("user_id"))
                    target_uname = cached.get("username") or handle.lstrip("@")
                else:
                    res = await tg_api("getChat", {"chat_id": handle})
                    if res and res.get("ok"):
                        target_uid = int(res["result"]["id"])
                        target_uname = res["result"].get("username") or handle.lstrip("@")

            if not target_uid:
                await send_message(
                    chat_id,
                    f"<blockquote>❌ User not found. Send numeric <code>User ID</code> or <code>@username</code>.</blockquote>",
                    parse_mode="HTML",
                    reply_to_message_id=msg_id,
                )
                return True

            rule["access_mode"] = "specific"
            rule["allowed_user_id"] = target_uid
            rule["allowed_username"] = target_uname
            pending_inputs.pop(user_id, None)
            await save_vault(rule)
            await edit_message_text(ctx["chat_id"], panel_msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule, host_url))
            return True

    if user_id in pending_pw_unlock:
        gctx = pending_pw_unlock[user_id]
        vid = gctx["vault_id"]
        media_data, rule = await resolve_media_and_vault(vid)
        if not media_data or not rule:
            pending_pw_unlock.pop(user_id, None)
            await send_message(chat_id, "<blockquote>❌ Link expired or purged.</blockquote>", parse_mode="HTML", reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]}, reply_to_message_id=msg_id)
            return True

        tkey = f"tg:{user_id}|{vid}"
        if vault_throttle.blocked(tkey):
            await send_message(chat_id, "<blockquote>⏳ <b>Too many failed attempts.</b> Please wait a few minutes.</blockquote>", parse_mode="HTML", reply_to_message_id=msg_id)
            return True
        if not verify_vault_password(vid, text.strip(), rule["password_hash"]):
            vault_throttle.record_failure(tkey)
            await send_message(
                chat_id,
                "<blockquote>❌ <b>Incorrect Password!</b> Try again or tap Cancel.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": "vault_guest_cancel", "style": "danger"}]]},
                reply_to_message_id=msg_id,
            )
            return True

        pending_pw_unlock.pop(user_id, None)
        try:
            await delete_message(chat_id, msg_id)
        except Exception:
            pass
        await _deliver_with_view_check(chat_id, gctx.get("reply_msg_id") or msg_id, user_id, media_data, rule)
        return True

    return False


async def open_tg_link(chat_id: int, msg_id: int, user_id: int, key: str, host_url: str, from_chat_paste: bool = False):
    media_data, rule = await resolve_media_and_vault(key)
    if not media_data or not rule:
        await send_message(
            chat_id,
            "<blockquote>❌ <b>Link Expired or Purged</b></blockquote>\n<blockquote>This media link has expired and was permanently deleted from the database.</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )
        return

    if from_chat_paste and is_vault_owner(rule, user_id):
        await open_owner_panel(chat_id, msg_id, rule, host_url)
        return

    if is_vault_owner(rule, user_id):
        await handle_media_payload(chat_id, media_data, reply_to_message_id=msg_id)
        return

    if rule["expires_at"] > 0 and time.time() > rule["expires_at"]:
        await purge_vault_completely(rule["vault_id"], rule)
        await send_message(
            chat_id,
            "<blockquote>⌛ <b>Link Expired</b></blockquote>\n<blockquote>This media has passed its expiration time and was erased.</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )
        return

    if rule["access_mode"] == "only_me":
        await send_message(
            chat_id,
            "<blockquote>⛔ <b>Private Media</b></blockquote>\n<blockquote>Only the creator of this link can access it.</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )
        return

    if rule["access_mode"] == "specific" and int(user_id or 0) != int(rule["allowed_user_id"]):
        await send_message(
            chat_id,
            "<blockquote>⛔ <b>Access Restricted</b></blockquote>\n<blockquote>This media is restricted to a specific user.</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )
        return

    if rule["max_views"] > 0:
        if str(user_id) in rule["viewed_users"]:
            await send_message(
                chat_id,
                "<blockquote>👁️ <b>Already Viewed</b></blockquote>\n<blockquote>You have already used your access to this link.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return
        if rule["view_count"] >= rule["max_views"]:
            await purge_vault_completely(rule["vault_id"], rule)
            await send_message(
                chat_id,
                f"<blockquote>🚫 <b>View Limit Reached ({rule['view_count']}/{rule['max_views']})</b></blockquote>\n<blockquote>No more views remaining. Media purged.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

    if rule["password_hash"]:
        b_key = rule.get("browser_key")
        web_link = f"{host_url.rstrip('/')}/sr/{b_key}" if (host_url and b_key) else ""
        btn_row = []
        if web_link:
            btn_row.append({"text": "🔓 Open Protected Web Link", "url": web_link, "style": "primary"})
        btn_row.append({"text": "❌ Cancel", "callback_data": "vault_guest_cancel", "style": "danger"})
        await send_message(
            chat_id,
            "<blockquote>🔒 <b>Password Protected Media</b></blockquote>\n"
            "<blockquote>This file is locked with a password and protected against unauthorized saving. Please open it via the secure Web Link below to unlock:</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [btn_row]},
            reply_to_message_id=msg_id,
        )
        return

    await _deliver_with_view_check(chat_id, msg_id, user_id, media_data, rule)
