#!/usr/bin/env python3
"""
Google Trends RSS Feed Downloader - Fast, Rich Media Data

This module provides fast access to Google Trends RSS feed data,
including images, news articles, and headlines. Perfect for:
- Real-time monitoring
- Qualitative research (news context)
- Visual content (images for presentations)
- Fast data collection (typically 0.2-2s vs ~10s for CSV)

Use Cases:
- Journalism: Breaking news validation with sources
- Research: Mixed methods (combine with CSV for complete picture)
- Trading: Fast alerts with news context
- Marketing: Quick trend checks with visual content
"""

import asyncio
import time
import warnings
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Literal, Optional, Union, cast

import requests

if TYPE_CHECKING:
    import pandas as pd
    import aiohttp

from . import _net
from ._trending import explore_url
from .archive import _disk_cache_get_safely, _disk_cache_set_safely, _store_snapshot_safely
from .config import DEFAULT_GEO
from .exceptions import DownloadError, InvalidParameterError, RateLimitError, TrendspygException
from .normalize import _now_iso, normalize_rss
from .regions import validate_geo
from .utils import _parse_traffic_to_min, get_rss_cache

# Type aliases
OutputFormat = Literal["csv", "json", "dataframe", "dict"]


def _make_cache_key(
    geo: str, include_images: bool, include_articles: bool, max_articles_per_trend: int
) -> str:
    """Generate a cache key from request parameters."""
    # Separate from pre-timestamp entries so older installations can share the DB.
    return f"rss:v2:{geo}:{include_images}:{include_articles}:{max_articles_per_trend}"


def _rss_result(
    trends: List[Dict[str, Any]],
    geo: str,
    fetched_at: str,
    output_format: OutputFormat,
    include_images: bool,
    include_articles: bool,
    normalize: bool,
    envelope: bool,
) -> Any:
    """Format one observation without changing its age."""
    if normalize:
        return normalize_rss(trends, geo, fetched_at=fetched_at)
    if envelope:
        return {"fetched_at": fetched_at, "geo": geo, "count": len(trends), "trends": trends}
    return _format_output(trends, output_format, include_images, include_articles)


#: Seconds before asking again when Google refuses a feed. Measured 2026-12-24 after
#: several hundred feeds: refusals hit single requests at random (3 of 12, whoever
#: asked), while others in the same second were answered.
_REFUSAL_WAITS = (2.0, 5.0)


def _handle_http_error(status_code: int, geo: str, url: str) -> None:
    """
    Raise appropriate exception based on HTTP status code.

    Provides specific, actionable error messages for common HTTP errors.
    """
    if status_code == 429 or status_code == 403:
        raise RateLimitError(
            f"Rate limit exceeded (HTTP {status_code})\n\n"
            "Google is temporarily blocking requests. Solutions:\n"
            "• Wait a minute or two before trying again\n"
            "• Reduce request frequency (add delays between calls)\n"
            "• Use caching: results are cached for 5 minutes by default\n"
            "• For batch operations, on_error='skip' keeps what was fetched\n\n"
            f"Geo: {geo} | URL: {url}"
        )
    elif status_code == 404:
        raise DownloadError(
            f"RSS feed not found (HTTP 404)\n\n"
            f"The geo code '{geo}' may not have an RSS feed available.\n"
            "Try a different country code or check if the code is correct.\n\n"
            f"URL attempted: {url}"
        )
    elif status_code >= 500:
        raise DownloadError(
            f"Google Trends server error (HTTP {status_code})\n\n"
            "Google's servers are having issues. This is temporary.\n"
            "• Wait a few minutes and try again\n"
            "• Check https://trends.google.com to verify it's working\n\n"
            f"URL: {url}"
        )
    else:
        raise DownloadError(
            f"HTTP error {status_code} when fetching RSS feed\n\n"
            f"Geo: {geo}\n"
            f"URL: {url}\n\n"
            "If this persists, please report at:\n"
            "https://github.com/flack0x/trendspyg/issues"
        )


