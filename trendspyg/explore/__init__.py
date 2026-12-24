#!/usr/bin/env python3
"""
Google Trends *Explore* path — keyword analysis over time.

This is the third trendspyg data path, alongside the real-time "Trending Now"
paths (``rss_downloader`` and ``downloader``). Where those answer *"what is
trending right now?"*, this answers *"how has interest in THIS keyword moved,
where is it strongest, and what do people search alongside it?"* — the
``interest_over_time`` / ``related_queries`` / ``interest_by_region`` data that
the archived ``pytrends`` was most used for.

How it works:
    Google's Explore page gets its data from ``/trends/api/explore`` (which
    returns one token per widget) and ``/trends/api/widgetdata/...``. By default
    trendspyg makes those same requests over plain HTTP (``_http``), about a
    second per question. If that stops working it drives Chrome to the page and
    replays the requests the page itself issued (``_engine``). Asked the same
    question in the same minute, both gave identical values (106 of 106 points,
    2026-12-24).

    Google refuses questions with HTTP 429 in two situations, both of which
    pass within about 80 seconds if the same cookie asks again; ``_http``
    describes them. The default settings wait that long.

The returned data is JSON-safe by construction (ISO dates, int values, plain
lists) — agent-ready without a separate ``normalize`` pass.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Literal,
    Optional,
    Sequence,
    Tuple,
    Union,
    cast,
)

if TYPE_CHECKING:
    import pandas as pd

from ..archive import _explore_cache_get_safely, _explore_cache_set_safely, _store_snapshot_safely
from ..exceptions import DownloadError, InvalidParameterError, ParseError, RateLimitError
from ..regions import validate_explore_geo
from ._cookies import _default_cookie_path, _forget_cookies
from ._engine import (  # noqa: F401  — re-exported: tests + backward compatibility
    _await_chart,
    _build_driver,
    _build_explore_url,
    _chart_errored,
    _chart_ready,
    _collect_widget_urls,
    _collect_widget_urls_comparison,
    _dismiss_cookie_banner,
    _fetch_comparison,
    _fetch_explore,
    _page_blocked,
    _raise_for_chart_status,
    _replay_widget,
    _req_comparison_size,
    _warm_up,
)
from ._http import _fetch_comparison_http, _fetch_explore_http, _visiting
from ._parsers import (  # noqa: F401  — re-exported: tests + backward compatibility
    _epoch_to_iso,
    _parse_comparedgeo,
    _parse_comparedgeo_comparison,
    _parse_multiline,
    _parse_multiline_comparison,
    _parse_relatedsearches,
    _strip_xssi,
)

_logger = logging.getLogger(__name__)

# Type aliases
TimeseriesFormat = Literal["dict", "dataframe", "json", "csv"]

#: Bumped when the Explore envelope changes shape so agents can detect drift.
#: 1.1 (trendspyg 1.5.0): added the ``gprop`` field (Google property).
#: 1.2 (trendspyg 1.6.0): added ``is_empty`` — True when the interest series has
#: no non-zero point (Google answers a no-data keyword with zeros; returned as-is).
EXPLORE_SCHEMA_VERSION = "1.2"

#: Bumped when the multi-keyword ComparisonEnvelope changes shape (new in 1.1.0).
#: 1.1 (trendspyg 1.5.0): added the ``gprop`` field (Google property).
#: 1.2 (trendspyg 2.0.0): one keyword can be compared across regions or time
#: ranges; points then name their ``dates`` and ``periods`` when the ranges differ.
COMPARISON_SCHEMA_VERSION = "1.2"

#: Google's own limits, measured 2026-12-24 by asking past them: a sixth term
#: and a 101st character are HTTP 400 (characters count as UTF-16 units: 100
#: Arabic letters pass, 100 emoji do not).
_MAX_COMPARISON_KEYWORDS = 5
_MAX_KEYWORD_LENGTH = 100

#: Every named period Google accepts. Measured the same day: "now 2-H", "now
#: 12-H", "now 3-d", "today 2-m", "4-m", "6-m", "1-y", "2-y" and "10-y" are HTTP 400.
_NAMED_TIMEFRAMES = (
    "now 1-H",
    "now 4-H",
    "now 1-d",
    "now 7-d",
    "today 1-m",
    "today 3-m",
    "today 12-m",
    "today 5-y",
    "all",
)
_DATE_RANGE = re.compile(
    r"(\d{4})-(\d{1,2})-(\d{1,2})(?:T(\d{1,2}))? (\d{4})-(\d{1,2})-(\d{1,2})(?:T(\d{1,2}))?"
)

_TIMESERIES_FORMATS = ("dict", "dataframe", "json", "csv")

#: Google properties the Explore page supports (verified live 2026-08-11).
#: "" = web search; "froogle" is Google's internal name for Shopping.
_VALID_GPROPS = ("", "images", "news", "youtube", "froogle")

# --------------------------------------------------------------------------- #
# Output formatting (interest-over-time only — already JSON-safe)
# --------------------------------------------------------------------------- #


def _format_timeseries(
    points: List[Dict[str, Any]], output_format: TimeseriesFormat
) -> Union[List[Dict[str, Any]], str, "pd.DataFrame"]:
    """Render the interest-over-time list in the requested output format."""
    if output_format == "dict":
        return points

    if output_format == "json":
        return json.dumps(points, indent=2)

    if output_format == "csv":
        import csv as _csv
        from io import StringIO

        buf = StringIO()
        writer = _csv.DictWriter(buf, fieldnames=["date", "value", "is_partial"])
        writer.writeheader()
        for point in points:
            writer.writerow(point)
        return buf.getvalue()

    if output_format == "dataframe":
        try:
            import pandas as pd
        except ImportError:
            raise ImportError(
                "pandas is required for 'dataframe' format.\n"
                "Install with: pip install trendspyg[analysis]"
            )
        return pd.DataFrame(points)

    raise InvalidParameterError(
        f"Invalid output_format: '{output_format}'. "
        "Must be one of: 'dict', 'dataframe', 'json', 'csv'"
    )


def _format_comparison(
    envelope: Dict[str, Any], output_format: TimeseriesFormat
) -> Union[Dict[str, Any], str, "pd.DataFrame"]:
    """Render a ComparisonEnvelope in the requested output format.

    ``dict``/``json`` return the full envelope. ``dataframe``/``csv`` render
    the interest-over-time series as a table with one column per keyword
    (pytrends-style): ``date, <kw1>, ..., <kwN>, is_partial``.
    """
    if output_format == "dict":
        return envelope

    if output_format == "json":
        return json.dumps(envelope, indent=2)

    keywords: List[str] = list(envelope["keywords"])
    fieldnames = ["date"] + keywords + ["is_partial"]
    table_rows = [
        {"date": p["date"], **p["values"], "is_partial": p["is_partial"]}
        for p in envelope["interest_over_time"]
    ]

    if output_format == "csv":
        import csv as _csv
        from io import StringIO

        buf = StringIO()
        writer = _csv.DictWriter(buf, fieldnames=fieldnames)
        writer.writeheader()
        for row in table_rows:
            writer.writerow(row)
        return buf.getvalue()

    if output_format == "dataframe":
        try:
            import pandas as pd
        except ImportError:
            raise ImportError(
                "pandas is required for 'dataframe' format.\n"
                "Install with: pip install trendspyg[analysis]"
            )
        return pd.DataFrame(table_rows, columns=fieldnames)

    raise InvalidParameterError(
        f"Invalid output_format: '{output_format}'. "
        "Must be one of: 'dict', 'dataframe', 'json', 'csv'"
    )


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #


def _validate_retry_params(max_retries: int, retry_wait: float) -> None:
    """Reject retry settings that would silently produce misleading errors.

    max_retries=0 would mean zero chart-load attempts — the call would always
    end in a confusing BrowserError rather than doing no retries.
    """
    if max_retries < 1:
        raise InvalidParameterError(
            f"max_retries must be >= 1 (got {max_retries}): "
            "max_retries x retry_wait is how long to wait while Google refuses."
        )
    if retry_wait <= 0:
        raise InvalidParameterError(
            f"retry_wait must be > 0 seconds (got {retry_wait}). "
            "It is how long each attempt watches the chart before reloading."
        )


def _validate_keyword(keyword: Any) -> str:
    """Return the stripped term, or refuse what Google would."""
    if not isinstance(keyword, str) or not keyword.strip():
        raise InvalidParameterError(f"keyword must be a non-empty string (got {keyword!r}).")
    term = keyword.strip()
    length = len(term.encode("utf-16-le", "surrogatepass")) // 2
    if length > _MAX_KEYWORD_LENGTH:
        raise InvalidParameterError(
            f"Google Trends accepts at most {_MAX_KEYWORD_LENGTH} characters per keyword "
            f"(got {length})."
        )
    return term


def _validate_timeframe(timeframe: Any) -> str:
    """Return the time range, or refuse one Google would reject, before any request."""
    text = timeframe.strip() if isinstance(timeframe, str) else ""
    if text in _NAMED_TIMEFRAMES:
        return text
    match = _DATE_RANGE.fullmatch(text)
    if match is None:
        raise InvalidParameterError(
            f"Invalid timeframe: {timeframe!r}. Google accepts "
            f"{', '.join(repr(name) for name in _NAMED_TIMEFRAMES)}, a date range "
            "('2025-01-01 2025-06-30') or an hourly range of up to about a week "
            "('2025-01-01T00 2025-01-03T12')."
        )
    parts = [int(part) if part else 0 for part in match.groups()]
    try:
        start, end = datetime(*parts[:4]), datetime(*parts[4:])  # type: ignore[arg-type]
    except ValueError as exc:
        raise InvalidParameterError(f"Invalid date in timeframe {timeframe!r}: {exc}.") from None
    if (match.group(4) is None) != (match.group(8) is None):
        raise InvalidParameterError(f"Give both ends of {timeframe!r} an hour, or neither.")
    if end < start:
        raise InvalidParameterError(f"timeframe {timeframe!r} ends before it starts.")
    if end.year < 2004:
        # Google answers this one with a misleading HTTP 429, not a 400.
        raise InvalidParameterError("Google Trends data starts in 2004.")
    return text


def _direct_only(keywords: Sequence[str]) -> str:
    """Why these terms cannot go through Chrome (``""`` if they can).

    The Explore page's address separates terms with commas, so Chrome would
    show "paris, france" as "paris" against "france".
    """
    return "A keyword containing a comma" if any("," in kw for kw in keywords) else ""


def _validate_comparison_keywords(keywords: Sequence[str]) -> List[str]:
    """Validate and clean 2-5 distinct terms to compare; return them stripped.

    A plain string is rejected explicitly, because iterating it as characters
    would produce a nonsense comparison.
    """
    terms, _, _, _ = _comparison_columns(keywords, "", "all")
    return terms


def _comparison_columns(
    keywords: Any, geo: Any, timeframe: Any
) -> Tuple[List[str], List[str], List[str], List[str]]:
    """Validated ``(terms, regions, time ranges, labels)``, one of each per compared line."""
    if isinstance(keywords, str) or not isinstance(keywords, Iterable):
        raise InvalidParameterError(
            "keywords must be a list of 2-5 search terms, not a single string. "
            'Example: download_google_trends_comparison(["bitcoin", "ethereum"]). '
            "For one keyword use download_google_trends_interest_over_time."
        )
    terms = [_validate_keyword(item) for item in keywords]
    geos = [validate_explore_geo(one) for one in _as_list(geo)]
    times = [_validate_timeframe(one) for one in _as_list(timeframe)]
    size = max(len(terms), len(geos), len(times))
    if not 2 <= size <= _MAX_COMPARISON_KEYWORDS:
        raise InvalidParameterError(
            f"Pass between 2 and {_MAX_COMPARISON_KEYWORDS} keywords to compare (got {size}), "
            "or one keyword with a list of regions or time ranges. Google compares at most "
            f"{_MAX_COMPARISON_KEYWORDS}; for a single keyword use "
            "download_google_trends_interest_over_time."
        )
    if any(len(values) not in (1, size) for values in (terms, geos, times)):
        raise InvalidParameterError(
            f"keywords ({len(terms)}), geo ({len(geos)}) and timeframe ({len(times)}) must each "
            "hold one value, or one per compared line."
        )
    terms, geos, times = (
        values * size if len(values) == 1 else values for values in (terms, geos, times)
    )
    if "" in geos and len(set(geos)) > 1:
        raise InvalidParameterError("Google does not compare worldwide with single regions.")
    names = [term.lower() for term in terms]
    labels = []
    for term, name, one_geo, one_time in zip(terms, names, geos, times):
        differs = [one_geo] if len(set(geos)) > 1 else []
        differs += [one_time] if len(set(times)) > 1 else []
        labels.append(
            f"{term} ({', '.join(differs)})" if names.count(name) > 1 and differs else term
        )
    lowered = [label.lower() for label in labels]
    if len(set(lowered)) != len(lowered):
        duplicates = sorted({label for label in lowered if lowered.count(label) > 1})
        raise InvalidParameterError(
            f"Duplicate keyword(s) in comparison: {', '.join(duplicates)}. "
            "Google ignores case; list each term once, or give it different regions or "
            "time ranges."
        )
    return terms, geos, times, labels


def _as_list(value: Any) -> List[Any]:
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _validate_explore_cache(cache: Union[bool, str], cache_ttl: Optional[float]) -> bool:
    """Validate the Explore cache args up-front; return whether the disk cache is on.

    ``cache=True`` is rejected on purpose: on the RSS path ``True`` means the
    in-memory cache, which the Explore path does not have — silently treating
    ``True`` as "disk" would make the same value mean different things on
    different paths.
    """
    if cache is True or (isinstance(cache, str) and cache != "disk"):
        raise InvalidParameterError(
            "Invalid cache: %r. The Explore path has no in-memory cache; "
            "use cache='disk' for the persistent disk cache, or cache=False (default)." % (cache,)
        )
    if cache_ttl is not None:
        if not isinstance(cache_ttl, (int, float)) or isinstance(cache_ttl, bool) or cache_ttl <= 0:
            raise InvalidParameterError(
                "cache_ttl must be a positive number of seconds, got %r." % (cache_ttl,)
            )
    return cache == "disk"


def _validate_explore_cookies(cookies: Union[bool, str]) -> Optional[str]:
    """Validate the ``cookies`` arg up-front; return the jar path, or None when off.

    ``"disk"`` (the public default) or ``False``. ``True`` and other
    strings are rejected so the value can never mean different things.
    """
    if cookies is False:
        return None
    if cookies == "disk":
        return _default_cookie_path()
    raise InvalidParameterError(
        "Invalid cookies: %r. Use cookies='disk' (default) to keep Google's cookie "
        "between runs (a small file next to the archive DB, or the "
        "TRENDSPYG_COOKIES path), or cookies=False to write nothing." % (cookies,)
    )


def clear_explore_cookies(path: Optional[str] = None) -> bool:
    """Delete the Explore session cookie jar written by ``cookies="disk"``.

    Args:
        path: The jar file (default: the ``TRENDSPYG_COOKIES`` env var, else
            ``explore_cookies.json`` beside the archive DB).

    Returns:
        ``True`` if a file was removed, ``False`` if there was none.
    """
    return _forget_cookies(path)


def _validate_gprop(gprop: str) -> str:
    """Validate the Google property; returns it normalized (``"web"`` → ``""``).

    Fail-fast like the other Explore validations — a typo'd property must not
    cost a 10-40s browser run before erroring.
    """
    if gprop == "web":
        return ""
    if not isinstance(gprop, str) or gprop not in _VALID_GPROPS:
        raise InvalidParameterError(
            "Invalid gprop: %r. Valid options: '' or 'web' (web search, default), "
            "'images', 'news', 'youtube', 'froogle' (Google Shopping)." % (gprop,)
        )
    return gprop


#: How keyword analysis reaches Google: "auto" (the default since 2.0.0) asks
#: directly first and starts Chrome only if that fails; "http" never starts
#: Chrome; "browser" always does (the default in 1.9.0).
_ENGINES = ("auto", "http", "browser")

#: Arguments the direct engine's functions take; it reads the cookie jar too,
#: and the rest (headless, the reload ladder) belong to the browser alone.
_DIRECT_ARGS = (
    "keyword",
    "keywords",
    "geo",
    "timeframe",
    "category",
    "want_related",
    "want_geo",
    "gprop",
    "region_variants",
)


def _validate_engine(engine: str) -> str:
    """Fail fast on an unknown engine, before any request or browser."""
    if engine not in _ENGINES:
        raise InvalidParameterError(
            "Invalid engine: %r. Use 'auto' (default: direct requests first, Chrome "
            "if Google refuses), 'http' (direct requests only; never starts Chrome) "
            "or 'browser' (always drives Chrome)." % (engine,)
        )
    return engine


def _run_engine(
    engine: str,
    browser: Callable[..., Dict[str, Any]],
    direct: Callable[..., Dict[str, Any]],
    direct_extra: Optional[Dict[str, Any]] = None,
    direct_only: str = "",
    **kwargs: Any,
) -> Dict[str, Any]:
    """Fetch with the chosen engine; ``"auto"`` uses the browser when the direct request fails.

    Both engines return the same shape. ``direct_extra`` carries arguments only
    the direct engine has (per-keyword related queries for comparisons).
    ``direct_only`` names what in this question Chrome cannot ask.
    """
    if direct_only and engine == "browser":
        raise InvalidParameterError(
            f"{direct_only} cannot be asked through Chrome. Use engine='auto' or 'http'."
        )
    if engine != "browser":
        direct_kwargs = {name: value for name, value in kwargs.items() if name in _DIRECT_ARGS}
        direct_kwargs.update(direct_extra or {})
        try:
            patience = kwargs.get("max_load_attempts", 10) * kwargs.get("per_attempt_wait", 8.0)
            with _visiting(kwargs.get("cookie_path"), patience):
                return direct(**direct_kwargs)
        except (RateLimitError, DownloadError, ParseError) as exc:
            if engine == "http" or direct_only:
                raise
            if isinstance(exc, RateLimitError) and patience < 60:
                raise  # Chrome is refused by the same rules; only a longer wait would tell more
            _logger.info("Direct Explore request failed (%s); using the browser.", exc)
    return browser(**kwargs)


def _default_cache_ttl(timeframe: str) -> float:
    """Freshness default by data granularity: ``"now *"`` timeframes carry
    hourly points that move all day (1h); everything else is daily/weekly (24h)."""
    return 3600.0 if timeframe.strip().lower().startswith("now ") else 86400.0


def _explore_cache_key(
    keyword: str,
    geo: str,
    timeframe: str,
    category: int,
    want_related: bool,
    want_geo: bool,
    gprop: str = "",
) -> str:
    """Exact-match cache key over every parameter that shapes the payload.

    The keyword is lowercased — Google treats search terms case-insensitively
    (the shipped comparison validation already relies on this).
    """
    return "explore|%s|%s|%s|%s|%s|%s|%s" % (
        keyword.lower(),
        geo,
        timeframe,
        category,
        want_related,
        want_geo,
        gprop,
    )


def _explore_cache_lookup(
    keyword: str,
    geo: str,
    timeframe: str,
    category: int,
    want_related: bool,
    want_geo: bool,
    gprop: str,
    ttl: float,
    db_path: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Disk-cache lookup that lets a bigger cached answer serve a smaller question.

    Exact key first. On a miss, any cached payload for the same keyword / geo /
    timeframe / category / gprop whose widgets are a *superset* of the wanted
    ones is trimmed down and served — a ``--full`` fetch already contains the
    plain interest-over-time series (1.6.0; before, ``explore -k x --full``
    followed by ``explore -k x`` cost a second fetch). The trimmed
    payload equals what a fresh fetch with the wanted flags would return.
    """
    exact = _explore_cache_get_safely(
        _explore_cache_key(keyword, geo, timeframe, category, want_related, want_geo, gprop),
        ttl,
        db_path=db_path,
    )
    if exact is not None:
        return cast(Dict[str, Any], exact)
    for cached_related, cached_geo in ((True, True), (True, False), (False, True)):
        if (cached_related, cached_geo) == (want_related, want_geo):
            continue
        if (want_related and not cached_related) or (want_geo and not cached_geo):
            continue  # not a superset of what is wanted
        hit = _explore_cache_get_safely(
            _explore_cache_key(
                keyword, geo, timeframe, category, cached_related, cached_geo, gprop
            ),
            ttl,
            db_path=db_path,
        )
        if hit is not None:
            data = dict(hit["data"])
            if not want_related:
                data.pop("related_queries", None)
            if not want_geo:
                data.pop("interest_by_region", None)
            return {"fetched_at": hit["fetched_at"], "data": data}
    return None


