"""The browser engine: drive Chrome to the Explore page, replay widget requests.

Everything that touches Selenium lives here. The parsers are pure
(:mod:`._parsers`); the public API and its validation live in the package
``__init__``.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
import warnings
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from urllib3.exceptions import HTTPError as TransportError

from ..exceptions import BrowserError, DownloadError, RateLimitError
from ._cookies import _forget_cookies, _inject_cookies, _load_cookies, _save_cookies
from ._parsers import (
    _parse_comparedgeo,
    _parse_comparedgeo_comparison,
    _parse_multiline,
    _parse_multiline_comparison,
    _parse_relatedsearches,
    _strip_xssi,
)

_BASE_URL = "https://trends.google.com/trends/explore"
_HOME_URL = "https://trends.google.com/"
_NAVIGATION_TIMEOUT = 20.0
_COMMAND_TIMEOUT = 25.0
_SCRIPT_TIMEOUT = 10.0
_BROWSER_ERRORS = (WebDriverException, TransportError, OSError)
_logger = logging.getLogger(__name__)
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Replays a same-origin widgetdata URL from inside the page so it carries the
# page's freshly-minted token + cookies. Returns the raw text (or 'ERR:...').
_REPLAY_JS = """
const url = arguments[0]; const cb = arguments[arguments.length - 1];
const controller = new AbortController();
const timer = setTimeout(() => controller.abort(), 8000);
fetch(url, {credentials: 'include', signal: controller.signal})
  .then(r => (r.status === 429 || r.status === 403) ? 'HTTP:' + r.status : r.text())
  .then(t => cb(t)).catch(e => cb('ERR:' + e)).finally(() => clearTimeout(timer));
"""


def _command_timeout(driver: webdriver.Chrome, seconds: float) -> None:
    """Set this connection's timeout without changing other browser sessions."""
    executor = driver.command_executor
    config = getattr(executor, "_client_config", None)
    if config is not None:  # Selenium 4.26+
        config.timeout = seconds
    else:  # Older supported Selenium releases keep the value on the executor.
        executor._timeout = seconds


def _remaining(deadline: Optional[float]) -> float:
    if deadline is None:
        return _COMMAND_TIMEOUT
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise BrowserError("Explore browser time budget exhausted; no further requests were made.")
    return seconds


def _navigate(driver: webdriver.Chrome, url: str, deadline: Optional[float] = None) -> None:
    remaining = _remaining(deadline)
    _command_timeout(driver, min(_COMMAND_TIMEOUT, remaining + 1))
    driver.set_page_load_timeout(min(_NAVIGATION_TIMEOUT, remaining))
    try:
        driver.get(url)
    except TimeoutException:
        # A usable chart may already exist while unrelated resources still
        # load. Let the chart/block detectors decide instead of abandoning it.
        _logger.info("Page loading timed out; checking rendered Trends data")


def _quit_driver(driver: webdriver.Chrome) -> None:
    """Cleanup must not mask the real fetch error or wait another two minutes."""
    try:
        _command_timeout(driver, 5.0)
        driver.quit()
    except _BROWSER_ERRORS as exc:
        warnings.warn(f"Explore browser cleanup failed: {type(exc).__name__}", RuntimeWarning)