def _parse_rss_xml(
    xml_content: bytes,
    geo: str,
    include_images: bool,
    include_articles: bool,
    max_articles_per_trend: int,
) -> List[Dict]:
    """
    Parse RSS XML content into list of trend dictionaries.

    Shared parsing logic used by both sync and async downloaders.

    Args:
        xml_content: Raw XML bytes from RSS feed
        geo: Geographic code for explore links
        include_images: Include image URLs and sources
        include_articles: Include news articles data
        max_articles_per_trend: Max news articles per trend

    Returns:
        List of trend dictionaries

    Raises:
        DownloadError: If XML parsing fails
    """
    try:
        root = ET.fromstring(xml_content)
    except ET.ParseError as e:
        raise DownloadError(f"Failed to parse RSS XML: {e}")

    # Define namespace
    ns = {"ht": "https://trends.google.com/trending/rss"}

    # Extract trend data
    trends = []

    for item in root.findall(".//item"):
        # Basic info
        title = item.find("title")
        trend = title.text if title is not None else "N/A"

        traffic_elem = item.find("ht:approx_traffic", ns)
        traffic = traffic_elem.text if traffic_elem is not None else "N/A"

        pub_date_elem = item.find("pubDate")
        pub_date_str = pub_date_elem.text if pub_date_elem is not None else None

        # Parse date to datetime
        published: Union[datetime, str, None] = None
        if pub_date_str:
            try:
                # RFC 2822 format: "Tue, 4 Nov 2025 03:00:00 -0800"
                published = datetime.strptime(pub_date_str, "%a, %d %b %Y %H:%M:%S %z")
            except ValueError:
                # Fallback: keep as string
                published = pub_date_str

        # Build trend dict
        trend_data: Dict = {
            "trend": trend,
            "traffic": traffic,
            "traffic_min": _parse_traffic_to_min(traffic),
            "published": published,
            "explore_link": explore_url(trend or "", geo),
        }

        # Add image if requested
        if include_images:
            picture_elem = item.find("ht:picture", ns)
            picture_source_elem = item.find("ht:picture_source", ns)

            trend_data["image"] = {
                "url": picture_elem.text if picture_elem is not None else None,
                "source": picture_source_elem.text if picture_source_elem is not None else None,
            }

        # Add news articles if requested
        if include_articles:
            articles = []
            news_items = item.findall("ht:news_item", ns)[:max_articles_per_trend]

            for news in news_items:
                headline_elem = news.find("ht:news_item_title", ns)
                url_elem = news.find("ht:news_item_url", ns)
                source_elem = news.find("ht:news_item_source", ns)
                image_elem = news.find("ht:news_item_picture", ns)

                article = {
                    "headline": headline_elem.text if headline_elem is not None else None,
                    "url": url_elem.text if url_elem is not None else None,
                    "source": source_elem.text if source_elem is not None else None,
                    "image": image_elem.text if image_elem is not None else None,
                }
                articles.append(article)

            trend_data["news_articles"] = articles

        trends.append(trend_data)

    return trends


def _format_output(
    trends: List[Dict], output_format: OutputFormat, include_images: bool, include_articles: bool
) -> Union[List[Dict], str, "pd.DataFrame"]:
    """
    Format trends data into requested output format.

    Shared formatting logic used by both sync and async downloaders.

    Args:
        trends: List of trend dictionaries
        output_format: Output format ('dict', 'dataframe', 'json', 'csv')
        include_images: Whether images were included
        include_articles: Whether articles were included

    Returns:
        Formatted output in requested format

    Raises:
        InvalidParameterError: If output_format is invalid
        ImportError: If pandas not installed for 'dataframe' format
    """
    if output_format == "dict":
        return trends

    elif output_format == "dataframe":
        try:
            import pandas as pd
        except ImportError:
            raise ImportError(
                "pandas is required for 'dataframe' format.\n"
                "Install with: pip install trendspyg[analysis]"
            )

        # Flatten nested structures for DataFrame
        flattened = []
        for trend in trends:
            flat = {
                "trend": trend["trend"],
                "traffic": trend["traffic"],
                "traffic_min": trend.get("traffic_min", 0),
                "published": trend["published"],
                "explore_link": trend["explore_link"],
            }

            if include_images and "image" in trend:
                flat["image_url"] = trend["image"]["url"]
                flat["image_source"] = trend["image"]["source"]

            if include_articles and "news_articles" in trend:
                # Add count and first article for main DataFrame
                flat["article_count"] = len(trend["news_articles"])
                if trend["news_articles"]:
                    flat["top_article_headline"] = trend["news_articles"][0]["headline"]
                    flat["top_article_url"] = trend["news_articles"][0]["url"]
                    flat["top_article_source"] = trend["news_articles"][0]["source"]

            flattened.append(flat)

        return pd.DataFrame(flattened)

    elif output_format == "json":
        import json

        # Convert datetime objects to strings for JSON
        json_trends = []
        for trend in trends:
            trend_copy = trend.copy()
            if isinstance(trend_copy.get("published"), datetime):
                trend_copy["published"] = trend_copy["published"].isoformat()
            json_trends.append(trend_copy)

        return json.dumps(json_trends, indent=2)

    elif output_format == "csv":
        # Simple CSV format
        import csv
        from io import StringIO

        output = StringIO()
        if not trends:
            return ""

        # Determine fields based on options
        fieldnames = ["trend", "traffic", "traffic_min", "published", "explore_link"]
        if include_images:
            fieldnames.extend(["image_url", "image_source"])
        if include_articles:
            fieldnames.extend(
                ["article_count", "top_article_headline", "top_article_url", "top_article_source"]
            )

        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()

        for trend in trends:
            row = {
                "trend": trend["trend"],
                "traffic": trend["traffic"],
                "traffic_min": trend.get("traffic_min", 0),
                "published": (
                    trend["published"].isoformat()
                    if isinstance(trend["published"], datetime)
                    else trend["published"]
                ),
                "explore_link": trend["explore_link"],
            }

            if include_images and "image" in trend:
                row["image_url"] = trend["image"]["url"]
                row["image_source"] = trend["image"]["source"]

            if include_articles and "news_articles" in trend:
                row["article_count"] = len(trend["news_articles"])
                if trend["news_articles"]:
                    row["top_article_headline"] = trend["news_articles"][0]["headline"]
                    row["top_article_url"] = trend["news_articles"][0]["url"]
                    row["top_article_source"] = trend["news_articles"][0]["source"]

            writer.writerow(row)

        return output.getvalue()

    else:
        raise InvalidParameterError(
            f"Invalid output_format: '{output_format}'. "
            "Must be one of: 'dict', 'dataframe', 'json', 'csv'"
        )


