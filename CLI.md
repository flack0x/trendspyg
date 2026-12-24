# trendspyg CLI Documentation

Command-line interface for downloading Google Trends data.

## Installation

```bash
# Install with CLI support
pip install trendspyg[cli]

# Or install all features
pip install trendspyg[all]
```

## Quick Start

```bash
# Show help
trendspyg --help

# Show package info
trendspyg info

# Download US trends via RSS (fast)
trendspyg rss --geo US

# Download the full US list (hundreds of trends)
trendspyg csv --geo US
```

## Commands

### `trendspyg suggest` - Choose a Topic

```bash
trendspyg suggest -k "apple company"
trendspyg suggest -k pomme --language fr
# After selecting the company and fruit IDs from the results:
trendspyg explore -k /m/0k8z -k /m/014j1m --cache disk --quiet
```

Lookup prints only a JSON list of `{mid, title, type}` candidates to stdout;
errors go to stderr with a nonzero exit. No Chrome is needed for lookup.
`[]` means no suggestions, not zero search interest. Selection is explicit;
the order is not a popularity ranking. Google's lookup fails for some common
single words (`apple`, `iphone`): add a describing word.

Options: required `--keyword/-k`, `--language` (default `en-US`),
`--timeout` (default 10 seconds per HTTP connection/read wait), and
`--cache/--no-cache` (default on). The one-hour cache is process-local, so
separate CLI invocations each perform a lookup. Language changes candidate
labels, not the geography of a later analysis. New in 1.8.0.

### `trendspyg rss` - Fast RSS Download

The top 10 trends with news articles and images (typically 0.2-2s). Accepts
every region with a trending list: `trendspyg list --type regions`.

**Options:**
- `--geo TEXT` - Country/region code (default: US)
- `--output [dict|dataframe|json|csv]` - Output format (default: dict)
- `--no-images` - Exclude images
- `--no-articles` - Exclude news articles
- `--max-articles INTEGER` - Max articles per trend (default: 5)
- `--archive` - Also record this fetch in the local trends archive *(new in 1.3.0)*
- `--cache [memory|disk|off]` - Cache mode; `disk` persists across runs (default: memory) *(new in 1.3.0)*
- `--db PATH` - Archive/disk-cache file (default: `TRENDSPYG_DB` env var, else platform data dir) *(new in 1.3.0)*

**Examples:**
```bash
# Basic usage
trendspyg rss --geo US

# Get UK trends as JSON
trendspyg rss --geo GB --output json

# Get Japan trends without media
trendspyg rss --geo JP --no-images --no-articles

# California trends with 3 articles max
trendspyg rss --geo US-CA --max-articles 3
```

### `trendspyg csv` - The Full Trending List

Every current trend, with filters (1-4s, no browser; hundreds of trends for a
large country).

**Options:**
- `--geo TEXT` - Country/region code (default: US)
- `--hours [4|24|48|168]` - Time period (default: 24)
- `--category TEXT` - Category filter (default: all)
- `--output [csv|json|dataframe|parquet|dict]` - Output format (default: csv)
- `--active-only` - Only trends that have not ended
- `--sort [relevance|title|volume|recency]` - Sort order (default: relevance). Applied since 2.0.0; before, it had no effect
- `--output-dir PATH` - Folder for the file (default: ./downloads)
- `--engine [auto|http|browser]` - `auto` uses Chrome only if the plain request fails, `http` never, `browser` always (default: auto) *(new in 2.0.0)*
- `--timeout INTEGER` - Seconds to wait for Google (default: 10)
- `--max-retries INTEGER` - Attempts on transient failure (default: 3)
- `--archive` - Also record this fetch in the local trends archive *(new in 1.3.0)*
- `--db PATH` - Archive file (default: `TRENDSPYG_DB` env var, else platform data dir) *(new in 1.3.0)*

**Examples:**
```bash
# Basic usage
trendspyg csv --geo US

# California, past 7 days, sports only
trendspyg csv --geo US-CA --hours 168 --category sports

# Active trends only, as DataFrame
trendspyg csv --geo GB --active-only --output dataframe

# Germany, health trends, past 48h
trendspyg csv --geo DE --hours 48 --category health
```

### `trendspyg explore` - Keyword Analysis Over Time

