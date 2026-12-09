"""The notice printed when the API answers HTTP 402: the organization has used up its
monthly test results.

Built from the response body, which may carry no `details` (older API) or not be JSON
at all (a proxy's error page), so nothing here raises.
"""

from __future__ import annotations

import json
import math
import re
import urllib.parse
from datetime import datetime, timezone

_SELF_HOST_URL = "https://nijam.dev/self-host"
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# An ISO 8601 date, or a date and time with an explicit zone (the shape the API sends).
# Anything looser is treated as missing, so a zone-less time is never guessed at.
_ISO_DATE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2}))?"
)


def _parse_details(body: bytes) -> dict[str, object]:
    """Read `error.details` out of a 402 body. Every field is optional."""
    try:
        parsed = json.loads(body.decode("utf-8", errors="replace"))
    except Exception:
        return {}
    error = parsed.get("error") if isinstance(parsed, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    return details if isinstance(details, dict) else {}


def _number(value: object) -> str | None:
    """A JSON number as text (100, never 100.0). None for anything else."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        if value.is_integer():
            return str(int(value))
    return str(value)


def _format_reset_date(resets_at: object) -> str | None:
    """`2026-12-15T00:00:00.000Z` becomes `Dec 15, 2026` (the UTC date)."""
    if not isinstance(resets_at, str) or not _ISO_DATE.fullmatch(resets_at):
        return None
    # Python 3.8 to 3.10 read neither a trailing Z nor every fraction length. Only the
    # date is needed, so drop the fraction and spell the zone out.
    text = re.sub(r"\.[0-9]+", "", resets_at).replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(text)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        utc = moment.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None
    return f"{_MONTHS[utc.month - 1]} {utc.day}, {utc.year}"


def _is_nijam_dev(api_url: str) -> bool:
    """Whether the API is nijam.dev's own. A self-hosted instance must not advertise it."""
    try:
        host = urllib.parse.urlsplit(api_url).hostname or ""
    except ValueError:
        return False
    return host == "nijam.dev" or host.endswith(".nijam.dev")


def limit_notice(body: bytes, api_url: str) -> list[str]:
    """The lines to log (without the `[nijam]` prefix, the logger adds it) for a 402
    response `body` from the API at `api_url`."""
    details = _parse_details(body)
    limit = _number(details.get("limit"))
    tests = _number(details.get("tests"))
    usage = ""
    if limit is not None:
        usage = f" ({limit if tests is None else tests} of {limit})"
    reset_date = _format_reset_date(details.get("resetsAt"))
    resumes = f" Reporting resumes {reset_date}." if reset_date else ""

    lines = [
        f"Monthly test limit reached for this organization{usage}.",
        f"Results past the limit were not recorded.{resumes}",
    ]
    if _is_nijam_dev(api_url):
        lines.append(
            f"Your test run is unaffected. No limit on your own instance: {_SELF_HOST_URL}"
        )
    return lines
