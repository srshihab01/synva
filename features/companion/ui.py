from __future__ import annotations

import html
import secrets
import time

from core import mode_lock, ui
from core import repository as repo
from core.storage import StorageError
from core.telegram_api import (
    answer_callback_query,
    edit_message_reply_markup,
    edit_message_text,
    send_message,
)
from features.companion import history as cp_history
from features.companion import memory as cp_memory
from features.companion import settings as cs

CONFIRM_TTL_SEC = 120
_pending: dict[int, dict] = {}
_menu_msg_ids: dict[tuple[int, int], set[int]] = {}

INTERVALS = (60, 120, 240, 480, 720)
CAPS = (1, 2, 3, 5)
QUIET_PRESETS = {
    "0000-0700": "12:00 AM – 7:00 AM (default)",
    "2300-0700": "11:00 PM – 7:00 AM",
    "0100-0800": "1:00 AM – 8:00 AM",
    "0000-0600": "12:00 AM – 6:00 AM",
    "off": "No quiet hours",
}
MORNING_TIMES = ("0700", "0800", "0900", "1000")
TONE_LABEL = {
    "normal": "🙂 Normal",
    "caring": "🫂 Caring",
    "deep": "💍 Close Partner",
    "romantic": "🌹 Romantic",
    "naughty": "😜 Playful",
}
PERSONAL_TITLE = "Your Personal SYNVA"
_LANG_PER_PAGE = 10


def _on(v: bool) -> str:
    return "ON ✅" if v else "OFF ⛔"


def _hhmm(v: str) -> str:
    return f"{v[:2]}:{v[2:]}"


def _mode_icon(mode: str) -> str:
    return "💕" if mode == "girlfriend" else "💙"


def _tone_label(mode: str, tone: str) -> str:
    if tone == "deep":
        return "💍 Wife" if mode == "girlfriend" else "💍 Husband"
    return TONE_LABEL.get(tone, TONE_LABEL["caring"])


def mark_menu_msg(chat_id: int, user_id: int, msg_id: int | None) -> None:
    if not msg_id:
        return
    if len(_menu_msg_ids) > 5000:
        for k in list(_menu_msg_ids.keys())[:2500]:
            _menu_msg_ids.pop(k, None)
    key = (int(chat_id), int(user_id))
    bucket = _menu_msg_ids.setdefault(key, set())
    if len(bucket) > 25:
        bucket.clear()
    bucket.add(int(msg_id))


def unmark_menu_msg(chat_id: int, user_id: int, msg_id: int | None) -> None:
    if not msg_id:
        return
    bucket = _menu_msg_ids.get((int(chat_id), int(user_id)))
    if bucket:
        bucket.discard(int(msg_id))


def is_menu_msg(chat_id: int, user_id: int, msg_id: int | None) -> bool:
    if not msg_id:
        return False
    return int(msg_id) in _menu_msg_ids.get((int(chat_id), int(user_id)), set())


def personal_chat_buttons() -> dict:
    return ui.keyboard(
        [ui.back("ais_cp_chat_back", "⬅️ Back")],
        [ui.exit_button("ais_ai_exit", "❌ Exit")],
    )


async def _hide_buttons(chat_id: int, msg_id: int | None) -> None:
    if not msg_id:
        return
    try:
        await edit_message_reply_markup(chat_id, msg_id, {"inline_keyboard": []})
    except Exception:
        pass


async def _render(
    chat_id: int,
    msg_id: int | None,
    user_id: int,
    text: str,
    markup: dict,
    *,
    edit: bool = True,
) -> int | None:
    body = f"<blockquote>{text}</blockquote>" if "<blockquote>" not in text else text
    can_edit = edit and msg_id and is_menu_msg(chat_id, user_id, msg_id)
    if can_edit:
        res = await edit_message_text(chat_id, msg_id, body, parse_mode="HTML", reply_markup=markup)
        if res and res.get("ok"):
            mark_menu_msg(chat_id, user_id, msg_id)
            return msg_id
        desc = str((res or {}).get("description", "")).lower()
        if "message is not modified" in desc:
            mark_menu_msg(chat_id, user_id, msg_id)
            return msg_id
    elif msg_id and not is_menu_msg(chat_id, user_id, msg_id):
        await _hide_buttons(chat_id, msg_id)

    res = await send_message(chat_id, body, parse_mode="HTML", reply_markup=markup)
    if res and res.get("ok"):
        new_id = res["result"]["message_id"]
        mark_menu_msg(chat_id, user_id, new_id)
        return new_id
    return None


