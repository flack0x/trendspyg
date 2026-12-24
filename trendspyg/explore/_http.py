"""The direct engine: Explore data over HTTP, without a browser (new in 1.9.0).

Google's Explore page fetches its data in two steps, and so does this module:
one ``api/explore`` request returns the page's widgets, each carrying a token,
then one ``api/widgetdata/<name>`` request per widget returns its data. These
are the requests pytrends made. Results have exactly the shape of the browser
engine's ``_fetch_explore`` / ``_fetch_comparison`` and go through the same
parsers.

What Google refuses (HTTP 429), measured 2026-12-24 from one address:

- more than 90 questions in a minute, for every visitor from that address;
- on an address it considers busy, any visitor whose ``NID`` cookie is younger
  than about 75 seconds (refused up to 60 s old, answered from 75 s, while
  brand-new visitors were refused in the same seconds);
- after heavy use, single requests at random; the same one was answered 6 s
  later.

All pass by themselves within 80 seconds, provided the same cookie asks again.
Hence one session per visitor and process, kept through a refusal, and a wait
instead of an error. ``cookies="disk"`` (the default) shares the cookie with later processes
and with the browser engine, so only the first one ever waits.
Requests follow the ``HTTPS_PROXY`` / ``HTTP_PROXY`` environment variables, as
``requests`` does.
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Union

import requests

from .. import _net
from ..exceptions import DownloadError, InvalidParameterError, ParseError, RateLimitError
from ._cookies import _forget_cookies, _load_cookies, _write_jar
from ._engine import _USER_AGENT, RegionVariant, _region_variant_key
from ._parsers import (
    _parse_comparedgeo,
    _parse_comparedgeo_comparison,
    _parse_multiline,
    _parse_multiline_comparison,
    _parse_multirange,
    _parse_relatedsearches,
    _strip_xssi,
)

_logger = logging.getLogger(__name__)

_HOME_URL = "https://trends.google.com/"
_EXPLORE_URL = "https://trends.google.com/trends/api/explore"
_WIDGET_URL = "https://trends.google.com/trends/api/widgetdata/"
_TIMEOUT = (5.0, 20.0)
#: Seconds before the second try, which ends a random refusal, and between later ones.
_FIRST_RETRY, _RETRY_EVERY = 3.0, 10.0
#: A saved cookie still refused after this long is not being timed out: it is no good.
_JAR_GIVEN_UP = 60.0

#: One session per visitor (see :func:`_visitor`).
_sessions: Dict[str, requests.Session] = {}


class _Visit:
    """One call: its cookie jar, the seconds it may still wait, and those it has waited."""

    def __init__(self, cookie_path: Optional[str] = None, patience: float = 0.0) -> None:
        self.cookie_path = cookie_path
        self.patience = patience
        self.waited = 0.0


_visit: "ContextVar[_Visit]" = ContextVar("trendspyg_visit", default=_Visit())

RegionRows = List[Dict[str, Any]]
#: One value for every compared term, or one per term.
OneOrEach = Union[str, Sequence[str]]


def _tz() -> int:
    """This machine's UTC offset as a browser reports it (minutes behind UTC: UTC+3 -> -180)."""
    return -(time.localtime().tm_gmtoff // 60)


@contextmanager
def _visiting(cookie_path: Optional[str], patience: float) -> Iterator[None]:
    """Ask with the cookies saved at ``cookie_path``, waiting out refusals for ``patience`` seconds.

    Through a proxy neither applies: the cookies belong to this address, and
    the caller has other proxies to try.
    """
    visit = _Visit() if _net.proxies() else _Visit(cookie_path, patience)
    token = _visit.set(visit)
    try:
        yield
    finally:
        _visit.reset(token)


def _visitor() -> str:
    """Who Google sees: a proxy's address, a saved cookie jar, or (``""``) this process."""
    proxies = _net.proxies()
    return proxies["https"] if proxies else _visit.get().cookie_path or ""


def _get_session() -> requests.Session:
    """The current visitor's session; one without saved cookies opens Google's home page first."""
    visitor = _visitor()
    known = _sessions.get(visitor)
    if known is not None:
        return known
    session = requests.Session()
    session.headers.update({"User-Agent": _USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
    path = _visit.get().cookie_path
    saved = _load_cookies(path) if path else []
    for cookie in saved:
        session.cookies.set(
            str(cookie["name"]),
            str(cookie["value"]),
            domain=str(cookie.get("domain", ".google.com")),
            path=str(cookie.get("path", "/")),
        )
    if not saved:
        try:
            session.get(_HOME_URL, timeout=_TIMEOUT, proxies=_net.proxies())
        except requests.RequestException:
            return session  # not kept: it has no cookie that could age
    _sessions[visitor] = session
    _remember()
    return session


def _remember() -> None:
    """Save this visitor's ``NID`` cookie when it is new to the jar, so that it can age there."""
    path = _visit.get().cookie_path
    session = _sessions.get(path) if path else None
    if not path or session is None:
        return
    cookies = [
        {"name": c.name, "value": c.value, "domain": c.domain, "path": c.path}
        for c in session.cookies
    ]
    known = {c["name"]: c["value"] for c in _load_cookies(path)}
    if any(c["name"] == "NID" and c["value"] != known.get("NID") for c in cookies):
        _write_jar(cookies, path)


def _refused(status: int) -> RateLimitError:
    """The error for a refusal that outlasted this call's patience."""
    visit = _visit.get()
    if visit.cookie_path and visit.waited >= _JAR_GIVEN_UP:
        _forget_cookies(visit.cookie_path)
        _sessions.pop(visit.cookie_path, None)
    return RateLimitError(
        f"Google refused a direct Trends request (HTTP {status})"
        + (f", and still did after {visit.waited:.0f} s. " if visit.waited else ". ")
        + "It allows about 90 questions a minute per address, and a busy address must also "
        "present a cookie more than about 75 seconds old. Ask again in a minute or two; "
        "cookies='disk' (default) keeps the cookie between runs, and cache='disk' answers repeated "
        "questions without asking Google."
    )


def _request(method: str, url: str, params: Dict[str, Any]) -> Dict[str, Any]:
    visit = _visit.get()
    while True:
        try:
            response = _get_session().request(
                method, url, params=params, timeout=_TIMEOUT, proxies=_net.proxies()
            )
        except requests.RequestException as exc:
            raise DownloadError(
                f"Direct Google Trends request failed ({type(exc).__name__})."
            ) from exc
        if response.status_code not in (403, 429):
            break
        if visit.patience <= 0:
            raise _refused(response.status_code)
        if not visit.waited:
            _logger.info("Google refused; asking again for up to %.0f s", visit.patience)
        pause = min(_RETRY_EVERY if visit.waited else _FIRST_RETRY, visit.patience)
        time.sleep(pause)
        visit.patience -= pause
        visit.waited += pause
    if response.status_code == 400:
        raise InvalidParameterError(
            "Google rejected the question (HTTP 400). Check the category id, the timeframe and, "
            "when comparing time ranges, that they are date ranges of the same length."
        )
    if response.status_code != 200:
        raise DownloadError(f"Direct Google Trends request returned HTTP {response.status_code}.")
    try:
        data = json.loads(_strip_xssi(response.text))
    except ValueError as exc:
        raise ParseError("Google returned unexpected data to a direct Trends request.") from exc
    if not isinstance(data, dict):
        raise ParseError("Google returned unexpected data to a direct Trends request.")
    return data


def _per_item(value: OneOrEach, count: int) -> List[str]:
    return [value] * count if isinstance(value, str) else list(value)


def _widgets(
    keywords: Sequence[str], geo: OneOrEach, timeframe: OneOrEach, category: int, gprop: str
) -> List[Dict[str, Any]]:
    """The page's widgets for these keywords, each with its request and token."""
    req = {
        "comparisonItem": [
            {"keyword": kw, "time": each_time, "geo": each_geo}
            for kw, each_time, each_geo in zip(
                keywords, _per_item(timeframe, len(keywords)), _per_item(geo, len(keywords))
            )
        ],
        "category": category,
        "property": gprop,
    }
    params = {"hl": "en-US", "tz": _tz(), "req": json.dumps(req)}
    widgets = _request("POST", _EXPLORE_URL, params).get("widgets")
    if not isinstance(widgets, list):
        raise ParseError("Google's Explore answer had no widgets.")
    _remember()
    return [widget for widget in widgets if isinstance(widget, dict)]


def _widget_data(
    widget: Dict[str, Any], endpoint: str, changes: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """One widget's data; ``changes`` edits its request (e.g. another region level)."""
    try:
        request = dict(widget["request"])
        token = widget["token"]
    except (KeyError, TypeError, ValueError) as exc:
        raise ParseError("A Google Explore widget had no request or token.") from exc
    request.update(changes or {})
    params = {"req": json.dumps(request), "token": token, "tz": _tz()}
    return _request("GET", _WIDGET_URL + endpoint, params)


def _find(widgets: List[Dict[str, Any]], widget_id: str) -> Optional[Dict[str, Any]]:
    return next((widget for widget in widgets if widget.get("id") == widget_id), None)


def _interest_over_time(
    widgets: List[Dict[str, Any]], endpoint: str = "multiline"
) -> Dict[str, Any]:
    widget = _find(widgets, "TIMESERIES")
    if widget is None:
        if _find(widgets, "timeline_length_note"):
            raise InvalidParameterError(
                "Google compares time ranges only when they are equally long."
            )
        raise DownloadError("Google's Explore answer had no interest-over-time widget.")
    return _widget_data(widget, endpoint)


def _region_views(
    widget: Dict[str, Any],
    variants: Sequence[RegionVariant],
    parse: Callable[[Dict[str, Any]], RegionRows],
) -> Dict[str, Optional[RegionRows]]:
    """Extra region views; a view Google refuses is ``None``, as in the browser engine."""
    out: Dict[str, Optional[RegionRows]] = {}
    for resolution, include_low_volume in variants:
        key = _region_variant_key(resolution, include_low_volume)
        changes: Dict[str, Any] = {"includeLowSearchVolumeGeos": include_low_volume}
        if resolution:
            changes["resolution"] = resolution
        try:
            out[key] = parse(_widget_data(widget, "comparedgeo", changes))
        except (RateLimitError, DownloadError, ParseError, InvalidParameterError):
            out[key] = None
    return out


def _fetch_explore_http(
    keyword: str,
    geo: str,
    timeframe: str,
    category: int,
    want_related: bool,
    want_geo: bool,
    gprop: str = "",
    region_variants: Sequence[RegionVariant] = (),
) -> Dict[str, Any]:
    """The direct counterpart of ``_engine._fetch_explore``: the same result shape.

    Raises:
        RateLimitError: Google still refused (HTTP 403/429) once the call's
            patience was spent.
        InvalidParameterError: Google rejected the question (HTTP 400).
        DownloadError: network failure, another HTTP status, or no
            interest-over-time widget.
        ParseError: Google's answer was not the expected JSON.
    """
    widgets = _widgets([keyword], geo, timeframe, category, gprop)
    result: Dict[str, Any] = {"interest_over_time": _parse_multiline(_interest_over_time(widgets))}
    if want_related:
        related = _find(widgets, "RELATED_QUERIES")
        result["related_queries"] = (
            _parse_relatedsearches(_widget_data(related, "relatedsearches"))
            if related
            else {"top": [], "rising": []}
        )
    if want_geo:
        geo_widget = _find(widgets, "GEO_MAP")
        if geo_widget is None:
            result["interest_by_region"] = []
        else:
            regions = _widget_data(geo_widget, "comparedgeo")
            result["interest_by_region"] = _parse_comparedgeo(regions)
            if region_variants:
                result["region_variants"] = _region_views(
                    geo_widget, region_variants, _parse_comparedgeo
                )
    return result


def _fetch_comparison_http(
    keywords: List[str],
    geo: OneOrEach,
    timeframe: OneOrEach,
    category: int,
    want_geo: bool,
    gprop: str = "",
    region_variants: Sequence[RegionVariant] = (),
    want_related: bool = False,
    labels: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """The direct counterpart of ``_engine._fetch_comparison``: the same result shape.

    ``geo`` and ``timeframe`` may hold one value per keyword, which the browser
    engine cannot do; ``labels`` then names the columns (default: the keywords).
    Google draws no combined region map when the regions differ.
    ``want_related`` adds ``related_queries_by_keyword`` (``{keyword: {"top",
    "rising"}}``), which Google's answer includes per compared keyword; the
    browser engine has no equivalent. Raises as :func:`_fetch_explore_http`.
    """
    widgets = _widgets(keywords, geo, timeframe, category, gprop)
    labels = labels or keywords
    if len(set(_per_item(timeframe, len(keywords)))) > 1:
        points, averages = _parse_multirange(_interest_over_time(widgets, "multirange"), labels)
    else:
        points, averages = _parse_multiline_comparison(_interest_over_time(widgets), labels)
    result: Dict[str, Any] = {"interest_over_time": points, "averages": averages}

    def parse(data: Dict[str, Any]) -> RegionRows:
        return _parse_comparedgeo_comparison(data, labels)

    if want_geo:
        geo_widget = _find(widgets, "GEO_MAP")  # the combined map; per-keyword maps are suffixed
        if geo_widget is None:
            result["interest_by_region"] = []
        else:
            result["interest_by_region"] = parse(_widget_data(geo_widget, "comparedgeo"))
            if region_variants:
                result["region_variants"] = _region_views(geo_widget, region_variants, parse)
    if want_related:
        by_keyword: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
        for index, label in enumerate(labels):
            widget = _find(widgets, f"RELATED_QUERIES_{index}")
            if widget is not None:
                by_keyword[label] = _parse_relatedsearches(_widget_data(widget, "relatedsearches"))
        result["related_queries_by_keyword"] = by_keyword
    return result