def _build_driver(headless: bool) -> webdriver.Chrome:
    """Create a Chrome driver with the anti-bot flags + performance logging.

    The user-agent / window-size flags mirror the working CSV path: Google
    serves a stripped page to detectably-headless Chrome. Performance logging is
    how we read the widget request URLs the page issues.
    """
    options = Options()
    options.page_load_strategy = "eager"
    if headless:
        options.add_argument("--headless=new")
        options.add_argument("--disable-gpu")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--window-size=1920,1080")
        options.add_argument(f"--user-agent={_USER_AGENT}")
    # Stealth: Google's Explore endpoints throttle detectable automation harder.
    # These reduce the webdriver fingerprint and measurably help on a fresh IP.
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--log-level=3")
    options.add_experimental_option("excludeSwitches", ["enable-automation", "enable-logging"])
    options.add_experimental_option("useAutomationExtension", False)
    options.set_capability("goog:loggingPrefs", {"performance": "ALL"})
    try:
        _logger.info("Starting Chrome (first use may download a matching driver)")
        driver = webdriver.Chrome(options=options)
    except _BROWSER_ERRORS as exc:
        raise BrowserError(
            f"Failed to start Chrome browser: {exc}\n\n"
            "The Explore path needs Chrome installed (ChromeDriver is "
            "auto-managed by Selenium). Ensure Chrome is installed and on PATH."
        )
    try:
        _command_timeout(driver, _COMMAND_TIMEOUT)
        driver.set_page_load_timeout(_NAVIGATION_TIMEOUT)
        driver.set_script_timeout(_SCRIPT_TIMEOUT)
    except _BROWSER_ERRORS as exc:
        _quit_driver(driver)
        raise BrowserError("Could not configure Chrome timeouts") from exc
    # Hide navigator.webdriver before any page script runs.
    try:
        driver.execute_cdp_cmd(
            "Page.addScriptToEvaluateOnNewDocument",
            {"source": "Object.defineProperty(navigator,'webdriver'," "{get:()=>undefined});"},
        )
    except _BROWSER_ERRORS:
        pass  # non-fatal — stealth is best-effort
    return driver


def _warm_up(driver: webdriver.Chrome) -> None:
    """Visit the Trends home page once so the session carries Google's cookies.

    Google refuses an ``/trends/explore`` load without its ``NID`` cookie, which
    the home page sets, and on a busy address it also refuses a new one until it
    is about 75 seconds old (``_await_chart`` waits for that). Best-effort:
    a failure here is ignored — the Explore load itself decides.
    """
    try:
        _navigate(driver, _HOME_URL)
    except WebDriverException:
        pass


def _remember_session(
    driver: webdriver.Chrome, cookie_path: str, chart_status: str, jar_refused: bool
) -> None:
    """Cookie-jar bookkeeping once the chart settled (``cookies="disk"`` only).

    A session that rendered the chart is a session Google trusts — keep its
    cookies for next time (Google may have rotated them). A saved jar that was
    refused for longer than any limit of Google's lasts (``jar_refused``) is no
    good: forget it. Any other outcome leaves the jar as it is.
    """
    if chart_status == "ready":
        _save_cookies(driver, cookie_path)
    elif chart_status == "blocked" and jar_refused:
        _forget_cookies(cookie_path)


def _build_explore_url(
    keyword: str, geo: str, timeframe: str, category: int, gprop: str = ""
) -> str:
    """Assemble the Explore URL with proper encoding for spaces in keyword/date.

    ``gprop`` selects the Google property (``""`` = web search; ``"images"``,
    ``"news"``, ``"youtube"``, ``"froogle"``). Verified live 2026-08-11: the
    URL param propagates into every widget request the page mints
    (``requestOptions.property``), so no per-widget handling is needed.
    """
    params = {"q": keyword, "geo": geo, "hl": "en-US", "date": timeframe}
    if category:
        params["cat"] = str(category)
    if gprop:
        params["gprop"] = gprop
    return _BASE_URL + "?" + urllib.parse.urlencode(params)


def _chart_ready(driver: webdriver.Chrome) -> bool:
    """True once the interest-over-time chart has actually drawn (has data)."""
    return len(driver.find_elements(By.CSS_SELECTOR, "[widget-name='TIMESERIES'] svg")) > 0


def _chart_errored(driver: webdriver.Chrome) -> bool:
    """True when Google is showing its soft-throttle 'Oops / try again' state."""
    source = driver.page_source.lower()
    return "something went wrong" in source or "try again in a bit" in source


