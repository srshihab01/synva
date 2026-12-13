import asyncio
import html
import json
import logging
import re
import secrets

from core import config, database
from core.tasks import spawn
from core.telegram_api import (
    copy_button,
    reply_params,
    send_chat_action,
    send_file_bytes,
    send_message,
    tg_api,
)
from features.inspector import providers, pyro_service
from features.media.tools import stylize_text
from features.vault import manager as vault_mgr

logger = logging.getLogger("synva")


def extract_utf16_entity(text: str, offset: int, length: int) -> str:
    encoded = text.encode("utf-16-le")
    return encoded[offset * 2 : (offset + length) * 2].decode("utf-16-le", errors="ignore")


def extract_forward_block(msg: dict) -> str:
    if not any(k in msg for k in ("forward_origin", "forward_from", "forward_from_chat", "forward_sender_name")):
        return ""

    f_id = "N/A"
    f_name = "Protected Source"
    f_type = "Forwarded"
    f_extra = ""

    origin = msg.get("forward_origin")
    if origin:
        otype = origin.get("type")
        if otype == "user":
            u = origin.get("sender_user", {})
            if database.is_human_user(u):
                spawn(database.save_user(u))
            f_id = u.get("id", "N/A")
            f_name = u.get("first_name", "User")
            f_type = "User"
            if u.get("username"):
                f_extra = f"\n├─ 🏷️ Handle: @{html.escape(u['username'])}"
        elif otype == "hidden_user":
            f_id = "Hidden"
            f_name = origin.get("sender_user_name", "Hidden User")
            f_type = "Hidden User"
        elif otype == "chat":
            c = origin.get("sender_chat", {})
            f_id = c.get("id", "N/A")
            f_name = c.get("title", "Group")
            f_type = "Group"
            if c.get("username"):
                f_extra = f"\n├─ 🏷️ Handle: @{html.escape(c['username'])}"
        elif otype == "channel":
            c = origin.get("chat", {})
            f_id = c.get("id", "N/A")
            f_name = c.get("title", "Channel")
            f_type = "Channel"
            if c.get("username"):
                f_extra = f"\n├─ 🏷️ Handle: @{html.escape(c['username'])}"
            if origin.get("message_id"):
                f_extra += f"\n├─ 🧾 Post ID: <code>{origin['message_id']}</code>"
    elif msg.get("forward_from"):
        u = msg["forward_from"]
        if database.is_human_user(u):
            spawn(database.save_user(u))
        f_id = u.get("id", "N/A")
        f_name = u.get("first_name", "User")
        f_type = "User"
        if u.get("username"):
            f_extra = f"\n├─ 🏷️ Handle: @{html.escape(u['username'])}"
    elif msg.get("forward_from_chat"):
        c = msg["forward_from_chat"]
        f_id = c.get("id", "N/A")
        f_name = c.get("title", "Channel/Group")
        f_type = c.get("type", "Chat").title()
        if c.get("username"):
            f_extra = f"\n├─ 🏷️ Handle: @{html.escape(c['username'])}"
    elif msg.get("forward_sender_name"):
        f_id = "Hidden"
        f_name = msg["forward_sender_name"]
        f_type = "Hidden User"

    return (
        f"<blockquote>📩 <b>Forwarded Origin</b></blockquote>\n"
        f"<blockquote>┌─ 🆔 Source ID: <code>{html.escape(str(f_id))}</code>\n"
        f"├─ 👤 Name: <code>{html.escape(str(f_name))}</code>{f_extra}\n"
        f"└─ 📌 Type: <code>{html.escape(f_type)}</code></blockquote>\n"
    )


async def resolve_premium_status(user_id: int, chat_id: int, chat_info: dict, *, cached: dict | None = None):
    if cached and cached.get("is_premium") is not None:
        return cached["is_premium"]

    targets = [config.VERIFY_CHANNEL] if config.VERIFY_CHANNEL else []
    if int(chat_id) < 0:
        targets.append(chat_id)

    for target_chat in dict.fromkeys(targets):
        mem_res = await tg_api("getChatMember", {"chat_id": target_chat, "user_id": user_id})
        if mem_res and mem_res.get("ok"):
            mem_user = mem_res.get("result", {}).get("user")
            if mem_user:
                if database.is_human_user(mem_user):
                    spawn(database.save_user(mem_user))
                if "is_premium" in mem_user:
                    return bool(mem_user["is_premium"])
                return False

    if chat_info and chat_info.get("emoji_status_custom_emoji_id"):
        return True
    return None


