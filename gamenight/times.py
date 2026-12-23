"""
gamenight/times.py  —  Reads start times the way people type them.
"""

from __future__ import annotations

import datetime
import re
from zoneinfo import ZoneInfo

_CLOCK = re.compile(r"(?:^|\s)(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?$")
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def parse_time(text: str, now: datetime.datetime) -> datetime.datetime:
    """Turn "fri 8pm", "tomorrow 19:30" or "27 dec 8pm" into a future time.

    `now` must carry a ZoneInfo timezone, which the result uses too. Raises
    ValueError, worded for the person who typed it.
    """
    cleaned = re.sub(r"\bat\b|,", " ", text.lower()).strip()
    clock = _CLOCK.search(cleaned)
    if not clock or not (clock[2] or clock[3]):
        raise ValueError(f"“{text}” needs a time, like `fri 8pm`.")

    hour, minute = int(clock[1]), int(clock[2] or 0)
    if clock[3]:
        if not 1 <= hour <= 12:
            raise ValueError(f"“{text}” isn't a real time.")
        hour = hour % 12 + (12 if clock[3] == "pm" else 0)
    if hour > 23 or minute > 59:
        raise ValueError(f"“{text}” isn't a real time.")

    day_text = cleaned[: clock.start()].strip()
    at = datetime.time(hour, minute, tzinfo=now.tzinfo)
    try:
        date, repeat = _parse_day(day_text, now.date())
    except ValueError:
        raise ValueError(f"I can't read the day in “{text}”. Try `fri 8pm` or `27 dec 8pm`.") from None

    result = datetime.datetime.combine(date, at)
    if result <= now and repeat == "week":
        result = datetime.datetime.combine(date + datetime.timedelta(days=7), at)
    elif result <= now and repeat == "year":
        result = datetime.datetime.combine(date.replace(year=date.year + 1), at)
    if result <= now:
        raise ValueError(f"“{text}” has already passed.")
    if result - now > datetime.timedelta(days=180):
        raise ValueError(f"“{text}” is more than six months away.")
    return result


def _parse_day(text: str, today: datetime.date) -> tuple[datetime.date, str]:
    """(date, how it repeats if that turns out to be in the past)."""
    if text in ("", "today", "tonight"):
        return today, ""
    if text in ("tomorrow", "tmr", "tomorrow night"):
        return today + datetime.timedelta(days=1), ""

    weekday = re.fullmatch(r"(mon|tue|wed|thu|fri|sat|sun)[a-z]*", text)
    if weekday:
        ahead = (_DAYS.index(weekday[1]) - today.weekday()) % 7
        return today + datetime.timedelta(days=ahead), "week"

    # Drop a weekday written in front of a full date: "sat 27 dec".
    text = re.sub(r"^(mon|tue|wed|thu|fri|sat|sun)[a-z]*\s+", "", text)
    numeric = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})", text)      # day first
    if numeric:
        return datetime.date(today.year, int(numeric[2]), int(numeric[1])), "year"
    named = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3})[a-z]*", text)
    if named and named[2] in _MONTHS:
        return datetime.date(today.year, _MONTHS.index(named[2]) + 1, int(named[1])), "year"
    return datetime.date.fromisoformat(text), ""


def format_time(when: datetime.datetime) -> str:
    """"Fri 26 Dec, 8:00 pm" — for menus, where Discord timestamps don't work."""
    hour = when.hour % 12 or 12
    return f"{when:%a} {when.day} {when:%b}, {hour}:{when:%M} {'pm' if when.hour >= 12 else 'am'}"


def zone_now(name: str) -> datetime.datetime:
    return datetime.datetime.now(ZoneInfo(name))