def _comparison_cache_key(
    keywords: Sequence[str],
    geo: str,
    timeframe: str,
    category: int,
    want_geo: bool,
    gprop: str = "",
) -> str:
    """Comparison cache key; keyword ORDER is part of it (output shape follows it)."""
    return "comparison|%s|%s|%s|%s|%s|%s" % (
        json.dumps([kw.lower() for kw in keywords]),
        geo,
        timeframe,
        category,
        want_geo,
        gprop,
    )


def _build_explore_envelope(
    keyword: str,
    geo: str,
    timeframe: str,
    fetched_at: str,
    data: Dict[str, Any],
    gprop: str = "",
) -> Dict[str, Any]:
    """One construction for the ExploreEnvelope — fresh fetches, cache hits,
    and archive rows all go through here so the shape cannot drift."""
    series = data["interest_over_time"]
    return {
        "schema_version": EXPLORE_SCHEMA_VERSION,
        "source": "explore",
        "keyword": keyword,
        "geo": geo,
        "timeframe": timeframe,
        "gprop": gprop,
        "fetched_at": fetched_at,
        "count": len(series),
        # Google answers a keyword it has no data for with an all-zero series
        # (observed 2026-08-19); returned as-is, flagged here so agents can tell
        # "no data" from "genuinely flat". Precise meaning: no non-zero point.
        # Google samples, so a noise-floor keyword can come back all-zero on one
        # run and with a lone 100 spike on another (also observed 2026-08-19,
        # same keyword, ~1h apart) — a lone spike with empty related/regions is
        # still "no data" in practice; this flag does not try to guess that.
        "is_empty": not any(point.get("value") for point in series),
        "interest_over_time": series,
        "related_queries": data.get("related_queries", {"top": [], "rising": []}),
        "interest_by_region": data.get("interest_by_region", []),
    }


