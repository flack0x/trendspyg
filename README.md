# trendspyg

[![PyPI version](https://img.shields.io/pypi/v/trendspyg.svg)](https://pypi.org/project/trendspyg/)
[![PyPI Downloads](https://static.pepy.tech/personalized-badge/trendspyg?period=total&units=none&left_color=black&right_color=green&left_text=downloads)](https://pepy.tech/projects/trendspyg)
[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)
[![Tests](https://github.com/flack0x/trendspyg/actions/workflows/tests.yml/badge.svg)](https://github.com/flack0x/trendspyg/actions)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

Python library for Google Trends data: what is trending now, and how interest in a keyword moves over time. Interest over time, related queries, interest by region, comparison of keywords, regions or years on one shared scale, and YouTube / News / Images / Shopping interest. Answers in seconds without a browser. Ships a CLI, an **MCP server** for Claude and other AI agents, and an opt-in local **history archive**. A maintained alternative to the archived pytrends, with a pytrends-compatible `TrendReq`. Docs: **[flack0x.github.io/trendspyg](https://flack0x.github.io/trendspyg/)**.

> **Coming from pytrends?** Change the import and your code runs:
> `from trendspyg.compat.request import TrendReq` (install `trendspyg[analysis]`).
> Its trending calls work again. See
> [Migrating from pytrends](https://github.com/flack0x/trendspyg/blob/main/docs/MIGRATING_FROM_PYTRENDS.md)
> for what differs.

> **Using this library from a coding agent?** See [AGENTS.md](https://github.com/flack0x/trendspyg/blob/main/AGENTS.md) for a concise, agent-ready reference.

## Installation

```bash
pip install trendspyg

# With async support
pip install trendspyg[async]

# With CLI
pip install trendspyg[cli]

# With DataFrame, JSON and Parquet analysis output
pip install trendspyg[analysis]

# With the MCP server (use trendspyg from Claude & other AI agents; Python 3.10+)
pip install trendspyg[mcp]

# All features
pip install trendspyg[all]
```

## What's new in 2.0.0

We asked Google past every limit we documented. Most of them turned out to be
ours, and are gone. What remains is listed with its evidence in
**[Limits, tested](https://github.com/flack0x/trendspyg/blob/main/docs/LIMITS.md)**.

- **No browser needed.** Keyword analysis takes about a second and the full
  trending list 1-4 seconds. Chrome is only a fallback.
- **No more "IP block".** On a busy address Google makes a new cookie wait
  about 75 seconds. trendspyg now waits with the same cookie instead of giving
  up, and keeps it between runs, so later ones are answered at once.
- **Compare one keyword across regions or years** on one shared scale.
- **Every region Google has:** 3,681 for keyword analysis (US metro areas
  included) and 1,138 with a trending list, up from 176.
- **pytrends' `multirange_interest_over_time`, `proxies=` and full
  `realtime_trending_searches`** now work.
- Fixed: a keyword containing a comma returned another keyword's data;
  `prune_archive("yesterday")` deleted everything; one failed region lost a
  whole batch; MCP clients were not told why a tool failed.

Upgrading from 1.x: read [what changed](https://github.com/flack0x/trendspyg/blob/main/docs/INTERPRETING_DATA.md#upgrading-to-200)
first. Full list in the [changelog](https://github.com/flack0x/trendspyg/blob/main/CHANGELOG.md).

## Quick Start

For finished reporting, archive and keyword-study recipes, see
[Interpreting data and workflows](https://github.com/flack0x/trendspyg/blob/main/docs/INTERPRETING_DATA.md).

### RSS Feed (Fast, no browser)

```python
from trendspyg import download_google_trends_rss

# Get one JSON-safe snapshot with its original observation time
env = download_google_trends_rss(geo='US', normalize=True)
print(env['fetched_at'], env['count'])

for trend in env['trends'][:3]:
    print(f"{trend['keyword']} - at least {trend['volume_min']:,}")
    if trend['news']:
        print(f"  {trend['news'][0]['headline']}")
```

### The full trending list, with filters (1-4 s, no browser)

```python
from trendspyg import download_google_trends_csv

# Hundreds of trends for a large country; sub-regions such as "GB-ENG" work too
trends = download_google_trends_csv(
    geo='US',
    hours=168,            # 4, 24, 48 or 168
    category='sports',
    output_format='dict'  # or 'dataframe', 'csv', 'json', 'parquet'
)
```

### Explore — interest over time (the pytrends use case)

```python
from trendspyg import download_google_trends_interest_over_time

# Google's 0-100 relative-interest time series for a keyword
series = download_google_trends_interest_over_time("bitcoin", geo="US", timeframe="today 12-m")
for point in series[-3:]:
    print(point["date"], point["value"])   # {'date': '...', 'value': 57, 'is_partial': True}
```

```python
from trendspyg import download_google_trends_explore

# Full picture in one call: interest over time + related queries + interest by region
env = download_google_trends_explore("bitcoin", geo="US")
print(env["interest_over_time"][-1])
print(env["related_queries"]["rising"][0])     # {'query': '...', 'formatted_value': 'Breakout', ...}
print(env["interest_by_region"][0])            # {'geo_code': 'US-..', 'geo_name': '..', 'value': 100}
```

> **Google's rate limits, measured:** about 90 questions a minute from one address. An address
> it considers busy must also present a cookie more than about 75 seconds old. trendspyg waits
> these out (up to 80 s) and keeps the cookie in a small local file, so that only the first run
> waits (it is the anonymous cookie any visitor gets; `cookies=False` turns this off, `clear_explore_cookies()`
> deletes the file). For anything you run repeatedly add `cache="disk"`, which answers repeated
> questions without asking Google.

### Compare — one shared 0-100 scale

```python
from trendspyg import download_google_trends_comparison

# 2-5 keywords, directly comparable (single-keyword series are each scaled
# independently by Google, so only a comparison returns comparable numbers)
env = download_google_trends_comparison(["bitcoin", "ethereum", "solana"], geo="US")
print(env["averages"])                          # {'bitcoin': 39, 'ethereum': 7, 'solana': 5}
print(env["interest_by_region"][0])             # {'geo_code': 'US-WY', ..., 'top_keyword': 'bitcoin'}

# One keyword in several regions, or in several years (new in 2.0.0)
env = download_google_trends_comparison(["coffee"], geo=["US", "GB", "FR"])
print(env["averages"])                          # {'coffee (US)': 75, 'coffee (GB)': 62, 'coffee (FR)': 9}
env = download_google_trends_comparison(
    ["coffee"], timeframe=["2024-01-01 2024-12-31", "2025-01-01 2025-12-31"]
)

# pytrends-style table: one column per line
df = download_google_trends_comparison(["bitcoin", "ethereum"], output_format="dataframe")
```

### Watch — real-time monitoring (new in 0.7.0)

```python
from trendspyg import watch_google_trends_rss

# Stream changes between RSS snapshots (safe for continuous polling — RSS only)
for change in watch_google_trends_rss(geo="US", interval=60, events=["new", "volume_up"]):
    print(change["event"], change["keyword"], change["volume_min"])
    # {'event': 'new', 'keyword': '...', 'rank': 3, 'prev_rank': None, 'volume_min': 50000, ...}
```

> Monitoring reads the RSS feed (10 trends per region; 200 feeds in 46 seconds were all
> answered when tested), and survives failed polls. The pure `diff_trends(old, new)` helper is
> also exported if you manage snapshots yourself.

### Async (Parallel Fetching)

```python
import asyncio
from trendspyg import download_google_trends_rss_batch_async

async def main():
    results = await download_google_trends_rss_batch_async(
        ['US', 'GB', 'CA', 'DE', 'JP'],
        max_concurrent=5
    )
    for country, trends in results.items():
        print(f"{country}: {len(trends)} trends")

asyncio.run(main())
```

### CLI

```bash
trendspyg rss --geo US
trendspyg csv --geo US-CA --category sports --hours 168
trendspyg explore --keyword bitcoin --output csv
trendspyg explore -k bitcoin -k ethereum --quiet   # comparison (up to 5 lines)
trendspyg explore -k coffee --geo US --geo GB      # one keyword, several regions
trendspyg explore -k bitcoin --gprop youtube       # YouTube search interest (1.5.0)
trendspyg watch --geo US --interval 60 --events new,volume_up
trendspyg list --type regions
```

### MCP server — use trendspyg from Claude & AI agents (new in 0.8.0)

Give any MCP client (Claude Desktop, Claude Code, Cursor, ...) live Google Trends
tools — free, local, no API key. Requires Python 3.10+; runs on the MCP SDK v2
stable line or v1 (auto-detected).

```bash
pip install trendspyg[mcp]

# Claude Code — one command:
claude mcp add trendspyg -- trendspyg-mcp
```

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "trendspyg": { "command": "trendspyg-mcp" }
  }
}
```

Nine tools: `get_trending_now` (top 10 with news), `get_trending_full` (the whole
list with filters), `compare_trending`, `get_trend_changes` (what changed since the
last check), `get_interest_over_time`, `compare_interest_over_time` (keywords,
regions or date ranges on one scale), `suggest_keywords` (topic IDs and meanings),
`get_trending_history` (what WAS trending, from the local archive) and
`list_supported_options`. All answer in seconds without a browser, and identical
repeats come from a local cache.

## Data Sources

| | RSS | Full list (CSV) | Explore |
|---|-----|-----|---------|
| Answers | "what's trending now?" | "what's trending now?" | "how is interest in *X* moving?" |
| Speed | sub-second\* | 1-4 s | about 1 s per question\*\* |
| Output | the top 10 trends | every trend: hundreds for a large country | interest over time, related queries, regions; comparisons; web / YouTube / News / Images / Shopping |
| News articles | Yes | No | No |
| Time filtering | No | Yes (4h/24h/48h/7d) | Yes (named ranges or any dates from 2004) |
| Category filter | No | Yes (19 categories) | Yes |
| Regions | 1,138 | 1,138 | 3,681 |
| Chrome | Never | Only as a fallback | Only as a fallback |

\* Network-dominated: ~0.2s on low-latency links, ~1.4s measured on a high-RTT
connection; cache hits are instant. Measured numbers live in
[benchmarks/](https://github.com/flack0x/trendspyg/tree/main/benchmarks).
\*\* Plus up to 80 s, once, when Google makes a new cookie wait.

### Own the history Google doesn't offer (new in 1.3.0; Explore support in 1.4.0)

Trending data is ephemeral — once the feed updates, "what was trending last Tuesday"
is gone, and nobody sells it. Opt in to archiving and every fetch records a snapshot
to a single local SQLite file (stdlib only — no server, no keys, no new dependencies):

```bash
trendspyg rss --geo US --archive           # record a snapshot while fetching
trendspyg history -k bitcoin --timeline    # when did it first trend? how did it move?
trendspyg history --stats                  # size, date range, geos
```

```python
from trendspyg import download_google_trends_rss, get_keyword_history, read_archive

download_google_trends_rss(geo="US", archive=True)   # archive while you fetch
download_google_trends_rss(geo="US", cache="disk")   # cache that survives restarts
read_archive(geo="US", start="2026-08-01")           # what WAS trending
get_keyword_history("bitcoin")                       # first seen, rank over time
```

Keyword analysis can be archived and cached the same way:

```python
from trendspyg import download_google_trends_interest_over_time

# The first call asks Google; identical calls within 24h answer instantly from disk.
download_google_trends_interest_over_time("bitcoin", cache="disk", archive=True)
```

```bash
trendspyg explore -k bitcoin --cache disk --archive
trendspyg history --source explore -k bitcoin    # your keyword-research history
```

Cached Explore results stay fresh for 1 hour on `"now *"` timeframes and 24 hours
otherwise (override with `cache_ttl=` / `--cache-ttl`), and a cache hit keeps the
*original* fetch time, so the data's age is never hidden. Archive writes never
break a download (they warn instead), and `prune_archive` /
`trendspyg history --prune-before` reclaim space when you want it back
(~15 KB per RSS snapshot, ~4-26 KB per Explore snapshot; ~130-260 MB/year at
hourly RSS cadence).

## Features

- **Real-time trending** topics (RSS + CSV paths) and **keyword analysis over time** (Explore path)
- **Real-time monitoring** — `watch` streams trend changes as NDJSON
- **Interest over time, related queries, and interest by region** for any keyword — the core pytrends use case
- **Comparison** of up to 5 keywords, regions or date ranges on one shared 0-100 scale
- **Google property selection** — analyze **YouTube**, News, Images, or Shopping search interest, not just web (`gprop=`, 1.5.0)
- **Every region Google covers**: 3,681 for keyword analysis, 1,138 with a trending list; **19 categories**, **4 trending time periods** (4h, 24h, 48h, 7 days)
- **Output formats**: dict, DataFrame, JSON, CSV (+ Parquet on the CSV path)
- **Async support** for parallel fetching
- **Built-in caching** (5-min TTL) + opt-in **disk cache** that survives restarts, for keyword analysis too
- **Waits out Google's refusals** instead of failing, and keeps its cookie between runs (`cookies=False` turns that off)
- **Historical archiving** — opt-in local SQLite archive of every fetch (all three data paths) + `trendspyg history` (1.3.0/1.4.0)
- **Agent-ready**: typed shapes, `normalize=True`, and a JSON-native Explore schema
- **MCP server** — `trendspyg-mcp` exposes 9 tools to Claude and any MCP client (no API key; MCP SDK v1 & v2 both supported)
- **CLI** for terminal access
- **Stable API** — semantic versioning with a written contract: [STABILITY.md](https://github.com/flack0x/trendspyg/blob/main/STABILITY.md)
- **Documentation site** — [flack0x.github.io/trendspyg](https://flack0x.github.io/trendspyg/) (1.5.0)

## Normalized output (for agents & pipelines)

Pass `normalize=True` to get one **unified, JSON-native schema** that is identical
for both the RSS and CSV paths — no need to learn two different shapes.

```python
from trendspyg import download_google_trends_rss

env = download_google_trends_rss(geo='US', normalize=True)
# {'schema_version': '1.1', 'source': 'rss', 'geo': 'US',
#  'fetched_at': '2026-05-22T...Z', 'count': 10, 'trends': [...]}

for t in env['trends']:
    print(t['rank'], t['keyword'], t['volume_min'])  # volume_min is a real int
```

Every trend has a fixed, JSON-safe shape: `keyword`, `rank`, `volume_text`,
`volume_min` (int), `started_at` / `ended_at` (ISO 8601 or `None`), `is_active`,
`related_queries` (list), `news` (list), `image`, `explore_url`. `normalize=True`
works on every entry point — RSS, CSV, async, and the batch functions (each geo
then maps to its own envelope) — and on the CLI (`trendspyg rss --geo US --normalize`).
It is opt-in — default output is unchanged.

## Caching

```python
from trendspyg import clear_rss_cache, get_rss_cache_stats

# Results are cached for 5 minutes by default
trends = download_google_trends_rss(geo='US')  # Network call
trends = download_google_trends_rss(geo='US')  # From cache

# Bypass cache
trends = download_google_trends_rss(geo='US', cache=False)

# Check cache stats
print(get_rss_cache_stats())

# Clear cache
clear_rss_cache()
```

## Documentation

- **[Documentation site](https://flack0x.github.io/trendspyg/)** — everything below, rendered and searchable
- [API Reference](https://github.com/flack0x/trendspyg/blob/main/docs/API.md)
- [CLI Documentation](https://github.com/flack0x/trendspyg/blob/main/CLI.md)
- [Coding-agent quick reference](https://github.com/flack0x/trendspyg/blob/main/AGENTS.md)
- [API stability policy](https://github.com/flack0x/trendspyg/blob/main/STABILITY.md)
- [Benchmarks](https://github.com/flack0x/trendspyg/tree/main/benchmarks)
- [Changelog](https://github.com/flack0x/trendspyg/blob/main/CHANGELOG.md)
- [Examples](https://github.com/flack0x/trendspyg/tree/main/examples)

## Stability

The public API follows [semantic versioning](https://semver.org/spec/v2.0.0.html)
under a written contract: what's covered (every exported name, the exception types,
CLI commands and flags, MCP tools, the versioned data schemas), what a breaking
change is, and how deprecations work. The honest boundary: Google's side of the
wire is not ours to guarantee — upstream changes are fixed in patch releases.
Details in [STABILITY.md](https://github.com/flack0x/trendspyg/blob/main/STABILITY.md).

## Requirements

- Python 3.8+
- Chrome only if a plain request to Google stops working, or for `engine="browser"`

## License

MIT License - see [LICENSE](https://github.com/flack0x/trendspyg/blob/main/LICENSE) for details.

## Links

- [GitHub](https://github.com/flack0x/trendspyg)
- [PyPI](https://pypi.org/project/trendspyg/)
- [Issues](https://github.com/flack0x/trendspyg/issues)
