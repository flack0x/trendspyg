# AGENTS.md

Reference for coding agents (Claude Code, Codex, Gemini CLI, Cursor, etc.) working with the `trendspyg` library. Human-written; agent-readable. Keep it short — link out for depth.

---

## What this library does

`trendspyg` is a Python library + CLI for Google Trends data. It is the maintained replacement for the archived `pytrends`. Three paths, none of which needs a browser in normal use:

- **RSS path** (`download_google_trends_rss`) — the top 10 trends of a region with news articles and images (typically 0.2–2s).
- **Full list** (`download_google_trends_csv`) — every current trend, hundreds for a large country, with time/category filters (1–4s). No news.
- **Explore path** (`download_google_trends_interest_over_time`, `download_google_trends_explore`, `download_google_trends_comparison`) — keyword analysis over time: interest, related queries, regions, and comparison of up to 5 keywords, regions or date ranges on one scale (about 1s per question).

**Rate limits, measured** (evidence: `docs/LIMITS.md`): Google allows about 90 Explore questions a minute per address and, on a busy address, refuses any cookie younger than about 75 seconds. The library waits up to 80s for both. Google's cookie is kept in a small file by default (`cookies=False` turns that off), so only the first run waits. Pass `cache="disk"` so repeats do not ask at all. After a `RateLimitError`, ask again in a minute or two.

## Install

```bash
pip install trendspyg[all]      # everything
pip install trendspyg           # core (RSS path + CSV path, no CLI/async/DataFrame)
pip install trendspyg[cli]      # CLI only
pip install trendspyg[async]    # async RSS
pip install trendspyg[analysis] # DataFrame/JSON/Parquet output
pip install trendspyg[mcp]      # MCP server (Python 3.10+)
```

## MCP server — the zero-code path

If your host supports MCP, you don't need to write Python at all: register the
`trendspyg-mcp` command (stdio) and call the tools directly.

```bash
pip install trendspyg[mcp]
claude mcp add trendspyg -- trendspyg-mcp   # Claude Code; other clients: command = "trendspyg-mcp"
```

Tools: `get_trending_now(geo)` (top 10 + news), `get_trending_full(geo, hours,
category)` (the whole list), `compare_trending(geos)` (≤20), `get_trend_changes(geo)`
(diff since last call), `get_interest_over_time(keyword, geo, timeframe)`,
`compare_interest_over_time(keywords, geo, timeframe)` (2–5 lines on one scale; one
keyword with `geo` or `timeframe` as a list compares it across regions or years),
`suggest_keywords(keyword)`, `list_supported_options(country)` and
`get_trending_history(geo, keyword, start, end, limit)` (what WAS trending, from the
local archive; only covers fetches recorded with archiving on). All answer in
seconds; identical interest questions come from a disk cache (fresh 1h on `"now *"`
timeframes, 24h otherwise). The interest tools wait at most 24s for a refusing Google;
if one reports a rate limit, call it again after a minute or two.

## Minimal recipes

