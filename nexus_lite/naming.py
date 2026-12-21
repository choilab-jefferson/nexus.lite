"""nexus_lite.naming — session, machine, and base-agent name folding (Python stdlib only)."""

from __future__ import annotations

import os
import re
import socket
from typing import Optional, Tuple

MAX_PART = 63
MAX_PART_LEN = MAX_PART

BASE_AGENT_ALIASES = {
    "claude-code": "claude",
    "copilot-cli": "copilot",
}

_BAD = re.compile(r"[^a-z0-9-]+")
_ORDINAL = re.compile(r"^(.*)\.([0-9]{1,9})$")


def fold_part(raw: Optional[str], *, default: str = "") -> str:
    """Fold a label: lowercase, ``[^a-z0-9-]+`` -> ``-``, strip ends, cap 63 chars, rstrip ``-``."""
    if not isinstance(raw, str):
        return default
    folded = _BAD.sub("-", raw.lower()).strip("-")[:MAX_PART_LEN].rstrip("-")
    return folded or default


def fold_machine(raw: Optional[str], *, default: str = "") -> str:
    """Fold a machine/hostname using only its first dotted label."""
    if not isinstance(raw, str):
        return default
    return fold_part(raw.split(".", 1)[0], default=default)


def normalize_base(raw: Optional[str]) -> str:
    """``fold_part`` first, then ``BASE_AGENT_ALIASES`` lookup; ``""`` when empty."""
    f = fold_part(raw)
    return BASE_AGENT_ALIASES.get(f, f)


def fold_base(raw: Optional[str], *, default: str = "agent") -> str:
    """Fold a base agent/role name, applying ``BASE_AGENT_ALIASES`` after folding."""
    return normalize_base(raw) or default


def split_session_name(raw: Optional[str]) -> Tuple[str, int]:
    """``(base, n)`` of a session name ``<base>[.<n>]``: ``n`` is ``max(1, n)``; ``("", 1)`` when empty."""
    if not isinstance(raw, str):
        return "", 1
    m = _ORDINAL.match(raw.strip())
    base, n = (m.group(1), int(m.group(2))) if m else (raw, 1)
    return normalize_base(base), max(1, n)


def fold_session_name(raw: Optional[str]) -> str:
    """Canonical session name ``<base>[.<n>]`` (``""`` when empty)."""
    base, n = split_session_name(raw)
    return "" if not base else (base if n <= 1 else f"{base}.{n}")


def format_session_name(base: Optional[str], ordinal: int) -> str:
    """Format ``<base>[.<n>]`` without truncating the folded ``base`` (``MAX_PART_LEN`` caps ``base`` only)."""
    b = fold_base(base)
    n = int(ordinal)
    return b if n <= 1 else f"{b}.{n}"


def parse_session_name(name: Optional[str]) -> Tuple[str, int]:
    """Parse ``<base>[.<n>]`` into ``(folded_base, ordinal)``."""
    base, n = split_session_name(name)
    return base or "agent", n


def resolve_machine(override: Optional[str] = None) -> str:
    """Resolve machine label: explicit override > ``$NEXUS_EDGE_MACHINE`` > ``socket.gethostname()``."""
    raw = (override or "").strip()
    if not raw:
        raw = (os.environ.get("NEXUS_EDGE_MACHINE") or "").strip()
    if not raw:
        raw = socket.gethostname()
    return fold_machine(raw, default="host")
