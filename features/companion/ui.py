from __future__ import annotations

import html
import secrets
import time

from core import mode_lock, ui
from core import repository as repo
from core.storage import StorageError
from core.telegram_api import answer_callback_query, edit_message_text, send_message
from features.companion import history as cp_history
from features.companion import memory as cp_memory
from features.companion import settings as cs

CONFIRM_TTL_SEC = 120
_pending: dict[int, dict] = {}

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
LANG_LABEL = {"auto": "🌐 Auto", "en": "🇬🇧 English", "bn": "🇧🇩 বাংলা", "banglish": "💬 Banglish"}
TONE_LABEL = {
    "normal": "🙂 Normal",
    "caring": "🫂 Caring",
    "deep": "💍 Wife / Husband",
    "romantic": "🌹 Romantic",
    "naughty": "😜 Dustami",
}
MODE_LABEL = {"girlfriend": ("💕", "Girlfriend"), "boyfriend": ("💙", "Boyfriend")}


def _on(v: bool) -> str:
    return "ON ✅" if v else "OFF ⛔"


def _hhmm(v: str) -> str:
    return f"{v[:2]}:{v[2:]}"


def _tone_label(mode: str, tone: str) -> str:
    if tone == "deep":
        return "💍 Wife" if mode == "girlfriend" else "💍 Husband"
    return TONE_LABEL.get(tone, TONE_LABEL["caring"])


async def _render(chat_id: int, msg_id: int | None, text: str, markup: dict, *, edit: bool = True) -> None:
    body = f"<blockquote>{text}</blockquote>" if "<blockquote>" not in text else text
    if edit and msg_id:
        res = await edit_message_text(chat_id, msg_id, body, parse_mode="HTML", reply_markup=markup)
        if res and res.get("ok"):
            return
        desc = str((res or {}).get("description", "")).lower()
        if "message is not modified" in desc:
            return
    await send_message(chat_id, body, parse_mode="HTML", reply_markup=markup)


async def show_hub(
    chat_id: int, msg_id: int | None, user_id: int, hooks: dict, args: str = "", *, edit: bool = False
) -> bool:
    if chat_id != user_id:
        await send_message(
            chat_id, "<blockquote>🔒 Companion settings are available in private chat only.</blockquote>", parse_mode="HTML"
        )
        return True
    if args.strip():
        return await _handle_args(chat_id, msg_id, user_id, args.strip(), hooks)
    lock = await _safe_lock(user_id)
    if lock is None:
        text = (
            "💞 <b>Companion Hub</b>\n\nNo companion mode is active.\n"
            "• <code>/girlfriend</code> or <code>/boyfriend</code> starts one (only one at a time).\n"
            "• Every new chat starts in Assistant Mode."
        )
        rows = [[ui.danger("🗑️ Delete Companion Data", "ais_cp_del")], [ui.close_button()]]
    else:
        icon, label = MODE_LABEL[lock["mode"]]
        text = (
            f"💞 <b>Companion Hub</b>\n\n{icon} <b>{label} Mode</b> is active. "
            "Its history is stored separately from Assistant chats."
        )
        rows = [
            [ui.primary(f"▶️ Resume {label} chat", "ais_cp_resume")],
            [ui.primary("⚙️ Settings", "ais_cp_menu")],
            [ui.danger("🗑️ Delete Companion Data", "ais_cp_del")],
            [ui.close_button()],
        ]
    await _render(chat_id, msg_id, text, ui.keyboard(*rows), edit=edit)
    return True


async def _safe_lock(user_id: int) -> dict | None:
    try:
        return await mode_lock.get_active(user_id)
    except StorageError:
        return None


def _settings_text(mode: str, s: cs.CompanionSettings, tz: str) -> str:
    icon, label = MODE_LABEL[mode]
    quiet = (
        "Disabled"
        if not s.quiet_enabled
        else f"{_hhmm(s.quiet_start.replace(':', ''))} – {_hhmm(s.quiet_end.replace(':', ''))}"
    )
    return (
        f"⚙️ <b>{icon} {label} Settings</b>\n\n"
        f"🔔 Proactive messages: <b>{_on(s.proactive_enabled)}</b>\n"
        f"⏱️ Check-in interval: <code>{s.interval_min // 60}h{(s.interval_min % 60) or ''}</code> · max <code>{s.daily_cap}</code>/day\n"
        f"🌙 Quiet hours: <code>{quiet}</code>\n"
        f"😴 Sleep reminder: <b>{_on(s.sleep_reminder_enabled)}</b>\n"
        f"☀️ Morning greeting: <b>{_on(s.morning_enabled)}</b> at <code>{cs.fmt_hhmm(s.morning_min)}</code>\n"
        f"🕒 Timezone: <code>{html.escape(tz)}</code>\n"
        f"🗣️ Language: <b>{LANG_LABEL.get(s.language, LANG_LABEL['auto'])}</b> · Mode: <b>{_tone_label(mode, s.tone)}</b>\n\n"
        "<i>Messages are best-effort: Telegram notifications may be delayed or muted on your device, "
        "and I can't wake you or make you sleep.</i>"
    )