def download_google_trends_rss(
    geo: str = DEFAULT_GEO,
    output_format: OutputFormat = "dict",
    include_images: bool = True,
    include_articles: bool = True,
    max_articles_per_trend: int = 5,
    cache: Union[bool, str] = True,
    normalize: bool = False,
    archive: bool = False,
    db_path: Optional[str] = None,
    *,
    envelope: bool = False,
) -> Union[List[Dict], str, "pd.DataFrame", Dict[str, Any]]:
    """
    Download Google Trends RSS feed data with rich media content.

    **News context for the top of the list** (typically 0.2-2s):
    - Returns at most 10 current trends (all that Google puts in the feed)
    - Includes images, news articles, headlines
    - No time filtering (always current trends)
    - Perfect for real-time monitoring and qualitative research

    **Caching:** Results are cached for 5 minutes by default to reduce
    API calls and improve performance for repeated requests. Use `cache=False`
    to bypass the cache and always fetch fresh data.

    **Data Provided (RSS-specific):**
    - ✅ News article headlines and URLs
    - ✅ Article images and sources
    - ✅ Trend image (thumbnail)
    - ✅ Publication timestamp
    - ✅ Traffic volume

    **NOT Provided (use download_google_trends_csv, 1-4s, no browser):**
    - ❌ Start/end timestamps
    - ❌ Related search breakdown
    - ❌ Time period filtering
    - ❌ Category filtering
    - ❌ The full list (hundreds of trends)

    **When to use RSS:**
    - Journalism: Need news articles + sources quickly
    - Research: Qualitative analysis (article content)
    - Monitoring: Real-time alerts (fast, frequent polling)
    - Visual content: Images for presentations/articles

    **When to use CSV instead:**
    - Need more than 10 trends
    - Need time filtering (4h, 24h, 48h, 7d)
    - Need category filtering (sports, tech, etc.)
    - Need historical context (start/end times)
    - Statistical analysis (large dataset)

    Args:
        geo: Country/region code (e.g., 'US', 'GB', 'US-CA')
              Supports 125 countries + 1,013 sub-regions
        output_format: Output format
            - 'dict' (default): List of dictionaries (Python native)
            - 'dataframe': pandas DataFrame (requires pandas)
            - 'json': JSON string
            - 'csv': CSV string
        include_images: Include image URLs and sources
        include_articles: Include news articles data
        max_articles_per_trend: Max news articles to include per trend (default: 5)
        cache: Use cached results if available (default: True)
            - True: in-memory cache (this process only)
            - 'disk': persistent cache in the local archive DB — survives
              process restarts, so repeated CLI/MCP calls stay fast
            - False: always fetch fresh data
        normalize: Return the normalized envelope instead of raw output
        archive: Also record this fetch (as a normalized snapshot) in the
            local archive DB. Only fresh fetches are archived — cache hits
            are not re-recorded. A failed archive write warns instead of
            raising; the download always returns.
        db_path: Archive/disk-cache file (default: the TRENDSPYG_DB env var,
            else the platform data directory)

        envelope: If True, return the raw TrendEnvelope dict with original
            fetched_at, geo, count and trends; output_format is ignored.
            normalize=True takes precedence. Cache hits keep the fetch timestamp.

    Returns:
        Depending on output_format:
        - 'dict': List[Dict] - List of trend dictionaries
        - 'dataframe': pd.DataFrame - pandas DataFrame
        - 'json': str - JSON string
        - 'csv': str - CSV string

    Raises:
        InvalidParameterError: If parameters are invalid
        DownloadError: If RSS fetch fails

    Examples:
        >>> # Basic usage - Fast data for monitoring
        >>> trends = download_google_trends_rss(geo='US')
        >>> print(f"Found {len(trends)} trending topics")
        >>> print(trends[0]['trend'])  # First trend title

        >>> # For research - Get news articles for qualitative analysis
        >>> trends = download_google_trends_rss(
        ...     geo='US',
        ...     output_format='dataframe',  # pandas for analysis
        ...     include_articles=True
        ... )
        >>> # Access news articles for each trend
        >>> for trend in trends:
        ...     print(f"{trend['trend']}: {len(trend['news_articles'])} articles")

        >>> # For journalism - Quick check with sources
        >>> trends = download_google_trends_rss(geo='US', output_format='json')
        >>> # Use in API or save to file

        >>> # For presentations - Get images
        >>> trends = download_google_trends_rss(geo='US', include_images=True)
        >>> image_url = trends[0]['image']['url']
        >>> image_source = trends[0]['image']['source']

        >>> # Bypass cache for fresh data
        >>> trends = download_google_trends_rss(geo='US', cache=False)

    Performance:
        - Speed: typically 0.2-2 seconds depending on network;
          instant if cached
        - Trends: at most 10 items
        - Data size: ~50-100KB
        - Update frequency: ~9 times per hour
        - Cache TTL: 5 minutes (configurable via set_rss_cache_ttl)

    Data Structure (dict format):
        {
            'trend': str,              # Search term
            'traffic': str,            # '200+', '2000+', etc.
            'published': datetime,     # Publication time
            'image': {                 # Trend thumbnail (if include_images=True)
                'url': str,
                'source': str
            },
            'news_articles': [         # Related articles (if include_articles=True)
                {
                    'headline': str,
                    'url': str,
                    'source': str,
                    'image': str
                }
            ],
            'explore_link': str        # Google Trends explore URL
        }
    """
    # Validate parameters
    geo = validate_geo(geo)
    # Fail fast on a bad output_format BEFORE any network fetch — a cache miss
    # would otherwise hit Google and only raise later from _format_output.
    if not normalize and output_format not in ("dict", "dataframe", "json", "csv"):
        raise InvalidParameterError(
            f"Invalid output_format: '{output_format}'. "
            "Valid options: dict, dataframe, json, csv."
        )

    # Strings other than 'disk' were never a valid cache mode — fail loudly.
    if isinstance(cache, str) and cache != "disk":
        raise InvalidParameterError(
            f"Invalid cache: '{cache}'. Valid options: True, False, 'disk'."
        )

    # Check cache first ('disk' = persistent cross-process cache in the archive
    # DB; True = the in-process TTLCache; both honor the same configurable TTL)
    cache_key = _make_cache_key(geo, include_images, include_articles, max_articles_per_trend)
    use_disk_cache = cache == "disk"
    if use_disk_cache:
        cached_trends = _disk_cache_get_safely(cache_key, get_rss_cache().ttl, db_path=db_path)
    elif cache:
        cached_trends = get_rss_cache().get(cache_key)
    else:
        cached_trends = None
    if cached_trends is not None:
        return _rss_result(
            cached_trends["trends"],
            geo,
            cached_trends["fetched_at"],
            output_format,
            include_images,
            include_articles,
            normalize,
            envelope,
        )

    # Build RSS URL
    url = f"https://trends.google.com/trending/rss?geo={geo}"

    try:
        # Fetch RSS feed
        for wait in (*_REFUSAL_WAITS, None):
            response = requests.get(url, timeout=10, proxies=_net.proxies())
            if response.status_code != 429 or wait is None:
                break
            time.sleep(wait)
        response.raise_for_status()

    except requests.HTTPError as e:
        # Handle HTTP errors with specific messages
        _handle_http_error(e.response.status_code, geo, url)

    except requests.ConnectionError:
        raise DownloadError(
            "Connection failed - cannot reach Google Trends\n\n"
            "Possible causes:\n"
            "• No internet connection\n"
            "• DNS resolution failed\n"
            "• Firewall blocking the request\n\n"
            "Check your internet connection and try again."
        )

    except requests.Timeout:
        raise DownloadError(
            "Request timed out after 10 seconds\n\n"
            "Possible causes:\n"
            "• Slow internet connection\n"
            "• Google Trends is experiencing delays\n\n"
            "Try again in a moment."
        )

    except requests.RequestException as e:
        raise DownloadError(
            f"Network error: {type(e).__name__}\n\n" f"Details: {e}\n" f"URL: {url}"
        )

    # Parse XML and extract trends using shared helper
    trends = _parse_rss_xml(
        xml_content=response.content,
        geo=geo,
        include_images=include_images,
        include_articles=include_articles,
        max_articles_per_trend=max_articles_per_trend,
    )

    # Cache the observation time with raw data, shared by sync/async and all formats.
    fetched_at = _now_iso()
    entry = {"trends": trends, "fetched_at": fetched_at}
    if use_disk_cache:
        _disk_cache_set_safely(cache_key, entry, get_rss_cache().ttl, db_path=db_path)
    elif cache:
        get_rss_cache().set(cache_key, entry)

    # Only fresh fetches are archived; cache hits are not new observations.
    if archive:
        _store_snapshot_safely(normalize_rss(trends, geo, fetched_at=fetched_at), db_path=db_path)
    return _rss_result(
        trends,
        geo,
        fetched_at,
        output_format,
        include_images,
        include_articles,
        normalize,
        envelope,
    )


