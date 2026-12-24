#!/usr/bin/env python3
"""
Command-line interface for trendspyg.

Provides easy access to Google Trends data via terminal commands.
"""

import json
import sys
from typing import Any, Dict, Optional, Union, cast

try:
    import click
except ImportError:
    print("Error: click is required for CLI functionality")
    print("Install with: pip install trendspyg[cli]")
    sys.exit(1)

from .config import CATEGORIES, COUNTRIES, SORT_OPTIONS, TIME_PERIODS, US_STATES
from .downloader import download_google_trends_csv
from .exceptions import TrendspygException
from .explore import (
    download_google_trends_comparison,
    download_google_trends_explore,
    download_google_trends_interest_over_time,
)
from .keywords import get_keyword_suggestions
from .regions import region_names
from .rss_downloader import download_google_trends_rss
from .version import __version__


def _configure_stdout_encoding() -> None:
    """Force UTF-8 on stdout/stderr so non-ASCII trend data renders on Windows.

    Fails open: older Pythons or redirected streams without reconfigure() are skipped.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


@click.group()
@click.version_option(version=__version__, prog_name="trendspyg")
def cli() -> None:
    """
    trendspyg - Google Trends data downloader

    Free, open-source tool for downloading Google Trends data.
    Supports 125 countries, 1,013 sub-regions, 19 categories.
    """
    pass


@cli.command()
@click.option(
    "--geo", default="US", help="Country/region code (e.g., US, GB, US-CA)", show_default=True
)
@click.option(
    "--output",
    type=click.Choice(["dict", "dataframe", "json", "csv"], case_sensitive=False),
    default="dict",
    help="Output format",
    show_default=True,
)
@click.option("--no-images", is_flag=True, help="Exclude images from output")
@click.option("--no-articles", is_flag=True, help="Exclude news articles from output")
@click.option(
    "--max-articles", type=int, default=5, help="Maximum articles per trend", show_default=True
)
@click.option(
    "--quiet",
    "-q",
    is_flag=True,
    help="Suppress human-readable banners; print only the requested output (pipe-safe).",
)
@click.option(
    "--envelope",
    is_flag=True,
    help="Wrap output in {fetched_at, geo, count, trends: [...]}. Only affects --output json/dict.",
)
@click.option(
    "--normalize",
    is_flag=True,
    help="Return the unified agent-friendly NormalizedEnvelope as JSON (ignores --output).",
)
@click.option(
    "--archive",
    is_flag=True,
    help="Also record this fetch in the local trends archive (query with `trendspyg history`).",
)
@click.option(
    "--cache",
    type=click.Choice(["memory", "disk", "off"], case_sensitive=False),
    default="memory",
    help="Cache mode: 'disk' persists across runs (fast repeated CLI calls), 'off' always fetches.",
    show_default=True,
)
@click.option(
    "--db",
    default=None,
    help="Archive/disk-cache file (default: TRENDSPYG_DB env var, else the platform data dir).",
)
def rss(
    geo: str,
    output: str,
    no_images: bool,
    no_articles: bool,
    max_articles: int,
    quiet: bool,
    envelope: bool,
    normalize: bool,
    archive: bool,
    cache: str,
    db: Optional[str],
) -> None:
    """
    Download trends via RSS feed (fast, rich media).

    Examples:
        trendspyg rss --geo US
        trendspyg rss --geo GB --output json
        trendspyg rss --geo JP --no-images --no-articles
        trendspyg rss --geo US --output json --quiet | jq .
        trendspyg rss --geo US --output json --quiet --envelope
    """
    if not quiet and not normalize:
        click.echo(f"Downloading RSS trends for {geo}...")

    try:
        cache_modes: Dict[str, Union[bool, str]] = {"memory": True, "disk": "disk", "off": False}
        cache_mode = cache_modes[cache.lower()]
        result = download_google_trends_rss(
            geo=geo,
            output_format=cast(Any, output),
            include_images=not no_images,
            include_articles=not no_articles,
            max_articles_per_trend=max_articles,
            normalize=normalize,
            envelope=envelope and output in ("dict", "json"),
            cache=cache_mode,
            archive=archive,
            db_path=db,
        )

        if normalize:
            import json as _json

            click.echo(_json.dumps(result, indent=2, default=str))
            return

        if envelope and output in ("dict", "json"):
            import json as _json

            if output == "json":
                click.echo(_json.dumps(result, indent=2, default=str))
            else:
                click.echo(result)
            return

        result = cast(Any, result)
        if output == "dict":
            if quiet:
                click.echo(result)
            else:
                click.echo(f"\nFound {len(result)} trends:\n")
                click.echo("=" * 70)
                for i, trend in enumerate(result, 1):
                    click.echo(f"\n{i}. {trend['trend'].upper()}")
                    click.echo(f"   Traffic: {trend['traffic']}")
                    click.echo(f"   Published: {trend['published']}")

                    if "image" in trend and trend["image"]["url"]:
                        click.echo(f"   Image: {trend['image']['source']}")

                    if "news_articles" in trend and trend["news_articles"]:
                        click.echo(f"   News Articles ({len(trend['news_articles'])}):")
                        for j, article in enumerate(trend["news_articles"][:3], 1):
                            click.echo(f"     {j}. {article['headline']}")
                            click.echo(f"        Source: {article['source']}")
                            if j < len(trend["news_articles"][:3]):
                                click.echo("")
                        if len(trend["news_articles"]) > 3:
                            click.echo(
                                f"     ... and {len(trend['news_articles']) - 3} more articles"
                            )

                    click.echo(f"   Explore: {trend['explore_link']}")

                    if i < len(result):
                        click.echo("-" * 70)
        elif output == "dataframe":
            if not quiet:
                click.echo(f"\nDataFrame with {len(result)} rows")
            click.echo(result.to_string(max_rows=5) if not quiet else result.to_string())
        elif output == "json":
            click.echo(result)
        elif output == "csv":
            click.echo(result)

        if not quiet:
            click.echo("\n[OK] Success!")

    except Exception as e:
        click.echo(f"[ERROR] {e}", err=True)
        sys.exit(1)


@cli.command()
@click.option(
    "--geo", default="US", help="Country/region code (e.g., US, GB, US-CA)", show_default=True
)
@click.option(
    "--hours",
    type=click.Choice(["4", "24", "48", "168"], case_sensitive=False),
    default="24",
    help="Time period in hours",
    show_default=True,
)
@click.option(
    "--category",
    default="all",
    help="Category filter (e.g., sports, technology, health)",
    show_default=True,
)
@click.option(
    "--output",
    type=click.Choice(["csv", "json", "dataframe", "parquet", "dict"], case_sensitive=False),
    default="csv",
    help="Output format",
    show_default=True,
)
@click.option("--active-only", is_flag=True, help="Only trends that have not ended")
@click.option(
    "--sort",
    type=click.Choice(SORT_OPTIONS, case_sensitive=False),
    default="relevance",
    help="Sort order",
    show_default=True,
)
@click.option(
    "--output-dir",
    type=click.Path(),
    default=None,
    help="Folder for the csv/json/parquet file (default: ./downloads).",
)
@click.option(
    "--quiet",
    "-q",
    is_flag=True,
    help="Suppress human-readable banners; print only the requested output (pipe-safe).",
)
@click.option(
    "--normalize",
    is_flag=True,
    help="Return the unified agent-friendly NormalizedEnvelope as JSON (ignores --output).",
)
@click.option(
    "--timeout",
    type=int,
    default=10,
    help="Page-load timeout in seconds.",
    show_default=True,
)
@click.option(
    "--max-retries",
    type=int,
    default=3,
    help="Scrape attempts on transient failure.",
    show_default=True,
)
@click.option(
    "--archive",
    is_flag=True,
    help="Also record this fetch in the local trends archive (query with `trendspyg history`).",
)
@click.option(
    "--db",
    default=None,
    help="Archive file (default: TRENDSPYG_DB env var, else the platform data dir).",
)
@click.option(
    "--engine",
    type=click.Choice(["auto", "http", "browser"], case_sensitive=False),
    default="auto",
    help="'auto' asks Google over plain HTTP and starts Chrome only if that fails; 'http' never "
    "starts Chrome; 'browser' always does.",
    show_default=True,
)
def csv(
    geo: str,
    hours: str,
    category: str,
    output: str,
    active_only: bool,
    sort: str,
    output_dir: Optional[str],
    quiet: bool,
    normalize: bool,
    timeout: int,
    max_retries: int,
    archive: bool,
    db: Optional[str],
    engine: str,
) -> None:
    """
    Download the full Trending Now list, with filters (no browser needed).

    Examples:
        trendspyg csv --geo US
        trendspyg csv --geo US-CA --hours 168 --category sports
        trendspyg csv --geo GB --active-only --output json
    """
    if not quiet and not normalize:
        click.echo(f"Downloading CSV trends for {geo}...")
        click.echo(f"  Time period: {hours}h")
        click.echo(f"  Category: {category}")
        click.echo(f"  Active only: {active_only}")

    try:
        result = download_google_trends_csv(
            geo=geo,
            hours=int(hours),
            category=category,
            output_format=cast(Any, output),
            active_only=active_only,
            sort_by=sort,
            download_dir=output_dir,
            normalize=normalize,
            timeout=timeout,
            max_retries=max_retries,
            archive=archive,
            db_path=db,
            engine=engine,
        )

        if normalize:
            import json as _json

            click.echo(_json.dumps(result, indent=2, default=str))
            return

        result = cast(Any, result)
        if output in ("csv", "json", "parquet"):
            if quiet:
                click.echo(result)
            else:
                click.echo(f"\n[OK] Downloaded: {result}")
        elif output == "dict":
            if not quiet:
                click.echo(f"\nRetrieved {len(result)} trends")
            click.echo(result)
        elif output == "dataframe":
            if quiet:
                click.echo(result.to_string())
            else:
                click.echo(f"\nTop 10 Trends (Total: {len(result)}):\n")
                click.echo("=" * 100)

                # Show first 10 trends with details
                for i, (idx, row) in enumerate(result.head(10).iterrows(), 1):
                    click.echo(f"\n{i}. {row['Trends'].upper()}")
                    click.echo(f"   Search Volume: {row['Search volume']}")
                    if "Started" in row and row["Started"]:
                        click.echo(f"   Started: {row['Started']}")
                    if "Trend breakdown" in row and row["Trend breakdown"]:
                        breakdown = row["Trend breakdown"]
                        if len(str(breakdown)) > 100:
                            breakdown = str(breakdown)[:100] + "..."
                        click.echo(f"   Related: {breakdown}")
                    click.echo(f"   Explore: {row['Explore link']}")

                    if i < 10 and i < len(result):
                        click.echo("-" * 100)

                if len(result) > 10:
                    click.echo(f"\n... and {len(result) - 10} more trends")

                click.echo(f"\n[OK] Total: {len(result)} trends")

    except Exception as e:
        click.echo(f"[ERROR] {e}", err=True)
        sys.exit(1)


@cli.command()
@click.option(
    "--keyword",
    "-k",
    "keywords",
    multiple=True,
    required=True,
    help='Search term to analyze (e.g. "bitcoin"). Repeat -k (2-5 times) to *compare* terms '
    "on one shared 0-100 scale.",
)
@click.option(
    "--geo",
    multiple=True,
    default=["US"],
    help="Region code (e.g. US, GB-ENG, US-NY-501; '' = worldwide). Repeat --geo to compare "
    "regions on one scale. All codes: trendspyg list --type explore-regions",
    show_default=True,
)
@click.option(
    "--timeframe",
    multiple=True,
    default=["today 12-m"],
    help="'now 1-H|4-H|1-d|7-d', 'today 1-m|3-m|12-m|5-y', 'all' or 'YYYY-MM-DD YYYY-MM-DD'. "
    "Repeat it to compare equally long date ranges on one scale.",
    show_default=True,
)
@click.option(
    "--category", type=int, default=0, help="Google Trends category id (0 = all)", show_default=True
)
@click.option(
    "--output",
    type=click.Choice(["dict", "json", "csv", "dataframe"], case_sensitive=False),
    default="json",
    help="Output format for the interest-over-time series",
    show_default=True,
)
@click.option(
    "--full",
    is_flag=True,
    help="Output the full Explore envelope (interest + related queries + regions) as JSON.",
)
@click.option("--visible", is_flag=True, help="Show the Chrome window, if Chrome is used")
@click.option(
    "--quiet", "-q", is_flag=True, help="Suppress banners; print only the data (pipe-safe)."
)
@click.option(
    "--max-retries",
    type=int,
    default=10,
    help="With --retry-wait: how long to wait while Google refuses (10 x 8 s = 80 s).",
    show_default=True,
)
@click.option(
    "--retry-wait",
    type=float,
    default=8.0,
    help="Seconds per retry.",
    show_default=True,
)
@click.option(
    "--archive",
    is_flag=True,
    help="Also record this fetch in the local trends archive (query with `trendspyg history`).",
)
@click.option(
    "--cache",
    type=click.Choice(["disk", "off"], case_sensitive=False),
    default="off",
    help="'disk' serves an identical recent request from the local archive DB without asking "
    "Google (fresh for 1h on 'now *' timeframes, 24h otherwise).",
    show_default=True,
)
@click.option(
    "--cache-ttl",
    type=float,
    default=None,
    help="Max age in seconds a cached result may be served (overrides the 1h/24h default).",
)
@click.option(
    "--db",
    default=None,
    help="Archive/disk-cache file (default: TRENDSPYG_DB env var, else the platform data dir).",
)
@click.option(
    "--cookies",
    type=click.Choice(["disk", "off"], case_sensitive=False),
    default="disk",
    help="'disk' keeps Google's anonymous visitor cookie between runs (a small file beside the "
    "archive DB, or TRENDSPYG_COOKIES), because on a busy address Google makes every new one "
    "wait about 75 seconds. 'off' writes nothing.",
    show_default=True,
)
@click.option(
    "--gprop",
    type=click.Choice(["web", "images", "news", "youtube", "froogle"], case_sensitive=False),
    default="web",
    help="Google property to analyze: web search (default), Images, News, "
    "YouTube search, or froogle (Google Shopping).",
    show_default=True,
)
@click.option(
    "--engine",
    type=click.Choice(["auto", "http", "browser"], case_sensitive=False),
    default="auto",
    help="'auto' asks Google directly and starts Chrome only if that fails; 'http' never "
    "starts Chrome; 'browser' always does.",
    show_default=True,
)
def explore(
    keywords: tuple,
    geo: tuple,
    timeframe: tuple,
    category: int,
    output: str,
    full: bool,
    visible: bool,
    quiet: bool,
    max_retries: int,
    retry_wait: float,
    archive: bool,
    cache: str,
    cache_ttl: Optional[float],
    db: Optional[str],
    cookies: str,
    gprop: str,
    engine: str,
) -> None:
    """
    Analyze a keyword over time (interest over time, related queries, regions).

    Repeat -k, --geo or --timeframe (up to 5 lines) to *compare* keywords,
    regions or date ranges on one shared 0-100 scale: the output is then the
    comparison envelope (values per line, averages, per-region winners).

    About a second per question. Google allows roughly 90 a minute from one
    address, and makes a new cookie wait about 75 seconds when that address
    is busy; the cookie is kept, so only the first run waits.

    Examples:
        trendspyg explore --keyword bitcoin
        trendspyg explore -k "taylor swift" --timeframe "today 5-y" --output csv
        trendspyg explore -k bitcoin --full --quiet | jq .
        trendspyg explore -k bitcoin -k ethereum -k solana --quiet | jq .averages
        trendspyg explore -k coffee --geo US --geo GB --quiet | jq .averages
        trendspyg explore -k bitcoin --cache disk --archive
    """
    where, when = ", ".join(geo), ", ".join(timeframe)
    if max(len(keywords), len(geo), len(timeframe)) > 1:
        # Comparison mode: 2-5 lines on one shared relative scale.
        if not quiet and not full:
            click.echo(f"Comparing {', '.join(keywords)} ({where}, {when})...")
        try:
            # [*keywords], not list(keywords) — the `list` click command shadows
            # the builtin in this module's namespace.
            result = download_google_trends_comparison(
                [*keywords],
                geo=[*geo] if len(geo) > 1 else geo[0],
                timeframe=[*timeframe] if len(timeframe) > 1 else timeframe[0],
                category=category,
                headless=not visible,
                output_format=cast(Any, output),
                max_retries=max_retries,
                retry_wait=retry_wait,
                cache="disk" if cache.lower() == "disk" else False,
                cookies="disk" if cookies.lower() == "disk" else False,
                cache_ttl=cache_ttl,
                archive=archive,
                db_path=db,
                gprop=gprop.lower(),
                engine=engine.lower(),
            )
            result = cast(Any, result)
            if output == "dataframe":
                click.echo(result.to_string())
            else:
                click.echo(result)
            if not quiet:
                click.echo("\n[OK] Success!")
        except Exception as e:
            click.echo(f"[ERROR] {e}", err=True)
            sys.exit(1)
        return

    keyword = keywords[0]
    if not quiet and not full:
        click.echo(f"Analyzing '{keyword}' ({where}, {when})...")

    try:
        if full:
            import json as _json

            env = download_google_trends_explore(
                keyword,
                geo=geo[0],
                timeframe=timeframe[0],
                category=category,
                headless=not visible,
                max_retries=max_retries,
                retry_wait=retry_wait,
                cache="disk" if cache.lower() == "disk" else False,
                cookies="disk" if cookies.lower() == "disk" else False,
                cache_ttl=cache_ttl,
                archive=archive,
                db_path=db,
                gprop=gprop.lower(),
                engine=engine.lower(),
            )
            click.echo(_json.dumps(env, indent=2, default=str))
            return

        result = download_google_trends_interest_over_time(
            keyword,
            geo=geo[0],
            timeframe=timeframe[0],
            category=category,
            headless=not visible,
            output_format=cast(Any, output),
            max_retries=max_retries,
            retry_wait=retry_wait,
            cache="disk" if cache.lower() == "disk" else False,
            cookies="disk" if cookies.lower() == "disk" else False,
            cache_ttl=cache_ttl,
            archive=archive,
            db_path=db,
            gprop=gprop.lower(),
            engine=engine.lower(),
        )

        result = cast(Any, result)
        if output == "dataframe":
            click.echo(result.to_string())
        else:
            click.echo(result)

        if not quiet:
            click.echo("\n[OK] Success!")

    except Exception as e:
        click.echo(f"[ERROR] {e}", err=True)
        sys.exit(1)


@cli.command()
@click.option(
    "--geo", default="US", help="Country/region code (e.g., US, GB, US-CA)", show_default=True
)
@click.option("--interval", type=int, default=60, help="Seconds between polls", show_default=True)
@click.option(
    "--iterations",
    type=int,
    default=None,
    help="Number of polls before stopping (default: run until Ctrl-C)",
)
@click.option(
    "--min-volume",
    type=int,
    default=None,
    help="Only report changes at/above this traffic_min",
)
@click.option(
    "--events",
    default=None,
    help="Comma-separated events to report: new,dropped,volume_up,volume_down,rank_change",
)
@click.option(
    "-k",
    "--keyword",
    "keywords",
    multiple=True,
    help="Watchlist term (repeatable); case-insensitive substring match",
)
@click.option(
    "--webhook", default=None, help="POST each change as JSON to this URL (fire-and-forget)"
)
@click.option(
    "--quiet", "-q", is_flag=True, help="Suppress the startup banner; stream only NDJSON."
)
@click.option("--archive", is_flag=True, help="Record every poll for later history queries.")
@click.option("--db", default=None, type=click.Path(), help="Archive database file.")
@click.option("--context", is_flag=True, help="Include geo and observed_at in each change event.")
def watch(
    geo: str,
    interval: int,
    iterations: int,
    min_volume: int,
    events: str,
    keywords: tuple,
    webhook: str,
    quiet: bool,
    archive: bool,
    db: Optional[str],
    context: bool,
) -> None:
    """
    Monitor trends in real time; stream each change as NDJSON (one JSON per line).

    Built on the fast RSS path, so it is safe for continuous polling (unlike the
    `csv` and `explore` paths). The first poll is the baseline; each later poll
    is diffed against it. stdout carries only NDJSON — pipe it into `jq` or a
    file.

    Examples:
        trendspyg watch --geo US --interval 60
        trendspyg watch --geo US --events new,volume_up --min-volume 50000
        trendspyg watch -k bitcoin -k ethereum --webhook https://example.com/hook
        trendspyg watch --geo US --iterations 5 --quiet | jq .
    """
    import json as _json

    from .monitor import watch_google_trends_rss

    event_list = [e.strip() for e in events.split(",") if e.strip()] if events else None

    if not quiet:
        click.echo(
            f"[watch] Monitoring RSS trends for {geo} every {interval}s. "
            "Streaming NDJSON; Ctrl-C to stop.",
            err=True,
        )

    try:
        for change in watch_google_trends_rss(
            geo=geo,
            interval=interval,
            iterations=iterations,
            min_volume=min_volume,
            events=event_list,
            keywords=[*keywords] or None,
            webhook=webhook,
            include_context=context,
            archive=archive,
            db_path=db,
        ):
            click.echo(_json.dumps(change, default=str))
    except KeyboardInterrupt:
        if not quiet:
            click.echo("\n[watch] Stopped.", err=True)
    except Exception as e:
        click.echo(f"[ERROR] {e}", err=True)
        sys.exit(1)


@cli.command()
@click.option("--geo", default=None, help="Filter: region code (e.g., US, GB, US-CA)")
@click.option(
    "--source",
    type=click.Choice(["rss", "csv", "explore", "explore_comparison"], case_sensitive=False),
    default=None,
    help="Filter: data path the snapshot came from",
)
@click.option("--since", default=None, help="Only snapshots fetched at/after this ISO 8601 time")
@click.option("--until", default=None, help="Only snapshots fetched at/before this ISO 8601 time")
@click.option(
    "-k",
    "--keyword",
    default=None,
    help="Only snapshots containing this keyword (case-insensitive)",
)
@click.option(
    "--timeline",
    is_flag=True,
    help="Output the keyword's appearance history (oldest first) instead of snapshots; needs -k.",
)
@click.option("--limit", type=int, default=None, help="At most N newest snapshots")
@click.option("--stats", is_flag=True, help="Show archive statistics instead of data")
@click.option(
    "--prune-before",
    default=None,
    help="Delete snapshots fetched before this ISO 8601 time, print the deleted count, and exit.",
)
@click.option(
    "--db",
    default=None,
    help="Archive file (default: TRENDSPYG_DB env var, else the platform data dir).",
)
@click.option(
    "--quiet", "-q", is_flag=True, help="Suppress the stderr summary; print only JSON (pipe-safe)."
)
def history(
    geo: Optional[str],
    source: Optional[str],
    since: Optional[str],
    until: Optional[str],
    keyword: Optional[str],
    timeline: bool,
    limit: Optional[int],
    stats: bool,
    prune_before: Optional[str],
    db: Optional[str],
    quiet: bool,
) -> None:
    """
    Query the local trends archive (built by `rss --archive` / `csv --archive`).

    The archive records what WAS trending — data Google does not offer anywhere.
    stdout carries only JSON; summaries go to stderr, so pipe straight into jq.

    Examples:
        trendspyg history --geo US --limit 5
        trendspyg history -k bitcoin --timeline --quiet | jq .
        trendspyg history --since 2026-08-01 --until 2026-08-05
        trendspyg history --stats
        trendspyg history --prune-before 2026-01-01
    """
    import json as _json

    from .archive import get_archive_stats, get_keyword_history, prune_archive, read_archive

    try:
        if prune_before is not None:
            deleted = prune_archive(prune_before, geo=geo, source=source, db_path=db)
            if not quiet:
                click.echo(f"[history] Deleted {deleted} snapshots", err=True)
            click.echo(_json.dumps({"deleted": deleted}))
            return

        if stats:
            click.echo(_json.dumps(get_archive_stats(db_path=db), indent=2))
            return

        if timeline:
            if not keyword:
                raise click.UsageError("--timeline requires -k/--keyword")
            points = get_keyword_history(keyword, geo=geo, start=since, end=until, db_path=db)
            if not quiet:
                click.echo(f"[history] {len(points)} appearances of '{keyword}'", err=True)
            click.echo(_json.dumps(points, indent=2))
            return

        envelopes = read_archive(
            geo=geo,
            source=source,
            start=since,
            end=until,
            keyword=keyword,
            limit=limit,
            db_path=db,
        )
        if not quiet:
            click.echo(f"[history] {len(envelopes)} snapshots", err=True)
        click.echo(_json.dumps(envelopes, indent=2))

    except click.UsageError:
        raise
    except Exception as e:
        click.echo(f"[ERROR] {e}", err=True)
        sys.exit(1)


@cli.command()
@click.option(
    "--type",
    "list_type",
    type=click.Choice(
        ["countries", "states", "regions", "explore-regions", "categories", "hours"],
        case_sensitive=False,
    ),
    required=True,
    help="Type of list to show",
)
def list(list_type: str) -> None:
    """
    List available options.

    Examples:
        trendspyg list --type countries
        trendspyg list --type regions           (countries and sub-regions with trends)
        trendspyg list --type explore-regions   (every region `explore` accepts)
        trendspyg list --type categories
    """
    names = {"countries": COUNTRIES, "states": US_STATES}.get(list_type)
    title = {"countries": "Countries", "states": "US States"}.get(list_type, "Regions")
    if list_type in ("regions", "explore-regions"):
        names = region_names(explore=list_type == "explore-regions")
    if names is not None:
        click.echo(f"\nAvailable {title} ({len(names)}):\n")
        for code, name in sorted(names.items()):
            click.echo(f"  {code:8} - {name}")

    elif list_type == "categories":
        click.echo(f"\nAvailable Categories ({len(CATEGORIES)}):\n")
        for cat in sorted(CATEGORIES.keys()):
            click.echo(f"  {cat}")

    elif list_type == "hours":
        click.echo("\nAvailable Time Periods:\n")
        for hours, label in TIME_PERIODS.items():
            click.echo(f"  {hours:3} hours - {label}")


@cli.command()
def info() -> None:
    """Show package information and statistics."""
    click.echo("\n" + "=" * 60)
    click.echo("trendspyg - Google Trends Data Downloader")
    click.echo("=" * 60)
    click.echo(f"\nVersion: {__version__}")
    click.echo("License: MIT")
    click.echo("Homepage: https://github.com/flack0x/trendspyg")
    click.echo("\nSupported Options:")
    click.echo(f"  Countries:  {len(COUNTRIES)}")
    click.echo(f"  US States:  {len(US_STATES)}")
    click.echo(f"  Regions with a Trending Now list: {len(region_names()):,}")
    click.echo(f"  Regions for keyword analysis:     {len(region_names(explore=True)):,}")
    click.echo(f"  Categories: {len(CATEGORIES)}")
    click.echo(f"  Time Periods: {len(TIME_PERIODS)}")
    click.echo(f"  Sort Options: {len(SORT_OPTIONS)}")
    click.echo("\nData Sources:")
    click.echo("  RSS:      Fast (typically 0.2-2s), news and images, at most 10 trends")
    click.echo("  CSV:      The full list (1-4s, no browser), filters; hundreds of trends")
    click.echo("  Explore:  Keyword analysis over time (interest, related, regions)")
    click.echo("  Watch:    Continuous RSS monitoring (trendspyg watch)")
    click.echo("\n" + "=" * 60)


@cli.command()
@click.option("--keyword", "-k", required=True, help="Text to look up, e.g. 'apple company'.")
@click.option("--language", default="en-US", show_default=True, help="Language of topic labels.")
@click.option(
    "--cache/--no-cache", default=True, help="Reuse lookups in this process for one hour."
)
@click.option("--timeout", default=10.0, type=float, show_default=True, help="HTTP wait timeout.")
def suggest(keyword: str, language: str, cache: bool, timeout: float) -> None:
    """Find topic IDs and meanings without Chrome. Prints a JSON list.

    Choose a candidate's mid explicitly, then use it with explore -k.
    Suggestions are not a popularity ranking; [] means no candidates. Google's
    lookup fails for some common words: add a describing one ('apple fruit').
    """
    try:
        result = get_keyword_suggestions(keyword, language, cache=cache, timeout=timeout)
    except TrendspygException as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result, ensure_ascii=False, indent=2))


def main() -> None:
    """Main entry point for CLI."""
    _configure_stdout_encoding()
    cli()


if __name__ == "__main__":
    main()
