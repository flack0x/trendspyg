"""The full Trending Now list over plain HTTP, without a browser (new in 2.0.0).

Google puts the whole list in the HTML of its Trending Now page; the page's
"Download CSV" button only reformats it. Checked 2026-12-24 against four real
exports of the same minute (US 24h, 383 rows; US 7 days, active sports, 37;
JP 48h, 758; LB politics, 6): every row carried the same keyword, volume, start,
end and related searches. Google orders ties differently from one request to
the next.

The page applies ``geo`` and ``hours``. The category and active-only filters
run in the page's own script, so they are applied here, on the same fields.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import requests

from . import _net
from .exceptions import DownloadError, ParseError, RateLimitError
from .explore._engine import _USER_AGENT

_PAGE_URL = "https://trends.google.com/trending"

#: Column order of Google's own CSV export.
CSV_COLUMNS = ("Trends", "Search volume", "Started", "Ended", "Trend breakdown", "Explore link")

# Positions in one of the page's trend rows.
_KEYWORD, _GEO, _START, _END, _VOLUME, _RELATED, _CATEGORIES = 0, 2, 3, 4, 6, 9, 10

_LIST_KEY_RE = re.compile(r"'(ds:\d+)'\s*:\s*\{id:'[^']*ListTrends'")

_MONTHS = (
    "January February March April May June July August September October November December"
).split()


def explore_url(keyword: str, geo: str) -> str:
    """The Explore page for a keyword, safe for any characters in it."""
    return (
        f"https://trends.google.com/trends/explore?q={quote(keyword, safe='')}&geo={geo}&hl=en-US"
    )


def _parse_page(html: str, geo: str) -> List[List[Any]]:
    """The raw trend rows inside the page, or ``ParseError`` when they are not there.

    An empty list is Google's own answer for a quiet region and window; a page
    without the list, or with another region's list, is an error.
    """
    key = _LIST_KEY_RE.search(html)
    start = html.find(f"AF_initDataCallback({{key: '{key.group(1)}'") if key else -1
    start = html.find("data:", start) if start >= 0 else -1
    if start < 0:
        raise ParseError("Google's Trending Now page did not contain the trends list.")
    try:
        data, _ = json.JSONDecoder().raw_decode(html, start + len("data:"))
    except ValueError as exc:
        raise ParseError("The trends list in Google's Trending Now page was not readable.") from exc
    if data == []:
        return []
    if data == ["er"]:
        raise DownloadError(f"Google publishes no Trending Now list for '{geo}'.")
    try:
        rows = [row for row in data[1]]
        for row in rows:
            if row[_GEO] != geo:
                raise ParseError(f"Google answered with trends for '{row[_GEO]}', not '{geo}'.")
            int(row[_VOLUME]), int(row[_START][0]), row[_KEYWORD].strip()
            ",".join(row[_RELATED]), row[_END] and int(row[_END][0]), list(row[_CATEGORIES])
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise ParseError("The trends list in Google's page has a new layout.") from exc
    return rows


def _volume_text(volume: int) -> str:
    """``100000`` -> ``"100K+"``, as Google's export writes it."""
    for size, unit in ((1_000_000, "M"), (1_000, "K")):
        if volume >= size:
            return f"{volume / size:g}{unit}+"
    return f"{volume}+"


def _time_text(epoch: int) -> str:
    """Google's export format, always in UTC: ``December 24, 2026 at 2:30:00 AM UTC``."""
    when = datetime.fromtimestamp(epoch, tz=timezone.utc)
    clock = f"{when.hour % 12 or 12}:{when:%M:%S} {'AM' if when.hour < 12 else 'PM'}"
    return f"{_MONTHS[when.month - 1]} {when.day}, {when.year} at {clock} UTC"


def _to_csv_row(row: List[Any], geo: str) -> Dict[str, Any]:
    """One page row under the export's column names; related searches stay a list."""
    return {
        "Trends": row[_KEYWORD],
        "Search volume": _volume_text(int(row[_VOLUME])),
        "Started": _time_text(int(row[_START][0])),
        "Ended": _time_text(int(row[_END][0])) if row[_END] else None,
        "Trend breakdown": list(row[_RELATED]),
        "Explore link": explore_url(row[_KEYWORD], geo),
    }


def fetch_trending(
    geo: str,
    hours: int,
    category_id: Optional[int] = None,
    active_only: bool = False,
    timeout: float = 10.0,
) -> List[Dict[str, Any]]:
    """The full list for one region, filtered, in Google's order.

    Raises:
        RateLimitError: Google refused the request (HTTP 403/429).
        DownloadError: network failure or another HTTP status.
        ParseError: the page did not contain a readable list.
    """
    try:
        response = requests.get(
            _PAGE_URL,
            params={"geo": geo, "hours": str(hours), "hl": "en-US"},
            headers={"User-Agent": _USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
            timeout=timeout,
            proxies=_net.proxies(),
        )
    except requests.RequestException as exc:
        raise DownloadError(
            f"Could not reach Google's Trending Now page ({type(exc).__name__})."
        ) from exc
    if response.status_code in (403, 429):
        raise RateLimitError(
            f"Google refused the Trending Now page (HTTP {response.status_code}). "
            "Wait several minutes before trying again."
        )
    if response.status_code != 200:
        raise DownloadError(f"Google's Trending Now page returned HTTP {response.status_code}.")
    response.encoding = "utf-8"
    rows = _parse_page(response.text, geo)
    if category_id is not None:
        rows = [row for row in rows if category_id in row[_CATEGORIES]]
    if active_only:
        rows = [row for row in rows if not row[_END]]
    return [_to_csv_row(row, geo) for row in rows]