async def download_google_trends_rss_async(
    geo: str = DEFAULT_GEO,
    output_format: OutputFormat = "dict",
    include_images: bool = True,
    include_articles: bool = True,
    max_articles_per_trend: int = 5,
    session: Optional["aiohttp.ClientSession"] = None,
    cache: Union[bool, str] = True,
    normalize: bool = False,
    archive: bool = False,
    db_path: Optional[str] = None,
    *,
    envelope: bool = False,
) -> Union[List[Dict], str, "pd.DataFrame", Dict[str, Any]]:
    """
    Async version of download_google_trends_rss for concurrent fetching.

    **Why use async?**
    - Fetch multiple countries/regions in parallel
    - 3x-100x faster for batch operations
    - Non-blocking for web applications (FastAPI, Django async)
    - Resource efficient - one thread handles many connections

    **Caching:** Results are cached for 5 minutes by default (shared with sync version).
    Use `cache=False` to bypass the cache and always fetch fresh data.

    **Performance comparison:**
    ```python
    # Sync (sequential) - 125 countries takes ~25 seconds
    for geo in COUNTRIES:
        trends = download_google_trends_rss(geo=geo)

    # Async (parallel) - 125 countries takes ~0.5 seconds
    results = await asyncio.gather(*[
        download_google_trends_rss_async(geo=geo)
        for geo in COUNTRIES
    ])
    ```

    Args:
        geo: Country/region code (e.g., 'US', 'GB', 'US-CA')
              Supports 125 countries + 1,013 sub-regions
        output_format: Output format
            - 'dict' (default): List of dictionaries (Python native)
            - 'dataframe': pandas DataFrame (requires pandas)
            - 'json': JSON string
            - 'csv': CSV string
        include_images: Include image URLs and sources
        include_articles: Include news articles data
        max_articles_per_trend: Max news articles to include per trend (default: 5)
        session: Optional aiohttp.ClientSession for connection reuse.
                 If not provided, a new session is created per call.
                 For best performance with multiple requests, create and
                 reuse a single session.
        cache: Use cached results if available (default: True)
            - True: in-memory cache (this process only)
            - 'disk': persistent cache in the local archive DB
            - False: always fetch fresh data
        normalize: Return the normalized envelope instead of raw output
        archive: Also record fresh fetches in the local archive DB
            (write failures warn instead of raising)
        db_path: Archive/disk-cache file (default: TRENDSPYG_DB env var,
            else the platform data directory)

        envelope: If True, return the raw TrendEnvelope dict with original
            fetched_at, geo, count and trends; output_format is ignored.
            normalize=True takes precedence. Cache hits keep the fetch timestamp.

    Returns:
        Depending on output_format:
        - 'dict': List[Dict] - List of trend dictionaries
        - 'dataframe': pd.DataFrame - pandas DataFrame
        - 'json': str - JSON string
        - 'csv': str - CSV string

    Raises:
        InvalidParameterError: If parameters are invalid
        DownloadError: If RSS fetch fails
        ImportError: If aiohttp is not installed

    Examples:
        >>> # Basic async usage
        >>> import asyncio
        >>> trends = asyncio.run(download_google_trends_rss_async(geo='US'))

        >>> # Fetch multiple countries in parallel (50x faster than sync)
        >>> async def fetch_all():
        ...     countries = ['US', 'GB', 'CA', 'AU', 'DE']
        ...     results = await asyncio.gather(*[
        ...         download_google_trends_rss_async(geo=geo)
        ...         for geo in countries
        ...     ])
        ...     return dict(zip(countries, results))
        >>> all_trends = asyncio.run(fetch_all())

        >>> # With session reuse for better performance
        >>> import aiohttp
        >>> async def fetch_with_session():
        ...     async with aiohttp.ClientSession() as session:
        ...         tasks = [
        ...             download_google_trends_rss_async(geo=geo, session=session)
        ...             for geo in ['US', 'GB', 'JP', 'DE', 'FR']
        ...         ]
        ...         return await asyncio.gather(*tasks)

        >>> # Use with FastAPI
        >>> from fastapi import FastAPI
        >>> app = FastAPI()
        >>> @app.get("/trends/{country}")
        ... async def get_trends(country: str):
        ...     return await download_google_trends_rss_async(geo=country)

        >>> # Bypass cache for fresh data
        >>> trends = await download_google_trends_rss_async(geo='US', cache=False)

    Note:
        Requires aiohttp: pip install trendspyg[async]
    """
    try:
        import aiohttp
    except ImportError:
        raise ImportError(
            "aiohttp is required for async operations.\n"
            "Install with: pip install trendspyg[async]"
        )

    # Validate parameters
    geo = validate_geo(geo)
    # Fail fast on a bad output_format BEFORE any network fetch — a cache miss
    # would otherwise hit Google and only raise later from _format_output.
    if not normalize and output_format not in ("dict", "dataframe", "json", "csv"):
        raise InvalidParameterError(
            f"Invalid output_format: '{output_format}'. "
            "Valid options: dict, dataframe, json, csv."
        )

    # Strings other than 'disk' were never a valid cache mode — fail loudly.
    if isinstance(cache, str) and cache != "disk":
        raise InvalidParameterError(
            f"Invalid cache: '{cache}'. Valid options: True, False, 'disk'."
        )

    # Check cache first ('disk' = persistent cross-process cache in the archive
    # DB; True = the in-process TTLCache; both honor the same configurable TTL)
    cache_key = _make_cache_key(geo, include_images, include_articles, max_articles_per_trend)
    use_disk_cache = cache == "disk"
    if use_disk_cache:
        cached_trends = _disk_cache_get_safely(cache_key, get_rss_cache().ttl, db_path=db_path)
    elif cache:
        cached_trends = get_rss_cache().get(cache_key)
    else:
        cached_trends = None
    if cached_trends is not None:
        return _rss_result(
            cached_trends["trends"],
            geo,
            cached_trends["fetched_at"],
            output_format,
            include_images,
            include_articles,
            normalize,
            envelope,
        )

    # Build RSS URL
    url = f"https://trends.google.com/trending/rss?geo={geo}"

    # Determine if we need to create our own session
    close_session = session is None

    try:
        if session is None:
            session = aiohttp.ClientSession()

        try:
            for wait in (*_REFUSAL_WAITS, None):
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as response:
                    if response.status == 200:
                        content = await response.read()
                        break
                    if response.status != 429 or wait is None:
                        _handle_http_error(response.status, geo, url)
                await asyncio.sleep(wait or 0)

        except aiohttp.ClientResponseError as e:
            _handle_http_error(e.status, geo, url)

        except aiohttp.ClientConnectorError:
            raise DownloadError(
                "Connection failed - cannot reach Google Trends\n\n"
                "Possible causes:\n"
                "• No internet connection\n"
                "• DNS resolution failed\n"
                "• Firewall blocking the request\n\n"
                "Check your internet connection and try again."
            )

        except asyncio.TimeoutError:
            raise DownloadError(
                "Request timed out after 10 seconds\n\n"
                "Possible causes:\n"
                "• Slow internet connection\n"
                "• Google Trends is experiencing delays\n\n"
                "Try again in a moment."
            )

        except aiohttp.ClientError as e:
            raise DownloadError(
                f"Network error: {type(e).__name__}\n\n" f"Details: {e}\n" f"URL: {url}"
            )

    finally:
        if close_session and session is not None:
            await session.close()

    # Parse XML and extract trends using shared helper
    trends = _parse_rss_xml(
        xml_content=content,
        geo=geo,
        include_images=include_images,
        include_articles=include_articles,
        max_articles_per_trend=max_articles_per_trend,
    )

    # Store in cache
    fetched_at = _now_iso()
    entry = {"trends": trends, "fetched_at": fetched_at}
    if use_disk_cache:
        _disk_cache_set_safely(cache_key, entry, get_rss_cache().ttl, db_path=db_path)
    elif cache:
        get_rss_cache().set(cache_key, entry)

    # Only fresh fetches are archived; cache hits are not new observations.
    if archive:
        _store_snapshot_safely(normalize_rss(trends, geo, fetched_at=fetched_at), db_path=db_path)
    return _rss_result(
        trends,
        geo,
        fetched_at,
        output_format,
        include_images,
        include_articles,
        normalize,
        envelope,
    )


