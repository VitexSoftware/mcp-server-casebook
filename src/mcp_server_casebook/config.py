"""Runtime settings, read from environment variables only (never from CLI arguments)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from .profiles import PROFILES

_ORG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_TRUE = {"1", "true", "yes", "on"}


def _flag(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    return default if value is None else value.strip().lower() in _TRUE


@dataclass(frozen=True)
class Settings:
    """One casebook instance serves one organisation (each mcprack instance has its own VM)."""

    org: str = "default"
    db_path: str = "/var/lib/mcp-server-casebook/casebook.sqlite3"
    profiles: tuple[str, ...] = field(default_factory=lambda: tuple(PROFILES))
    actor: str = "agent"
    read_only: bool = False
    supervisor: bool = False
    graphiti_url: str | None = None
    max_text: int = 8000

    def __post_init__(self) -> None:
        if not _ORG_RE.match(self.org):
            raise ValueError("CASEBOOK_ORG must be lowercase letters, digits and hyphens")
        unknown = [p for p in self.profiles if p not in PROFILES]
        if unknown:
            raise ValueError(f"Unknown profile(s): {', '.join(unknown)}")

    @classmethod
    def from_env(cls) -> "Settings":
        profiles = os.environ.get("CASEBOOK_PROFILES", "").replace(" ", "")
        return cls(
            org=os.environ.get("CASEBOOK_ORG", "default"),
            db_path=os.environ.get("CASEBOOK_DB", cls.db_path),
            profiles=tuple(p for p in profiles.split(",") if p) or tuple(PROFILES),
            actor=os.environ.get("CASEBOOK_ACTOR", "agent"),
            read_only=_flag("CASEBOOK_READ_ONLY", True),
            supervisor=_flag("CASEBOOK_SUPERVISOR"),
            graphiti_url=os.environ.get("CASEBOOK_GRAPHITI_URL") or None,
            max_text=int(os.environ.get("CASEBOOK_MAX_TEXT", "8000")),
        )