def _panel_content(mode: str, *, from_prompts: bool = True) -> tuple[str, dict]:
    icon = _mode_icon(mode)
    text = (
        f"{icon} <b>{PERSONAL_TITLE}</b>\n\n"
        "Personal mode is active. Your private companion chats are stored separately from Assistant Mode."
    )
    back_btn = ui.back("ais_cp_panel_back", "⬅️ Back") if from_prompts else ui.close_button()
    markup = ui.keyboard(
        [ui.primary("💬 Start Chat", "ais_cp_start")],
        [ui.primary("⚙️ Settings", "ais_cp_open_settings")],
        [back_btn],
    )
    return text, markup


async def show_panel(
    chat_id: int,
    msg_id: int | None,
    user_id: int,
    mode: str,
    hooks: dict,
    *,
    edit: bool = True,
    from_prompts: bool = True,
) -> int | None:
    text, markup = _panel_content(mode, from_prompts=from_prompts)
    new_id = await _render(chat_id, msg_id, user_id, text, markup, edit=edit)
    sess = hooks["sessions"].get((int(chat_id), int(user_id)))
    if sess is not None and new_id:
        sess["menu_msg_id"] = new_id
        sess["last_btn_msg_id"] = new_id
    return new_id


async def show_hub(
    chat_id: int, msg_id: int | None, user_id: int, hooks: dict, args: str = "", *, edit: bool = False
) -> bool:
    if int(chat_id) <= 0 or int(chat_id) != int(user_id):
        await send_message(
            chat_id,
            "<blockquote>🔒 Personal SYNVA settings are available in private chat only.</blockquote>",
            parse_mode="HTML",
        )
        return True
    if args.strip():
        return await _handle_args(chat_id, msg_id, user_id, args.strip(), hooks)
    lock = await _safe_lock(user_id)
    if lock is None:
        text = (
            f"✨ <b>{PERSONAL_TITLE}</b>\n\nPersonal mode is not active right now.\n"
            "• Use <code>/girlfriend</code> or <code>/boyfriend</code> to start.\n"
            "• Use <code>/ai</code> anytime for SYNVA AI Assistant."
        )
        markup = ui.keyboard([ui.danger("🗑️ Remove Chat History", "ais_cp_del")], [ui.close_button()])
        await _render(chat_id, msg_id, user_id, text, markup, edit=edit)
        return True
    await show_panel(chat_id, msg_id, user_id, lock["mode"], hooks, edit=edit, from_prompts=False)
    return True


async def _safe_lock(user_id: int) -> dict | None:
    try:
        return await mode_lock.get_active(user_id)
    except StorageError:
        return None


def _settings_text(mode: str, s: cs.CompanionSettings, tz: str) -> str:
    icon = _mode_icon(mode)
    quiet = (
        "Disabled"
        if not s.quiet_enabled
        else f"{_hhmm(s.quiet_start.replace(':', ''))} – {_hhmm(s.quiet_end.replace(':', ''))}"
    )
    lang_display = cs.LANGUAGE_LABELS.get(s.language, cs.LANGUAGE_LABELS["auto"])
    return (
        f"⚙️ <b>{icon} {PERSONAL_TITLE} • Settings</b>\n\n"
        f"🔔 Proactive Messages: <b>{_on(s.proactive_enabled)}</b>\n"
        f"⏱️ Check-in Interval: <code>{s.interval_min // 60}h{(s.interval_min % 60) or ''}</code> · max <code>{s.daily_cap}</code>/day\n"
        f"🌙 Quiet Hours: <code>{quiet}</code>\n"
        f"😴 Sleep Reminder: <b>{_on(s.sleep_reminder_enabled)}</b>\n"
        f"☀️ Morning Greeting: <b>{_on(s.morning_enabled)}</b> at <code>{cs.fmt_hhmm(s.morning_min)}</code>\n"
        f"🕒 Timezone: <code>{html.escape(tz)}</code>\n"
        f"🗣️ Language: <b>{lang_display}</b> · Tone: <b>{_tone_label(mode, s.tone)}</b>\n\n"
        "<i>Messages are best-effort and depend on your Telegram notification settings.</i>"
    )


