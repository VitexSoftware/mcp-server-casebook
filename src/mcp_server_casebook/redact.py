"""Strip credentials from free text before it is stored. Records are shared with other agents."""

from __future__ import annotations

import re

REDACTED = "[REDACTED]"

_KEYWORD = r"[A-Za-z0-9_.-]*(?:pass(?:word|wd)?|secret|token|api[_-]?key|credential|auth)[A-Za-z0-9_.-]*"

_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
    re.compile(r"(?i)\b(authorization\s*[:=]\s*)(?:(?:bearer|basic|token|digest)\s+)?[^\s,;\"']{6,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\b(?:sk|pk|ghp|gho|ghs|ghu|glpat|xox[abp])[-_][A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"),
    re.compile(
        rf"(?i)(\b{_KEYWORD})([\"']?\s*[:=]\s*|\s+is\s+)"
        r"(?:\"[^\"]*\"|'[^']*'|\S+)"
    ),
    re.compile(r"(?i)(?<=://)[^/\s:@]*:[^/\s@]+(?=@)"),
)


def redact(text: str) -> str:
    """Return ``text`` with secrets replaced by ``[REDACTED]``."""
    for pattern in _PATTERNS:
        if pattern.groups:
            text = pattern.sub(lambda m: "".join(g for g in m.groups() if g) + REDACTED, text)
        else:
            text = pattern.sub(REDACTED, text)
    return text


_SECRET_KEY = re.compile(r"(?i)pass(?:word|wd)?|secret|token|api[_-]?key|credential|auth")


def redact_data(value):
    """Redact a JSON-like structure: values under secret-looking keys vanish, strings are scrubbed."""
    if isinstance(value, dict):
        return {k: REDACTED if _SECRET_KEY.search(str(k)) else redact_data(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_data(v) for v in value]
    return redact(value) if isinstance(value, str) else value