def _build_comparison_envelope(
    keywords: List[str],
    geo: str,
    timeframe: str,
    fetched_at: str,
    data: Dict[str, Any],
    gprop: str = "",
) -> Dict[str, Any]:
    """One construction for the ComparisonEnvelope (see _build_explore_envelope)."""
    series = data["interest_over_time"]
    return {
        "schema_version": COMPARISON_SCHEMA_VERSION,
        "source": "explore_comparison",
        "keywords": keywords,
        "geo": geo,
        "timeframe": timeframe,
        "gprop": gprop,
        "fetched_at": fetched_at,
        "count": len(series),
        "averages": data["averages"],
        "interest_over_time": series,
        "interest_by_region": data.get("interest_by_region", []),
    }


def download_google_trends_interest_over_time(
    keyword: str,
    geo: str = "US",
    timeframe: str = "today 12-m",
    category: int = 0,
    headless: bool = True,
    output_format: TimeseriesFormat = "dict",
    max_retries: int = 10,
    retry_wait: float = 8.0,
    cache: Union[bool, str] = False,
    cache_ttl: Optional[float] = None,
    archive: bool = False,
    db_path: Optional[str] = None,
    gprop: str = "",
    cookies: Union[bool, str] = "disk",
    engine: str = "auto",
) -> Union[List[Dict[str, Any]], str, "pd.DataFrame"]:
    """Download a keyword's *interest over time* — the headline Explore metric.

    This is the data the archived ``pytrends`` was most used for: Google's
    0-100 relative-interest index for one search term across a time range.

    Args:
        keyword: Search term of up to 100 characters (Google's limit) or a
            selected Google topic ID from ``get_keyword_suggestions``. Topic selection is explicit.
        geo: Country / sub-region code (e.g. ``"US"``, ``"GB"``, ``"US-CA"``).
             Any of Google's 3,681 Explore regions, US metro areas included
             (``"US-NY-501"``); ``""`` is worldwide. Default ``"US"``.
        timeframe: One of the named ranges Google accepts (``"now 1-H"``,
            ``"now 4-H"``, ``"now 1-d"``, ``"now 7-d"``, ``"today 1-m"``,
            ``"today 3-m"``, ``"today 12-m"`` (default), ``"today 5-y"``,
            ``"all"``), a date range from 2004 on (``"2024-01-01 2024-12-31"``)
            or an hourly range of up to about a week
            (``"2024-01-01T00 2024-01-03T12"``). Google has no others
            (``"today 6-m"``, for instance, is refused): use dates.
        category: Google Trends category id (0 = all categories).
        headless: Run Chrome headless (default True).
        output_format: ``"dict"`` (default), ``"dataframe"``, ``"json"``, ``"csv"``.
        max_retries, retry_wait: Their product, 80 seconds by default, is
            how long to wait out a refusal (HTTP 429). Every refusal measured
            passed within that time. With Chrome, ``max_retries`` page loads
            are watched for ``retry_wait`` seconds each.
        cache: ``False`` (default) or ``"disk"`` — serve an identical recent
            request from the local archive DB without asking Google (new in
            1.4.0). There is no in-memory mode; ``True`` is rejected.
        cache_ttl: Max age in seconds a cached result may be served (default:
            1 hour for ``"now *"`` timeframes, 24 hours otherwise — hourly
            points go stale much faster than weekly ones).
        archive: Also record this fetch (as a full ExploreEnvelope snapshot)
            in the local archive DB. Only fresh fetches are archived — cache
            hits are not re-recorded. A failed write warns instead of raising.
        db_path: Archive/disk-cache file (default: the TRENDSPYG_DB env var,
            else the platform data dir).
        gprop: Google property to analyze (new in 1.5.0): ``""``/``"web"``
            (default, web search), ``"images"``, ``"news"``, ``"youtube"``
            (YouTube search interest), or ``"froogle"`` (Google Shopping).
        cookies: ``"disk"`` (default since 2.0.0) keeps Google's anonymous
            visitor cookie in a small JSON file beside the archive DB (or at
            ``TRENDSPYG_COOKIES``) and presents it in later runs. On a busy
            address Google answers only cookies older than about 75 seconds,
            so without it every new process may wait that long. ``False``
            writes nothing; ``clear_explore_cookies()`` deletes the file.
        engine: How to reach Google. ``"auto"`` (default since 2.0.0) asks
            directly, about a second per question, and starts Chrome only if
            that fails. ``"http"`` never starts Chrome. ``"browser"`` always
            does (10-30 s; the default before 2.0.0). The result is the same.
            Direct requests follow the ``HTTPS_PROXY`` / ``HTTP_PROXY``
            environment variables; Chrome does not, so use ``"http"`` to keep
            every request on a proxy.

    Returns:
        For ``"dict"``: a list of ``{'date': ISO8601, 'value': int,
        'is_partial': bool}`` points, oldest first. A keyword Google has no
        data for comes back empty, or as a series of zeros from Chrome;
        ``download_google_trends_explore`` flags it as ``is_empty``. Other formats render the
        same data. Every value is JSON-safe.

    Raises:
        InvalidParameterError: If ``keyword`` is empty, ``geo`` or
            ``output_format`` is invalid, ``max_retries`` < 1,
            ``retry_wait`` <= 0, or ``cache``/``cache_ttl``/``cookies`` is invalid.
            Validated up-front, before the browser starts.
        RateLimitError: If Google still refuses after the wait.
        BrowserError: If Chrome cannot start.
        DownloadError: If the data cannot be retrieved after the chart renders.

    Performance:
        About a second; up to 80 s more while Google refuses. Google allows
        roughly 90 questions a minute from one address. Chrome, when used,
        works within a 40-90 s budget plus start-up.

    Examples:
        >>> series = download_google_trends_interest_over_time("bitcoin", geo="US")
        >>> series[-1]
        {'date': '2026-05-31T00:00:00+00:00', 'value': 57, 'is_partial': True}
    """
    keyword = _validate_keyword(keyword)
    timeframe = _validate_timeframe(timeframe)
    _validate_retry_params(max_retries, retry_wait)
    if output_format not in _TIMESERIES_FORMATS:
        # Fail fast — before any request, not after it.
        raise InvalidParameterError(
            f"Invalid output_format: '{output_format}'. "
            "Must be one of: 'dict', 'dataframe', 'json', 'csv'"
        )
    use_disk_cache = _validate_explore_cache(cache, cache_ttl)
    cookie_path = _validate_explore_cookies(cookies)
    gprop = _validate_gprop(gprop)
    engine = _validate_engine(engine)
    geo = validate_explore_geo(geo)

    cache_key = _explore_cache_key(keyword, geo, timeframe, category, False, False, gprop)
    if use_disk_cache:
        ttl = cache_ttl if cache_ttl is not None else _default_cache_ttl(timeframe)
        hit = _explore_cache_lookup(
            keyword, geo, timeframe, category, False, False, gprop, ttl, db_path
        )
        if hit is not None:
            return _format_timeseries(hit["data"]["interest_over_time"], output_format)

    data = _run_engine(
        engine,
        _fetch_explore,
        _fetch_explore_http,
        direct_only=_direct_only([keyword]),
        keyword=keyword,
        geo=geo,
        timeframe=timeframe,
        category=category,
        headless=headless,
        want_related=False,
        want_geo=False,
        max_load_attempts=max_retries,
        per_attempt_wait=retry_wait,
        gprop=gprop,
        cookie_path=cookie_path,
    )
    fetched_at = datetime.now(timezone.utc).isoformat()
    if use_disk_cache:
        _explore_cache_set_safely(
            cache_key, {"fetched_at": fetched_at, "data": data}, db_path=db_path
        )
    # Only fresh fetches are archived — cache hits never re-record.
    if archive:
        _store_snapshot_safely(
            _build_explore_envelope(keyword, geo, timeframe, fetched_at, data, gprop),
            db_path=db_path,
        )
    return _format_timeseries(data["interest_over_time"], output_format)


