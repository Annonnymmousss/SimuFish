"""Credential patterns, shared by prompt scrubbing and log redaction.

Lives in `core` so both the logging pipeline (here) and the model middleware
(`app.agents.middleware.scrub_secrets`) apply the same list: a key that is
scrubbed from a prompt must not reappear in a log line, and the reverse.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, MutableMapping
from typing import Any

#: Patterns that are never legitimately part of a prompt or a log line.
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("groq_key", re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b")),
    ("google_key", re.compile(r"\bAQ\.[A-Za-z0-9_-]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("langfuse_key", re.compile(r"\b[ps]k-lf-[A-Za-z0-9-]{8,}\b")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{12,}=*")),
    ("dsn_password", re.compile(r"(?<=://)[^:/@\s]+:[^@\s]+(?=@)")),
    ("labelled_secret", re.compile(r"(?i)\b(?:api[_-]?key|secret|password|token)\b\s*[:=]\s*\S+")),
)

#: Log fields whose value is a credential whatever it looks like. Anchored to
#: the end of the name: `groq_api_key` and `access_token` match, while
#: `tokens`, `token_usage` and `max_output_tokens` (counts) do not.
SENSITIVE_KEYS = re.compile(
    r"(?i)(^|[_-])(api[_-]?key|secret([_-]key)?|password|passwd|token|authorization"
    r"|cookie|credentials?)$"
)
#: Counters and budgets are named like tokens but are numbers, not secrets.
_NUMERIC_OK = (int, float, bool, type(None))


def redact(text: str, *, extra: tuple[tuple[str, re.Pattern[str]], ...] = ()) -> tuple[str, int]:
    """Replace credentials with markers. Returns the text and how many it replaced."""
    redactions = 0
    for kind, pattern in (*SECRET_PATTERNS, *extra):
        text, count = pattern.subn(f"[redacted:{kind}]", text)
        redactions += count
    return text, redactions


def _clean(value: Any, depth: int = 0) -> Any:
    if isinstance(value, str):
        return redact(value)[0]
    if depth >= 4:
        return value
    if isinstance(value, Mapping):
        return {k: _field(str(k), v, depth + 1) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return type(value)(_clean(v, depth + 1) for v in value)
    return value


def _field(key: str, value: Any, depth: int = 0) -> Any:
    if SENSITIVE_KEYS.search(key) and not isinstance(value, _NUMERIC_OK):
        return "[redacted]"
    return _clean(value, depth)


def redact_event(_: Any, __: str, event: MutableMapping[str, Any]) -> Mapping[str, Any]:
    """structlog processor: mask sensitive fields and credential-shaped text.

    Runs after exceptions are formatted, so a traceback quoting a connection
    string is cleaned too.
    """
    return {key: _field(key, value) for key, value in event.items()}