def _check_batch(geos: Any, on_error: str) -> None:
    """Reject a bad region or option before the first request, not halfway through."""
    if isinstance(geos, str):
        raise InvalidParameterError(f"geos must be a list of region codes, e.g. [{geos!r}].")
    if on_error not in ("raise", "skip"):
        raise InvalidParameterError(f"Invalid on_error: {on_error!r}. Use 'raise' or 'skip'.")
    for geo in geos:
        validate_geo(geo)


def _finish_batch(
    geos: List[str], results: Dict[str, Any], errors: Dict[str, Exception], on_error: str
) -> Dict[str, Any]:
    """Return a batch's results; report failures without losing what was fetched."""
    if not errors:
        return results
    missing = [geo for geo in geos if geo not in results]
    summary = (
        f"Fetched {len(results)} of {len(results) + len(missing)} regions; "
        f"missing: {', '.join(missing[:10])}{', ...' if len(missing) > 10 else ''}."
    )
    first = next(iter(errors.values()))
    if on_error == "skip":
        reason = str(first).splitlines()[0]
        warnings.warn(f"trendspyg batch: {summary} First error: {reason}", RuntimeWarning, 3)
        return results
    first.args = (f"{first}\n\n{summary} The fetched ones are in this exception's .results.",)
    if isinstance(first, TrendspygException):
        first.results, first.errors = results, errors
    raise first


