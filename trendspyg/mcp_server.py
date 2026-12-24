"""MCP server exposing trendspyg as tools for AI agents.

Lets any MCP client (Claude Desktop, Claude Code, Cursor, ...) query Google
Trends through trendspyg — no Python required on the agent side.

Install and run::

    pip install trendspyg[mcp]     # needs Python 3.10+
    trendspyg-mcp                  # stdio transport

The tool functions below are plain, framework-free functions so they import
and test on every Python trendspyg supports (3.8+); only ``build_server()``
touches the ``mcp`` SDK, which requires Python 3.10+.
"""

import functools
from typing import Any, Callable, Dict, List, Optional, Type, Union, cast

from .archive import get_keyword_history, read_archive
from .config import CATEGORIES, COUNTRIES, TIME_PERIODS, US_STATES
from .downloader import download_google_trends_csv
from .exceptions import TrendspygException
from .explore import download_google_trends_comparison, download_google_trends_interest_over_time
from .keywords import get_keyword_suggestions
from .monitor import diff_trends
from .regions import region_names, validate_explore_geo, validate_geo
from .rss_downloader import (
    download_google_trends_rss,
    download_google_trends_rss_batch,
)
from .version import __version__

SERVER_NAME = "trendspyg"

_INSTRUCTIONS = (
    "Use suggest_keywords to resolve ambiguous text to topic IDs without Chrome. "
    "Choose the intended title/type explicitly, then pass its mid to an interest tool; "
    "keep the ID-to-label mapping when explaining results. Suggestions are not "
    "a popularity ranking and empty suggestions do not mean zero interest. "
    "Live Google Trends data. Every tool answers in seconds and none needs a browser "
    "in normal use. get_trending_now gives a region's top 10 with news; get_trending_full "
    "gives the whole list with filters. get_interest_over_time and "
    "compare_interest_over_time answer questions about a keyword's history; Google "
    "allows roughly 90 such questions a minute from one address, and an identical "
    "repeat is served from a local cache (1h for 'now *' timeframes, 24h otherwise). "
    "If one fails with a rate-limit error, ask again after a minute or two: Google makes "
    "this machine's cookie age a little first. The cookie is kept in a small file beside "
    "the cache (delete it with trendspyg.clear_explore_cookies()). "
    "get_trending_history answers 'what WAS trending' instantly from this "
    "machine's local archive (no network; only covers fetches that were "
    "recorded with archiving on). Pass archive=true to Trending Now fetch tools "
    "from the first call to build that history; cached reads do not add observations."
)

_MAX_COMPARE_GEOS = 20

# Wait at most 24 s while Google refuses: MCP clients commonly give up after 60 s,
# and the cookie keeps ageing between calls.
_EXPLORE_MAX_RETRIES = 4
_EXPLORE_RETRY_WAIT = 6.0

# Last raw snapshot per geo, so get_trend_changes can diff against the
# previous call within this server process's lifetime.
_last_snapshots: Dict[str, List[Dict[str, Any]]] = {}


def get_trending_now(geo: str = "US", archive: bool = False) -> Dict[str, Any]:
    """Get what is trending on Google right now for a country or sub-region.

    Fast (typically 0.2-2s, no browser). Returns a normalized envelope with at most 10
    trends (get_trending_full has them all): keyword, rank, search volume
    (text + numeric minimum), start time, related queries, news articles with sources, and an image.
    geo examples: "US", "GB", "JP", "US-CA". Use list_supported_options
    for the full list.
    Pass archive=true from the first fetch to record fresh observations locally
    for get_trending_history. Cached reads do not add history; use
    get_trend_changes(archive=true) to record a fresh poll when needed.
    """
    # normalize=True always returns the envelope dict; the annotation is a wide Union.
    envelope = cast(
        Dict[str, Any], download_google_trends_rss(geo=geo, normalize=True, archive=archive)
    )
    return envelope


def _compact_envelope(envelope: Dict[str, Any]) -> Dict[str, Any]:
    """The normalized envelope minus per-trend news, images, related queries and
    URLs — keyword, rank, volume and active flag only (measured 2026-08-19:
    45.8 KB → 2.8 KB for 3 geos)."""
    return {
        "schema_version": envelope.get("schema_version"),
        "source": envelope.get("source"),
        "geo": envelope.get("geo"),
        "fetched_at": envelope.get("fetched_at"),
        "count": envelope.get("count"),
        "trends": [
            {
                "keyword": t.get("keyword"),
                "rank": t.get("rank"),
                "volume_min": t.get("volume_min"),
                "is_active": t.get("is_active"),
            }
            for t in envelope.get("trends", [])
        ],
    }