def _settings_markup() -> dict:
    return ui.keyboard(
        [ui.primary("🔔 Proactive", "ais_cp_tg:pro"), ui.primary("😴 Sleep reminder", "ais_cp_tg:sleep")],
        [ui.primary("☀️ Morning", "ais_cp_tg:morn"), ui.primary("⏰ Wake time", "ais_cp_mt")],
        [ui.primary("⏱️ Interval", "ais_cp_int"), ui.primary("📈 Daily max", "ais_cp_cap")],
        [ui.primary("🌙 Quiet hours", "ais_cp_q"), ui.primary("🕒 Timezone", "ais_cp_tz")],
        [ui.primary("🗣️ Language", "ais_cp_lang"), ui.primary("🎭 Mode / Tone", "ais_cp_tone")],
        [ui.primary("🔓 Release Mode", "ais_cp_release")],
        [ui.back("ais_cp_back")],
    )


async def _show_settings(chat_id, msg_id, user_id, mode) -> None:
    s = await cs.load(user_id, mode)
    tz = await cs.load_timezone(user_id)
    await _render(chat_id, msg_id, _settings_text(mode, s, tz), _settings_markup())


def _picker(title: str, buttons: list[dict], cols: int = 2) -> tuple[str, dict]:
    return title, ui.keyboard(*ui.grid(buttons, cols), [ui.back("ais_cp_menu")])


async def handle_callback(cq: dict, chat_id: int, msg_id: int, user_id: int, data: str, hooks: dict) -> bool:
    if not data.startswith("ais_cp_"):
        return False
    cq_id = cq["id"]
    if chat_id != user_id:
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
        await ans()
        if not await hooks["resume"](chat_id, msg_id, user_id):
            await ans("⌛ No active companion to resume.", True)
        return True
    if data == "ais_cp_release":
        released = await hooks["release"](chat_id, user_id)
        await ans("🔓 Released" if released else "No active companion", False)
        await _render(
            chat_id,
            msg_id,
            "🔓 <b>Companion mode released.</b>\nYour history is kept. You can now start <code>/girlfriend</code> or <code>/boyfriend</code> again, and new chats stay in Assistant Mode.",
            ui.keyboard([ui.primary("🤖 Start Assistant Chat", "ais_cp_assistant")], [ui.close_button()]),
        )
        return True
    if data == "ais_cp_assistant":
        await ans()
        await hooks["init_assistant"](chat_id, msg_id, user_id)
        return True

    if mode is None:
        await ans("⌛ This menu expired - no companion mode is active.", True)
        return await show_hub(chat_id, msg_id, user_id, hooks, edit=True)

    if data == "ais_cp_back":
        await ans()
        sess = hooks["sessions"].get((chat_id, user_id))
        if sess and sess.get("companion"):
            from features.ai.chat import _companion_buttons

            icon, label = MODE_LABEL[mode]
            await _render(
                chat_id, msg_id, f"{icon} <b>{label} Mode</b> — chat below. 🤖 AI companion.", _companion_buttons()
            )
            return True
        return await show_hub(chat_id, msg_id, user_id, hooks, edit=True)

    s = await cs.load(user_id, mode)

    if data == "ais_cp_menu":
        await ans()
        await _show_settings(chat_id, msg_id, user_id, mode)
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
            await ans("Unknown option", True)
            return True
        await cs.save(user_id, mode, s)
        await ans("Saved ✅")
        await _show_settings(chat_id, msg_id, user_id, mode)
        return True

    picks: dict[str, tuple[str, list[dict], int]] = {
        "ais_cp_int": (
            "⏱️ <b>How often may I check in?</b>\nMessages are spread out and capped per day.",
            [ui.primary(f"{m // 60}h", f"ais_cp_int_set:{m}") for m in INTERVALS],
            2,
        ),
        "ais_cp_cap": (
            "📈 <b>Maximum check-ins per day</b>\nChoose how many proactive check-ins you'd like.",
            [ui.primary(str(n), f"ais_cp_cap_set:{n}") for n in CAPS],
            2,
        ),
        "ais_cp_q": (
            "🌙 <b>Quiet hours</b>\nNo ordinary messages are sent during this window.",
            [ui.primary(label, f"ais_cp_q_set:{k}") for k, label in QUIET_PRESETS.items()],
            1,
        ),
        "ais_cp_mt": (
            "⏰ <b>Preferred morning message time</b>\nNever earlier than quiet hours end.",
            [ui.primary(_hhmm(t), f"ais_cp_mt_set:{t}") for t in MORNING_TIMES],
            2,
        ),
        "ais_cp_tz": (
            "🕒 <b>Your timezone</b>\nChoose a city or type <code>/companion tz Area/City</code>.",
            [ui.primary(z.split("/")[-1].replace("_", " "), f"ais_cp_tz_set:{i}") for i, z in enumerate(cs.TZ_SHORTLIST)],
            2,
        ),
        "ais_cp_lang": (
            f"🗣️ <b>Chat Language</b>\nChoose your preferred language.\nCurrent: <b>{LANG_LABEL.get(s.language, LANG_LABEL['auto'])}</b>",
            [ui.primary(v, f"ais_cp_lang_set:{k}") for k, v in LANG_LABEL.items()],
            2,
        ),
        "ais_cp_tone": (
            f"🎭 <b>Relationship Style & Tone</b>\nChoose how Synva AI talks and behaves with you.\nCurrent: <b>{_tone_label(mode, s.tone)}</b>",
            [ui.primary(_tone_label(mode, k), f"ais_cp_tone_set:{k}") for k in cs.TONES],
            2,
        ),
    }
    if data in picks:
        await ans()
        title, buttons, cols = picks[data]
        text, markup = _picker(title, buttons, cols=cols)
        await _render(chat_id, msg_id, text, markup)
        return True

    if data.startswith("ais_cp_tz_set:") and data.split(":")[1].isdigit():
        idx = int(data.split(":")[1])
        if idx < len(cs.TZ_SHORTLIST):
            await cs.save_timezone(user_id, cs.TZ_SHORTLIST[idx])
            await ans("Saved ✅")
            await _show_settings(chat_id, msg_id, user_id, mode)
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
        await ans("⌛ That option isn't valid anymore.", True)
        return True
    await cs.save(user_id, mode, s)
    await ans("Saved ✅")
    await _show_settings(chat_id, msg_id, user_id, mode)
    return True