def format_profile_card(title: str, profile: dict) -> tuple:
    uid = profile.get("id") or profile.get("user_id") or "N/A"
    first_name = str(profile.get("first_name") or profile.get("title") or "")
    last_name = str(profile.get("last_name") or "")
    full_name = f"{first_name} {last_name}".strip() or "Hidden Name"
    username = str(profile.get("username") or "").lstrip("@").strip()
    lang = profile.get("language_code") or "N/A"
    bio = str(profile.get("bio") or profile.get("description") or "")
    ctype = str(profile.get("type") or "private").title()
    prem = profile.get("is_premium")
    prem_str = "✅" if prem is True else ("❌" if prem is False else "🔒 Private")
    reg_text = providers.registration_text(profile)
    flags = [
        label
        for key, label in (
            ("is_bot", "🤖 Bot"),
            ("is_verified", "✔️ Verified"),
            ("is_scam", "⚠️ Scam"),
            ("is_fake", "⚠️ Fake"),
            ("is_restricted", "🚫 Restricted"),
            ("is_deleted", "👻 Deleted"),
        )
        if profile.get(key) is True
    ]
    flags_line = f"\n├─ 🚩 Flags: {' · '.join(flags)}" if flags else ""

    name_html = (
        f'<a href="https://t.me/{html.escape(username, quote=True)}">{html.escape(full_name)}</a>'
        if username
        else f"<code>{html.escape(full_name)}</code>"
    )
    uname_display = f"@{html.escape(username)}" if username else "None"
    bio_line = f"\n├─ 📝 Bio: <i>{html.escape(bio[:120])}</i>" if bio else ""

    if ctype.lower() in ("channel", "group", "supergroup"):
        card = (
            f"<blockquote>🔍 <b>{html.escape(title)}</b></blockquote>\n"
            f"<blockquote>┌─ 🆔 ID: <code>{uid}</code>\n"
            f"├─ 📛 Title: {name_html}\n"
            f"├─ 🏷️ Handle: {uname_display}\n"
            f"├─ 📌 Type: <code>{html.escape(ctype)}</code>{bio_line}\n"
            f"└─ 🔗 Link: {'https://t.me/' + html.escape(username) if username else 'Private'}</blockquote>"
        )
    else:
        card = (
            f"<blockquote>🔍 <b>{html.escape(title)}</b></blockquote>\n"
            f"<blockquote>┌─ 🆔 ID: <code>{uid}</code>\n"
            f"├─ 👤 Name: {name_html}\n"
            f"├─ 🏷️ User: {uname_display}\n"
            f"├─ 🌐 Lang: <code>{html.escape(str(lang))}</code>\n"
            f"├─ ⭐ Prem: {prem_str}{flags_line}{bio_line}\n"
            f"└─ 📅 Registration Date: <code>{html.escape(reg_text)}</code></blockquote>"
        )

    buttons = []
    c_btn = copy_button("Copy ID", str(uid))
    if c_btn:
        buttons.append([c_btn])
    if username:
        btn_text = "💬 Open Profile" if ctype.lower() == "private" else "🔗 Open Chat"
        buttons.append([{"text": btn_text, "url": f"https://t.me/{username}", "style": "primary"}])
    buttons.append([config.CLOSE_BUTTON])
    return card, buttons


async def _deliver_profile_card(
    chat_id: int,
    msg_id: int,
    status_msg_id: int | None,
    card: str,
    buttons: list,
    photo_id: str | None = None,
) -> None:
    markup = {"inline_keyboard": buttons}
    if photo_id and len(card) <= 1024:
        await send_chat_action(chat_id, "upload_photo")
        p_res = await tg_api(
            "sendPhoto",
            {
                "chat_id": chat_id,
                "photo": photo_id,
                "caption": card,
                "parse_mode": "HTML",
                "reply_parameters": reply_params(msg_id),
                "reply_markup": markup,
            },
        )
        if p_res and p_res.get("ok"):
            if status_msg_id:
                await tg_api("deleteMessage", {"chat_id": chat_id, "message_id": status_msg_id})
            return

    if status_msg_id:
        edit_res = await tg_api(
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": status_msg_id,
                "text": card,
                "parse_mode": "HTML",
                "reply_markup": markup,
            },
        )
        if edit_res and edit_res.get("ok"):
            return
        await tg_api("deleteMessage", {"chat_id": chat_id, "message_id": status_msg_id})

    await send_message(
        chat_id,
        card,
        parse_mode="HTML",
        reply_markup=markup,
        reply_to_message_id=msg_id,
    )


async def handle_inline_query(iq: dict):
    iq_id = iq["id"]
    query = (iq.get("query") or "").strip()
    results = []

    match_payload = re.search(r"((?:srmeta|synva)_[a-zA-Z0-9]+)", query)
    if match_payload:
        payload = match_payload.group(1)
        media_item = await database.get_media(payload)
        if media_item and media_item.get("fileId") and not await vault_mgr.is_media_restricted(payload, media_item):
            ftype = media_item.get("fileType")
            fid = media_item.get("fileId")
            type_map = {
                "photo": ("photo", "photo_file_id"),
                "video": ("video", "video_file_id"),
                "gif": ("gif", "gif_file_id"),
                "document": ("document", "document_file_id"),
                "audio": ("audio", "audio_file_id"),
                "voice": ("voice", "voice_file_id"),
                "sticker": ("sticker", "sticker_file_id"),
            }
            if ftype in type_map:
                res_type, field = type_map[ftype]
                item = {"type": res_type, "id": f"media_{payload}", field: fid}
                if res_type != "sticker":
                    item["title"] = f"Shared {ftype.title()}"
                    item["caption"] = f"✨ Shared via <b>{config.BOT_NAME}</b>"
                    item["parse_mode"] = "HTML"
                results.append(item)

    if query and not results:
        for idx, (style_name, styled) in enumerate(stylize_text(query[:100])[:6]):
            results.append(
                {
                    "type": "article",
                    "id": f"font_{idx}",
                    "title": f"{style_name}: {styled[:40]}",
                    "description": "Tap to send this styled text",
                    "input_message_content": {"message_text": styled},
                }
            )
    elif not query:
        results.append(
            {
                "type": "article",
                "id": "help_inline",
                "title": f"{config.BOT_NAME} • Inline Tools",
                "description": "Type any text for stylish fonts or paste a share link",
                "input_message_content": {
                    "message_text": f"🤖 Try <b>{config.BOT_NAME}</b> for Media Links, Video Downloads &amp; User Info!",
                    "parse_mode": "HTML",
                },
            }
        )

    await tg_api("answerInlineQuery", {"inline_query_id": iq_id, "results": results, "cache_time": 10})