# Google's refusal replaces the whole Explore page. Observed live 2026-08-16
# after ~9 fresh sessions in ~10 minutes: <title>Error 429 (Too Many
# Requests)!!1</title> + "We're sorry, but you have sent too many requests to us
# recently. Please try again later." The "/sorry/" interstitial ("Our systems
# have detected unusual traffic from your computer network") is Google's other
# block form (known page; not observed in that session). Neither contains the
# soft-throttle phrases, so before 1.5.1 both fell through to "timeout" and were
# reported as a DOM change — after reloading the block page ~10 times.
_BLOCK_PAGE_MARKERS = (
    "error 429 (too many requests)",  # the block page's <title>, verbatim
    "sent too many requests",
    "unusual traffic from your computer network",
)


def _page_blocked(driver: webdriver.Chrome) -> bool:
    """True when Google replaced the Explore page with a refusal (429/sorry)."""
    source = driver.page_source.lower()
    return any(marker in source for marker in _BLOCK_PAGE_MARKERS)


def _await_chart(
    driver: webdriver.Chrome,
    url: str,
    attempts: int,
    per_attempt: float = 8.0,
    deadline: Optional[float] = None,
) -> str:
    """Load the Explore chart, reloading past Google's transient soft-throttle.

    Polls responsively (1s) instead of sleeping in fixed blocks: it returns the
    instant the chart renders, and reloads the instant the 'Oops' state shows —
    so a fast success costs a few seconds, not a minute.

    Returns:
        ``"ready"`` if the interest-over-time chart rendered; ``"blocked"`` if
        Google still replaced the page with its 429 / "unusual traffic" page
        after the last try (each session starts with a new cookie, which a busy
        address must keep for about 75 s before Google answers it, so the same
        session waits and reloads: see ``_http``);
        ``"throttled"`` if Google's soft-throttle ('try again') state was seen
        while waiting; or ``"timeout"`` if none of these happened — which
        usually means the Explore DOM changed rather than a rate-limit (so the
        caller should not tell the user to "wait and retry").
    """
    saw_throttle = False
    for _ in range(attempts):
        waited = 0.0
        while waited < per_attempt:
            _command_timeout(driver, min(_COMMAND_TIMEOUT, _remaining(deadline)))
            if _chart_ready(driver):
                return "ready"
            if _page_blocked(driver):
                if deadline is not None and deadline - time.monotonic() <= per_attempt + 5:
                    return "blocked"
                time.sleep(per_attempt)
                break
            if _chart_errored(driver):
                saw_throttle = True
                break  # don't keep waiting on an errored widget — reload now
            time.sleep(1.0)
            waited += 1.0
        _navigate(driver, url, deadline)
        time.sleep(2.0)
    # one final check after the last reload settles
    if _chart_ready(driver):
        return "ready"
    if _page_blocked(driver):
        return "blocked"
    return "throttled" if saw_throttle else "timeout"


def _dismiss_cookie_banner(driver: webdriver.Chrome) -> None:
    """Click through Google's cookie/consent banner if it is present."""
    for label in ("OK, got it", "Accept all", "I agree", "Got it"):
        try:
            driver.find_element(By.XPATH, f"//button[contains(., '{label}')]").click()
            time.sleep(1.5)
            return
        except WebDriverException:
            continue


def _req_keyword_type(widget_url: str) -> str:
    """The ``req`` param's keywordType: ``"QUERY"`` (related queries) or
    ``"ENTITY"`` (related topics); empty string if unparseable."""
    try:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(widget_url).query)
        req = json.loads(query["req"][0])
    except (KeyError, IndexError, ValueError):
        return ""
    return str(req.get("keywordType", "")) if isinstance(req, dict) else ""


