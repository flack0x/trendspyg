# trendspyg

**Google Trends data in Python** — real-time trending topics *and* keyword
analysis over time. A modern, actively maintained alternative to the archived
`pytrends`.

```bash
pip install trendspyg            # core
pip install trendspyg[all]       # + CLI, async, pandas/parquet
pip install trendspyg[mcp]       # + MCP server for Claude & AI agents
```

## Three data paths

**2.0.0:** no browser needed, every region Google has, one keyword compared
across regions or years, and refusals waited out instead of reported as a block.
What Google really limits is on one page, with the evidence:
[Limits, tested](LIMITS.md). Coming from pytrends? See
[Migrating from pytrends](MIGRATING_FROM_PYTRENDS.md).

| Path | Answers | Speed | Chrome? |
|---|---|---|---|
| **RSS** | what's trending right now (top 10, with news and images) | sub-second\* | Never |
| **Full list (CSV)** | what's trending right now (hundreds of trends, time/category filters) | 1-4 s | Fallback only |
| **Explore** | how interest in a keyword moves: over time, by region, related queries, compared across keywords, regions or years; web/YouTube/News/Images/Shopping | about 1 s | Fallback only |

\* Network-dominated; measured numbers per path live in
[benchmarks](https://github.com/flack0x/trendspyg/tree/main/benchmarks).

!!! tip "For anything you run repeatedly"
    Pass `cache="disk"`. Google allows about 90 questions a minute
    from one address and, when that address is busy, answers only cookies older than about
    75 seconds. trendspyg waits up to 80 seconds for that and keeps the cookie, so it waits
    only once.

## Sixty seconds of everything

```python
from trendspyg import (
    download_google_trends_rss,
    download_google_trends_interest_over_time,
    download_google_trends_comparison,
    get_keyword_history,
)

# What's trending in the US right now?
trends = download_google_trends_rss(geo="US", normalize=True)

# How has interest in "bitcoin" moved this year? (cache: repeats do not ask Google)
series = download_google_trends_interest_over_time("bitcoin", cache="disk")

# bitcoin vs ethereum on ONE shared 0-100 scale (the pytrends kw_list use case)
env = download_google_trends_comparison(["bitcoin", "ethereum"])

# ... or one keyword in several regions (new in 2.0.0)
env = download_google_trends_comparison(["coffee"], geo=["US", "GB", "FR"])

# YouTube search interest instead of web (new in 1.5.0)
yt = download_google_trends_interest_over_time("bitcoin", gprop="youtube")

# Archive fetches locally, then ask "when did X first trend?"
download_google_trends_rss(geo="US", archive=True)
get_keyword_history("bitcoin")
```

Or from the terminal:

```bash
trendspyg rss --geo US
trendspyg explore -k bitcoin --cache disk --archive
trendspyg watch --geo US --events new,volume_up
trendspyg history -k bitcoin --timeline
```

## Where to go next

- **[Limits, tested](LIMITS.md)** — what Google really limits, with evidence.
- **[API Reference](API.md)** — every function, parameter and returned shape.
- **[CLI](CLI.md)** — all commands and flags.
- **[Agents & MCP](AGENTS.md)** — the MCP server (9 tools for Claude and any
  MCP client) and agent-ready schemas.
- **[Stability Contract](STABILITY.md)** — what semver covers, in writing.
- **[Changelog](CHANGELOG.md)** · **[Roadmap](ROADMAP.md)**
- [GitHub](https://github.com/flack0x/trendspyg) ·
  [PyPI](https://pypi.org/project/trendspyg/)