async def handle_user_command(chat_id: int, msg_id: int, chat_type: str):
    if chat_type != "private":
        bot_u = config.bot_state["username"]
        markup = (
            {"inline_keyboard": [[{"text": "👤 Open Private Chat", "url": f"https://t.me/{bot_u}?start=user", "style": "primary"}], [config.CLOSE_BUTTON]]}
            if bot_u
            else {"inline_keyboard": [[config.CLOSE_BUTTON]]}
        )
        await send_message(
            chat_id,
            "<blockquote>👤 <b>User Selector</b></blockquote>\n<blockquote>Tap the button below to open this feature in private chat.</blockquote>",
            parse_mode="HTML",
            reply_markup=markup,
            reply_to_message_id=msg_id,
        )
        return

    res_u = await send_message(
        chat_id,
        (
            f"<blockquote>👤 <b>User &amp; Bot Selector</b></blockquote>\n"
            f"<blockquote>Tap a button below to choose any user or bot and view full profile details. 🚀</blockquote>"
        ),
        parse_mode="HTML",
        reply_markup=config.USER_INFO_KEYBOARD,
        reply_to_message_id=msg_id,
    )
    if res_u and not res_u.get("ok"):
        fallback_kb = {
            "keyboard": [
                [
                    {
                        "text": "👤 Select User",
                        "request_users": {
                            "request_id": 101,
                            "user_is_bot": False,
                            "request_name": True,
                            "request_username": True,
                            "request_photo": True,
                        },
                    }
                ]
            ],
            "resize_keyboard": True,
            "one_time_keyboard": True,
        }
        await send_message(
            chat_id,
            "<blockquote>👤 <b>User Selector</b></blockquote>\n<blockquote>Tap the button below to select a user.</blockquote>",
            parse_mode="HTML",
            reply_markup=fallback_kb,
            reply_to_message_id=msg_id,
        )