def _collect_widget_urls(driver: webdriver.Chrome) -> Dict[str, str]:
    """Read the widgetdata request URLs the page issued, from the perf log.

    The page issues TWO ``relatedsearches`` requests — related *queries*
    (``keywordType: QUERY``) and related *topics* (``ENTITY``) — verified live
    2026-08-11. The queries slot is pinned to the QUERY-kind request so it can
    never silently pick up topic-shaped data on a page reorder (before 1.5.0
    this relied on request ordering). An ENTITY request is never used as a
    fallback; an unknown kind is (defensive: if Google drops keywordType, the
    pre-1.5.0 behavior is preserved rather than losing related queries).
    """
    wanted = ("multiline", "relatedsearches", "comparedgeo")
    urls: Dict[str, str] = {}
    related_fallback = None
    for entry in driver.get_log("performance"):
        try:
            message = json.loads(entry["message"])["message"]
        except (KeyError, ValueError):
            continue
        if message.get("method") != "Network.requestWillBeSent":
            continue
        url = message.get("params", {}).get("request", {}).get("url", "")
        for key in wanted:
            if f"widgetdata/{key}" not in url:
                continue
            if key == "relatedsearches":
                kind = _req_keyword_type(url)
                if kind == "QUERY":
                    urls[key] = url  # keep the most recent QUERY-kind request
                elif kind != "ENTITY":
                    related_fallback = url
            else:
                urls[key] = url  # keep the most recent successful request
    if "relatedsearches" not in urls and related_fallback is not None:
        urls["relatedsearches"] = related_fallback
    return urls


def _req_comparison_size(widget_url: str) -> int:
    """How many comparison items a widgetdata request covers (0 if unparseable).

    Every widgetdata URL embeds a ``req`` JSON param. Comparison-scoped widgets
    carry ``comparisonItem`` (one entry per compared keyword); single-keyword
    widgets (e.g. per-keyword relatedsearches) carry ``restriction`` instead.
    """
    try:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(widget_url).query)
        req = json.loads(query["req"][0])
    except (KeyError, IndexError, ValueError):
        return 0
    items = req.get("comparisonItem")
    if isinstance(items, list):
        return len(items)
    return 1 if "restriction" in req else 0


def _collect_widget_urls_comparison(driver: webdriver.Chrome, n_keywords: int) -> Dict[str, str]:
    """Read the multiline + *combined* comparedgeo URLs for an N-keyword comparison.

    With N compared keywords the page issues (verified live 2026-07-10): one
    multiline request covering all keywords, one combined comparedgeo carrying
    N comparison items PLUS one comparedgeo per keyword, and one
    relatedsearches per keyword. We want the multiline and the combined
    comparedgeo only — the per-keyword ones are filtered out by their
    ``req`` item count.
    """
    urls: Dict[str, str] = {}
    for entry in driver.get_log("performance"):
        try:
            message = json.loads(entry["message"])["message"]
        except (KeyError, ValueError):
            continue
        if message.get("method") != "Network.requestWillBeSent":
            continue
        url = message.get("params", {}).get("request", {}).get("url", "")
        if "widgetdata/multiline" in url:
            urls["multiline"] = url
        elif "widgetdata/comparedgeo" in url and _req_comparison_size(url) == n_keywords:
            urls["comparedgeo"] = url
    return urls


def _raise_for_chart_status(chart_status: str, context: str) -> None:
    """Translate a non-``ready`` :func:`_await_chart` status into the right error.

    ``blocked`` → RateLimitError (Google's 429 / "unusual traffic" page outlasted
    the tries); ``throttled`` → RateLimitError
    (Google's soft-throttle persisted); ``timeout`` → BrowserError (chart never
    rendered *and* no throttle message — the Explore DOM likely changed, so
    "wait and retry" would be bad advice).
    """
    if chart_status == "ready":
        return
    if chart_status == "blocked":
        raise RateLimitError(
            "Google Trends kept refusing Explore requests from this address "
            "(HTTP 429 'too many requests' / 'unusual traffic' page).\n\n"
            "Google allows about 90 questions a minute per address, and on a busy "
            "address it refuses any cookie younger than about 75 seconds, which "
            "every new browser session has. Solutions:\n"
            "• cookies='disk': reuse one cookie between runs, so it is old enough\n"
            "• Ask again in a minute or two, with the default max_retries\n"
            "• cache='disk' answers identical repeat requests without asking Google\n"
            "• Use the RSS path for fast, frequent real-time checks\n\n" + context
        )
    if chart_status == "throttled":
        raise RateLimitError(
            "Google Trends did not return Explore data (persistent "
            "rate-limit / 'try again in a bit').\n\n"
            "The Explore endpoints throttle aggressively. Solutions:\n"
            "• Wait 1-2 minutes before trying again\n"
            "• Space out requests (this path is not for high-frequency polling)\n"
            "• Use the RSS path for fast, frequent real-time checks\n\n" + context
        )
    raise BrowserError(
        "Google Trends Explore did not render the interest-over-time "
        "chart, and no rate-limit message was shown — the page structure "
        "may have changed.\n\n"
        "This usually means Google updated the Explore UI. Solutions:\n"
        "• Update trendspyg: pip install --upgrade trendspyg\n"
        "• Run with headless=False (CLI: --visible) to see the page\n"
        "• Report it: https://github.com/flack0x/trendspyg/issues\n\n" + context
    )


