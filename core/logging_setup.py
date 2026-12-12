"""Structured logging with automatic secret redaction.

Every log record passes through :class:`RedactingFilter`, so a secret that leaks into an
exception message or a URL is scrubbed before it reaches any handler.
"""
from __future__ import annotations

import json
import logging
import sys
import time

from core import config


class RedactingFilter(logging.Filter):
    """Scrub secrets from the formatted message, arguments and exception text."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # malformed %-format args must never break logging
            message = str(record.msg)
        record.msg = config.redact_secret(message)
        record.args = ()
        if record.exc_info:
            # Render now so the traceback text can be redacted as well.
            record.exc_text = config.redact_secret(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = config.redact_secret(record.exc_text)
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + "Z",
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_text:
            payload["exc"] = record.exc_text
        extra = getattr(record, "ctx", None)
        if isinstance(extra, dict):
            payload["ctx"] = extra
        return json.dumps(payload, ensure_ascii=False)


_configured = False


def setup_logging(force: bool = False) -> None:
    """Idempotently configure root logging (text or JSON via LOG_FORMAT)."""
    global _configured
    if _configured and not force:
        return
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    handler = logging.StreamHandler(sys.stdout)
    if config.LOG_FORMAT == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter())
    root.addHandler(handler)
    root.setLevel(getattr(logging, config.LOG_LEVEL, logging.INFO))
    # Third-party libraries can log full request URLs; keep them quiet.
    for noisy in ("aiohttp.access", "pyrogram", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _configured = True


def log_ctx(logger: logging.Logger, level: int, msg: str, **ctx) -> None:
    """Log *msg* with structured context (visible in JSON mode)."""
    logger.log(level, msg, extra={"ctx": {k: config.redact_secret(str(v)) for k, v in ctx.items()}})
