# Migrating from pytrends

pytrends was archived in April 2025, so it receives no fixes. Checked from one
machine on 2026-10-02, pytrends 4.9.2's keyword analysis (`interest_over_time`,
`interest_by_region`, `related_queries`) still answered, but
`trending_searches`, `today_searches`, `realtime_trending_searches` and
`top_charts` failed with HTTP 404 because Google no longer serves those
endpoints. Its issue tracker also records waves of HTTP 429
(`TooManyRequestsError`) when Google refuses its direct requests.

Since 1.9.0, trendspyg ships a **pytrends-compatible `TrendReq`**: your
existing code runs after changing its imports. What you gain: the trending
calls work again, the code is maintained, and when Google refuses (HTTP 429) it
waits with the same cookie until Google answers, where pytrends raises.

```bash
pip install "trendspyg[analysis]"   # pandas, as pytrends needed
```

```python
# from pytrends.request import TrendReq          # before
from trendspyg.compat.request import TrendReq     # after

pytrends = TrendReq(hl="en-US", tz=360)
pytrends.build_payload(["coffee"], cat=0, timeframe="today 5-y", geo="", gprop="")

pytrends.interest_over_time()        # same DataFrame: date index, one column per keyword, isPartial
pytrends.interest_by_region(resolution="COUNTRY", inc_low_vol=True, inc_geo_code=False)
pytrends.related_queries()           # {"coffee": {"top": DataFrame, "rising": DataFrame}}
```

Replace `pytrends` with `trendspyg.compat` in every import: `pytrends.request`
becomes `trendspyg.compat.request`, and `pytrends.exceptions` becomes
`trendspyg.compat.exceptions`. `from trendspyg.compat import TrendReq` also works.

## How it is different underneath

`trendspyg.compat` makes the requests pytrends made. If they stop working it
opens the real Explore page in Chrome and reads the data the page itself loads
(`engine="auto"`, the default; `"http"` never starts Chrome).

- **The first data call after `build_payload` fetches everything the payload
  can give**: interest over time, related queries (for every compared
  keyword) and every supported region view, in 1-7 seconds. Later calls on the
  same payload return from memory.
- **Refusals are waited out.** Google allows about 90 questions a minute from
  one address and, when that address is busy, answers only cookies older than
  about 75 seconds. pytrends takes a new cookie for every `TrendReq`, so on such
  an address it is refused each time. trendspyg keeps its cookie and asks again
  for up to 80 seconds, then raises `TooManyRequestsError`.
- **For anything you run repeatedly**, keep the answers too:

  ```python
  pytrends = TrendReq(hl="en-US", tz=360, cache="disk")
  ```

  `cache="disk"` answers an identical recent payload without asking (fresh for
  1 hour on `now *` timeframes, 24 hours otherwise). The cookie is kept in a
  small file by default, so only the first run ever waits; `cookies=False`
  writes nothing.

The measurements are in [Limits, tested](LIMITS.md).

## Method by method

| pytrends call | trendspyg.compat |
|---|---|
| `build_payload(kw_list, cat, timeframe, geo, gprop)` | Same arguments, validated before any request. 1-5 keywords. |
| `interest_over_time()` | Same DataFrame (`date` index, int column per keyword, `isPartial`). |
| `interest_by_region(resolution, inc_low_vol, inc_geo_code)` | Same DataFrame (sorted `geoName` index, optional `geoCode`). `inc_low_vol=True` and `resolution="DMA"` (US metro areas, `geo="US"`) work. See the differences below. |
| `related_queries()` | Same dict of `top` / `rising` DataFrames (`query`, `value`), `None` when Google lists none. |
| `related_topics()` | Returns `None` tables and warns: Google answers it with an empty list for automated visitors. |
| `suggestions(keyword)` | Same list of `{mid, title, type}`; uses `hl`. No browser. |
| `categories()` | Same category tree; uses `hl`. No browser. |
| `trending_searches(pn="united_states")` | Same one-column DataFrame, from Google's Trending Now feed (the top 10). `pn` accepts pytrends' names or codes. |
| `today_searches(pn="US")` | A Series of trending searches (`query`), from the Trending Now feed. |
| `realtime_trending_searches(pn="US", cat="all", count=300)` | `title` and `entityNames` from Google's full Trending Now list (hundreds for a large country); `entityNames` holds the related searches. `cat` takes pytrends' letters (`"b"`, `"e"`, `"m"`, `"s"`, `"t"`) or a category name. |
| `top_charts(...)` | `NotImplementedError`: Google's Year in Search endpoint answers HTTP 404. |
| `multirange_interest_over_time()`, a list `timeframe` | Same DataFrame. One date range per keyword, all equally long. |
| `get_historical_interest(...)` | `NotImplementedError`, as in pytrends, which removed it for incorrectness. |

## Differences to know

- **Regions with no data are left out.** pytrends listed them with a value of
  0. Sorting and taking the top rows gives the same answer.
- **`resolution="CITY"` raises `NotImplementedError`.** Google answers it with
  200 city names and no values. `"DMA"` works for `geo="US"`. A worldwide
  payload (`geo=""`) serves countries only, as before.
- **`proxies=` is used for every request**, moving to the next proxy when one
  fails or is refused, as in pytrends. Chrome is then never started, because it
  would connect from your own address.
- **`tz`, `timeout`, `retries` and `backoff_factor` are accepted but not
  applied.** `hl` applies to `suggestions()` and `categories()`; Explore data
  comes back in English.
- **At most 100 characters per keyword** and Google's own time ranges only:
  Google answers anything else with an HTTP 400, and trendspyg says so before
  asking.
- **Exceptions:** `TooManyRequestsError` and `ResponseError` keep their
  pytrends names. Both are also trendspyg exceptions (`TooManyRequestsError`
  is a `RateLimitError`). Their `response` attribute is `None`. A missing
  Chrome raises trendspyg's `BrowserError`; a bad argument raises
  `InvalidParameterError`.

## Checked against pytrends itself

The compatibility tests feed the same raw Google data to pytrends 4.9.2 and to
`trendspyg.compat` and compare the DataFrames, including column order, index
and dtypes, under pandas 2 and pandas 3. The only intended difference is the
omitted no-data regions. A live run of pytrends' README example (`"Blockchain"`,
worldwide, five years) on 2026-10-02 returned 262 weekly points, 218 countries
with `inc_low_vol=True` and 25 top and 25 rising related queries from one
16-second browser session. That night pytrends itself, from the same machine,
answered 12 of 12 keyword-analysis requests (0.6-4.4 seconds each) and failed
its four trending calls with HTTP 404. On 2026-12-24 both were given Google's
answer for two years of "coffee": the multirange and region tables were equal.

Rising related queries deserve care whichever library fetches them: see
[Interpreting data](INTERPRETING_DATA.md#related-queries-are-leads-not-facts).

## Moving to the native API (optional)

The native functions return JSON-safe data, record history, and compare
keywords in one call:

```python
from trendspyg import download_google_trends_explore, download_google_trends_comparison

env = download_google_trends_explore("coffee", geo="US", cache="disk")
cmp = download_google_trends_comparison(["coffee", "tea"], geo="US")
```

See the [API reference](API.md) and
[Interpreting data](INTERPRETING_DATA.md).