async def handle_chat_command(chat_id: int, msg_id: int, chat_type: str):
    if chat_type != "private":
        await send_message(
            chat_id,
            f"<blockquote>💬 Please use <b>/chat</b> in private chat with {config.BOT_NAME}.</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )
        return

    res_c = await send_message(
        chat_id,
        (
            f"<blockquote>💬 <b>Group &amp; Channel Selector</b></blockquote>\n"
            f"<blockquote>Select any group or channel using the buttons below to view its ID &amp; details. 🚀</blockquote>"
        ),
        parse_mode="HTML",
        reply_markup=config.CHAT_INFO_KEYBOARD,
        reply_to_message_id=msg_id,
    )
    if res_c and not res_c.get("ok"):
        fallback_ckb = {
            "keyboard": [
                [
                    {
                        "text": "👥 Select Group",
                        "request_chat": {
                            "request_id": 201,
                            "chat_is_channel": False,
                            "request_title": True,
                            "request_username": True,
                            "request_photo": True,
                        },
                    },
                    {
                        "text": "📢 Select Channel",
                        "request_chat": {
                            "request_id": 202,
                            "chat_is_channel": True,
                            "request_title": True,
                            "request_username": True,
                            "request_photo": True,
                        },
                    },
                ]
            ],
            "resize_keyboard": True,
            "one_time_keyboard": True,
        }
        await send_message(
            chat_id,
            "<blockquote>💬 <b>Group &amp; Channel Selector</b></blockquote>\n<blockquote>Tap a button below to select a chat.</blockquote>",
            parse_mode="HTML",
            reply_markup=fallback_ckb,
            reply_to_message_id=msg_id,
        )


async def handle_my_command(chat_id: int, msg_id: int, sender: dict):
    full_name = f"{sender.get('first_name', '')} {sender.get('last_name', '')}".strip()
    uname = f"@{html.escape(sender['username'])}" if sender.get("username") else "N/A"
    lang = html.escape(sender.get("language_code") or "N/A")
    cached_me = await database.lookup_user_by_id(sender.get("id")) if sender.get("id") else None
    reg_text = providers.registration_text(cached_me)
    buttons = []
    c_btn = copy_button("Copy My ID", str(sender.get("id", "")))
    if c_btn:
        buttons.append([c_btn])
    buttons.append([config.CLOSE_BUTTON])
    await send_message(
        chat_id,
        (
            f"<blockquote>🆔 <b>Your Profile Card</b></blockquote>\n"
            f"<blockquote>┌─ 🆔 ID: <code>{sender.get('id')}</code>\n"
            f"├─ 👤 Name: <code>{html.escape(full_name)}</code>\n"
            f"├─ 🏷️ User: {uname}\n"
            f"├─ 🌐 Lang: <code>{lang}</code>\n"
            f"├─ ⭐ Prem: {'✅' if sender.get('is_premium') else '❌'}\n"
            f"└─ 📅 Registration Date: <code>{html.escape(reg_text)}</code></blockquote>"
        ),
        parse_mode="HTML",
        reply_markup={"inline_keyboard": buttons},
        reply_to_message_id=msg_id,
    )


async def handle_info_command(chat_id: int, msg_id: int, msg: dict):
    target_msg = msg.get("reply_to_message") or msg
    t_from = target_msg.get("from", {})
    t_id = t_from.get("id", "N/A")
    t_name = f"{t_from.get('first_name', '')} {t_from.get('last_name', '')}".strip() or "Unknown"
    t_user = f"@{html.escape(t_from['username'])}" if t_from.get("username") else "N/A"
    t_lang = html.escape(t_from.get("language_code") or "N/A")
    fwd_block = extract_forward_block(target_msg)
    cached_sender = await database.lookup_user_by_id(t_id) if (isinstance(t_id, int) and not t_from.get("is_bot")) else None
    reg_text = providers.registration_text(cached_sender)
    info_text = (
        f"<blockquote>🔎 <b>Message Inspector</b></blockquote>\n"
        f"<blockquote>┌─ 🆔 Msg ID: <code>{target_msg.get('message_id')}</code>\n"
        f"├─ 👤 Sender ID: <code>{t_id}</code>\n"
        f"├─ 📛 Name: <code>{html.escape(t_name)}</code>\n"
        f"├─ 🏷️ User: {t_user}\n"
        f"├─ 🌐 Lang: <code>{t_lang}</code>\n"
        f"├─ 🤖 Bot: {'✅' if t_from.get('is_bot') else '❌'}\n"
        f"├─ ⭐ Prem: {'✅' if t_from.get('is_premium') else '❌'}\n"
        f"└─ 📅 Registration Date: <code>{html.escape(reg_text)}</code></blockquote>"
    )
    if fwd_block:
        info_text = fwd_block + info_text
    buttons = []
    c_btn = copy_button("Copy Sender ID", str(t_id))
    if c_btn:
        buttons.append([c_btn])
    buttons.append([config.CLOSE_BUTTON])
    await send_message(
        chat_id,
        info_text,
        parse_mode="HTML",
        reply_markup={"inline_keyboard": buttons},
        reply_to_message_id=msg_id,
    )


async def handle_json_command(chat_id: int, msg_id: int, msg: dict):
    target_obj = msg.get("reply_to_message") or msg
    pretty = json.dumps(target_obj, indent=2, ensure_ascii=False)
    if len(pretty) <= 3800:
        await send_message(
            chat_id,
            f"<blockquote>🧩 <b>Raw Message JSON</b></blockquote>\n<pre><code class=\"language-json\">{html.escape(pretty)}</code></pre>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )
    else:
        await send_chat_action(chat_id, "upload_document")
        await send_file_bytes(
            "sendDocument",
            "document",
            chat_id,
            pretty.encode("utf-8"),
            f"msg_{target_obj.get('message_id', 'raw')}.json",
            "application/json",
            caption="<blockquote>🧩 <b>Raw Message JSON</b></blockquote>",
            reply_to_message_id=msg_id,
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
        )


async def _send_profile(chat_id: int, msg_id: int, title: str, profile: dict, photo_bytes: bytes | None = None) -> None:
    card, buttons = format_profile_card(title, profile)
    markup = {"inline_keyboard": buttons}
    if photo_bytes and len(card) <= 1024:
        await send_chat_action(chat_id, "upload_photo")
        res = await send_file_bytes("sendPhoto", "photo", chat_id, photo_bytes, "profile.jpg", "image/jpeg", caption=card, reply_to_message_id=msg_id, reply_markup=markup)
        if res and res.get("ok"):
            return
    photo_id = profile.get("photo_id")
    if photo_id and len(card) <= 1024:
        await send_chat_action(chat_id, "upload_photo")
        p_res = await tg_api(
            "sendPhoto",
            {
                "chat_id": chat_id,
                "photo": photo_id,
                "caption": card,
                "parse_mode": "HTML",
                "reply_parameters": reply_params(msg_id),
                "reply_markup": markup,
            },
        )
        if p_res and p_res.get("ok"):
            return
    await send_message(chat_id, card, parse_mode="HTML", reply_markup=markup, reply_to_message_id=msg_id)


async def handle_id_command(chat_id: int, msg_id: int, msg: dict, text: str):
    args = text.split()
    requester = (msg.get("from") or {}).get("id") or chat_id
    reply = msg.get("reply_to_message")
    if reply and not (len(args) > 1):
        r_user = reply.get("from") or {}
        raw_target: str | int | None = f"@{r_user['username']}" if r_user.get("username") else r_user.get("id")
        seed = {k: v for k, v in r_user.items() if k in ("id", "first_name", "last_name", "username", "is_bot", "is_premium", "language_code") and v is not None}
    elif len(args) > 1:
        raw_target, seed = args[1], {}
    else:
        await send_message(chat_id, config.STRINGS["id_err"], parse_mode="HTML", reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]}, reply_to_message_id=msg_id)
        return

    norm = pyro_service.normalize_identifier(raw_target) if raw_target is not None else None
    if norm is None:
        await send_message(
            chat_id,
            "<blockquote>⚠️ <b>Invalid target.</b> Use <code>/id @username</code>, <code>/id username</code> or <code>/id 123456789</code>.</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )
        return
    if not providers.allow_lookup(requester):
        await send_message(chat_id, "<blockquote>⏳ <b>Too many lookups.</b> Please wait a minute and try again.</blockquote>", parse_mode="HTML", reply_to_message_id=msg_id)
        return

    await send_chat_action(chat_id, "typing")
    result = await providers.inspect(norm[1] if norm[0] == "id" else f"@{norm[1]}", seed=seed)
    if not result.found:
        shown = f"@{norm[1]}" if norm[0] == "username" else str(norm[1])
        await send_message(
            chat_id,
            (
                f"<blockquote>❌ <b>Not Found: {html.escape(shown)}</b></blockquote>\n"
                f"<blockquote>Could not resolve this account right now (it may be private, deleted or unknown to the lookup service).\n"
                f"💡 Use <b>/user</b> or <b>/chat</b> to inspect any private user or group.</blockquote>"
            ),
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )
        return

    photo_bytes = None
    if "pyrogram" in result.sources and result.profile.get("id"):
        photo_bytes = await pyro_service.get_service().download_profile_photo(int(result.profile["id"]))
    await _send_profile(chat_id, msg_id, "Lookup Result", result.profile, photo_bytes)


async def handle_shared_users(chat_id: int, msg_id: int, msg: dict):
    shared_obj = None
    users_shared = msg.get("users_shared") or {}
    req_id = users_shared.get("request_id") or (msg.get("user_shared") or {}).get("request_id")
    if users_shared.get("users"):
        shared_obj = users_shared["users"][0]
    elif users_shared.get("user_ids"):
        shared_obj = {"user_id": users_shared["user_ids"][0]}
    elif msg.get("user_shared"):
        shared_obj = {"user_id": msg["user_shared"].get("user_id")}

    is_bot_req = req_id == 102
    loading_text = "<blockquote>🤖 <b>Loading bot profile...</b></blockquote>" if is_bot_req else "<blockquote>🔎 <b>Loading user profile...</b></blockquote>"

    status_res = await send_message(
        chat_id,
        loading_text,
        parse_mode="HTML",
        reply_markup=config.HIDE_KEYBOARD,
        reply_to_message_id=msg_id,
    )
    status_msg_id = status_res["result"]["message_id"] if (status_res and status_res.get("ok")) else None

    if not shared_obj or not shared_obj.get("user_id"):
        err_html = "<blockquote>❌ <b>Could not read the selected profile.</b> Please try again.</blockquote>"
        if status_msg_id:
            await tg_api(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": status_msg_id,
                    "text": err_html,
                    "parse_mode": "HTML",
                    "reply_markup": {"inline_keyboard": [[config.CLOSE_BUTTON]]},
                },
            )
        else:
            await send_message(chat_id, err_html, parse_mode="HTML", reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]}, reply_to_message_id=msg_id)
        return

    shared_user_id = int(shared_obj["user_id"])
    photo_list = shared_obj.get("photo") or []
    shared_photo_id = photo_list[-1].get("file_id") if photo_list else None
    profile_data: dict = {
        "id": shared_user_id,
        "first_name": shared_obj.get("first_name") or "",
        "last_name": shared_obj.get("last_name") or "",
        "username": shared_obj.get("username") or None,
        "photo_id": shared_photo_id,
        "type": "private",
    }
    if is_bot_req:
        profile_data["is_bot"] = True

    card_title = "Shared Bot Info" if is_bot_req else "Shared User Info"

    try:
        await send_chat_action(chat_id, "typing")
        if is_bot_req:
            # Bots are always easy to fetch via live API and are never saved to user backup DB.
            res = await tg_api("getChat", {"chat_id": shared_user_id})
            chat_info = res["result"] if (res and res.get("ok")) else {}
            seed_bot = {
                **profile_data,
                **{k: v for k, v in chat_info.items() if v is not None},
                "id": shared_user_id,
                "is_bot": True,
                "type": "private",
            }
            uname_bot = str(seed_bot.get("username") or "").lstrip("@")
            inspected = await providers.inspect(
                f"@{uname_bot}" if uname_bot else shared_user_id,
                seed=seed_bot,
                persist=False,
                use_pyro=bool(uname_bot),
                bot_api_done=True,
                preloaded_db={},
            )
            profile_data = inspected.profile or seed_bot
            photo_id = profile_data.get("photo_id") or shared_photo_id
            card, buttons = format_profile_card("Shared Bot Info", profile_data)
            await _deliver_profile_card(chat_id, msg_id, status_msg_id, card, buttons, photo_id=photo_id)
            return

        # Human user: run DB backup lookup + live Bot API getChat concurrently.
        existing, res = await asyncio.gather(
            database.lookup_user_by_id(shared_user_id),
            tg_api("getChat", {"chat_id": shared_user_id}),
        )
        existing = existing or {}
        chat_info = res["result"] if (res and res.get("ok")) else {}

        first_name = chat_info.get("first_name") or shared_obj.get("first_name") or existing.get("first_name") or ""
        last_name = chat_info.get("last_name") or shared_obj.get("last_name") or existing.get("last_name") or ""
        username = chat_info.get("username") or shared_obj.get("username") or existing.get("username") or ""
        bio = chat_info.get("bio") or existing.get("bio") or ""
        lang = existing.get("language_code") or "N/A"
        photo_id = shared_photo_id or existing.get("photo_id")

        prem_val = await resolve_premium_status(shared_user_id, chat_id, chat_info, cached=existing)

        seed_user = {
            "id": shared_user_id,
            "first_name": first_name,
            "last_name": last_name,
            "username": username or None,
            "language_code": None if lang == "N/A" else lang,
            "is_premium": prem_val,
            "is_bot": False,
            "bio": bio,
            "photo_id": photo_id,
            "registration_month": existing.get("registration_month"),
            "type": "private",
        }

        lookup_target: str | int = f"@{str(username).lstrip('@')}" if username else shared_user_id
        inspected = await providers.inspect(
            lookup_target,
            seed=seed_user,
            persist=False,
            bot_api_done=True,
            preloaded_db=existing,
        )
        profile_data = inspected.profile or seed_user
        photo_id = profile_data.get("photo_id") or photo_id
        is_bot_detected = bool(profile_data.get("is_bot"))
        card_title = "Shared Bot Info" if is_bot_detected else "Shared User Info"
        card, buttons = format_profile_card(card_title, profile_data)

        if not is_bot_detected:
            log_name = (f"{profile_data.get('first_name', '')} {profile_data.get('last_name', '')}").strip() or "Hidden"
            log_uname = profile_data.get("username")
            log_text = (
                f"<blockquote>👤 <b>User Profile Logged</b></blockquote>\n"
                f"<blockquote>┌─ 🆔 ID: <code>{shared_user_id}</code>\n"
                f"├─ 👤 Name: <code>{html.escape(log_name)}</code>\n"
                f"└─ 🏷️ User: {'@' + html.escape(log_uname) if log_uname else 'None'}</blockquote>"
            )
            spawn(database.save_user(dict(profile_data), log_to_group_text=log_text))

        await _deliver_profile_card(chat_id, msg_id, status_msg_id, card, buttons, photo_id=photo_id)
    except Exception as exc:
        logger.warning("handle_shared_users fallback for %s: %s", shared_user_id, config.redact_secret(repr(exc)))
        card, buttons = format_profile_card(card_title, profile_data)
        await _deliver_profile_card(chat_id, msg_id, status_msg_id, card, buttons, photo_id=None)


