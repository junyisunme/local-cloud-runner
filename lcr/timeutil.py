"""Small time/duration helpers used by the CLI and records."""

from __future__ import annotations

import re
from datetime import datetime


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|s|m|h)?", re.IGNORECASE)


def parse_duration(value: str | int | float | None) -> float | None:
    """Parse '30s', '2m', '1h30m', or a bare number of seconds.

    Returns None for None/empty. Raises ValueError for unparseable input.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    total = 0.0
    pos = 0
    for match in _DURATION_PART.finditer(text):
        if text[pos:match.start()].strip():
            raise ValueError(f"invalid duration: {value!r}")
        amount = float(match.group(1))
        unit = (match.group(2) or "s").lower()
        total += amount * {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}[unit]
        pos = match.end()
    if text[pos:].strip():
        raise ValueError(f"invalid duration: {value!r}")
    return total


def seconds_text(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    if seconds < 1:
        return f"{seconds * 1000:.0f}ms"
    if seconds < 60:
        return f"{seconds:.2f}s"
    minutes = int(seconds // 60)
    rest = seconds - minutes * 60
    return f"{minutes}m{rest:04.1f}s"


def safe_round(value: float | int | None, digits: int = 3) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)