def _replay_widget(
    driver: webdriver.Chrome, url: str, tries: int = 3, deadline: Optional[float] = None
) -> Optional[Dict[str, Any]]:
    """Replay a widgetdata URL in-page and return the parsed JSON, or None."""
    raw = ""
    for _ in range(tries):
        remaining = _remaining(deadline)
        _command_timeout(driver, min(_COMMAND_TIMEOUT, remaining + 1))
        driver.set_script_timeout(min(_SCRIPT_TIMEOUT, remaining))
        try:
            raw = driver.execute_async_script(_REPLAY_JS, url)
        except TimeoutException:
            raw = ""
        if raw in ("HTTP:429", "HTTP:403"):
            raise RateLimitError("Google rate-limited the Explore data request; stop and back off.")
        if raw and not raw.startswith("ERR:") and "<html" not in raw[:200].lower():
            try:
                parsed = json.loads(_strip_xssi(raw))
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                return parsed
        time.sleep(2)
    return None


#: One extra by-region request: (``resolution``, ``include_low_volume``).
#: An empty resolution keeps the page's own level (countries worldwide, states
#: for the US). Used by :mod:`trendspyg.compat`; the public functions send none.
RegionVariant = Tuple[str, bool]


def _region_variant_key(resolution: str, include_low_volume: bool) -> str:
    """JSON-safe key for a region variant, e.g. ``"DMA|0"`` or ``"|1"``."""
    return f"{resolution}|{int(include_low_volume)}"


def _rewrite_region_request(url: str, resolution: str, include_low_volume: bool) -> str:
    """Return the page's comparedgeo URL asking for another region level or low-volume regions.

    The ``req`` query param is JSON. Changing its ``resolution`` or
    ``includeLowSearchVolumeGeos`` and replaying the URL in the same session is
    answered with the page's own token -- verified live 2026-10-01: US ``DMA``
    returned 210 metro areas, and low-volume regions worldwide returned 229 of
    250 rows with data instead of 56. ``CITY`` for the US was refused, so it is
    not offered.
    """
    parts = urllib.parse.urlsplit(url)
    rewritten = []
    for key, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=True):
        if key == "req":
            req = json.loads(value)
            if resolution:
                req["resolution"] = resolution
            req["includeLowSearchVolumeGeos"] = include_low_volume
            value = json.dumps(req, separators=(",", ":"))
        rewritten.append((key, value))
    query = urllib.parse.urlencode(rewritten, quote_via=urllib.parse.quote, safe="")
    return urllib.parse.urlunsplit(parts._replace(query=query))


def _replay_region_variants(
    driver: webdriver.Chrome,
    url: str,
    variants: Sequence[RegionVariant],
    parse: Callable[[Dict[str, Any]], List[Dict[str, Any]]],
    deadline: Optional[float],
) -> Dict[str, Optional[List[Dict[str, Any]]]]:
    """Replay each region variant of the by-region request; ``None`` marks one not served.

    Runs after the main data is parsed, so a refused or failed variant can
    never cost the caller the interest series it already has.
    """
    out: Dict[str, Optional[List[Dict[str, Any]]]] = {}
    for resolution, include_low_volume in variants:
        key = _region_variant_key(resolution, include_low_volume)
        try:
            variant_url = _rewrite_region_request(url, resolution, include_low_volume)
            data = _replay_widget(driver, variant_url, tries=2, deadline=deadline)
        except (RateLimitError, BrowserError, ValueError, KeyError) + _BROWSER_ERRORS:
            data = None
        out[key] = parse(data) if data else None
    return out


