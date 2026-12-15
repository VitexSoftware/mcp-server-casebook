"""Strip credentials from free text before it is stored. Records are shared with other agents."""

from __future__ import annotations

import re

REDACTED = "[REDACTED]"

MAX_INPUT = 64_000  # bound regex work; longer input is cut before scanning
_KEYWORD = re.compile(r"(?i)pass(?:word|wd)?|secret|token|api[_-]?key|credential|auth")

_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
    re.compile(
        r"(?i)\b((?:proxy-)?authorization\s*[:=]\s*)"
        r"(?:\"[^\"]{0,4096}\"|'[^']{0,4096}'|[\"'][^\r\n]*|[^\s\"'][^\r\n]*)"
    ),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\b(?:sk|pk|ghp|gho|ghs|ghu|glpat|xox[abp])[-_][A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"),
    re.compile(r"(?i)(?<=://)[^/\s:@]*:[^/\s@]+(?=@)"),
)

# Name and separator only: the value is consumed (in code) when the name is a secret keyword,
# otherwise scanning resumes right after the separator so nested assignments are still seen.
_NAME_SEP = re.compile(r"(?<![A-Za-z0-9_.-])([A-Za-z0-9_.-]{1,128})([\"']?\s*[:=]\s*|\s+is\s+)")
_VALUE = re.compile(r"\"[^\"]{0,4096}\"|'[^']{0,4096}'|[\"'][^\r\n]*|\S+")


def _redact_assignments(text: str) -> str:
    out: list[str] = []
    pos = 0
    scan = 0
    while True:
        m = _NAME_SEP.search(text, scan)
        if m is None:
            break
        if _KEYWORD.search(m.group(1)):
            value = _VALUE.match(text, m.end())
            end = value.end() if value else m.end()
            out.append(text[pos:m.end()])
            out.append(REDACTED)
            pos = scan = end
        else:
            scan = m.end()
    out.append(text[pos:])
    return "".join(out)


def redact(text: str) -> str:
    """Return ``text`` with secrets replaced by ``[REDACTED]``."""
    text = text[:MAX_INPUT]
    for pattern in _PATTERNS:
        if pattern.groups:
            text = pattern.sub(lambda m: m.group(1) + REDACTED, text)
        else:
            text = pattern.sub(REDACTED, text)
    return _redact_assignments(text)


_SECRET_KEY = re.compile(r"(?i)pass(?:word|wd)?|secret|token|api[_-]?key|credential|auth")


def redact_data(value):
    """Redact a JSON-like structure: values under secret-looking keys vanish, strings are scrubbed."""
    if isinstance(value, dict):
        return {k: REDACTED if _SECRET_KEY.search(str(k)) else redact_data(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_data(v) for v in value]
    return redact(value) if isinstance(value, str) else value