def _settings_markup() -> dict:
    return ui.keyboard(
        [ui.primary("🔔 Proactive", "ais_cp_tg:pro"), ui.primary("😴 Sleep Reminder", "ais_cp_tg:sleep")],
        [ui.primary("☀️ Morning", "ais_cp_tg:morn"), ui.primary("⏰ Wake Time", "ais_cp_mt")],
        [ui.primary("⏱️ Interval", "ais_cp_int"), ui.primary("📈 Daily Max", "ais_cp_cap")],
        [ui.primary("🌙 Quiet Hours", "ais_cp_q"), ui.primary("🕒 Timezone", "ais_cp_tz")],
        [ui.primary("🗣️ Language", "ais_cp_lang"), ui.primary("🎭 Tone", "ais_cp_tone")],
        [ui.danger("🗑️ Remove Chat", "ais_cp_remove_ask")],
        [ui.back("ais_cp_panel", "⬅️ Back")],
    )


async def _show_settings(
    chat_id: int, msg_id: int | None, user_id: int, mode: str, hooks: dict | None = None, *, edit: bool = True
) -> int | None:
    s = await cs.load(user_id, mode)
    tz = await cs.load_timezone(user_id)
    new_id = await _render(chat_id, msg_id, user_id, _settings_text(mode, s, tz), _settings_markup(), edit=edit)
    if hooks and new_id:
        sess = hooks["sessions"].get((int(chat_id), int(user_id)))
        if sess is not None:
            sess["menu_msg_id"] = new_id
            sess["last_btn_msg_id"] = new_id
    return new_id


def _picker(title: str, buttons: list[dict], cols: int = 2) -> tuple[str, dict]:
    return title, ui.keyboard(*ui.grid(buttons, cols), [ui.back("ais_cp_menu", "⬅️ Back")])