def _fetch_explore(
    keyword: str,
    geo: str,
    timeframe: str,
    category: int,
    headless: bool,
    want_related: bool,
    want_geo: bool,
    max_load_attempts: int = 10,
    per_attempt_wait: float = 8.0,
    gprop: str = "",
    cookie_path: Optional[str] = None,
    region_variants: Sequence[RegionVariant] = (),
) -> Dict[str, Any]:
    """Drive one browser session and return the requested Explore widgets.

    Always returns ``interest_over_time``. Returns ``related_queries`` /
    ``interest_by_region`` only when requested (they need a scroll to load).
    With ``cookie_path`` the session presents the saved cookie jar (a returning
    visitor) and refreshes it on success — see :mod:`._cookies`.
    ``region_variants`` (with ``want_geo``) adds ``region_variants``: the
    by-region rows per :func:`_region_variant_key`, from the same session.

    Raises:
        RateLimitError: if Google keeps serving its 429 / "unusual traffic" page
            page (detected at once, no reload ladder), or the chart never
            renders because the soft-throttle persisted.
        BrowserError: if Chrome cannot start.
        DownloadError: if the chart renders but its data cannot be retrieved.
    """
    url = _build_explore_url(keyword, geo, timeframe, category, gprop)
    driver = _build_driver(headless)
    started = time.monotonic()
    deadline = started + min(90.0, max(40.0, max_load_attempts * per_attempt_wait + 20))
    try:
        _warm_up(driver)
        jar = _load_cookies(cookie_path) if cookie_path else []
        if jar:
            _inject_cookies(driver, jar)
        _navigate(driver, url, deadline)
        time.sleep(3)
        _dismiss_cookie_banner(driver)

        chart_status = _await_chart(
            driver, url, attempts=max_load_attempts, per_attempt=per_attempt_wait, deadline=deadline
        )
        if cookie_path:
            _remember_session(
                driver, cookie_path, chart_status, bool(jar) and time.monotonic() - started >= 60
            )
        _raise_for_chart_status(
            chart_status, f"Keyword: {keyword!r} | Geo: {geo} | Timeframe: {timeframe}"
        )

        # Related/geo widgets lazy-load on scroll into view.
        if want_related or want_geo:
            driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
            time.sleep(4)

        widget_urls = _collect_widget_urls(driver)

        if "multiline" not in widget_urls:
            raise DownloadError(
                "Interest-over-time chart rendered but its data request was not "
                "found. Google may have changed the Explore page structure.\n"
                "Please report at https://github.com/flack0x/trendspyg/issues"
            )

        multiline = _replay_widget(driver, widget_urls["multiline"], deadline=deadline)
        if multiline is None:
            raise DownloadError(
                "Failed to retrieve interest-over-time data after the chart "
                "rendered (the widget request was rate-limited on replay). "
                "Try again in a moment."
            )

        result: Dict[str, Any] = {
            "interest_over_time": _parse_multiline(multiline),
        }

        if want_related and "relatedsearches" in widget_urls:
            related = _replay_widget(driver, widget_urls["relatedsearches"], deadline=deadline)
            result["related_queries"] = (
                _parse_relatedsearches(related) if related else {"top": [], "rising": []}
            )
        elif want_related:
            result["related_queries"] = {"top": [], "rising": []}

        if want_geo and "comparedgeo" in widget_urls:
            geo_data = _replay_widget(driver, widget_urls["comparedgeo"], deadline=deadline)
            result["interest_by_region"] = _parse_comparedgeo(geo_data) if geo_data else []
            if region_variants:
                result["region_variants"] = _replay_region_variants(
                    driver,
                    widget_urls["comparedgeo"],
                    region_variants,
                    _parse_comparedgeo,
                    deadline,
                )
        elif want_geo:
            result["interest_by_region"] = []

        return result
    except _BROWSER_ERRORS as exc:
        raise BrowserError(f"Explore browser request failed ({type(exc).__name__}): {exc}") from exc
    finally:
        _quit_driver(driver)


