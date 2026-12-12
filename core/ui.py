"""Button design system.

Telegram (Bot API 9.4+) supports a per-button ``style`` field with exactly three values:
``primary`` (blue), ``success`` (green) and ``danger`` (red). Arbitrary colours are NOT
supported, so this module maps three *semantic* categories onto those styles:

* PRIMARY - main actions and navigation (including every Back button)
* SUCCESS - confirmations and positive results
* DANGER  - deletion, cancellation, exit and other destructive actions

Always build keyboards through these helpers so labels, emojis and styles stay uniform.
"""
from __future__ import annotations

from typing import Any

PRIMARY = "primary"
SUCCESS = "success"
DANGER = "danger"
VALID_STYLES = (PRIMARY, SUCCESS, DANGER)

# Telegram limits callback_data to 1-64 bytes.
MAX_CALLBACK_BYTES = 64

Button = dict[str, Any]
Row = list[Button]


def _cb(data: str) -> str:
    if len(data.encode("utf-8")) > MAX_CALLBACK_BYTES:
        raise ValueError(f"callback_data exceeds {MAX_CALLBACK_BYTES} bytes: {data!r}")
    return data


def button(text: str, callback_data: str, style: str = PRIMARY) -> Button:
    if style not in VALID_STYLES:
        raise ValueError(f"invalid button style: {style!r}")
    return {"text": text, "callback_data": _cb(callback_data), "style": style}


def primary(text: str, callback_data: str) -> Button:
    return button(text, callback_data, PRIMARY)


def success(text: str, callback_data: str) -> Button:
    return button(text, callback_data, SUCCESS)


def danger(text: str, callback_data: str) -> Button:
    return button(text, callback_data, DANGER)


def url_button(text: str, url: str, style: str = PRIMARY) -> Button:
    if style not in VALID_STYLES:
        raise ValueError(f"invalid button style: {style!r}")
    return {"text": text, "url": url, "style": style}


def back(callback_data: str, label: str = "🔙 Back") -> Button:
    """Back navigation is a PRIMARY action."""
    return primary(label, callback_data)


def cancel(callback_data: str, label: str = "❌ Cancel") -> Button:
    return danger(label, callback_data)


def exit_button(callback_data: str, label: str = "🚪 Exit") -> Button:
    return danger(label, callback_data)


def close_button() -> Button:
    return danger("🗑️ Close", "close_msg")


def confirm(callback_data: str, label: str = "✅ Confirm") -> Button:
    return success(label, callback_data)


def keyboard(*rows: Row | Button | None) -> dict[str, list[Row]]:
    """Build an inline keyboard; bare buttons become single-button rows, empties are dropped."""
    out: list[Row] = []
    for row in rows:
        if not row:
            continue
        out.append([row] if isinstance(row, dict) else list(row))
    return {"inline_keyboard": out}


def grid(buttons: list[Button], per_row: int = 2) -> list[Row]:
    """Lay buttons out in balanced rows."""
    per_row = max(1, per_row)
    return [buttons[i : i + per_row] for i in range(0, len(buttons), per_row)]


def pager(prefix: str, page: int, total_pages: int, home: str | None = None) -> Row:
    """Prev / page-indicator / Next row; ``prefix`` is formatted as ``f'{prefix}:{page}'``."""
    row: Row = []
    if page > 0:
        row.append(primary("⬅️ Prev", f"{prefix}:{page - 1}"))
    row.append(primary(f"{page + 1}/{max(total_pages, 1)}", f"{prefix}:{page}"))
    if page + 1 < total_pages:
        row.append(primary("Next ➡️", f"{prefix}:{page + 1}"))
    return row


def iter_buttons(markup: dict | None):
    """Yield every button of an inline keyboard (used by tests and audits)."""
    for row in (markup or {}).get("inline_keyboard", []):
        yield from row
