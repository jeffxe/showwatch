"""Redaction of sensitive data from logs and HTML dumps.

ShowWatch never asks for or types credentials, but pages and logs could still
contain them (e.g. a masked card the site echoes back). Defense in depth.
"""
from __future__ import annotations

import re
from typing import Any

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # 13-19 digit card-like runs (with optional spaces/dashes)
    (re.compile(r"\b(?:\d[ -]?){12,18}\d\b"), "[REDACTED-CARD]"),
    # OTP / PIN / CVV followed by digits
    (re.compile(r"(?i)\b(otp|one[- ]time password|pin|upi pin|cvv|cvc)\b([^\d<>]{0,16}?)\d{3,8}\b"), r"\1\2[REDACTED]"),
    # password=..., "password": "..."
    (re.compile(r"(?i)(pass(?:word)?|pwd|secret|token)([\"']?\s*[:=]\s*[\"']?)[^\s\"'&,}]+"), r"\1\2[REDACTED]"),
    # Telegram bot tokens: 123456789:AA...
    (re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"), "[REDACTED-BOT-TOKEN]"),
]

_SENSITIVE_KEYS = {"password", "otp", "pin", "upi_pin", "cvv", "cvc", "card_number", "token", "bot_token"}

# <input ... value="..."> : drop every input value from dumps
_INPUT_VALUE = re.compile(r"(<input\b[^>]*?\bvalue\s*=\s*)([\"']).*?\2", re.IGNORECASE | re.DOTALL)


def redact_text(text: str) -> str:
    for pat, repl in _PATTERNS:
        text = pat.sub(repl, text)
    return text


def redact_html(html: str) -> str:
    html = _INPUT_VALUE.sub(r'\1"[REDACTED]"', html)
    return redact_text(html)


def redact_obj(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: ("[REDACTED]" if str(k).lower() in _SENSITIVE_KEYS else redact_obj(v))
            for k, v in obj.items()
        }
    if isinstance(obj, (list, tuple)):
        return type(obj)(redact_obj(v) for v in obj)
    if isinstance(obj, str):
        return redact_text(obj)
    return obj


def structlog_processor(_logger: Any, _method: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    res: dict[str, Any] = redact_obj(event_dict)
    return res