def compare_trending(
    geos: List[str], compact: bool = False, archive: bool = False
) -> Dict[str, Any]:
    """Get current Google trends for several countries/states in one call.

    Fast (typically 0.2-2s per geo, no browser). Returns {geo: envelope} with the same
    normalized shape as get_trending_now. Accepts 1-20 geo codes, e.g.
    ["US", "GB", "DE"]. The full envelopes are large (about 15 KB per geo:
    news articles and images per trend) — pass compact=true to get only
    keyword, rank, volume_min and is_active per trend (about 1 KB per geo),
    which is enough to compare what is trending where.
    Pass archive=true from the first fetch to record fresh observations locally
    for get_trending_history. Cached reads do not add history; use
    get_trend_changes(archive=true) to record a fresh poll when needed.
    """
    if not geos or len(geos) > _MAX_COMPARE_GEOS:
        raise ValueError(
            f"Pass between 1 and {_MAX_COMPARE_GEOS} geo codes (got {len(geos)}). "
            "For a broad sweep, call this tool several times with smaller batches."
        )
    results = download_google_trends_rss_batch(
        list(geos), show_progress=False, normalize=True, archive=archive
    )
    if compact:
        # normalize=True always yields envelope dicts; the batch annotation is a wide Union.
        return {geo: _compact_envelope(cast(Dict[str, Any], env)) for geo, env in results.items()}
    return dict(results)


def get_trend_changes(geo: str = "US", archive: bool = False) -> Dict[str, Any]:
    """Report what changed in Google trends for a geo since this tool was last called.

    Fast (typically 0.2-2s, no browser). The first call for a geo captures a baseline
    and reports no changes; each later call returns events diffed against
    the previous call: new, dropped, volume_up, volume_down, rank_change.
    Useful for monitoring a topic over a conversation or scheduled runs.
    Pass archive=true from the first fetch to record fresh observations locally
    for get_trending_history. Cached reads do not add history; use
    get_trend_changes(archive=true) to record a fresh poll when needed.
    """
    geo = validate_geo(geo)
    current = cast(
        List[Dict[str, Any]],
        download_google_trends_rss(geo=geo, output_format="dict", cache=False, archive=archive),
    )
    previous = _last_snapshots.get(geo)
    _last_snapshots[geo] = current

    if previous is None:
        return {
            "geo": geo,
            "baseline": True,
            "trend_count": len(current),
            "changes": [],
            "message": (
                "Baseline captured for this geo in this session. "
                "Call again later to see what changed."
            ),
        }

    changes = diff_trends(previous, current)
    return {
        "geo": geo,
        "baseline": False,
        "previous_count": len(previous),
        "current_count": len(current),
        "change_count": len(changes),
        "changes": list(changes),
    }


def list_supported_options(country: str = "") -> Dict[str, Any]:
    """List the supported region codes and the filters get_trending_full accepts.

    Instant (no network). Returns the 125 countries with a Trending Now list,
    the US states, the category keys and hour windows for get_trending_full,
    and timeframes for get_interest_over_time. Pass country (e.g. "GB") to also
    get its sub-regions: trending_regions work in every tool,
    interest_regions (US metro areas included) only in the interest tools.
    """
    options: Dict[str, Any] = {
        "countries": dict(COUNTRIES),
        "us_states": dict(US_STATES),
        "csv_categories": sorted(CATEGORIES),
        "csv_hours": sorted(TIME_PERIODS),
        "explore_timeframe_examples": ["now 7-d", "today 1-m", "today 12-m", "today 5-y", "all"],
    }
    if country:
        prefix = validate_explore_geo(country).split("-")[0] + "-"
        for name, explore in (("trending_regions", False), ("interest_regions", True)):
            options[name] = {
                code: label
                for code, label in region_names(explore=explore).items()
                if code.startswith(prefix)
            }
    return options


def get_interest_over_time(
    keyword: str, geo: str = "US", timeframe: str = "today 12-m", gprop: str = ""
) -> List[Dict[str, Any]]:
    """Get Google's 0-100 relative search interest for a keyword over time.

    Takes about a second (up to 25 s while Google is refusing); an identical
    repeat is instant from a local cache (up to 1h old for "now *" timeframes,
    24h otherwise). On a rate-limit error ask again after a minute or two.
    Returns [{date, value, is_partial}, ...]; an empty list or all zeros means
    Google has no data for the keyword. keyword: up to 100 characters.
    geo: any region from list_supported_options, "" for worldwide.
    timeframe: "now 1-H", "now 4-H", "now 1-d", "now 7-d", "today 1-m",
    "today 3-m", "today 12-m", "today 5-y", "all", or dates as
    "YYYY-MM-DD YYYY-MM-DD" (Google has no "today 6-m": use dates).
    gprop selects the Google property: "" (web search, default), "youtube",
    "images", "news", or "froogle" (Google Shopping).
    """
    points = download_google_trends_interest_over_time(
        keyword,
        geo=geo,
        timeframe=timeframe,
        output_format="dict",
        max_retries=_EXPLORE_MAX_RETRIES,
        retry_wait=_EXPLORE_RETRY_WAIT,
        cache="disk",
        cookies="disk",
        gprop=gprop,
    )
    return list(points)


