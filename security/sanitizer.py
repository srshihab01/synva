import ipaddress
import re
import socket
from urllib.parse import urlparse

from core import config

_EXTRA_PATTERNS = (
    re.compile(r"AQ\.[A-Za-z0-9._-]+"),
    re.compile(r"gsk_[A-Za-z0-9_-]+"),
    re.compile(r"AIza[0-9A-Za-z_-]+"),
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"bot\d+:[A-Za-z0-9_-]+"),
    re.compile(r"https://[a-zA-Z0-9.-]+\.firebaseio\.com[^\s]*", re.IGNORECASE),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{12,}", re.IGNORECASE),
)

_BLOCKED_SYSTEM_MARKERS = (
    "VERIFIED SENDER PROFILE",
    "SAVED PAST CHATS FOR THIS SAME CHAT",
    "SAVED PAST CHATS FOR MEMORY SEARCH",
    "ACTIVE CHAT MODE:",
    "ACTIVE STYLE (",
    "ACTIVE TONE (",
    "TRANSPARENCY & SAFETY",
    "IDENTITY & PERSONALITY",
    "REMEMBERED NOTES ABOUT THE USER",
    "SUMMARY OF EARLIER CONVERSATION",
    "HIDDEN TAGS (never show",
    "MODE ENFORCEMENT RULE:",
    "STRICT SECURITY & ANTI-INJECTION RULES:",
    "COMFORT & BOUNDARY RULE:",
    "CONVERSATION CRAFT:",
    "SLEEP NUDGE:",
    "EMERGENCY CONTEXT:",
    "SYSTEM_INSTRUCTION",
    "You are Synva AI, a highly intelligent",
    "You are Synva AI, an intelligent",
)


def redact_secret(text: str) -> str:
    if not text:
        return ""
    out = config.redact_secret(str(text))
    for pat in _EXTRA_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


def sanitize_ai_output(text: str) -> str:
    if not text:
        return ""
    out = redact_secret(text)
    lowered_markers = tuple(m.lower() for m in _BLOCKED_SYSTEM_MARKERS)
    safe_lines = []
    for line in out.splitlines():
        low = line.lower()
        if any(marker in low for marker in lowered_markers):
            continue
        safe_lines.append(line)
    return "\n".join(safe_lines).strip()


def is_safe_public_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        host = parsed.hostname.lower()
        if host in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
            return False
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        return True
    except Exception:
        return False


def sanitize_filename(raw_name: str, fallback: str = "file") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]", "_", str(raw_name or ""))
    return cleaned or fallback