Analyze a keyword's interest over time, related queries, and interest by region.
About a second per question. Google allows about 90 a minute from one address and,
when that address is busy, answers only cookies older than about 75 seconds. The command
waits up to 80 seconds for that and keeps the cookie, so only the first run ever does.
See [Limits, tested](https://github.com/flack0x/trendspyg/blob/main/docs/LIMITS.md).

**Options:**
- `-k, --keyword TEXT` - Search term to analyze, up to 100 characters (required). **Repeat
  `-k`, `--geo` or `--timeframe` (up to 5 lines) to *compare* on one shared 0-100 scale**;
  the output is then the comparison envelope (values per line, averages, per-region winners).
- `--geo TEXT` - Region code (default: US; `""` = worldwide). All codes:
  `trendspyg list --type explore-regions`. Repeatable *(new in 2.0.0)*
- `--timeframe TEXT` - `now 1-H`, `now 4-H`, `now 1-d`, `now 7-d`, `today 1-m`, `today 3-m`,
  `today 12-m` (default), `today 5-y`, `all`, or `YYYY-MM-DD YYYY-MM-DD`. Repeatable, for
  equally long date ranges *(new in 2.0.0)*
- `--category INTEGER` - Google Trends category id, 0 = all (default: 0)
- `--output [dict|json|csv|dataframe]` - Output format (default: json). In comparison
  mode, `csv`/`dataframe` render one column per keyword.
- `--full` - Output the full Explore envelope (interest + related queries + regions) as JSON.
  Ignored in comparison mode (the comparison envelope is already full).
- `--engine [auto|http|browser]` - `auto` uses Chrome only if direct requests fail, `http` never, `browser` always (default: auto) *(new in 2.0.0)*
- `--visible` - Show the Chrome window, if Chrome is used
- `-q, --quiet` - Suppress banners; print only the data (pipe-safe)
- `--max-retries INTEGER`, `--retry-wait FLOAT` - Their product is how long to wait while
  Google refuses (default: 10 x 8 s = 80 s)
- `--archive` - Also record this fetch in the local trends archive (query with `trendspyg history`) *(new in 1.4.0)*
- `--cache [disk|off]` - `disk` serves an identical recent request from the local archive DB without asking Google — fresh for 1h on `now *` timeframes, 24h otherwise (default: off) *(new in 1.4.0)*
- `--cache-ttl FLOAT` - Max age in seconds a cached result may be served (overrides the 1h/24h default) *(new in 1.4.0)*
- `--db TEXT` - Archive/disk-cache file (default: `TRENDSPYG_DB` env var, else the platform data dir) *(new in 1.4.0)*
- `--cookies [disk|off]` - `disk` keeps Google's anonymous visitor cookie between runs (a small file beside the archive DB, or `TRENDSPYG_COOKIES`), so that only the first run may have to wait; `off` writes nothing (default: disk since 2.0.0)
- `--gprop [web|images|news|youtube|froogle]` - Google property to analyze; `froogle` = Google Shopping (default: web) *(new in 1.5.0)*

**Examples:**
```bash
# Interest over time as JSON
trendspyg explore --keyword bitcoin

# YouTube search interest instead of web (new in 1.5.0)
trendspyg explore -k bitcoin --gprop youtube

# Past 5 years, as CSV
trendspyg explore -k "taylor swift" --timeframe "today 5-y" --output csv

# Full envelope (interest + related + regions), pipe-clean for jq
trendspyg explore -k bitcoin --full --quiet | jq '.related_queries.rising[0]'

# Compare keywords on one shared scale (new in 1.1.0)
trendspyg explore -k bitcoin -k ethereum --quiet | jq .averages
trendspyg explore -k bitcoin -k ethereum -k solana --output csv --quiet

# One keyword in several regions, or in two years (new in 2.0.0)
trendspyg explore -k coffee --geo US --geo GB --quiet | jq .averages
trendspyg explore -k coffee --timeframe "2024-01-01 2024-12-31" --timeframe "2025-01-01 2025-12-31"

# Cache + archive (new in 1.4.0): the second run answers from disk
trendspyg explore -k bitcoin --cache disk --archive
trendspyg explore -k bitcoin --cookies off            # write no cookie file
```

### `trendspyg watch` - Real-Time Monitoring

Poll the RSS feed and stream each change between snapshots as NDJSON (one JSON
object per line). **New in 0.7.0.** A failed poll is reported on stderr and the
watch goes on; it ends after five in a row. stdout carries only NDJSON.

**Options:**
- `--geo TEXT` - Country/region code (default: US)
- `--interval INTEGER` - Seconds between polls (default: 60)
- `--iterations INTEGER` - Number of polls before stopping (default: run until Ctrl-C)
- `--min-volume INTEGER` - Only report changes at/above this `traffic_min`
- `--events TEXT` - Comma-separated events: `new,dropped,volume_up,volume_down,rank_change`
- `-k, --keyword TEXT` - Watchlist term (repeatable); case-insensitive substring match
- `--webhook TEXT` - POST each change as JSON to this URL (fire-and-forget)
- `-q, --quiet` - Suppress the startup banner; stream only NDJSON
- `--archive` - Record every poll, including baseline and unchanged polls
- `--db PATH` - Archive file (or `TRENDSPYG_DB`)
- `--context` - Add `geo` and original `observed_at` to each event

**Examples:**
```bash
# Watch US trends, print every change
trendspyg watch --geo US --interval 60

# Only new or surging trends above a volume floor
trendspyg watch --geo US --events new,volume_up --min-volume 50000

# Watch a keyword list and POST changes to a webhook
trendspyg watch -k bitcoin -k ethereum --webhook https://example.com/hook

# Five polls, pipe-clean for jq
trendspyg watch --geo US --iterations 5 --quiet | jq .

# Collect a history and keep event logs self-contained
trendspyg watch --geo US --archive --db trends.sqlite3 --context --quiet
trendspyg history --geo US --db trends.sqlite3 --quiet
```

### `trendspyg history` - Query the Local Trends Archive

Query the snapshots recorded by `rss --archive` / `csv --archive` /
`explore --archive` (or `archive=True` in Python). **New in 1.3.0; Explore
sources in 1.4.0.** The archive is what was trending *in the past* — data
Google does not offer anywhere — plus, if you archive Explore fetches, your
own keyword-research history. stdout carries only JSON; summaries go to stderr.

**Options:**
- `--geo TEXT` - Filter: region code
- `--source [rss|csv|explore|explore_comparison]` - Filter: data path the snapshot came from
- `--since TEXT` - Only snapshots fetched at/after this ISO 8601 time
- `--until TEXT` - Only snapshots fetched at/before this ISO 8601 time
- `-k, --keyword TEXT` - Only snapshots containing this keyword (case-insensitive)
- `--timeline` - Output the keyword's appearance history (oldest first) instead of snapshots; needs `-k`
- `--limit INTEGER` - At most N newest snapshots
- `--stats` - Show archive statistics (size, counts, date range, geos) instead of data
- `--prune-before TEXT` - Delete snapshots fetched before this ISO time, print `{"deleted": N}`, exit
- `--db PATH` - Archive file (default: `TRENDSPYG_DB` env var, else platform data dir)
- `-q, --quiet` - Suppress the stderr summary; print only JSON (pipe-safe)

**Examples:**
```bash
# Record snapshots while fetching (cron this for a continuous archive)
trendspyg rss --geo US --archive --quiet > /dev/null

# The newest 5 archived snapshots
trendspyg history --geo US --limit 5

# When did a keyword first trend, and how did it move?
trendspyg history -k bitcoin --timeline --quiet | jq .

# A specific window
trendspyg history --since 2026-08-01 --until 2026-08-05

# Size, counts, date range
trendspyg history --stats

# Reclaim space
trendspyg history --prune-before 2026-01-01
```

### `trendspyg list` - List Available Options

Show available regions, categories, or time periods.

**Options:**
- `--type [countries|states|regions|explore-regions|categories|hours]` - Type of list (required).
  `regions` have a trending list; `explore-regions` can be analyzed with `explore`

**Examples:**
```bash
# List all countries
trendspyg list --type countries

# List US states
trendspyg list --type states

# List categories
trendspyg list --type categories

# List time periods
trendspyg list --type hours
```

### `trendspyg info` - Package Information

Show package version, statistics, and capabilities.

**Example:**
```bash
trendspyg info
```

## Common Use Cases

### Real-time Monitoring
```bash
# Quick check - what's trending now
trendspyg rss --geo US --no-images --no-articles
```

### Research Data Collection
```bash
# Download comprehensive dataset
trendspyg csv --geo US --hours 168 --output dataframe
```

### Category-Specific Trends
```bash
# Sports trends in California
trendspyg csv --geo US-CA --category sports --hours 24

# Technology trends in India
trendspyg csv --geo IN --category technology --hours 48
```

### Multiple Countries
```bash
# US trends
trendspyg csv --geo US --output json > us_trends.json

# UK trends
trendspyg csv --geo GB --output json > gb_trends.json

# Japan trends
trendspyg csv --geo JP --output json > jp_trends.json
```

### Active/Rising Trends Only
```bash
# Show only currently rising trends
trendspyg csv --geo US --active-only
```

## Output Formats

### RSS Formats
- **dict** (default) - Python dictionaries, displayed in terminal
- **dataframe** - pandas DataFrame preview
- **json** - JSON output to stdout
- **csv** - CSV output to stdout

### CSV Formats
- **csv** (default) - CSV file saved to downloads/
- **json** - JSON file saved to downloads/
- **parquet** - Parquet file saved to downloads/
- **dataframe** - DataFrame preview in terminal

## Tips

1. **Fast Checks**: Use `rss` for quick trend checks
2. **Research**: Use `csv` for comprehensive datasets
3. **JSON Output**: Pipe to files for later processing
   ```bash
   trendspyg rss --geo US --output json > trends.json
   ```
4. **Automation**: Use in shell scripts or cron jobs
5. **Help**: Use `--help` on any command for details
   ```bash
   trendspyg rss --help
   trendspyg csv --help
   ```

## Supported Options

- **1,138 regions with a trending list** (125 countries, 1,013 sub-regions) - See `trendspyg list --type regions`
- **3,681 regions for keyword analysis** - See `trendspyg list --type explore-regions`
- **19 categories** and `all` - See `trendspyg list --type categories`
- **4 time periods** - See `trendspyg list --type hours`

## Troubleshooting

**"click is required for CLI functionality"**
```bash
pip install trendspyg[cli]
```

**"pandas is required for 'dataframe' format"**
```bash
pip install trendspyg[analysis]
```

**"Failed to start Chrome browser"**
- Chrome is used only when a plain request to Google fails, or with `--engine browser`.
  Try `--engine http` to see why the plain request failed.

## See Also

- [README.md](https://github.com/flack0x/trendspyg#readme) - Full documentation
- [CHANGELOG.md](CHANGELOG.md) - Version history
- [GitHub Issues](https://github.com/flack0x/trendspyg/issues) - Bug reports