def _lang_picker(current_lang: str, page: int = 0) -> tuple[str, dict]:
    lang_items = [(k, v) for k, v in cs.LANGUAGE_LABELS.items() if k != "auto"]
    total_pages = max(1, (len(lang_items) + _LANG_PER_PAGE - 1) // _LANG_PER_PAGE)
    p = max(0, min(total_pages - 1, int(page)))
    chunk = lang_items[p * _LANG_PER_PAGE : (p + 1) * _LANG_PER_PAGE]

    rows = []
    if p == 0:
        rows.append([ui.primary(cs.LANGUAGE_LABELS["auto"], "ais_cp_lang_set:auto")])
    rows.extend(ui.grid([ui.primary(v, f"ais_cp_lang_set:{k}") for k, v in chunk], 2))
    rows.append(ui.pager("ais_cp_lang_p", p, total_pages))
    rows.append([ui.back("ais_cp_menu", "⬅️ Back")])

    cur_label = cs.LANGUAGE_LABELS.get(current_lang, cs.LANGUAGE_LABELS["auto"])
    text = (
        f"🗣️ <b>Chat Language (Page {p + 1}/{total_pages})</b>\n"
        f"Select your preferred language (default is Auto).\n"
        f"Current: <b>{cur_label}</b>"
    )
    return text, ui.keyboard(*rows)


async def handle_callback(cq: dict, chat_id: int, msg_id: int, user_id: int, data: str, hooks: dict) -> bool:
    if not data.startswith("ais_cp_"):
        return False
    cq_id = cq["id"]
    from_id = int((cq.get("from") or {}).get("id") or 0)
    if int(chat_id) <= 0 or int(chat_id) != int(user_id) or from_id != int(user_id):
        await answer_callback_query(cq_id, "🔒 Private chat only.", show_alert=True)
        return True
    try:
        return await _route(cq_id, chat_id, msg_id, user_id, data, hooks)
    except StorageError:
        await answer_callback_query(cq_id, "⚠️ Storage unavailable. Nothing was changed.", show_alert=True)
        return True


async def _route(cq_id: str, chat_id: int, msg_id: int, user_id: int, data: str, hooks: dict) -> bool:
    ans = lambda text="", alert=False: answer_callback_query(cq_id, text, show_alert=alert)  # noqa: E731
    lock = await mode_lock.get_active(user_id)
    mode = lock["mode"] if lock else None

    if data == "ais_cp_hub":
        await ans()
        return await show_hub(chat_id, msg_id, user_id, hooks, edit=True)

    if data.startswith(("ais_cp_del", "ais_cp_dh", "ais_cp_dm", "ais_cp_dc")):
        return await _route_delete(cq_id, chat_id, msg_id, user_id, data, hooks)

    if data == "ais_cp_resume":
        ok = await hooks["resume"](chat_id, msg_id, user_id, edit=True)
        if not ok:
            await ans("⌛ No active Personal SYNVA session found.", True)
        else:
            await ans()
        return True

    if data == "ais_cp_start":
        ok = await hooks["start_chat"](chat_id, msg_id, user_id)
        if not ok:
            await ans("⌛ No active Personal SYNVA session found.", True)
        else:
            await ans("✨ Ready to chat!")
        return True

    if data == "ais_cp_panel_back":
        await ans()
        if "back_to_prompts" in hooks:
            await hooks["back_to_prompts"](chat_id, msg_id, user_id)
            return True
        return await show_hub(chat_id, msg_id, user_id, hooks, edit=True)

    if data == "ais_cp_assistant":
        await ans()
        await hooks["init_assistant"](chat_id, msg_id, user_id)
        return True

    if data == "ais_cp_release":
        released = await hooks["release"](chat_id, user_id)
        await ans("Switched" if released else "No active mode", False)
        await hooks["init_assistant"](chat_id, msg_id, user_id)
        return True

    if mode is None:
        await ans("⌛ This menu has expired.", True)
        return await show_hub(chat_id, msg_id, user_id, hooks, edit=True)

    if data == "ais_cp_panel":
        await ans()
        await show_panel(chat_id, msg_id, user_id, mode, hooks, edit=True, from_prompts=True)
        return True

    if data == "ais_cp_chat_back":
        await ans()
        force_new = not is_menu_msg(chat_id, user_id, msg_id)
        await show_panel(chat_id, msg_id, user_id, mode, hooks, edit=not force_new, from_prompts=True)
        return True

    if data == "ais_cp_remove_ask":
        await ans()
        token = _new_pending(user_id, "remove_all", mode)
        icon = _mode_icon(mode)
        await _render(
            chat_id,
            msg_id,
            user_id,
            (
                f"⚠️ <b>Remove Chat History?</b>\n\n"
                f"This will permanently delete all conversation history for <b>{icon} {PERSONAL_TITLE}</b>.\n"
                f"Your SYNVA AI Assistant chats will not be affected.\n"
                f"<i>Confirmation expires in {CONFIRM_TTL_SEC // 60} minutes.</i>"
            ),
            ui.keyboard(
                [ui.danger("🗑️ Yes, Remove All History", f"ais_cp_remove_ok:{mode}:{token}")],
                [ui.cancel("ais_cp_menu")],
            ),
            edit=True,
        )
        return True

    if data.startswith("ais_cp_remove_ok:"):
        parts = data.split(":")
        pend = _pending.get(user_id)
        if (
            len(parts) != 3
            or not pend
            or pend["kind"] != "remove_all"
            or pend["token"] != parts[2]
            or pend["mode"] != parts[1]
            or pend["exp"] < time.time()
        ):
            _pending.pop(user_id, None)
            await ans("⌛ Confirmation expired. Please try again.", True)
            await _show_settings(chat_id, msg_id, user_id, mode, hooks, edit=True)
            return True
        _pending.pop(user_id, None)
        target_mode = parts[1]
        await cp_history.delete(user_id, target_mode)
        sess = hooks["sessions"].get((int(chat_id), int(user_id)))
        if sess and sess.get("companion") and sess.get("mode") == target_mode:
            sess["history"] = []
        await ans("🗑️ Personal chat history removed!")
        await _render(
            chat_id,
            msg_id,
            user_id,
            f"✅ <b>Chat History Removed</b>\n\nAll conversation history for <b>{PERSONAL_TITLE}</b> has been permanently deleted.",
            ui.keyboard(
                [ui.primary("💬 Start Chat", "ais_cp_start")],
                [ui.back("ais_cp_menu", "⬅️ Back")],
            ),
            edit=True,
        )
        return True

    if data == "ais_cp_back":
        await ans()
        await show_panel(chat_id, msg_id, user_id, mode, hooks, edit=True, from_prompts=True)
        return True

    s = await cs.load(user_id, mode)

    if data in ("ais_cp_open_settings", "ais_cp_menu"):
        await ans()
        await _show_settings(chat_id, msg_id, user_id, mode, hooks, edit=True)
        return True

    if data == "ais_cp_lang" or data.startswith("ais_cp_lang_p:"):
        raw_p = data.split(":", 1)[1] if ":" in data else "0"
        page = int(raw_p) if raw_p.isdigit() else 0
        await ans()
        text, markup = _lang_picker(s.language, page)
        await _render(chat_id, msg_id, user_id, text, markup, edit=True)
        return True

    if data.startswith("ais_cp_tg:"):
        which = data.split(":", 1)[1]
        if which == "pro":
            s.proactive_enabled = not s.proactive_enabled
            s.blocked = False
        elif which == "sleep":
            s.sleep_reminder_enabled = not s.sleep_reminder_enabled
        elif which == "morn":
            s.morning_enabled = not s.morning_enabled
        else:
            await ans("Invalid option.", True)
            return True
        await cs.save(user_id, mode, s)
        await ans("Saved ✅")
        await _show_settings(chat_id, msg_id, user_id, mode, hooks, edit=True)
        return True

    picks: dict[str, tuple[str, list[dict], int]] = {
        "ais_cp_int": (
            "⏱️ <b>Check-in Interval</b>\nChoose how often proactive check-ins may be sent.",
            [ui.primary(f"{m // 60}h", f"ais_cp_int_set:{m}") for m in INTERVALS],
            2,
        ),
        "ais_cp_cap": (
            "📈 <b>Daily Check-in Limit</b>\nChoose the maximum check-ins per day.",
            [ui.primary(str(n), f"ais_cp_cap_set:{n}") for n in CAPS],
            2,
        ),
        "ais_cp_q": (
            "🌙 <b>Quiet Hours</b>\nNo proactive messages will be sent during this window.",
            [ui.primary(label, f"ais_cp_q_set:{k}") for k, label in QUIET_PRESETS.items()],
            1,
        ),
        "ais_cp_mt": (
            "⏰ <b>Morning Greeting Time</b>\nScheduled after your quiet hours end.",
            [ui.primary(_hhmm(t), f"ais_cp_mt_set:{t}") for t in MORNING_TIMES],
            2,
        ),
        "ais_cp_tz": (
            "🕒 <b>Your Timezone</b>\nSelect your city or use <code>/companion tz Area/City</code>.",
            [ui.primary(z.split("/")[-1].replace("_", " "), f"ais_cp_tz_set:{i}") for i, z in enumerate(cs.TZ_SHORTLIST)],
            2,
        ),
        "ais_cp_tone": (
            (
                f"🎭 <b>Tone</b>\n"
                f"Choose how {PERSONAL_TITLE} responds to you.\n"
                f"Current: <b>{_tone_label(mode, s.tone)}</b>"
            ),
            [ui.primary(_tone_label(mode, k), f"ais_cp_tone_set:{k}") for k in cs.TONES],
            2,
        ),
    }
    if data in picks:
        await ans()
        title, buttons, cols = picks[data]
        text, markup = _picker(title, buttons, cols=cols)
        await _render(chat_id, msg_id, user_id, text, markup, edit=True)
        return True

    if data.startswith("ais_cp_tz_set:") and data.split(":")[1].isdigit():
        idx = int(data.split(":")[1])
        if idx < len(cs.TZ_SHORTLIST):
            await cs.save_timezone(user_id, cs.TZ_SHORTLIST[idx])
            await ans("Saved ✅")
            await _show_settings(chat_id, msg_id, user_id, mode, hooks, edit=True)
            return True

    changed = True
    if data.startswith("ais_cp_int_set:") and data.split(":")[1].isdigit() and int(data.split(":")[1]) in INTERVALS:
        s.interval_min = int(data.split(":")[1])
    elif data.startswith("ais_cp_cap_set:") and data.split(":")[1].isdigit() and int(data.split(":")[1]) in CAPS:
        s.daily_cap = int(data.split(":")[1])
    elif data.startswith("ais_cp_q_set:") and data.split(":")[1] in QUIET_PRESETS:
        k = data.split(":")[1]
        if k == "off":
            s.quiet_start = s.quiet_end = "00:00"
        else:
            s.quiet_start, s.quiet_end = f"{k[:2]}:{k[2:4]}", f"{k[5:7]}:{k[7:9]}"
    elif data.startswith("ais_cp_mt_set:") and data.split(":")[1] in MORNING_TIMES:
        t = data.split(":")[1]
        s.morning_time = f"{t[:2]}:{t[2:]}"
    elif data.startswith("ais_cp_lang_set:") and data.split(":")[1] in cs.LANGUAGES:
        s.language = data.split(":")[1]
    elif data.startswith("ais_cp_tone_set:") and data.split(":")[1] in cs.TONES:
        s.tone = data.split(":")[1]
    else:
        changed = False
    if not changed:
        await ans("⌛ That option is no longer valid.", True)
        return True
    await cs.save(user_id, mode, s)
    await ans("Saved ✅")
    await _show_settings(chat_id, msg_id, user_id, mode, hooks, edit=True)
    return True


def _new_pending(user_id: int, kind: str, mode: str) -> str:
    now = time.time()
    if len(_pending) > 1000:
        expired = [uid for uid, item in _pending.items() if item.get("exp", 0) < now]
        for uid in expired:
            _pending.pop(uid, None)
        if len(_pending) > 2000:
            for uid in list(_pending.keys())[:1000]:
                _pending.pop(uid, None)
    token = secrets.token_hex(4)
    _pending[user_id] = {"kind": kind, "mode": mode, "token": token, "exp": now + CONFIRM_TTL_SEC}
    return token


async def _route_delete(cq_id, chat_id, msg_id, user_id, data, hooks) -> bool:
    ans = lambda text="", alert=False: answer_callback_query(cq_id, text, show_alert=alert)  # noqa: E731
    if data == "ais_cp_del":
        await ans()
        rows = []
        for m in repo.COMPANION_MODES:
            icon = _mode_icon(m)
            tag = "Girlfriend" if m == "girlfriend" else "Boyfriend"
            rows.append([ui.danger(f"🗑️ {icon} Remove {tag} Chat History", f"ais_cp_dh:{m}")])
            rows.append([ui.danger(f"🧠 {icon} Clear {tag} Memories", f"ais_cp_dm:{m}")])
        rows.append([ui.back("ais_cp_hub", "⬅️ Back")])
        await _render(
            chat_id,
            msg_id,
            user_id,
            f"🗑️ <b>Remove {PERSONAL_TITLE} Data</b>\n\nAssistant chats are not affected. Nothing is deleted until you confirm.",
            ui.keyboard(*rows),
            edit=True,
        )
        return True

    if data.startswith(("ais_cp_dh:", "ais_cp_dm:")):
        kind = "h" if data.startswith("ais_cp_dh:") else "m"
        mode = data.split(":", 1)[1]
        if mode not in repo.COMPANION_MODES:
            await ans("Invalid option.", True)
            return True
        token = _new_pending(user_id, kind, mode)
        icon = _mode_icon(mode)
        what = "all conversation history" if kind == "h" else "all saved personal notes"
        await ans()
        await _render(
            chat_id,
            msg_id,
            user_id,
            f"⚠️ <b>Confirm Removal</b>\n\nPermanently delete {what} for <b>{icon} {PERSONAL_TITLE}</b>?\nThis cannot be undone.\n<i>Expires in {CONFIRM_TTL_SEC // 60} minutes.</i>",
            ui.keyboard(
                [ui.danger("🗑️ Yes, Delete Permanently", f"ais_cp_dc:{kind}:{mode}:{token}")],
                [ui.cancel("ais_cp_del")],
            ),
            edit=True,
        )
        return True

    if data.startswith("ais_cp_dc:"):
        parts = data.split(":")
        pend = _pending.get(user_id)
        if (
            len(parts) != 4
            or not pend
            or pend["token"] != parts[3]
            or pend["kind"] != parts[1]
            or pend["mode"] != parts[2]
            or pend["exp"] < time.time()
        ):
            _pending.pop(user_id, None)
            await ans("⌛ Confirmation expired. Please try again.", True)
            return True
        _pending.pop(user_id, None)
        kind, mode = parts[1], parts[2]
        if kind == "h":
            await cp_history.delete(user_id, mode)
            sess = hooks["sessions"].get((int(chat_id), int(user_id)))
            if sess and sess.get("companion") and sess.get("mode") == mode:
                sess["history"] = []
        else:
            await cp_memory.forget_all(user_id, mode)
        icon = _mode_icon(mode)
        await ans("🗑️ Deleted")
        await _render(
            chat_id,
            msg_id,
            user_id,
            f"✅ <b>Removed.</b> {'Chat history' if kind == 'h' else 'Saved notes'} for {icon} {PERSONAL_TITLE} deleted.",
            ui.keyboard([ui.back("ais_cp_del", "⬅️ Back")], [ui.close_button()]),
            edit=True,
        )
        return True
    await ans("Unknown option.", True)
    return True


async def _handle_args(chat_id, msg_id, user_id, args: str, hooks: dict) -> bool:
    lock = await _safe_lock(user_id)
    parts = args.split(None, 1)
    key, val = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")

    async def say(text: str) -> bool:
        await send_message(chat_id, f"<blockquote>{text}</blockquote>", parse_mode="HTML")
        return True

    if key == "tz":
        tz = await cs.save_timezone(user_id, val)
        return await say(
            f"🕒 Timezone set to <code>{html.escape(tz)}</code>."
            if tz
            else "⚠️ Unknown timezone. Use an IANA name such as <code>Asia/Dhaka</code>."
        )
    if lock is None:
        return await say("ℹ️ Start <code>/girlfriend</code> or <code>/boyfriend</code> first.")
    mode = lock["mode"]
    s = await cs.load(user_id, mode)
    if key == "quiet" and "-" in val:
        a, _, b = val.partition("-")
        if cs.parse_hhmm(a.strip()) is None or cs.parse_hhmm(b.strip()) is None:
            return await say("⚠️ Use 24h format: <code>/companion quiet 00:00-07:00</code>")
        s.quiet_start, s.quiet_end = a.strip().zfill(5), b.strip().zfill(5)
    elif key == "morning" and cs.parse_hhmm(val) is not None:
        s.morning_time = val.zfill(5)
    elif key == "name":
        s.companion_name = val
    elif key == "interval" and val.isdigit():
        s.interval_min = int(val)
    else:
        return await say(
            "Options: <code>tz Area/City</code> · <code>quiet 00:00-07:00</code> · <code>morning 07:30</code> · <code>interval 180</code> · <code>name Luna</code>"
        )
    s = await cs.save(user_id, mode, s)
    return await say("✅ Saved. Use <code>/companion</code> to review settings.")