def compare_interest_over_time(
    keywords: List[str],
    geo: Union[str, List[str]] = "US",
    timeframe: Union[str, List[str]] = "today 12-m",
    gprop: str = "",
) -> Dict[str, Any]:
    """Compare 2-5 keywords, regions or date ranges on ONE shared 0-100 scale.

    Use this (not repeated get_interest_over_time calls) to compare terms:
    Google scales each single-keyword series independently, so only this
    comparison returns directly comparable numbers. Takes about a second (up to
    25 s while Google is refusing); an identical repeat is instant from a local
    cache. On a rate-limit error ask again after a minute or two.
    keywords: 2-5 terms; or ONE term with geo as a list of regions
    (["US", "GB"]) or timeframe as a list of equally long date ranges, to
    compare it with itself (its lines are then named like "coffee (US)").
    Returns {keywords, averages: {line: 0-100}, interest_over_time: [{date,
    values: {line: 0-100}, is_partial}], ...}. timeframe: as in
    get_interest_over_time. gprop selects the Google
    property: "" (web, default), "youtube", "images", "news", "froogle".
    """
    envelope = cast(
        Dict[str, Any],
        download_google_trends_comparison(
            list(keywords),
            geo=geo,
            timeframe=timeframe,
            output_format="dict",
            include_geo=False,  # one question fewer; the averages answer "which is bigger"
            max_retries=_EXPLORE_MAX_RETRIES,
            retry_wait=_EXPLORE_RETRY_WAIT,
            cache="disk",
            cookies="disk",
            gprop=gprop,
        ),
    )
    return envelope


def get_trending_full(
    geo: str = "US", hours: int = 24, category: str = "all", archive: bool = False
) -> Dict[str, Any]:
    """Get the full trending list (hundreds of trends) with time and category filters.

    Takes 1-4 seconds, no browser. Large: a big country has several hundred
    trends, so filter by category when you can. No news articles (those come
    from get_trending_now). hours: 4, 24, 48 or 168.
    category examples: "all", "sports", "entertainment" — see
    list_supported_options. Returns the same normalized envelope shape as
    get_trending_now.
    Pass archive=true from the first fetch to record fresh observations locally
    for get_trending_history. Cached reads do not add history; use
    get_trend_changes(archive=true) to record a fresh poll when needed.
    """
    return cast(
        Dict[str, Any],
        download_google_trends_csv(
            geo=geo, hours=hours, category=category, normalize=True, archive=archive
        ),
    )


def get_trending_history(
    geo: Optional[str] = None,
    keyword: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    limit: int = 10,
) -> Dict[str, Any]:
    """Get what WAS trending on past dates, from this machine's local archive.

    Instant, no network, no browser — reads snapshots that earlier fetches
    recorded locally (fetch tools with archive=true, library archive=True,
    CLI --archive). Google offers no
    such history; it exists only if it was recorded here, so an empty result
    means "nothing was archived for these filters", not "nothing trended".
    Snapshots are compact: keyword, rank and minimum search volume per trend
    (newest snapshot first). If keyword is given, also returns that keyword's
    appearance timeline, oldest first — "when did X first trend?".
    start/end are ISO 8601 times like "2026-08-01". limit: 1-100 snapshots.
    """
    if not 1 <= limit <= 100:
        raise ValueError(f"limit must be between 1 and 100 (got {limit}).")

    # Trending-Now sources only — Explore-path snapshots (a user's research
    # queries, archived since 1.4.0) are not "what was trending".
    envelopes = cast(
        List[Dict[str, Any]],
        read_archive(
            geo=geo,
            source=("rss", "csv"),
            keyword=keyword,
            start=start,
            end=end,
            limit=limit,
        ),
    )
    snapshots = [
        {
            "fetched_at": env.get("fetched_at"),
            "geo": env.get("geo"),
            "source": env.get("source"),
            "trend_count": env.get("count"),
            "trends": [
                {
                    "keyword": t.get("keyword"),
                    "rank": t.get("rank"),
                    "volume_min": t.get("volume_min"),
                }
                for t in env.get("trends", [])
            ],
        }
        for env in envelopes
    ]
    result: Dict[str, Any] = {"snapshot_count": len(snapshots), "snapshots": snapshots}
    if keyword:
        result["keyword"] = keyword
        result["appearances"] = get_keyword_history(
            keyword, geo=geo, start=start, end=end, source=("rss", "csv")
        )
    if not snapshots:
        result["note"] = (
            "No archived snapshots match these filters. History accumulates only "
            "while fetches run with archiving enabled (archive=True / --archive) "
            "on this machine — there is no retroactive data."
        )
    return result


