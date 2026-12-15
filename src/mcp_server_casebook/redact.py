"""Strip credentials from free text before it is stored. Records are shared with other agents."""

from __future__ import annotations

import re

REDACTED = "[REDACTED]"

WORK_BUDGET = 256_000
MAX_INPUT = 64_000  # bound regex work; longer input is cut before scanning
_KEYWORD = re.compile(r"(?i)pass(?:word|wd)?|secret|token|api[_-]?key|credential|auth")

_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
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
_VALUE = re.compile(
    r'"(?:[^"\\]|\\.){0,4096}"|\'(?:[^\'\\]|\\.){0,4096}\'|["\'][^\r\n]*|\S+', re.S
)
_AUTH_VALUE = re.compile(
    r'"(?:[^"\\]|\\.){0,4096}"|\'(?:[^\'\\]|\\.){0,4096}\'|[^\r\n]+', re.S
)


def _redact_assignments(text: str) -> str:
    """Mask the value after every secret-looking name.

    Scanning always resumes right after the separator, never after the value, so a value spanning several
    lines (or an unterminated quote) cannot hide a later assignment; overlapping spans are merged.
    """
    spans: list[tuple[int, int]] = []
    scan = 0
    flat_end = 0  # end of the furthest unquoted value already masked: anything starting inside is covered
    cost = 0
    while (m := _NAME_SEP.search(text, scan)) is not None:
        scan = m.end()
        name = m.group(1)
        if not _KEYWORD.search(name):
            continue
        if m.end() < flat_end:
            continue
        value = (_AUTH_VALUE if name.lower().endswith("authorization") else _VALUE).match(text, m.end())
        if value and value.end() > m.end():
            spans.append((m.end(), value.end()))
            if value.group(0)[0] not in "\"'":
                flat_end = value.end()
            cost += value.end() - m.end()
            if cost > WORK_BUDGET:  # pathological input: fail closed, mask everything that follows
                spans.append((m.end(), len(text)))
                break
    out: list[str] = []
    pos = 0
    for start, end in spans:  # starts are increasing
        if start < pos:
            start = pos
        if end <= start:
            continue
        out.append(text[pos:start])
        out.append(REDACTED)
        pos = end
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


MAX_ITEMS = 200
MAX_DEPTH = 6


def redact_data(value, _depth: int = 0):
    """Redact a JSON-like structure: values under secret-looking keys vanish, strings are scrubbed.

    Size is bounded: at most ``MAX_ITEMS`` entries per container and ``MAX_DEPTH`` levels.
    """
    if _depth > MAX_DEPTH:
        return REDACTED
    if isinstance(value, dict):
        return {
            str(k)[:128]: REDACTED if _SECRET_KEY.search(str(k)) else redact_data(v, _depth + 1)
            for k, v in list(value.items())[:MAX_ITEMS]
        }
    if isinstance(value, list):
        return [redact_data(v, _depth + 1) for v in value[:MAX_ITEMS]]
    return redact(value) if isinstance(value, str) else value
