"""Log scrubbing for the web edition (security rule 15).

Installed as the log-record factory, so it covers every logger, third-party
ones included. Each record's message is formatted once, then:
- bearer tokens, `token=` / `password=` / `key=` values, provider keys and
  database URLs with passwords are replaced by `[redacted]`;
- anything longer than MAX_MESSAGE characters is cut, because a message
  that long is most likely course text or a prompt, which never belongs in
  a log.
The template and every argument are scrubbed in place, keeping the args'
shape: some formatters read them positionally (uvicorn's access log takes
five). Numbers stay numbers; any other object becomes its scrubbed text, so
a handler can't format an unscrubbed value back in.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any

MAX_MESSAGE = 2000

_PATTERNS = (
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\b(token|password|passwd|secret|api[_-]?key|key)=([^\s&\"']+)"),
    re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{20,}"),
    re.compile(r"postgres(?:ql)?://[^:/\s]+:[^@/\s]+@"),
)


def scrub(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub(_redact, text)
    if len(text) > MAX_MESSAGE:
        text = text[:MAX_MESSAGE] + " …[truncated]"
    return text


def _redact(match: re.Match[str]) -> str:
    if match.re.pattern.startswith("(?i)\\b(token"):
        return f"{match.group(1)}=[redacted]"
    if match.group(0).startswith(("postgres", "postgresql")):
        return match.group(0).split("://")[0] + "://[redacted]@"
    return "[redacted]"


def _clean(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return scrub(str(value))


_installed = False


def install() -> None:
    global _installed
    if _installed:
        return
    base = logging.getLogRecordFactory()

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = base(*args, **kwargs)
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        safe = scrub(message)
        template = scrub(str(record.msg))
        if isinstance(record.args, Mapping):
            cleaned: Any = {key: _clean(value) for key, value in record.args.items()}
        else:
            cleaned = tuple(_clean(value) for value in record.args or ())
        try:
            same = (template % cleaned if cleaned else template) == safe
        except (TypeError, ValueError, KeyError):
            same = False
        if same:
            # Scrubbing part by part gave the same text: keep the args'
            # shape for formatters that read them.
            record.msg, record.args = template, cleaned
        else:
            # A secret spans the template and an argument (`token=%s`), or
            # a part was cut: keep only the scrubbed whole.
            record.msg, record.args = safe, ()
        return record

    logging.setLogRecordFactory(factory)
    _installed = True