async def handle_shared_chat(chat_id: int, msg_id: int, msg: dict):
    cs = msg["chat_shared"]
    shared_chat_id = cs.get("chat_id")
    is_channel = cs.get("request_id") == 202
    loading_text = "<blockquote>📢 <b>Loading channel profile...</b></blockquote>" if is_channel else "<blockquote>👥 <b>Loading group profile...</b></blockquote>"
    card_title = "Shared Channel Info" if is_channel else "Shared Group Info"

    status_res = await send_message(
        chat_id,
        loading_text,
        parse_mode="HTML",
        reply_markup=config.HIDE_KEYBOARD,
        reply_to_message_id=msg_id,
    )
    status_msg_id = status_res["result"]["message_id"] if (status_res and status_res.get("ok")) else None

    if not shared_chat_id:
        err_html = "<blockquote>❌ <b>Could not read the selected chat.</b> Please try again.</blockquote>"
        if status_msg_id:
            await tg_api(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": status_msg_id,
                    "text": err_html,
                    "parse_mode": "HTML",
                    "reply_markup": {"inline_keyboard": [[config.CLOSE_BUTTON]]},
                },
            )
        return

    profile_data = {
        "id": shared_chat_id,
        "first_name": cs.get("title") or "Hidden Chat",
        "username": cs.get("username") or None,
        "type": "channel" if is_channel else "group",
    }
    try:
        await send_chat_action(chat_id, "typing")
        res = await tg_api("getChat", {"chat_id": shared_chat_id})
        chat_info = res["result"] if (res and res.get("ok")) else {}
        title = chat_info.get("title") or cs.get("title") or "Hidden Chat"
        username = chat_info.get("username") or cs.get("username") or ""
        ctype = chat_info.get("type") or ("channel" if is_channel else "group")
        desc = chat_info.get("description") or ""
        photo_list = cs.get("photo") or []
        photo_id = photo_list[-1].get("file_id") if photo_list else None

        profile_data = {
            "id": shared_chat_id,
            "first_name": title,
            "username": username or None,
            "type": ctype,
            "bio": desc,
            "photo_id": photo_id,
        }
        card_title = "Shared Channel Info" if str(ctype).lower() == "channel" else "Shared Group Info"
        card, buttons = format_profile_card(card_title, profile_data)
        await _deliver_profile_card(chat_id, msg_id, status_msg_id, card, buttons, photo_id=photo_id)
    except Exception as exc:
        logger.warning("handle_shared_chat fallback for %s: %s", shared_chat_id, config.redact_secret(repr(exc)))
        card, buttons = format_profile_card(card_title, profile_data)
        await _deliver_profile_card(chat_id, msg_id, status_msg_id, card, buttons, photo_id=None)