def suggest_keywords(keyword: str, language: str = "en-US") -> Dict[str, Any]:
    """Find Google Trends topic IDs and meanings before choosing a research query.

    No Chrome: a single HTTP lookup with one-hour caching in this server process.
    Returns {query, language, count, suggestions: [{mid, title, type}]}.
    Language controls the displayed labels, not a later analysis's geography.
    Select the intended meaning explicitly (e.g. Apple/Fruit versus
    Apple/Technology company), then pass its mid to get_interest_over_time or
    compare_interest_over_time. Retain the ID-to-label mapping in your answer.
    These are matching suggestions, not related searches or a popularity ranking;
    count=0 means no candidates were offered, not zero search interest. Google's
    lookup fails for some common words: add a describing one ("apple company").
    """
    suggestions = get_keyword_suggestions(keyword, language)
    return {
        "query": keyword.strip(),
        "language": language,
        "count": len(suggestions),
        "suggestions": suggestions,
    }


_TOOLS = (
    get_trending_now,
    compare_trending,
    get_trend_changes,
    list_supported_options,
    get_interest_over_time,
    compare_interest_over_time,
    get_trending_full,
    get_trending_history,
    suggest_keywords,
)


def _report_trendspyg_version(server: Any) -> None:
    """Make ``serverInfo.version`` in the MCP handshake report trendspyg's version.

    Used for SDK builds whose constructor has no ``version`` parameter (the v1
    ``FastMCP`` line advertised the SDK's own version, ``1.28.1``, from 1.5.x).
    The high-level server wraps a low-level ``Server`` whose ``version``
    attribute feeds the handshake — ``_mcp_server`` on v1, ``_lowlevel_server``
    on v2 — set it when present. Best-effort: an SDK without either keeps its
    default rather than failing to build.
    """
    for attr in ("_mcp_server", "_lowlevel_server"):
        inner = getattr(server, attr, None)
        if inner is not None and hasattr(inner, "version"):
            try:
                inner.version = __version__
            except AttributeError:  # read-only on some build — keep the default
                pass
            return


def _with_error_text(fn: Callable[..., Any], tool_error: Type[Exception]) -> Callable[..., Any]:
    """Let a failing tool tell the agent why.

    SDK v2 replaces any other exception's text with "Error executing tool
    NAME", which hid "stop, Google is refusing" from the agent; ``ToolError``
    is the SDK's way to pass a message on.
    """

    @functools.wraps(fn)
    def tool(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except (TrendspygException, ImportError, ValueError) as exc:
            raise tool_error(f"{type(exc).__name__}: {exc}") from exc

    return tool


def build_server() -> Any:
    """Build the MCP server (SDK v2 or v1) with all trendspyg tools registered."""
    try:  # mcp SDK v2 (2.x)
        from mcp.server.mcpserver import MCPServer
        from mcp.server.mcpserver.exceptions import ToolError
        from mcp_types import ToolAnnotations
    except ImportError:
        try:  # mcp SDK v1 line (1.27+)
            from mcp.server.fastmcp import FastMCP as MCPServer
            from mcp.server.fastmcp.exceptions import ToolError
            from mcp.types import ToolAnnotations
        except ImportError as exc:
            raise ImportError(
                "The 'mcp' package (SDK 1.x or 2.x) is required to run the "
                "trendspyg MCP server.\n"
                "Install with: pip install trendspyg[mcp] (requires Python 3.10+)"
            ) from exc

    # instructions must stay a keyword: v2's second positional parameter is
    # `title`, not `instructions`.
    try:  # SDK v2 takes the advertised version directly (v1's FastMCP does not)
        server = MCPServer(SERVER_NAME, instructions=_INSTRUCTIONS, version=__version__)
    except TypeError:
        server = MCPServer(SERVER_NAME, instructions=_INSTRUCTIONS)
        _report_trendspyg_version(server)
    annotations = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
    for fn in _TOOLS:
        server.tool(annotations=annotations)(_with_error_text(fn, ToolError))
    return server


def main() -> None:
    """Entry point for the ``trendspyg-mcp`` console script (stdio transport)."""
    build_server().run()


if __name__ == "__main__":
    main()