def _fetch_comparison(
    keywords: List[str],
    geo: str,
    timeframe: str,
    category: int,
    headless: bool,
    want_geo: bool,
    max_load_attempts: int = 10,
    per_attempt_wait: float = 8.0,
    gprop: str = "",
    cookie_path: Optional[str] = None,
    region_variants: Sequence[RegionVariant] = (),
) -> Dict[str, Any]:
    """Drive one browser session for a multi-keyword comparison.

    Always returns ``interest_over_time`` + ``averages``. Returns
    ``interest_by_region`` (the combined per-region comparison) only when
    requested — that widget lazy-loads on scroll. ``region_variants`` works as
    in :func:`_fetch_explore`.

    Raises:
        RateLimitError: if Google keeps serving its 429 / "unusual traffic" page
            page (detected at once, no reload ladder), or the chart never
            renders because the soft-throttle persisted.
        BrowserError: if Chrome cannot start, or the Explore DOM changed.
        DownloadError: if the chart renders but its data cannot be retrieved.
    """
    url = _build_explore_url(",".join(keywords), geo, timeframe, category, gprop)
    driver = _build_driver(headless)
    started = time.monotonic()
    deadline = started + min(90.0, max(40.0, max_load_attempts * per_attempt_wait + 20))
    try:
        _warm_up(driver)
        jar = _load_cookies(cookie_path) if cookie_path else []
        if jar:
            _inject_cookies(driver, jar)
        _navigate(driver, url, deadline)
        time.sleep(3)
        _dismiss_cookie_banner(driver)

        chart_status = _await_chart(
            driver, url, attempts=max_load_attempts, per_attempt=per_attempt_wait, deadline=deadline
        )
        if cookie_path:
            _remember_session(
                driver, cookie_path, chart_status, bool(jar) and time.monotonic() - started >= 60
            )
        _raise_for_chart_status(
            chart_status, f"Keywords: {keywords!r} | Geo: {geo} | Timeframe: {timeframe}"
        )

        # The combined by-region widget lazy-loads on scroll into view.
        if want_geo:
            driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
            time.sleep(4)

        widget_urls = _collect_widget_urls_comparison(driver, len(keywords))

        if "multiline" not in widget_urls:
            raise DownloadError(
                "Interest-over-time chart rendered but its data request was not "
                "found. Google may have changed the Explore page structure.\n"
                "Please report at https://github.com/flack0x/trendspyg/issues"
            )

        multiline = _replay_widget(driver, widget_urls["multiline"], deadline=deadline)
        if multiline is None:
            raise DownloadError(
                "Failed to retrieve interest-over-time data after the chart "
                "rendered (the widget request was rate-limited on replay). "
                "Try again in a moment."
            )

        points, averages = _parse_multiline_comparison(multiline, keywords)
        result: Dict[str, Any] = {
            "interest_over_time": points,
            "averages": averages,
        }

        if want_geo and "comparedgeo" in widget_urls:
            geo_data = _replay_widget(driver, widget_urls["comparedgeo"], deadline=deadline)
            result["interest_by_region"] = (
                _parse_comparedgeo_comparison(geo_data, keywords) if geo_data else []
            )
            if region_variants:
                result["region_variants"] = _replay_region_variants(
                    driver,
                    widget_urls["comparedgeo"],
                    region_variants,
                    lambda data: _parse_comparedgeo_comparison(data, keywords),
                    deadline,
                )
        elif want_geo:
            result["interest_by_region"] = []

        return result
    except _BROWSER_ERRORS as exc:
        raise BrowserError(f"Explore browser request failed ({type(exc).__name__}): {exc}") from exc
    finally:
        _quit_driver(driver)
