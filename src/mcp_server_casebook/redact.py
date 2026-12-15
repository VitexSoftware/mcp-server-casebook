"""Strip credentials from free text before it is stored. Records are shared with other agents."""

from __future__ import annotations

import re

REDACTED = "[REDACTED]"

_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\b(?:sk|pk|ghp|gho|glpat|xox[abp])[-_][A-Za-z0-9_-]{16,}"),
    re.compile(
        r"(?i)\b(pass(?:word|wd)?|secret|token|api[_-]?key|apikey|auth|credential)s?\b(\s*[:=]\s*|\s+is\s+)"
        r"(?:\"[^\"]*\"|'[^']*'|\S+)"
    ),
    re.compile(r"(?i)(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"),
)


def redact(text: str) -> str:
    """Return ``text`` with secrets replaced by ``[REDACTED]``."""
    for pattern in _PATTERNS:
        if pattern.groups:
            text = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
        else:
            text = pattern.sub(REDACTED, text)
    return text


_SECRET_KEY = re.compile(r"(?i)pass(?:word|wd)?|secret|token|api[_-]?key|apikey|auth|credential")


def redact_data(value):
    """Redact a JSON-like structure: values under secret-looking keys vanish, strings are scrubbed."""
    if isinstance(value, dict):
        return {k: REDACTED if _SECRET_KEY.search(str(k)) else redact_data(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_data(v) for v in value]
    return redact(value) if isinstance(value, str) else value
