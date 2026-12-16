"""Helpers for the MinderGas integration."""
from __future__ import annotations

from datetime import time
from typing import Any

from .const import POST_METER_WINDOW_END, POST_METER_WINDOW_START


def parse_time(value: Any) -> time | None:
    """Parse "HH:MM" or "HH:MM:SS" (as the time selector returns it)."""
    if isinstance(value, time):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        return time.fromisoformat(value)
    except ValueError:
        return None


POST_WINDOW_START: time = parse_time(POST_METER_WINDOW_START)  # type: ignore[assignment]
POST_WINDOW_END: time = parse_time(POST_METER_WINDOW_END)  # type: ignore[assignment]


def is_time_in_post_window(value: Any) -> bool:
    """Return True if value lies within the meter posting window (inclusive)."""
    parsed = parse_time(value)
    if parsed is None:
        return False
    return POST_WINDOW_START <= parsed.replace(second=0) <= POST_WINDOW_END