async def handle_media_and_entities_inspection(
    chat_id: int,
    msg_id: int,
    msg: dict,
    sender: dict,
    text: str,
    entities: list,
    host_url: str,
) -> bool:
    final_message = extract_forward_block(msg)
    inline_buttons = []

    media_keys = ("photo", "video", "animation", "sticker", "document", "audio", "voice")
    if any(k in msg for k in media_keys):
        await send_chat_action(chat_id, "typing")
        file_obj = None
        file_type_name = "file"
        m_type = ""
        m_extra = ""
        size_str = "N/A"
        is_pdf_doc = False
        is_image_doc = False

        if msg.get("photo"):
            file_obj = msg["photo"][-1]
            m_type = "📷 Photo Detected"
            file_type_name = "photo"
            size_str = f"{round((file_obj.get('file_size') or 0) / 1024, 2)} KB" if file_obj.get("file_size") else "N/A"
            if (file_obj.get("file_size") or 0) >= 1024 * 1024:
                size_str = f"{round(file_obj['file_size'] / (1024 * 1024), 2)} MB"
            m_extra = f"\n├─ 📐 Res: <code>{file_obj.get('width')}x{file_obj.get('height')}</code>\n├─ 📊 Size: <code>{size_str}</code>"
        elif msg.get("video"):
            file_obj = msg["video"]
            m_type = "🎬 Video Detected"
            file_type_name = "video"
            fsize = file_obj.get("file_size") or 0
            size_str = f"{round(fsize / (1024 * 1024), 2)} MB" if fsize >= 1024 * 1024 else (f"{round(fsize / 1024, 2)} KB" if fsize else "N/A")
            m_extra = (
                f"\n├─ 📐 Res: <code>{file_obj.get('width')}x{file_obj.get('height')}</code>"
                f"\n├─ ⏳ Duration: <code>{file_obj.get('duration', 0)}s</code>"
                f"\n├─ 📊 Size: <code>{size_str}</code>"
            )
        elif msg.get("animation"):
            file_obj = msg["animation"]
            m_type = "🎞️ GIF Detected"
            file_type_name = "gif"
            fsize = file_obj.get("file_size") or 0
            size_str = f"{round(fsize / (1024 * 1024), 2)} MB" if fsize >= 1024 * 1024 else (f"{round(fsize / 1024, 2)} KB" if fsize else "N/A")
            m_extra = f"\n├─ 📛 Name: <code>{html.escape(file_obj.get('file_name') or 'Animation')}</code>\n├─ 📊 Size: <code>{size_str}</code>"
        elif msg.get("sticker"):
            file_obj = msg["sticker"]
            m_type = "🎭 Sticker Detected"
            file_type_name = "sticker"
            fsize = file_obj.get("file_size") or 0
            size_str = f"{round(fsize / 1024, 2)} KB" if fsize else "N/A"
            m_extra = (
                f"\n├─ 📦 Set: <code>{html.escape(file_obj.get('set_name') or 'None')}</code>"
                f"\n├─ 😀 Emoji: <code>{html.escape(file_obj.get('emoji') or 'N/A')}</code>"
                f"\n├─ 📊 Size: <code>{size_str}</code>"
            )
        elif msg.get("document"):
            file_obj = msg["document"]
            m_type = "📄 File Detected"
            file_type_name = "document"
            fsize = file_obj.get("file_size") or 0
            size_str = f"{round(fsize / (1024 * 1024), 2)} MB" if fsize >= 1024 * 1024 else (f"{round(fsize / 1024, 2)} KB" if fsize else "N/A")
            raw_mime = str(file_obj.get("mime_type") or "").lower()
            mime = html.escape(raw_mime or "unknown")
            fname_low = str(file_obj.get("file_name") or "").lower()
            is_pdf_doc = raw_mime == "application/pdf" or fname_low.endswith(".pdf")
            is_image_doc = raw_mime.startswith("image/") or fname_low.endswith((".webp", ".png", ".jpg", ".jpeg"))
            m_extra = (
                f"\n├─ 📛 Name: <code>{html.escape(file_obj.get('file_name') or 'Document')}</code>"
                f"\n├─ 🧩 MIME: <code>{mime}</code>"
                f"\n├─ 📊 Size: <code>{size_str}</code>"
            )
        elif msg.get("audio"):
            file_obj = msg["audio"]
            m_type = "🎵 Audio Detected"
            file_type_name = "audio"
            fsize = file_obj.get("file_size") or 0
            size_str = f"{round(fsize / (1024 * 1024), 2)} MB" if fsize >= 1024 * 1024 else (f"{round(fsize / 1024, 2)} KB" if fsize else "N/A")
            m_extra = f"\n├─ ⏳ Duration: <code>{file_obj.get('duration', 0)}s</code>\n├─ 📊 Size: <code>{size_str}</code>"
        elif msg.get("voice"):
            file_obj = msg["voice"]
            m_type = "🎤 Voice Detected"
            file_type_name = "voice"
            fsize = file_obj.get("file_size") or 0
            size_str = f"{round(fsize / 1024, 2)} KB" if fsize else "N/A"
            m_extra = f"\n├─ ⏳ Duration: <code>{file_obj.get('duration', 0)}s</code>\n├─ 📊 Size: <code>{size_str}</code>"

        browser_direct_link = ""
        share_deep_link = ""
        m_id = ""
        m_uid = ""
        payload_id = ""

        if file_obj and file_obj.get("file_id"):
            m_id = file_obj["file_id"]
            m_uid = file_obj.get("file_unique_id", "N/A")
            rand_a = secrets.token_hex(4)
            rand_b = secrets.token_hex(4)
            browser_filename = f"sr-{file_type_name}-{rand_a}"
            payload_id = f"synva_{rand_b}"

            file_path = ""
            file_res = await tg_api("getFile", {"file_id": m_id})
            if file_res and file_res.get("ok"):
                file_path = file_res["result"].get("file_path") or ""

            media_object = {
                "type": "media",
                "filePath": file_path,
                "fileId": m_id,
                "fileType": file_type_name,
                "size": size_str,
                "user": sender,
                "vaultId": payload_id,
                "browserKey": browser_filename,
                "shareKey": payload_id,
            }
            await database.save_media(browser_filename, media_object)
            await database.save_media(payload_id, media_object)
            await vault_mgr.register_media_vault(payload_id, browser_filename, payload_id, sender.get("id") or 0, file_type_name)
            config.bot_stats["media_generated"] += 1

            browser_direct_link = f"{host_url}/sr/{browser_filename}"
            current_bot = config.bot_state["username"] or "SynvaBot"
            share_deep_link = f"https://t.me/{current_bot}?start={payload_id}"

        final_message += (
            f"<blockquote>✨ <b>{m_type}</b></blockquote>\n"
            f"<blockquote>┌─ 🆔 File ID: <code>{html.escape(m_id)}</code>\n"
            f"├─ 🔑 Unique ID: <code>{html.escape(m_uid)}</code>{m_extra}\n"
            f"└─ 🔗 Direct Link: <code>{html.escape(browser_direct_link)}</code></blockquote>\n"
        )
        copy_row = []
        c_fid = copy_button("Copy File ID", m_id)
        if c_fid:
            copy_row.append(c_fid)
        c_lnk = copy_button("Copy Link", browser_direct_link)
        if c_lnk:
            copy_row.append(c_lnk)
        if copy_row:
            inline_buttons.append(copy_row)

        if payload_id:
            if file_type_name == "photo" or is_image_doc:
                inline_buttons.append([
                    {"text": "🎭 Sticker", "callback_data": f"img_stk:{payload_id}", "style": "primary"},
                    {"text": "📄 PDF", "callback_data": f"pdf_pro_act:one:{payload_id}", "style": "primary"},
                ])
                inline_buttons.append([
                    {"text": "🖼️ Studio", "callback_data": f"img_menu:{payload_id}", "style": "success"},
                    {"text": "📝 Get Text", "callback_data": f"act_ocr:{payload_id}", "style": "success"},
                ])
            elif file_type_name in ("video", "gif"):
                inline_buttons.append([
                    {"text": "🎞️ HD GIF", "callback_data": f"gif_act:{payload_id}", "style": "primary"},
                    {"text": "🎵 Get MP3", "callback_data": f"av_act:mp3:{payload_id}", "style": "success"},
                ])
                inline_buttons.append([
                    {"text": "🌙 Slowed", "callback_data": f"av_act:reverb:{payload_id}", "style": "primary"},
                    {"text": "🔇 Mute", "callback_data": f"av_act:mute:{payload_id}", "style": "primary"},
                ])
            elif file_type_name in ("audio", "voice"):
                inline_buttons.append([
                    {"text": "🌙 Slowed", "callback_data": f"av_act:reverb:{payload_id}", "style": "success"},
                    {"text": "📝 Transcribe", "callback_data": f"act_stt:{payload_id}", "style": "success"},
                ])
                inline_buttons.append([
                    {"text": "🎙️ Voice", "callback_data": f"av_act:voice:{payload_id}", "style": "primary"},
                    {"text": "⚡ Nightcore", "callback_data": f"av_act:nightcore:{payload_id}", "style": "primary"},
                ])
            elif is_pdf_doc:
                inline_buttons.append([
                    {"text": "🔐 Lock", "callback_data": f"pdf_pro_act:lock:{payload_id}", "style": "primary"},
                    {"text": "🔓 Unlock", "callback_data": f"pdf_pro_act:unlock:{payload_id}", "style": "primary"},
                ])
                inline_buttons.append([
                    {"text": "📑 Merge PDF", "callback_data": f"pdf_pro_act:merge:{payload_id}", "style": "success"},
                ])
            elif file_type_name == "sticker" and not (file_obj.get("is_animated") or file_obj.get("is_video")):
                inline_buttons.append([{"text": "🖼️ To PNG", "callback_data": f"st_png:{payload_id}", "style": "success"}])

        if share_deep_link:
            inline_buttons.append([{"text": "📤 Share Link", "switch_inline_query": share_deep_link, "style": "primary"}])
        if payload_id:
            inline_buttons.append([{"text": "🔐 Link Controls", "callback_data": f"vault_menu:{payload_id}", "style": "primary"}])

    custom_emojis = [e for e in entities if e.get("type") == "custom_emoji"]
    if custom_emojis:
        unique_emoji_ids = list(
            dict.fromkeys(e.get("custom_emoji_id") for e in custom_emojis if e.get("custom_emoji_id"))
        )
        if unique_emoji_ids:
            final_message += "<blockquote>💎 <b>Premium Emoji Detected</b></blockquote>\n<blockquote expandable>"
            for idx, eid in enumerate(unique_emoji_ids, 1):
                final_message += f"🆔 Emoji {idx} ID: <code>{html.escape(str(eid))}</code>\n"
            final_message += "</blockquote>\n"
            if len(unique_emoji_ids) == 1:
                c_emo = copy_button("Copy Emoji ID", str(unique_emoji_ids[0]))
                if c_emo:
                    inline_buttons.append([c_emo])

    lookups = [e for e in entities if e.get("type") in ("mention", "url")]
    if lookups:
        await send_chat_action(chat_id, "typing")
        targets_list = []
        processed_targets = set()

        for ent in lookups:
            if len(targets_list) >= 5:
                break
            offset = ent["offset"]
            length = ent["length"]
            target = ""
            if ent["type"] == "mention":
                target = extract_utf16_entity(text, offset, length).lower()
            elif ent["type"] == "url":
                raw_url = extract_utf16_entity(text, offset, length)
                if "t.me/" in raw_url:
                    handle = raw_url.split("t.me/", 1)[1].split("/", 1)[0].split("?", 1)[0].lower()
                    if handle and not handle.startswith("+"):
                        target = f"@{handle}"

            if target.startswith("@") and target not in processed_targets:
                processed_targets.add(target)
                targets_list.append(target)

        inspect_results = (
            await asyncio.gather(*(providers.inspect(t) for t in targets_list), return_exceptions=True)
            if targets_list
            else []
        )
        found_profiles = []
        failed_targets = []
        for target, inspected in zip(targets_list, inspect_results):
            if isinstance(inspected, providers.InspectResult) and inspected.found:
                found_profiles.append((target, inspected.profile))
            else:
                failed_targets.append(target)

        if len(found_profiles) == 1 and not final_message and not failed_targets:
            _, prof = found_profiles[0]
            card, prof_buttons = format_profile_card("Profile Lookup", prof)
            photo_id = prof.get("photo_id")
            if photo_id and len(card) <= 1024:
                await send_chat_action(chat_id, "upload_photo")
                p_res = await tg_api(
                    "sendPhoto",
                    {
                        "chat_id": chat_id,
                        "photo": photo_id,
                        "caption": card,
                        "parse_mode": "HTML",
                        "reply_parameters": reply_params(msg_id),
                        "reply_markup": {"inline_keyboard": prof_buttons},
                    },
                )
                if p_res and p_res.get("ok"):
                    return True
            await send_message(
                chat_id,
                card,
                parse_mode="HTML",
                reply_markup={"inline_keyboard": prof_buttons},
                reply_to_message_id=msg_id,
            )
            return True

        if found_profiles:
            lookup_blocks = []
            for target, prof in found_profiles:
                uid = prof.get("id") or prof.get("user_id")
                full_n = f"{prof.get('first_name', '')} {prof.get('last_name', '')}".strip() or prof.get("title") or target
                ctype = str(prof.get("type") or "private").title()
                lang = prof.get("language_code") or "N/A"
                prem_val = prof.get("is_premium")
                prem_str = "✅" if prem_val is True else ("❌" if prem_val is False else "🔒 Private")
                reg_text = providers.registration_text(prof)
                extra_line = f"📌 Type: <code>{html.escape(ctype)}</code>" if ctype.lower() != "private" else f"🌐 Lang: <code>{html.escape(str(lang))}</code> • ⭐ Prem: {prem_str} • 📅 <code>{html.escape(reg_text)}</code>"
                lookup_blocks.append(
                    f"👤 <b>{html.escape(full_n)}</b>\n"
                    f"🆔 ID: <code>{uid}</code> • 🏷️ {html.escape(target)}\n"
                    f"{extra_line}"
                )
                if prof.get("username"):
                    uname_clean = str(prof["username"]).lstrip("@")
                    if ctype.lower() == "private":
                        is_bot = target.endswith("bot")
                        btn_label = f"🤖 Start {prof.get('first_name', 'Bot')[:18]}" if is_bot else f"💬 Message {prof.get('first_name', 'User')[:16]}"
                    else:
                        btn_label = "📢 Join Channel" if ctype.lower() == "channel" else "👥 Join Group"
                    inline_buttons.append([{"text": btn_label, "url": f"https://t.me/{uname_clean}", "style": "primary"}])

            final_message += f"<blockquote>🔍 <b>Auto Lookup</b></blockquote>\n<blockquote expandable>" + "\n\n".join(lookup_blocks) + "</blockquote>\n"

        if failed_targets:
            failed_list = ", ".join(f"<code>{html.escape(t)}</code>" for t in failed_targets)
            final_message += (
                f"<blockquote>❌ <b>Not Found:</b> {failed_list}\n"
                f"💡 Use <b>/user</b> or <b>/chat</b> to inspect any private user or group.</blockquote>\n"
            )

    if final_message:
        inline_buttons.append([config.CLOSE_BUTTON])
        await send_message(
            chat_id,
            final_message.strip(),
            parse_mode="HTML",
            reply_markup={"inline_keyboard": inline_buttons},
            reply_to_message_id=msg_id,
        )
        return True

    return False
