# Limits, tested

Every limit below was tested against Google on 2026-12-24 by asking past it,
from one residential connection. "Ours" means trendspyg imposed it without
Google requiring it; those were removed in 2.0.0. Google can change its side at
any time; a weekly live check watches the formats and the region list.

## Rate limits on keyword analysis (Explore)

| What was asked | What Google did |
|---|---|
| Questions one after another, no pause | Answered 90, refused the 91st with HTTP 429. Repeated: exactly 90 again. With `download_google_trends_interest_over_time`, which also fetches the data: 89. |
| Another cookie, in the second of that refusal | Refused too: the limit belongs to the address, not the visitor. |
| The same question every 10 s after the refusal | Answered again after 41 s, about a minute after the first question. |
| New visitors on an address Google considers busy | Refused while their `NID` cookie was 1, 15, 30, 45 and 60 s old. Answered at 75, 90 and 100 s. A brand-new visitor beside each of them was refused every time. |
| A cookie saved from an earlier run, same seconds | Answered at once. |
| Real calls after an hour of heavy testing | Single requests refused at random, questions and data alike; the same request was answered 6 s later. |

So every refusal seen was a matter of waiting up to about 80 seconds **with the same
cookie**. trendspyg does that by default (`max_retries` x `retry_wait` = 80 s),
in direct requests and in Chrome, and keeps the cookie between runs
(`cookies="disk"`, the default), so that at most the first run waits. Checked live: with no saved cookie
on a refusing address, a direct request was answered after 69 s and Chrome
after 83 s; 1.9.0 failed at once in both cases and advised waiting 30 minutes
or more.

Earlier versions said that "8-10 browser sessions in 15 minutes" cause an IP
block lasting tens of minutes, and that asking again makes it longer. Each
session started a new cookie and gave up before it was old enough, which looked
like a block. Nothing measured this time supports those statements. These are
measurements of one address on one day: a refusal that outlasts them is
reported as `RateLimitError`, and Google may treat other networks differently.

## What a question may contain

| Limit | Whose | Evidence |
|---|---|---|
| 5 compared lines | Google | 6 is HTTP 400 |
| 100 characters per keyword (UTF-16 units) | Google | 100 answered, 101 HTTP 400; 100 Arabic letters pass, 100 emoji do not |
| No comma in a keyword | **ours, removed** | "paris, france" is answered as one term. Before 2.0.0 Chrome split it and the result was the series of "paris": 0 of 53 points were right |
| 176 regions | **ours, removed** | Google's own picker has 3,681, now all accepted: provinces, US metro areas, countries without a trending list such as China |
| One region per comparison | **ours, removed** | US, GB, DE, FR and JP on one scale |
| One time range per comparison | **ours, removed** | 2024 against 2025 on one scale; the ranges must be equally long (Google) |
| Worldwide beside a region | Google | returns a note instead of a chart |
| Named time ranges | Google | `now 1-H`, `now 4-H`, `now 1-d`, `now 7-d`, `today 1-m`, `today 3-m`, `today 12-m`, `today 5-y`, `all`. HTTP 400 for `now 2-H`, `now 12-H`, `now 3-d`, `today 2-m`, `4-m`, `6-m`, `1-y`, `2-y`, `10-y`: use dates |
| Data starts in 2004 | Google | a range ending in 2003 gets a misleading HTTP 429 "(Bad Request)" |
| Hourly ranges up to about a week | Google | two days answered, a month HTTP 400 |

## What Google does not give automated visitors

Google's answers label these sessions `USER_TYPE_SCRAPER`, with or without a
browser, new or returning.

| Data | Result |
|---|---|
| Related topics | an empty list, for the US and worldwide |
| City-level interest | 200 city names, every one marked as having no data (US, California, UK, worldwide). Regions and US metro areas work |
| Rising related queries | served, but for some keywords mixed with unrelated searches; see [Interpreting data](INTERPRETING_DATA.md#related-queries-are-leads-not-facts) |

## Trending Now

| Limit | Whose | Evidence |
|---|---|---|
| The full list needs Chrome and about 10 s | **ours, removed** | Google's page carries the whole list in its HTML. Compared with Google's own CSV export of the same minute: 383 of 383 rows identical for the US, 37 of 37 for active US sports trends, 6 of 6 for Lebanon politics; for Japan the same 758 rows, equal volumes ordered differently |
| 125 countries and US states only | **ours, removed** | 1,013 sub-regions have a list, among them England, Ontario and Buenos Aires |
| Some countries have no list | Google | China, Iceland and others: the page says so and the feed is HTTP 400 |
| Windows of 4, 24, 48 and 168 hours | Google | 1, 12, 72, 169, 336 and 720 are silently answered with 24 hours, so trendspyg refuses them |
| `sort_by` had no effect | **ours, removed** | it now sorts |
| 10 trends in the RSS feed | Google | always 10; the feed ignores hours, category and status |
| RSS rate limit | Google, no fixed number found | 200 of 200 feeds answered in 46 s. After several hundred, single requests were refused at random, 3 of 12, while others in the same second were answered, whatever the cookie or browser identity. A refused feed is therefore asked again after 2 and 5 s: twice 125 countries in 13 and 17 s, 27 refusals absorbed. After about 1,200 feeds in two hours three tries in a row failed as well, for at least 15 minutes |

## Topic lookup

Google's lookup fails for some common words, whatever the language or cookie:
"apple", "amazon", "coffee" and "paris" return nothing, "iphone", "google" and
"java" an HTTP 500. Google's own Explore page gets the same empty answer when
"apple" is typed into it. A describing word helps: "apple company" and "apple
fruit" return the two expected topics, "java programming" the language.

## Direct requests or Chrome

The same question asked within a minute through both returned identical values:
106 of 106 points over two questions, with the same number of regions and
related queries. Direct requests are therefore the default since 2.0.0, and
Chrome the fallback should Google change them.