def download_google_trends_rss_batch(
    geos: List[str],
    include_images: bool = True,
    include_articles: bool = True,
    max_articles_per_trend: int = 5,
    show_progress: bool = True,
    delay: float = 0.0,
    normalize: bool = False,
    archive: bool = False,
    db_path: Optional[str] = None,
    *,
    cache: Union[bool, str] = True,
    on_error: str = "raise",
) -> Dict[str, Union[List[Dict], Dict[str, Any]]]:
    """
    Download RSS trends for multiple countries/regions with progress tracking.

    **Use this for batch operations** instead of looping manually.
    Shows a progress bar and returns results as a dictionary.

    Args:
        geos: List of geo codes (e.g., ['US', 'GB', 'CA', 'AU'])
        include_images: Include image URLs and sources
        include_articles: Include news articles data
        max_articles_per_trend: Max news articles per trend (default: 5)
        show_progress: Show tqdm progress bar (default: True)
        delay: Optional delay between requests in seconds (default: 0)
               Use 0.5-1.0 if you're fetching many countries to avoid rate limits
        normalize: If True, each geo maps to a NormalizedEnvelope instead of a
                   raw trend list. See trendspyg.types.NormalizedEnvelope.
        archive: Also record each fresh fetch in the local archive DB
                 (write failures warn instead of raising)
        cache: True for memory caching, False for fresh reads, or "disk" for
               persistent caching across processes (same as a single-region call).
        db_path: Archive file (default: TRENDSPYG_DB env var, else the
                 platform data directory)
        on_error: "raise" (default) or "skip": return the regions that worked
                  and warn about the others

    Returns:
        Dict mapping geo code to list of trends: {'US': [...], 'GB': [...]}
        (or geo -> NormalizedEnvelope dict when normalize=True)

    Raises:
        InvalidParameterError: If any geo code is invalid (checked before the
            first request)
        DownloadError, RateLimitError: If a region failed, after the others were
            tried. The exception carries the fetched data in ``.results`` and
            every failure in ``.errors``. When Google refuses (RateLimitError),
            the remaining regions are not requested.

    Examples:
        >>> # Fetch 5 countries with progress bar
        >>> results = download_google_trends_rss_batch(['US', 'GB', 'CA', 'AU', 'DE'])
        Fetching trends: 100%|██████████| 5/5 [00:01<00:00, 4.2 geo/s]
        >>> print(f"US has {len(results['US'])} trends")

        >>> # Fetch all countries (with small delay to be safe)
        >>> from trendspyg.config import COUNTRIES
        >>> results = download_google_trends_rss_batch(
        ...     list(COUNTRIES.keys()),
        ...     delay=0.5  # 0.5s between requests
        ... )
        Fetching trends: 100%|██████████| 125/125 [01:05<00:00, 1.9 geo/s]

    Warning:
        Fetching many countries (>50) without delay may trigger Google rate limits.
        If you get blocked, wait a few minutes and add delay=0.5 or delay=1.0.

    Note:
        For maximum speed with many countries, use the async version:
        `download_google_trends_rss_batch_async()` which fetches in parallel.
    """
    try:
        from tqdm import tqdm

        has_tqdm = True
    except ImportError:
        has_tqdm = False
        if show_progress:
            import sys

            print(
                "Note: Install tqdm for progress bar: pip install trendspyg[cli]", file=sys.stderr
            )

    _check_batch(geos, on_error)
    results: Dict[str, Union[List[Dict], Dict[str, Any]]] = {}
    errors: Dict[str, Exception] = {}

    # Create iterator with optional progress bar
    iterator: Iterable[str] = geos
    if show_progress and has_tqdm:
        iterator = tqdm(geos, desc="Fetching trends", unit="geo")

    for geo in iterator:
        try:
            trends = download_google_trends_rss(
                geo=geo,
                output_format="dict",
                include_images=include_images,
                include_articles=include_articles,
                max_articles_per_trend=max_articles_per_trend,
                normalize=normalize,
                cache=cache,
                archive=archive,
                db_path=db_path,
            )
            results[geo] = cast(Union[List[Dict], Dict[str, Any]], trends)
        except (DownloadError, RateLimitError) as exc:
            errors[geo] = exc
            if isinstance(exc, RateLimitError):
                break  # asking on only prolongs the refusal

        # Optional delay between requests
        if delay > 0:
            import time

            time.sleep(delay)

    return _finish_batch(geos, results, errors, on_error)