def download_google_trends_explore(
    keyword: str,
    geo: str = "US",
    timeframe: str = "today 12-m",
    category: int = 0,
    headless: bool = True,
    include_related: bool = True,
    include_geo: bool = True,
    max_retries: int = 10,
    retry_wait: float = 8.0,
    cache: Union[bool, str] = False,
    cache_ttl: Optional[float] = None,
    archive: bool = False,
    db_path: Optional[str] = None,
    gprop: str = "",
    cookies: Union[bool, str] = "disk",
    engine: str = "auto",
) -> Dict[str, Any]:
    """Download the full Explore picture for a keyword in a single browser load.

    Returns an :class:`~trendspyg.types.ExploreEnvelope` combining interest over
    time, related queries (top + rising), and interest by region — every field
    present and JSON-safe, so an agent learns the shape once.

    Args:
        keyword: Search term or a selected Google topic ID from
            ``get_keyword_suggestions``. Topic selection is explicit.
        geo: Country / sub-region code (default ``"US"``).
        timeframe: Google Trends date range (default ``"today 12-m"``).
        category: Google Trends category id (0 = all).
        headless: Run Chrome headless (default True).
        include_related: Include related queries (top + rising). Default True.
        include_geo: Include interest by region. Default True.
        max_retries, retry_wait: Their product, 80 seconds by default, is
            how long to wait out a refusal; see
            :func:`download_google_trends_interest_over_time`.
        cache: ``False`` (default) or ``"disk"`` — serve an identical recent
            request from the local archive DB without asking Google (new in
            1.4.0). On a hit ``fetched_at`` is the ORIGINAL fetch time, so the
            envelope stays honest about the data's age. ``True`` is rejected
            (no in-memory mode on this path).
        cache_ttl: Max age in seconds a cached result may be served (default:
            1 hour for ``"now *"`` timeframes, 24 hours otherwise).
        archive: Also record this fetch in the local archive DB (fresh fetches
            only — cache hits are not re-recorded; failed writes warn).
        db_path: Archive/disk-cache file (default: TRENDSPYG_DB env var, else
            the platform data dir).
        gprop: Google property to analyze (new in 1.5.0): ``""``/``"web"``
            (default), ``"images"``, ``"news"``, ``"youtube"``, ``"froogle"``
            (Google Shopping).
        cookies: ``"disk"`` (default since 2.0.0) keeps Google's anonymous
            visitor cookie in a small JSON file beside the archive DB (or at
            ``TRENDSPYG_COOKIES``) and presents it in later runs. On a busy
            address Google answers only cookies older than about 75 seconds,
            so without it every new process may wait that long. ``False``
            writes nothing; ``clear_explore_cookies()`` deletes the file.
        engine: ``"auto"`` (default), ``"http"`` (never starts Chrome) or
            ``"browser"``; see :func:`download_google_trends_interest_over_time`.

    Returns:
        ``{schema_version, source, keyword, geo, timeframe, gprop, fetched_at,
        interest_over_time, related_queries: {top, rising}, interest_by_region}``.
        ``related_queries`` / ``interest_by_region`` are empty when not requested
        or when Google did not return them (best-effort — the chart is the
        guaranteed payload).

    Raises:
        InvalidParameterError, RateLimitError, BrowserError, DownloadError — see
        :func:`download_google_trends_interest_over_time`.

    Examples:
        >>> env = download_google_trends_explore("bitcoin", geo="US")
        >>> env["count"], len(env["interest_over_time"])
        (53, 53)
        >>> env["related_queries"]["rising"][0]["query"]
        'bitcoin etf price'
    """
    keyword = _validate_keyword(keyword)
    timeframe = _validate_timeframe(timeframe)
    _validate_retry_params(max_retries, retry_wait)
    use_disk_cache = _validate_explore_cache(cache, cache_ttl)
    cookie_path = _validate_explore_cookies(cookies)
    gprop = _validate_gprop(gprop)
    engine = _validate_engine(engine)
    geo = validate_explore_geo(geo)

    cache_key = _explore_cache_key(
        keyword, geo, timeframe, category, include_related, include_geo, gprop
    )
    if use_disk_cache:
        ttl = cache_ttl if cache_ttl is not None else _default_cache_ttl(timeframe)
        hit = _explore_cache_lookup(
            keyword,
            geo,
            timeframe,
            category,
            include_related,
            include_geo,
            gprop,
            ttl,
            db_path,
        )
        if hit is not None:
            return _build_explore_envelope(
                keyword, geo, timeframe, hit["fetched_at"], hit["data"], gprop
            )

    data = _run_engine(
        engine,
        _fetch_explore,
        _fetch_explore_http,
        direct_only=_direct_only([keyword]),
        keyword=keyword,
        geo=geo,
        timeframe=timeframe,
        category=category,
        headless=headless,
        want_related=include_related,
        want_geo=include_geo,
        max_load_attempts=max_retries,
        per_attempt_wait=retry_wait,
        gprop=gprop,
        cookie_path=cookie_path,
    )
    fetched_at = datetime.now(timezone.utc).isoformat()
    envelope = _build_explore_envelope(keyword, geo, timeframe, fetched_at, data, gprop)
    if use_disk_cache:
        _explore_cache_set_safely(
            cache_key, {"fetched_at": fetched_at, "data": data}, db_path=db_path
        )
    # Only fresh fetches are archived — cache hits never re-record.
    if archive:
        _store_snapshot_safely(envelope, db_path=db_path)
    return envelope