1.7.0 workflow additions: Trending Now MCP tools accept `archive=true`;
CLI `watch --archive --db PATH --context` records polls and labels event times;
Python watcher uses `include_context=True`. Both RSS batch functions accept
`cache="disk"`. Cache hits retain original observation times and do not create
new history. Enable archiving from the first fetch, or use a fresh
`get_trend_changes(archive=true)` poll after enabling it.
See [interpretation and finished workflows](https://github.com/flack0x/trendspyg/blob/main/docs/INTERPRETING_DATA.md).

### Resolve ambiguous keywords to topics (1.8.0)

```python
from trendspyg import get_keyword_suggestions
candidates = get_keyword_suggestions("apple fruit", language="en-US")
# [{"mid": "/m/014j1m", "title": "Apple", "type": "Fruit"}, ...]
```

Lookup is HTTP-only, with a one-hour process-local cache (128 entries);
`cache=False` bypasses it. No browser, cookies or disk writes. Choose the
intended title/type explicitly, then pass its `mid` to an Explore function.
Keep the selected ID-to-label mapping: comparison and archive keys remain IDs.
Language controls labels, not analysis geography. These candidates are not a
popularity ranking or Related Topics; an empty list is not zero interest.
HTTP 403/429 raises `RateLimitError`, malformed data raises `ParseError`;
lookup does not retry. Google's lookup fails for some common single words
(`apple`, `iphone`): add a describing word. CLI: `trendspyg suggest -k "apple company"`. MCP's ninth tool:
`suggest_keywords(keyword, language="en-US")` returns
`{query, language, count, suggestions}` with the same three fields per candidate.
Existing text-keyword calls stay unchanged; nothing selects a topic automatically.

### Engines

`engine="auto"` (default since 2.0.0) asks Google directly and starts Chrome only if
that fails; `"http"` never starts Chrome; `"browser"` always does. The answers are the
same. Questions Chrome cannot ask (a comma in a keyword, several regions or time ranges)
always go directly.

### Existing pytrends code (1.9.0)

Change the imports from `pytrends` to `trendspyg.compat`; nothing else:

```python
from trendspyg.compat.request import TrendReq  # was: from pytrends.request import TrendReq
pytrends = TrendReq(hl="en-US", tz=360, cache="disk")
pytrends.build_payload(["coffee"], timeframe="today 5-y")
df = pytrends.interest_over_time()  # same DataFrame shape as pytrends 4.9.2
```

Needs `trendspyg[analysis]`. One fetch per payload (1-7s measured); later calls
return from memory. `proxies=` and `multirange_interest_over_time()` work since
2.0.0. Not served: `related_topics()` (warns, returns None tables), `top_charts()`,
`resolution="CITY"`. Full list: `docs/MIGRATING_FROM_PYTRENDS.md`.

### Get unified, normalized data — recommended for agents

Pass `normalize=True` to either download path. You get one JSON-native schema
(a `NormalizedEnvelope`) that is **identical for the RSS and CSV paths** — learn
it once, and every field is always present and JSON-safe.

```python
from trendspyg import download_google_trends_rss

env = download_google_trends_rss(geo="US", normalize=True)
# env: {"schema_version", "source", "geo", "fetched_at", "count", "request", "trends": [...]}
for t in env["trends"]:
    print(t["rank"], t["keyword"], t["volume_min"])   # volume_min is a real int
```

Same call shape for the CSV path: `download_google_trends_csv(geo="US", normalize=True)`.
CLI: `trendspyg rss --geo US --normalize` prints the envelope as pipe-clean JSON.

### Fetch trends for one region

```python
from trendspyg import download_google_trends_rss
trends = download_google_trends_rss(geo="US")
# trends: list[Trend]  (see type below)
```

### Interest over time for a keyword (the pytrends use case)

```python
from trendspyg import download_google_trends_interest_over_time
series = download_google_trends_interest_over_time("bitcoin", geo="US", timeframe="today 12-m")
# series: list[InterestPoint] -> [{"date": ISO8601, "value": int 0-100, "is_partial": bool}, ...]
```

Full Explore picture in one call:

```python
from trendspyg import download_google_trends_explore
env = download_google_trends_explore("bitcoin", geo="US", cache="disk")
# env: ExploreEnvelope -> interest_over_time + related_queries{top,rising} + interest_by_region
```

CLI: `trendspyg explore --keyword bitcoin --full --quiet | jq .`
`timeframe` is one of `now 1-H`, `now 4-H`, `now 1-d`, `now 7-d`, `today 1-m`,
`today 3-m`, `today 12-m`, `today 5-y`, `all`, or dates (`"2024-01-01 2024-12-31"`).
There is no `today 6-m`: use dates. A keyword has at most 100 characters.

`cache="disk"` serves identical recent requests from the local archive DB without
asking Google (fresh 1h for `"now *"` timeframes, 24h otherwise; `cache_ttl=`
overrides). A hit keeps the original `fetched_at` — check it if data age matters.
`archive=True` records envelopes for later querying. Google's
anonymous visitor cookie is kept in a small JSON file (`TRENDSPYG_COOKIES`);
`cookies=False` writes nothing, `clear_explore_cookies()` deletes it.

Since 1.5.0, pass `gprop=` to analyze a specific Google property instead of
web search: `"youtube"` (YouTube search interest — its own audience),
`"news"`, `"images"`, or `"froogle"` (Google Shopping). Same 0-100 relative
scale, same shapes, validated before the browser starts.

### Compare on ONE shared scale

**Use this to compare — never compare separate single-keyword calls.** Google
scales each single-keyword series independently (its own max = 100).

```python
from trendspyg import download_google_trends_comparison
env = download_google_trends_comparison(["bitcoin", "ethereum"], geo="US")
# env: ComparisonEnvelope ->
#   averages: {"bitcoin": 39, "ethereum": 7}                       # keyed by line
#   interest_over_time: [{"date", "values": {kw: int}, "is_partial"}, ...]
#   interest_by_region: [{"geo_code", "geo_name", "values": {kw: int}, "top_keyword"}, ...]

# One keyword in several regions or years (2.0.0): lines are named "coffee (US)", ...
download_google_trends_comparison(["coffee"], geo=["US", "GB", "FR"])
download_google_trends_comparison(["coffee"], timeframe=["2024-01-01 2024-12-31", "2025-01-01 2025-12-31"])
```

Limits (Google's): 5 lines; no worldwide line beside a region; time ranges must be
equally long. CLI: repeat `-k`, `--geo` or `--timeframe`.

### Fetch many regions in parallel

```python
import asyncio
from trendspyg import download_google_trends_rss_batch_async

results = asyncio.run(
    download_google_trends_rss_batch_async(
        ["US", "GB", "DE", "JP"], max_concurrent=5, normalize=True
    )
)
# results: dict[str, NormalizedEnvelope]  (geo -> envelope)
# drop normalize=True to get dict[str, list[Trend]] instead
# a failing region does not lose the rest: on_error="skip", or read exc.results
```

### Sort by volume

```python
trends = download_google_trends_rss(geo="US")
top = sorted(trends, key=lambda t: t["traffic_min"], reverse=True)[:5]
```

### Pipe-safe JSON from the CLI

```bash
trendspyg rss --geo US --output json --quiet | jq '.[0].trend'
trendspyg rss --geo US --output json --quiet --envelope | jq '.fetched_at, .count'
```

### Monitor for changes (new in 0.7.0)

```python
from trendspyg import watch_google_trends_rss, diff_trends

# Stream changes between RSS snapshots — RSS-only, safe for continuous polling.
for change in watch_google_trends_rss(geo="US", interval=60, events=["new", "volume_up"]):
    print(change["event"], change["keyword"], change["volume_min"])

# Or diff two snapshots yourself (pure, JSON-safe, no network):
#   diff_trends(old_list, new_list) -> list[TrendChange]
```

`TrendChange` = `{event, keyword, rank, prev_rank, volume_min, prev_volume_min}` where
`event ∈ {new, dropped, volume_up, volume_down, rank_change}`. The CLI equivalent
`trendspyg watch` streams one NDJSON change per line. The constants `SCHEMA_VERSION`,
`EXPLORE_SCHEMA_VERSION`, and `MONITOR_SCHEMA_VERSION` are importable from `trendspyg`
for drift detection.

### Archive fetches, then ask "what was trending?" (new in 1.3.0; Explore in 1.4.0)

Google's feed is ephemeral; the archive records it locally as fetches happen.
Nothing is recorded unless archiving is on — there is no retroactive data.

```python
from trendspyg import download_google_trends_rss, get_keyword_history, read_archive

download_google_trends_rss(geo="US", archive=True)        # record while fetching
download_google_trends_rss(geo="US", cache="disk")        # cache across processes

read_archive(geo="US", start="2026-08-01", limit=5)       # envelopes, newest first
get_keyword_history("bitcoin")                            # oldest first: when did it start?
# -> [{"fetched_at", "geo", "source", "rank", "volume_min"}, ...]
```

The Explore path archives too (1.4.0): `source` is then `"explore"` /
`"explore_comparison"` and `rank`/`volume_min` are `None` (research queries have
no trending rank). Pass `source=("rss", "csv")` to `get_keyword_history` /
`read_archive` to keep a timeline strictly "it trended".

Archive/cache writes never break a fetch (they warn). One SQLite file (stdlib);
override the path with `db_path=` or `TRENDSPYG_DB`. CLI: `trendspyg rss --archive`,
`trendspyg explore -k bitcoin --cache disk --archive`,
`trendspyg history -k bitcoin --timeline --quiet | jq .`

## Return shapes (import from `trendspyg`)

```python
from trendspyg import Trend, NewsArticle, TrendImage, TrendEnvelope
from trendspyg import InterestPoint, RelatedQuery, RegionInterest, ExploreEnvelope
```

- `Trend` — keys: `trend: str`, `traffic: str` (e.g. `"50,000+"`), `traffic_min: int` (parsed, always present, `0` if unparseable), `published: datetime | str`, `explore_link: str`, optional `image: TrendImage`, optional `news_articles: list[NewsArticle]`.
- `NewsArticle` — `headline: str`, `url: str`, `source: str`, `image: str`.
- `TrendImage` — `url: str`, `source: str`.
- `TrendEnvelope` — `{fetched_at: str, geo: str, count: int, trends: list[Trend]}`. CLI `--envelope` or keyword-only `envelope=True` on single-region RSS functions (1.7.0); `normalize=True` takes precedence.

The `Trend` / `NewsArticle` / `TrendImage` TypedDicts are `total=False` — `image` and `news_articles` keys are present only when the corresponding include flags are true (default: true).

### Normalized shape (`normalize=True`)

```python
from trendspyg import NormalizedEnvelope, NormalizedTrend
```

- `NormalizedEnvelope` — `{schema_version: str, source: "rss"|"csv", geo: str, fetched_at: str, count: int, trends: list[NormalizedTrend], request: dict}`. Schema 1.1 (1.7.0) adds `request`: CSV's requested `hours/category/active_only/sort_by`; `{}` on RSS. Old archived envelopes may omit it. `sort_by` orders the full list since 2.0.0.
- `NormalizedTrend` — **every field is always present and JSON-safe**:
  `keyword: str`, `rank: int`, `volume_text: str`, `volume_min: int`,
  `started_at: str|None` (ISO 8601), `ended_at: str|None`, `is_active: bool`,
  `related_queries: list[str]`, `news: list[NewsArticle]`, `image: TrendImage|None`,
  `explore_url: str`. Fields a path cannot provide are `None`/`[]` — never missing.

### Explore shapes (new in 0.6.0 — JSON-safe by construction, no `normalize` needed)

- `InterestPoint` — `{date: str (ISO 8601), value: int (0-100), is_partial: bool}`.
- `RelatedQuery` — `{query: str, value: int, formatted_value: str (e.g. "+3,650%", "Breakout"), link: str}`.
- `RegionInterest` — `{geo_code: str, geo_name: str, value: int (0-100)}`.
- `ExploreEnvelope` — `{schema_version, source: "explore", keyword, geo, timeframe, gprop, fetched_at, count, is_empty, interest_over_time: list[InterestPoint], related_queries: {"top": [...], "rising": [...]}, interest_by_region: list[RegionInterest]}` (`gprop` new in 1.5.0: "" = web, or images/news/youtube/froogle; `is_empty` new in 1.6.0 — schema 1.2 — True when the series has no non-zero point: Google answers a no-data keyword with zeros, returned as-is, so check this flag before reading "flat" as "nobody searched it". Caveat: Google samples, so a noise-floor keyword can be all-zero on one run and show a lone `100` spike on another; a lone spike with empty related queries/regions is still "no data" in practice).
  `related_queries`/`interest_by_region` are empty lists when not requested or not returned by Google (the time series is guaranteed).
- `ComparisonEnvelope` (new in 1.1.0) — `{schema_version, source: "explore_comparison", keywords: list[str], geo, timeframe, gprop, fetched_at, count, averages: {kw: int}, interest_over_time: list[ComparisonPoint], interest_by_region: list[ComparisonRegionInterest]}`.
  `ComparisonPoint` = `{date, values: {kw: int 0-100}, is_partial}`; `ComparisonRegionInterest` = `{geo_code, geo_name, values: {kw: int}, top_keyword}`. All values share ONE 0-100 scale across the compared keywords.

## Exceptions

Catch `TrendspygException` to handle any library error. Since 1.0.0 all exception
classes are importable from the package root (`from trendspyg import RateLimitError`);
`trendspyg.exceptions` also works. Specifically:

- `RateLimitError` — Google refused (HTTP 429/403) for as long as the call was allowed to wait. Ask again in a minute or two.
- `InvalidParameterError` — bad `geo`, `hours`, or `category`. Suggests valid values in the message.
- `DownloadError` — network / parse failure. Retry.
- `BrowserError` — Chrome/Selenium failed (only when Chrome was used).
- A batch that failed for some regions carries what it fetched in `.results` and the reasons in `.errors`.
- `ParseError` — malformed response.

## Things to know (read before coding)

**For agents: pass `normalize=True`.** You get one stable, JSON-native schema across
both paths (see the first recipe). The notes below describe the raw, non-normalized output.

1. **RSS for news on the top 10, the full list for everything else.** Neither needs a browser.
2. **The library caches RSS results for 5 minutes.** Pass `cache=False` to bypass. Use `clear_rss_cache()`, `get_rss_cache_stats()`, `set_rss_cache_ttl(seconds)` to control it.
3. **Rate limits are measured, not guessed:** see `docs/LIMITS.md`. 200 RSS feeds in 46s were all answered.
4. **`traffic_min` is new in 0.4.3.** Use it for sorting/filtering. Don't re-parse `traffic` by hand.
5. **Don't set `--envelope` unless you need it** — it changes the output shape.
6. **Region codes:** 1,138 regions have a trending list, 3,681 work in Explore. `trendspyg list --type regions` / `explore-regions`.

## Where things live

```
trendspyg/
├── __init__.py          — public exports
├── rss_downloader.py    — RSS path (sync + async + batch)
├── _trending.py         — the full trending list over plain HTTP (2.0.0)
├── downloader.py        — full-list path (outputs, filters, Chrome fallback)
├── explore/             — Explore path (_http.py direct requests, _engine.py Chrome, _parsers.py)
├── regions.py           — every region code Google has (_regions.json) and its validation
├── compat/              — pytrends-compatible TrendReq + exceptions (1.9.0; needs pandas)
├── normalize.py         — normalize=True engine (RSS/CSV unified schema)
├── cli.py               — click-based CLI
├── types.py             — TypedDicts (Trend, ExploreEnvelope, ...)
├── config.py            — COUNTRIES (125), US_STATES (51), CATEGORIES (20), TIME_PERIODS
├── utils.py             — TTLCache + helpers
├── exceptions.py        — TrendspygException + subclasses
└── version.py           — single source of truth for __version__
```

## If you're generating code

- Import from the top-level package (`from trendspyg import download_google_trends_rss`), not from submodules.
- Use the TypedDicts for annotations — don't redefine the dict shape.
- For batch fetches, default to the async batch function.
- Respect cache by default; only pass `cache=False` when you know you need fresh data.
- `geo` codes: ISO 3166 for countries (`"US"`, `"GB"`), `"US-CA"` / `"GB-ENG"` for sub-regions, `"US-NY-501"` for US metro areas (Explore only), `""` for worldwide (Explore only).

---

Full docs: `README.md`, `docs/API.md`, `CLI.md`, `CHANGELOG.md`, `examples/`.