async def download_google_trends_rss_batch_async(
    geos: List[str],
    include_images: bool = True,
    include_articles: bool = True,
    max_articles_per_trend: int = 5,
    show_progress: bool = True,
    max_concurrent: int = 10,
    normalize: bool = False,
    archive: bool = False,
    db_path: Optional[str] = None,
    *,
    cache: Union[bool, str] = True,
    on_error: str = "raise",
) -> Dict[str, Union[List[Dict], Dict[str, Any]]]:
    """
    Download RSS trends for multiple countries/regions in parallel with progress.

    **Fastest way to fetch multiple countries** - uses async/parallel requests.
    Shows a progress bar and returns results as a dictionary.

    Args:
        geos: List of geo codes (e.g., ['US', 'GB', 'CA', 'AU'])
        include_images: Include image URLs and sources
        include_articles: Include news articles data
        max_articles_per_trend: Max news articles per trend (default: 5)
        show_progress: Show tqdm progress bar (default: True)
        max_concurrent: Maximum concurrent requests (default: 10)
                       Lower this if you get rate limited (try 5 or 3)
        normalize: If True, each geo maps to a NormalizedEnvelope instead of a
                   raw trend list. See trendspyg.types.NormalizedEnvelope.
        archive: Also record each fresh fetch in the local archive DB
                 (write failures warn instead of raising)
        cache: True for memory caching, False for fresh reads, or "disk" for
               persistent caching across processes (same as a single-region call).
        db_path: Archive file (default: TRENDSPYG_DB env var, else the
                 platform data directory)
        on_error: "raise" (default) or "skip": return the regions that worked
                  and warn about the others

    Returns:
        Dict mapping geo code to list of trends: {'US': [...], 'GB': [...]}
        (or geo -> NormalizedEnvelope dict when normalize=True)

    Raises:
        InvalidParameterError: If any geo code is invalid (checked before the
            first request)
        DownloadError, RateLimitError: If a region failed, after the others were
            tried. The exception carries the fetched data in ``.results`` and
            every failure in ``.errors``. When Google refuses (RateLimitError),
            the remaining regions are not requested.
        ImportError: If aiohttp is not installed

    Examples:
        >>> # Fetch 5 countries in parallel (~0.3s total)
        >>> import asyncio
        >>> results = asyncio.run(
        ...     download_google_trends_rss_batch_async(['US', 'GB', 'CA', 'AU', 'DE'])
        ... )
        Fetching trends: 100%|██████████| 5/5 [00:00<00:00, 15.2 geo/s]

        >>> # Fetch ALL 125 countries in parallel (~2-5 seconds)
        >>> from trendspyg.config import COUNTRIES
        >>> results = asyncio.run(
        ...     download_google_trends_rss_batch_async(
        ...         list(COUNTRIES.keys()),
        ...         max_concurrent=10  # Limit concurrent requests
        ...     )
        ... )
        Fetching trends: 100%|██████████| 125/125 [00:03<00:00, 38.5 geo/s]

    Performance:
        - 5 countries: ~0.3 seconds (vs ~1s sync)
        - 125 countries: ~3-5 seconds (vs ~25s sync)
        - Uses connection pooling for efficiency

    Warning:
        High concurrency (>20) may trigger Google rate limits.
        If you get errors, reduce max_concurrent to 5 or 3.

    Note:
        Requires aiohttp: pip install trendspyg[async]
    """
    try:
        import asyncio

        import aiohttp
    except ImportError:
        raise ImportError(
            "aiohttp is required for async batch operations.\n"
            "Install with: pip install trendspyg[async]"
        )

    try:
        from tqdm.asyncio import tqdm as atqdm

        has_tqdm = True
    except ImportError:
        has_tqdm = False
        if show_progress:
            import sys

            print(
                "Note: Install tqdm for progress bar: pip install trendspyg[cli]", file=sys.stderr
            )

    _check_batch(geos, on_error)
    if max_concurrent < 1:
        raise InvalidParameterError(f"max_concurrent must be at least 1 (got {max_concurrent}).")
    results: Dict[str, Union[List[Dict], Dict[str, Any]]] = {}
    errors: Dict[str, Exception] = {}
    semaphore = asyncio.Semaphore(max_concurrent)

    async def fetch_one(session: "aiohttp.ClientSession", geo: str) -> None:
        async with semaphore:
            if any(isinstance(exc, RateLimitError) for exc in errors.values()):
                return  # asking on only prolongs the refusal
            try:
                trends = await download_google_trends_rss_async(
                    geo=geo,
                    output_format="dict",
                    include_images=include_images,
                    include_articles=include_articles,
                    max_articles_per_trend=max_articles_per_trend,
                    session=session,
                    normalize=normalize,
                    cache=cache,
                    archive=archive,
                    db_path=db_path,
                )
                results[geo] = cast(Union[List[Dict], Dict[str, Any]], trends)
            except (DownloadError, RateLimitError) as exc:
                errors[geo] = exc

    async with aiohttp.ClientSession() as session:
        tasks = [fetch_one(session, geo) for geo in geos]
        done: Any = asyncio.as_completed(tasks)
        if show_progress and has_tqdm:
            done = atqdm(done, total=len(tasks), desc="Fetching trends", unit="geo")
        for finished in done:
            await finished

    return _finish_batch(geos, results, errors, on_error)