def _new_pending(user_id: int, kind: str, mode: str) -> str:
    if len(_pending) > 2000:
        _pending.clear()
    token = secrets.token_hex(3)
    _pending[user_id] = {"kind": kind, "mode": mode, "token": token, "exp": time.time() + CONFIRM_TTL_SEC}
    return token


async def _route_delete(cq_id, chat_id, msg_id, user_id, data, hooks) -> bool:
    ans = lambda text="", alert=False: answer_callback_query(cq_id, text, show_alert=alert)  # noqa: E731
    if data == "ais_cp_del":
        await ans()
        rows = []
        for mode, (icon, label) in MODE_LABEL.items():
            rows.append([ui.danger(f"🗑️ {icon} {label} chat history", f"ais_cp_dh:{mode}")])
            rows.append([ui.danger(f"🧠 {icon} {label} memories", f"ais_cp_dm:{mode}")])
        rows.append([ui.back("ais_cp_hub")])
        await _render(
            chat_id,
            msg_id,
            "🗑️ <b>Delete Companion Data</b>\n\nThis menu is separate from Assistant chat clearing. Nothing is deleted until you confirm on the next screen.",
            ui.keyboard(*rows),
        )
        return True

    if data.startswith(("ais_cp_dh:", "ais_cp_dm:")):
        kind = "h" if data.startswith("ais_cp_dh:") else "m"
        mode = data.split(":", 1)[1]
        if mode not in repo.COMPANION_MODES:
            await ans("Invalid option", True)
            return True
        token = _new_pending(user_id, kind, mode)
        icon, label = MODE_LABEL[mode]
        what = "the entire conversation history" if kind == "h" else "everything I remember about you"
        await ans()
        await _render(
            chat_id,
            msg_id,
            f"⚠️ <b>Confirm deletion</b>\n\nPermanently delete {what} for <b>{icon} {label}</b>?\nThis cannot be undone. Your Assistant chats are not affected.\n<i>Expires in {CONFIRM_TTL_SEC // 60} minutes.</i>",
            ui.keyboard(
                [ui.danger("🗑️ Yes, delete permanently", f"ais_cp_dc:{kind}:{mode}:{token}")],
                [ui.cancel("ais_cp_del")],
            ),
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
            await ans("⌛ This confirmation expired. Open the menu again.", True)
            return True
        _pending.pop(user_id, None)
        kind, mode = parts[1], parts[2]
        if kind == "h":
            await cp_history.delete(user_id, mode)
            sess = hooks["sessions"].get((chat_id, user_id))
            if sess and sess.get("companion") and sess.get("mode") == mode:
                sess["history"] = []
        else:
            await cp_memory.forget_all(user_id, mode)
        icon, label = MODE_LABEL[mode]
        await ans("🗑️ Deleted")
        await _render(
            chat_id,
            msg_id,
            f"✅ <b>Deleted.</b> {'Conversation history' if kind == 'h' else 'Memories'} for {icon} {label} removed.",
            ui.keyboard([ui.back("ais_cp_del")], [ui.close_button()]),
        )
        return True
    await ans("Unknown option", True)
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