def download_google_trends_comparison(
    keywords: Sequence[str],
    geo: Union[str, Sequence[str]] = "US",
    timeframe: Union[str, Sequence[str]] = "today 12-m",
    category: int = 0,
    headless: bool = True,
    output_format: TimeseriesFormat = "dict",
    include_geo: bool = True,
    max_retries: int = 10,
    retry_wait: float = 8.0,
    cache: Union[bool, str] = False,
    cache_ttl: Optional[float] = None,
    archive: bool = False,
    db_path: Optional[str] = None,
    gprop: str = "",
    cookies: Union[bool, str] = "disk",
    engine: str = "auto",
) -> Union[Dict[str, Any], str, "pd.DataFrame"]:
    """Compare 2-5 keywords on Google's shared relative-interest scale.

    This is the pytrends ``kw_list`` use case: one browser load returns the
    comparison chart's data — every value on a single 0-100 scale relative to
    the strongest term, so the keywords are directly comparable (unlike
    fetching them one at a time, where each series is scaled independently).

    New in 1.1.0. Behavior verified live against Google's comparison page:
    one combined time-series request, values aligned to keyword order, plus a
    combined per-region breakdown.

    Args:
        keywords: 2-5 distinct search terms or selected Google topic IDs,
            e.g. ``["bitcoin", "ethereum"]``. Use ``get_keyword_suggestions``
            to choose topics explicitly; output keys retain the supplied IDs.
            Give one term to compare it with itself across regions or time
            ranges. Google compares at most 5 lines.
        geo: Country / sub-region code (e.g. ``"US"``, ``"GB"``, ``"US-CA"``),
            or a list with one per line: ``(["coffee"], geo=["US", "GB"])``
            (new in 2.0.0). Google does not compare worldwide with a region.
        timeframe: Time range (default ``"today 12-m"``), see
            :func:`download_google_trends_interest_over_time`; or a list of
            equally long date ranges, one per line (new in 2.0.0).
        category: Google Trends category id (0 = all categories).
        headless: Run Chrome headless (default True).
        output_format: ``"dict"`` (default) and ``"json"`` return the full
            :class:`~trendspyg.types.ComparisonEnvelope`; ``"dataframe"`` and
            ``"csv"`` render the interest-over-time series as a table with one
            column per keyword (``date, <kw1>, ..., <kwN>, is_partial``).
        include_geo: Include the combined interest-by-region breakdown
            (default True). Pass False to skip the extra scroll/fetch.
        max_retries, retry_wait: Their product, 80 seconds by default, is
            how long to wait out a refusal; see
            :func:`download_google_trends_interest_over_time`.
        cache: ``False`` (default) or ``"disk"`` — serve an identical recent
            comparison from the local archive DB without asking Google (new
            in 1.4.0). Keyword order is part of the cache key (the output
            shape follows it). ``True`` is rejected (no in-memory mode).
        cache_ttl: Max age in seconds a cached result may be served (default:
            1 hour for ``"now *"`` timeframes, 24 hours otherwise).
        archive: Also record this fetch (source ``"explore_comparison"``) in
            the local archive DB — every compared keyword becomes queryable
            via ``get_keyword_history``. Fresh fetches only; failed writes
            warn instead of raising.
        db_path: Archive/disk-cache file (default: TRENDSPYG_DB env var, else
            the platform data dir).
        gprop: Google property to compare on (new in 1.5.0): ``""``/``"web"``
            (default), ``"images"``, ``"news"``, ``"youtube"``, ``"froogle"``
            (Google Shopping).
        cookies: ``"disk"`` (default since 2.0.0) keeps Google's anonymous
            visitor cookie in a small JSON file beside the archive DB (or at
            ``TRENDSPYG_COOKIES``) and presents it in later runs. On a busy
            address Google answers only cookies older than about 75 seconds,
            so without it every new process may wait that long. ``False``
            writes nothing; ``clear_explore_cookies()`` deletes the file.
        engine: ``"auto"`` (default), ``"http"`` (never starts Chrome) or
            ``"browser"``; see :func:`download_google_trends_interest_over_time`.

    Returns:
        For ``"dict"``: ``{schema_version, source, keywords, geo, timeframe,
        gprop, fetched_at, count, averages: {kw: int}, interest_over_time:
        [{date, values: {kw: int}, is_partial}], interest_by_region:
        [{geo_code, geo_name, values: {kw: int}, top_keyword}]}``.
        Every value is JSON-safe. A term given more than once is named by
        what differs, e.g. ``"coffee (US)"``; ``geo`` and ``timeframe`` then
        list the values, comma-separated. When time ranges are compared each
        point adds ``dates`` and ``periods`` per line; when regions are,
        ``interest_by_region`` is empty (Google draws no combined map).

    Raises:
        InvalidParameterError: If Google would refuse the comparison: not 2-5
            distinct lines, an unknown region or time range, unequal ranges.
            Also for an invalid ``output_format`` or retry setting.
        RateLimitError: If Google still refuses after the wait.
        BrowserError: If Chrome cannot start, or the Explore DOM changed.
        DownloadError: If the data cannot be retrieved after the chart renders.

    Performance:
        As the other Explore functions. One comparison is one question however
        many lines it has, and only a comparison returns comparable numbers.

    Examples:
        >>> env = download_google_trends_comparison(["bitcoin", "ethereum"])
        >>> env["averages"]
        {'bitcoin': 39, 'ethereum': 7}
        >>> env["interest_over_time"][-1]["values"]
        {'bitcoin': 41, 'ethereum': 6}
        >>> env["interest_by_region"][0]["top_keyword"]
        'bitcoin'
    """
    terms, geos, times, labels = _comparison_columns(keywords, geo, timeframe)
    _validate_retry_params(max_retries, retry_wait)
    if output_format not in _TIMESERIES_FORMATS:
        # Fail fast — before any request, not after it.
        raise InvalidParameterError(
            f"Invalid output_format: '{output_format}'. "
            "Must be one of: 'dict', 'dataframe', 'json', 'csv'"
        )
    use_disk_cache = _validate_explore_cache(cache, cache_ttl)
    cookie_path = _validate_explore_cookies(cookies)
    gprop = _validate_gprop(gprop)
    engine = _validate_engine(engine)

    geo, timeframe = ",".join(dict.fromkeys(geos)), ",".join(dict.fromkeys(times))
    cache_key = _comparison_cache_key(labels, geo, timeframe, category, include_geo, gprop)
    if use_disk_cache:
        ttl = cache_ttl if cache_ttl is not None else _default_cache_ttl(timeframe)
        hit = _explore_cache_get_safely(cache_key, ttl, db_path=db_path)
        if hit is not None:
            return _format_comparison(
                _build_comparison_envelope(
                    labels, geo, timeframe, hit["fetched_at"], hit["data"], gprop
                ),
                output_format,
            )

    direct_only, direct_extra = _direct_only(terms), {}
    if len(set(geos)) > 1 or len(set(times)) > 1:
        direct_only = "A comparison across regions or time ranges"
        direct_extra = {"geo": geos, "timeframe": times, "labels": labels}
    data = _run_engine(
        engine,
        _fetch_comparison,
        _fetch_comparison_http,
        direct_only=direct_only,
        direct_extra=direct_extra,
        keywords=terms,
        geo=geo,
        timeframe=timeframe,
        category=category,
        headless=headless,
        want_geo=include_geo,
        max_load_attempts=max_retries,
        per_attempt_wait=retry_wait,
        gprop=gprop,
        cookie_path=cookie_path,
    )
    fetched_at = datetime.now(timezone.utc).isoformat()
    envelope = _build_comparison_envelope(labels, geo, timeframe, fetched_at, data, gprop)
    if use_disk_cache:
        _explore_cache_set_safely(
            cache_key, {"fetched_at": fetched_at, "data": data}, db_path=db_path
        )
    # Only fresh fetches are archived — cache hits never re-record.
    if archive:
        _store_snapshot_safely(envelope, db_path=db_path)
    return _format_comparison(envelope, output_format)
