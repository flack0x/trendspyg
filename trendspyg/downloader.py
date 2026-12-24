#!/usr/bin/env python3
"""
The full Trending Now list: hundreds of current trends with time, category and
status filters (about 1-4 seconds over plain HTTP; Chrome only as a fallback).

Usage Examples:
    # US trends from the past 24 hours
    python -m trendspyg.downloader

    # Canada, past 4 hours, sports only
    python -m trendspyg.downloader --geo CA --hours 4 --category sports

    # England, past 7 days, sorted by search volume
    python -m trendspyg.downloader --geo GB-ENG --hours 168 --sort volume
"""

import argparse
import csv
import os
import sys
import tempfile
import time
from contextlib import contextmanager
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    Iterator,
    List,
    Literal,
    Optional,
    Set,
    Union,
    cast,
)

from selenium import webdriver

if TYPE_CHECKING:
    import pandas as pd

from datetime import datetime

from selenium.common.exceptions import (
    ElementClickInterceptedException,
    NoSuchElementException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

# Import config and exceptions
from ._trending import CSV_COLUMNS, fetch_trending
from .archive import _store_snapshot_safely
from .config import CATEGORIES
from .exceptions import (
    BrowserError,
    DownloadError,
    InvalidParameterError,
    ParseError,
    RateLimitError,
)
from .normalize import _parse_csv_datetime, normalize_csv
from .regions import validate_geo
from .utils import _parse_traffic_to_min

# Type aliases
OutputFormat = Literal["csv", "json", "parquet", "dataframe", "dict"]
SortOption = Literal["relevance", "title", "volume", "recency"]
CsvResult = Union[str, "pd.DataFrame", List[Dict[str, Any]], Dict[str, Any], None]


def _log(message: str) -> None:
    """Write a progress/diagnostic line to stderr.

    Progress messages must never touch stdout: stdout is reserved for the
    requested data payload so that piping (e.g.
    ``trendspyg csv --output csv --quiet | ...``) stays clean.
    """
    print(message, file=sys.stderr)


_CATEGORY_LABELS = {
    "autos": "Autos and Vehicles",
    "beauty": "Beauty and Fashion",
    "business": "Business and Finance",
    "climate": "Climate",
    "entertainment": "Entertainment",
    "food": "Food and Drink",
    "games": "Games",
    "health": "Health",
    "hobbies": "Hobbies and Leisure",
    "jobs": "Jobs and Education",
    "law": "Law and Government",
    "other": "Other",
    "pets": "Pets and Animals",
    "politics": "Politics",
    "science": "Science",
    "shopping": "Shopping",
    "sports": "Sports",
    "technology": "Technology",
    "travel": "Travel and Transportation",
}


def _verify_category(driver: webdriver.Chrome, category: str, timeout: int) -> None:
    """Apply the UI filter if needed; reject an ignored selection before export."""
    if category == "all":
        return
    expected = _CATEGORY_LABELS[category] + ", select category"
    try:
        selector = (By.CSS_SELECTOR, "button[aria-label$='select category']")
        button = WebDriverWait(driver, timeout).until(EC.presence_of_element_located(selector))
        if button.get_attribute("aria-label") != expected:
            # Some sessions ignore a category supplied in the URL. Use the
            # actual menu and verify its resolved label, not merely the URL.
            driver.execute_script("arguments[0].click();", button)
            item = WebDriverWait(driver, timeout).until(
                EC.presence_of_element_located(
                    (
                        By.CSS_SELECTOR,
                        f"li[role='menuitemradio'][data-value='{CATEGORIES[category]}']",
                    )
                )
            )
            driver.execute_script("arguments[0].click();", item)
        WebDriverWait(driver, timeout).until(
            lambda d: d.find_element(*selector).get_attribute("aria-label") == expected
        )
    except WebDriverException as exc:
        raise BrowserError(
            f"Google did not apply category '{category}'; refusing to export unfiltered trends. "
            "The category selector may have changed."
        ) from exc


def _verify_active_only(driver: webdriver.Chrome, timeout: int) -> None:
    """Enable the status filter and verify it before allowing an export."""
    selector = (
        By.CSS_SELECTOR,
        "button[role='switch'][aria-label='Show active trends only']",
    )
    try:
        button = WebDriverWait(driver, timeout).until(
            EC.element_to_be_clickable(
                (By.CSS_SELECTOR, "button[aria-label*='select trend status']")
            )
        )
        button.click()
        toggle = WebDriverWait(driver, timeout).until(EC.element_to_be_clickable(selector))
        # A retry may retain the selected state: never toggle an enabled filter off.
        if toggle.get_attribute("aria-checked") != "true":
            driver.execute_script("arguments[0].click();", toggle)
        WebDriverWait(driver, timeout).until(
            lambda d: d.find_element(*selector).get_attribute("aria-checked") == "true"
        )
        driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
    except WebDriverException as exc:
        raise BrowserError(
            "Google did not apply 'Active trends only'; refusing to export unfiltered trends. "
            "The status selector may have changed."
        ) from exc


# Time period options (in hours)
TIME_PERIODS: Dict[str, int] = {"4h": 4, "24h": 24, "48h": 48, "7d": 168}  # 7 days = 168 hours

# Sort options
SORT_OPTIONS: List[str] = ["relevance", "title", "volume", "recency"]


def _download_with_retry(download_func: Callable[[], Any], max_retries: int = 3) -> Any:
    """Wrapper to retry download with exponential backoff.

    Args:
        download_func: Function to call for download
        max_retries: Maximum number of retry attempts

    Returns:
        Result of download_func

    Raises:
        Last exception if all retries fail
    """
    for attempt in range(max_retries):
        try:
            return download_func()
        except (BrowserError, DownloadError, TimeoutException) as e:
            if attempt < max_retries - 1:
                wait_time = 2**attempt  # Exponential backoff: 1s, 2s, 4s
                _log(f"[WARN] Attempt {attempt + 1} failed: {type(e).__name__}")
                _log(f"[INFO] Retrying in {wait_time}s... ({attempt + 2}/{max_retries})")
                time.sleep(wait_time)
            else:
                # Last attempt failed, re-raise
                _log(f"[ERROR] All {max_retries} attempts failed")
                raise


def validate_hours(hours: int) -> int:
    """Validate hours parameter against available time periods.

    Args:
        hours: Time period in hours

    Raises:
        InvalidParameterError: If hours value is invalid

    Returns:
        Validated hours value
    """
    valid_hours = [4, 24, 48, 168]

    if hours in valid_hours:
        return hours

    raise InvalidParameterError(
        f"Invalid hours value '{hours}'. Must be one of: {valid_hours}\n"
        f"  4   = Past 4 hours\n"
        f"  24  = Past 24 hours (1 day)\n"
        f"  48  = Past 48 hours (2 days)\n"
        f"  168 = Past 168 hours (7 days)"
    )


def validate_category(category: str) -> str:
    """Validate category parameter against available categories.

    Args:
        category: Category name

    Raises:
        InvalidParameterError: If category is invalid

    Returns:
        Validated category (lowercased)
    """
    if not isinstance(category, str):
        raise InvalidParameterError(
            f"category must be a string such as 'sports' (got {category!r})."
        )
    category = category.lower()

    if category in CATEGORIES:
        return category

    # Try to find similar matches
    similar = [
        cat for cat in CATEGORIES.keys() if cat.startswith(category[:3]) if len(category) >= 3
    ][:5]

    error_msg = f"Invalid category '{category}'."
    if similar:
        error_msg += f" Did you mean one of: {', '.join(similar)}?"
    error_msg += f"\n\nAvailable categories: {', '.join(sorted(CATEGORIES.keys()))}"

    raise InvalidParameterError(error_msg)


def _convert_csv_to_format(
    csv_path: str, output_format: OutputFormat, download_dir: str
) -> Union[str, "pd.DataFrame", List[Dict[str, Any]]]:
    """Convert downloaded CSV to requested output format.

    Args:
        csv_path: Path to the downloaded CSV file
        output_format: Desired output format
        download_dir: Directory for output files

    Returns:
        Path to converted file or DataFrame object

    Raises:
        ImportError: If required library is not installed
        DownloadError: If conversion fails
    """
    if output_format == "csv":
        return csv_path
    if output_format == "dict":
        return _joined(_read_export(csv_path))

    # Import pandas for the remaining formats
    try:
        import pandas as pd
    except ImportError:
        raise ImportError(
            f"pandas is required for '{output_format}' format.\n"
            "Install with: pip install trendspyg[analysis]"
        )

    # Read CSV
    try:
        # Only an empty cell is missing: "null" and "NA" are real search terms.
        df = pd.read_csv(csv_path, keep_default_na=False, na_values=[""])
    except Exception as e:
        raise DownloadError(f"Failed to read CSV file: {e}")

    # Return DataFrame directly if requested
    if output_format == "dataframe":
        return df

    # Convert to other formats
    base_path = csv_path.rsplit(".", 1)[0]  # Remove .csv extension

    if output_format == "json":
        json_path = base_path + ".json"
        try:
            df.to_json(json_path, orient="records", indent=2)
            # Remove original CSV
            os.remove(csv_path)
            _log(f"[OK] Converted to JSON: {os.path.basename(json_path)}")
            return json_path
        except Exception as e:
            raise DownloadError(f"Failed to convert to JSON: {e}")

    elif output_format == "parquet":
        parquet_path = base_path + ".parquet"
        try:
            df.to_parquet(parquet_path, index=False)
            # Remove original CSV
            os.remove(csv_path)
            _log(f"[OK] Converted to Parquet: {os.path.basename(parquet_path)}")
            return parquet_path
        except ImportError:
            raise ImportError(
                "pyarrow is required for parquet format.\n" "Install with: pip install pyarrow"
            )
        except Exception as e:
            raise DownloadError(f"Failed to convert to Parquet: {e}")

    # Should never reach here due to Literal type
    raise InvalidParameterError(f"Unsupported output format: {output_format}")


def _read_export(csv_path: str) -> List[Dict[str, Any]]:
    """Rows of a CSV export: empty cells are ``None``, Google's relative links are made whole."""
    try:
        with open(csv_path, encoding="utf-8-sig", newline="") as handle:
            rows = [
                {name: value or None for name, value in row.items() if name is not None}
                for row in csv.DictReader(handle, strict=True)
            ]
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        raise DownloadError(f"Failed to read CSV file: {e}")
    for row in rows:
        link = row.get("Explore link")
        if link and link.startswith("./"):
            row["Explore link"] = "https://trends.google.com/trends/" + link[2:]
    return rows


def _joined(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Rows as Google's export holds them: related searches in one comma-joined cell."""
    return [
        (
            {**row, "Trend breakdown": ",".join(row["Trend breakdown"])}
            if isinstance(row.get("Trend breakdown"), list)
            else row
        )
        for row in rows
    ]


def _write_export(path: str, rows: List[Dict[str, Any]]) -> None:
    """Write rows with Google's column names and order (any extra columns follow)."""
    extra = [name for row in rows[:1] for name in row if name not in CSV_COLUMNS]
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, [*CSV_COLUMNS, *extra], lineterminator="\n")
        writer.writeheader()
        writer.writerows(_joined(rows))


def _sort_rows(rows: List[Dict[str, Any]], sort_by: str) -> List[Dict[str, Any]]:
    """Google's own order for ``relevance``; the others sort by the column they name."""
    if sort_by == "title":
        return sorted(rows, key=lambda row: (row.get("Trends") or "").casefold())
    if sort_by == "volume":
        return sorted(rows, key=lambda row: -_parse_traffic_to_min(row.get("Search volume")))
    if sort_by == "recency":

        def started(row: Dict[str, Any]) -> float:
            iso = _parse_csv_datetime(row.get("Started"))
            return datetime.fromisoformat(iso).timestamp() if iso else 0.0

        return sorted(rows, key=started, reverse=True)
    return rows


@contextmanager
def _output_folder(download_dir: Optional[str], keep_file: bool) -> Iterator[str]:
    """The folder results are written to; a temporary one when no file is wanted."""
    if not keep_file:
        with tempfile.TemporaryDirectory(prefix="trendspyg_") as folder:
            yield folder
        return
    # Default to a 'downloads' folder in the current working directory
    folder = os.path.abspath(download_dir or os.path.join(os.getcwd(), "downloads"))
    os.makedirs(folder, exist_ok=True)
    yield folder


def _new_export_path(folder: str, geo: str, hours: int, category: str) -> str:
    """A file name describing the request, never one that already exists."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = os.path.join(folder, f"trends_{geo}_{hours}h_{category}_{stamp}")
    path, number = base + ".csv", 1
    while os.path.exists(path):
        number += 1
        path = f"{base}-{number}.csv"
    return path


def _export_with_chrome(
    geo: str,
    hours: int,
    category: str,
    active_only: bool,
    headless: bool,
    download_dir: str,
    timeout: int,
    max_retries: int,
) -> str:
    """Export the list with the page's own Download CSV button; returns the file's path."""
    # Get existing files
    existing_files = set(f for f in os.listdir(download_dir) if f.endswith(".csv"))

    # Setup Chrome options
    chrome_options = Options()
    chrome_options.page_load_strategy = "eager"
    prefs = {
        "download.default_directory": download_dir,
        "download.prompt_for_download": False,
        "download.directory_upgrade": True,
        "safebrowsing.enabled": True,
    }
    chrome_options.add_experimental_option("prefs", prefs)

    if headless:
        chrome_options.add_argument("--headless=new")
        chrome_options.add_argument("--disable-gpu")
        chrome_options.add_argument("--no-sandbox")
        chrome_options.add_argument("--disable-dev-shm-usage")
        # Anti-detection: Google Trends serves a stripped-down page to detectably-
        # headless browsers (no Export button). A realistic window size and UA
        # make the headless Chrome look the same as a normal one for DOM purposes.
        chrome_options.add_argument("--window-size=1920,1080")
        chrome_options.add_argument(
            "--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        )

    # Anti-detection kit (shared with the Explore path): reduce the webdriver
    # fingerprint so Google serves the full page instead of a stripped one.
    chrome_options.add_argument("--disable-blink-features=AutomationControlled")
    chrome_options.add_argument("--log-level=3")
    chrome_options.add_experimental_option(
        "excludeSwitches", ["enable-automation", "enable-logging"]
    )
    chrome_options.add_experimental_option("useAutomationExtension", False)

    _log("[INFO] Opening Google Trends...")
    _log(f"       Location: {geo}")
    _log(f"       Time: Past {hours} hours")
    _log(f"       Category: {category}")
    _log(f"       Active only: {active_only}")

    # Initialize browser. Browser-start failures are NOT transient (missing
    # Chrome, driver mismatch), so this is intentionally outside the retry.
    try:
        driver = webdriver.Chrome(options=chrome_options)
    except WebDriverException as e:
        raise BrowserError(
            f"Failed to start Chrome browser: {e}\n\n"
            "Please ensure:\n"
            "1. Chrome browser is installed\n"
            "2. ChromeDriver is compatible with your Chrome version\n"
            "3. You have proper permissions\n\n"
            "ChromeDriver is auto-downloaded by Selenium, but you need Chrome browser installed."
        )

    # Stealth: hide navigator.webdriver before any page script runs (best-effort).
    try:
        driver.execute_cdp_cmd(
            "Page.addScriptToEvaluateOnNewDocument",
            {"source": "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"},
        )
    except WebDriverException:
        pass

    def _scrape() -> str:
        """One navigate -> export -> download attempt on the shared driver.

        Returns the path to the freshly downloaded CSV. Transient failures raise
        BrowserError/DownloadError so the retry wrapper can re-attempt (it
        re-navigates the same driver, clearing a soft-throttle/overlay).
        """
        try:
            # Build URL. hl=en-US pins the UI language so the English 'Export'
            # text selectors don't break on an IP-inferred non-Latin locale.
            url = f"https://trends.google.com/trending?geo={geo}&hl=en-US"

            # Add time period if not default (24 hours)
            if hours != 24:
                url += f"&hours={hours}"

            # Add category if not 'all'
            cat_code = CATEGORIES.get(category.lower(), "")
            if cat_code:
                url += f"&category={cat_code}"

            _log(f"[INFO] Navigating to: {url}")
            # Cap the worst-case page-load hang (else Chrome waits ~300s default).
            driver.set_page_load_timeout(timeout)
            driver.get(url)

            # Wait for page to load by checking for Export button
            WebDriverWait(driver, timeout).until(
                EC.presence_of_element_located((By.XPATH, "//button[contains(., 'Export')]"))
            )

            _verify_category(driver, category, timeout)

            if active_only:
                _log("[INFO] Enabling 'Active trends only' filter...")
                _verify_active_only(driver, timeout)

            # Click Export button
            _log("[INFO] Downloading CSV...")
            export_button = WebDriverWait(driver, timeout).until(
                EC.element_to_be_clickable((By.XPATH, "//button[contains(., 'Export')]"))
            )
            export_button.click()
            time.sleep(1)

            # Click Download CSV
            download_csv = WebDriverWait(driver, 5).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, 'li[data-action="csv"]'))
            )
            driver.execute_script("arguments[0].click();", download_csv)

            # Wait for download with dynamic file checking
            _log("[INFO] Waiting for file download...")
            max_wait_time = float(timeout)
            check_interval = 0.5  # Check every 0.5 seconds
            elapsed_time = 0.0  # Use float to match check_interval type
            new_files: Set[str] = set()

            while elapsed_time < max_wait_time:
                time.sleep(check_interval)
                elapsed_time += check_interval

                # Check for new files
                current_files = set(f for f in os.listdir(download_dir) if f.endswith(".csv"))
                new_files = current_files - existing_files

                if new_files:
                    _log(f"[INFO] File detected after {elapsed_time:.1f}s")
                    break

            # Final check if loop ended without finding file
            if not new_files:
                current_files = set(f for f in os.listdir(download_dir) if f.endswith(".csv"))
                new_files = current_files - existing_files

            if new_files:
                # Pick the newest downloaded CSV rather than an arbitrary set order.
                downloaded_file = max(
                    new_files, key=lambda f: os.path.getmtime(os.path.join(download_dir, f))
                )
                full_path = os.path.join(download_dir, downloaded_file)

                new_path = _new_export_path(download_dir, geo, hours, category)
                os.rename(full_path, new_path)
                return new_path

            raise DownloadError(
                "No new file detected after download attempt.\n\n"
                "Possible causes:\n"
                "- Download may have failed silently\n"
                "- File may have been downloaded to a different location\n"
                "- Network timeout during download\n\n"
                f"Expected download directory: {download_dir}"
            )

        except TimeoutException as e:
            raise BrowserError(
                f"Page load timeout: {e}\n\n"
                "Possible causes:\n"
                "- Slow internet connection\n"
                "- Google Trends website is down or slow\n"
                "- Bot-detection served a stripped page (no Export control)\n\n"
                "Try again, or run with headless=False / --visible to see the page. "
                "If it persists, Google may have changed the UI — please file an issue."
            )

        except NoSuchElementException as e:
            raise BrowserError(
                f"Could not find UI element: {e}\n\n"
                "Possible causes:\n"
                "- Google Trends changed their website design\n"
                "- Page did not load correctly\n\n"
                "Solutions:\n"
                "- Update trendspyg: pip install --upgrade trendspyg\n"
                "- Check GitHub issues: https://github.com/flack0x/trendspyg/issues\n"
                "- Report this issue if it persists"
            )

        except ElementClickInterceptedException as e:
            raise BrowserError(
                f"Could not click UI element: {e}\n\n"
                "An element is blocking the click. This may be temporary.\n"
                "Try running again - this often resolves automatically."
            )

        except (InvalidParameterError, BrowserError, DownloadError):
            # Re-raise our custom exceptions without wrapping
            raise

        except Exception as e:
            # Catch any other unexpected errors
            raise BrowserError(
                f"Unexpected error during download: {type(e).__name__}: {e}\n\n"
                "This is an unexpected error. Please report it at:\n"
                "https://github.com/flack0x/trendspyg/issues"
            )

    # Retry only the scrape (transient throttle/overlay), then quit once.
    try:
        return cast(str, _download_with_retry(_scrape, max_retries=max_retries))
    finally:
        driver.quit()


def download_google_trends_csv(
    geo: str = "US",
    hours: int = 24,
    category: str = "all",
    active_only: bool = False,
    sort_by: str = "relevance",
    headless: bool = True,
    download_dir: Optional[str] = None,
    output_format: OutputFormat = "csv",
    normalize: bool = False,
    timeout: int = 10,
    max_retries: int = 3,
    archive: bool = False,
    db_path: Optional[str] = None,
    engine: str = "auto",
) -> CsvResult:
    """
    Download the full Trending Now list, with filters and several output formats.

    Since 2.0.0 this reads the list Google puts in the page itself, with one
    plain HTTP request (about 1-4 seconds) and no browser. Chrome starts only
    if that request fails. Both ways return the same rows.

    Args:
        geo: One of Google's 125 Trending Now countries ("US", "GB") or 1,013
            sub-regions ("US-CA", "GB-ENG"); see trendspyg.regions.region_names()
        hours: Time period in hours (4, 24, 48, 168). Google offers no others:
            asked for any other number, it answers with 24 hours.
        category: Category filter (all, sports, entertainment, etc.)
        active_only: Only trends that have not ended
        sort_by: relevance (Google's own order), title (A-Z), volume (highest
            first) or recency (latest start first). Applied to the returned
            rows since 2.0.0; before, it had no effect.
        headless: Run Chrome headless (Chrome only)
        download_dir: Directory to save the file in (default: ./downloads).
            The in-memory results (dataframe, dict, normalize) leave a CSV
            file behind only if you pass this.
        output_format: csv, json or parquet (returns the file's path),
            dataframe or dict (returns the data)
        normalize: If True, return a unified agent-friendly NormalizedEnvelope
            dict (output_format is ignored). See trendspyg.types.NormalizedEnvelope.
        timeout: Seconds to wait for Google (for Chrome: for the page, the
            Export control and the file, each)
        max_retries: Attempts for a transient failure. Failures to start Chrome
            are not retried. 1 disables retries.
        archive: Also record this fetch (as a normalized snapshot) in the local
            archive DB. A failed archive write warns instead of raising.
        db_path: Archive file (default: TRENDSPYG_DB env var, else the
            platform data directory)
        engine: "auto" (default: plain HTTP, Chrome if that fails), "http"
            (never starts Chrome) or "browser" (always Chrome, as before 2.0.0)

    Returns:
        Path to the file (csv/json/parquet), a DataFrame (dataframe), a list of
        row dicts (dict; missing values are None), or the envelope (normalize)

    Raises:
        InvalidParameterError: If any parameters are invalid
        RateLimitError: If Google refuses the request (engine="http")
        BrowserError: If browser automation fails
        DownloadError: If the download fails
        ParseError: If Google's page no longer holds a readable list (engine="http")
    """
    # Validate everything before the first request
    geo = validate_geo(geo)
    hours = validate_hours(hours)
    category = validate_category(category)
    if not normalize and output_format not in ("csv", "json", "parquet", "dataframe", "dict"):
        raise InvalidParameterError(f"Unsupported output format: {output_format}")
    sort_by = str(sort_by).lower()
    if sort_by not in SORT_OPTIONS:
        raise InvalidParameterError(
            f"Invalid sort_by: {sort_by!r}. Must be one of: {', '.join(SORT_OPTIONS)}"
        )
    if engine not in ("auto", "http", "browser"):
        raise InvalidParameterError(
            f"Invalid engine: {engine!r}. Use 'auto' (plain HTTP, Chrome if that fails), "
            "'http' (never starts Chrome) or 'browser' (always Chrome)."
        )
    max_retries = max(1, max_retries)

    rows: Optional[List[Dict[str, Any]]] = None
    if engine != "browser":

        def fetch() -> List[Dict[str, Any]]:
            category_id = int(CATEGORIES[category]) if CATEGORIES[category] else None
            return fetch_trending(geo, hours, category_id, active_only, timeout)

        try:
            # "auto" has Chrome to fall back on, so it does not wait out retries here.
            rows = _download_with_retry(fetch, max_retries) if engine == "http" else fetch()
        except (RateLimitError, DownloadError, ParseError) as exc:
            if engine == "http":
                raise
            _log(f"[INFO] Plain request failed ({exc}); using Chrome.")

    in_memory = normalize or output_format in ("dataframe", "dict")
    with _output_folder(download_dir, not in_memory or download_dir is not None) as folder:
        if rows is None:
            path = _export_with_chrome(
                geo, hours, category, active_only, headless, folder, timeout, max_retries
            )
            rows = _read_export(path)
        else:
            path = _new_export_path(folder, geo, hours, category)
        rows = _sort_rows(rows, sort_by)
        _write_export(path, rows)

        if normalize or archive:
            envelope = normalize_csv(
                rows,
                geo,
                request={
                    "hours": hours,
                    "category": category,
                    "active_only": active_only,
                    "sort_by": sort_by,
                },
            )
            if archive:
                _store_snapshot_safely(envelope, db_path=db_path)
            if normalize:
                _log(f"[OK] Normalized {len(rows)} trends")
                return envelope

        result = _convert_csv_to_format(path, output_format, folder)
    _log(f"[OK] {len(rows)} trends" + (f": {result}" if isinstance(result, str) else ""))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download Google Trends data with custom filters",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Default (US, past 24 hours, all categories)
  %(prog)s

  # Canada, past 4 hours
  %(prog)s --geo CA --hours 4

  # United Kingdom, past 7 days, Sports only, sorted by volume
  %(prog)s --geo GB --hours 168 --category sports --sort volume

  # India, active trends only
  %(prog)s --geo IN --active-only

  # Japan, Entertainment category, sorted by recency
  %(prog)s --geo JP --category entertainment --sort recency

Available countries (geo codes):
  US, CA, GB, AU, IN, JP, DE, FR, BR, MX, ES, IT, RU, KR, and many more

Available categories:
  all, sports, entertainment, business, politics, technology, health,
  science, games, shopping, food, travel, beauty, hobbies, climate, etc.
        """,
    )

    parser.add_argument(
        "--geo", type=str, default="US", help="Region code (US, CA, GB, GB-ENG, etc.). Default: US"
    )

    parser.add_argument(
        "--hours",
        type=int,
        choices=[4, 24, 48, 168],
        default=24,
        help="Time period: 4 (4h), 24 (24h), 48 (48h), 168 (7d). Default: 24",
    )

    parser.add_argument(
        "--category",
        type=str,
        choices=list(CATEGORIES.keys()),
        default="all",
        help="Category filter. Default: all",
    )

    parser.add_argument("--active-only", action="store_true", help="Show only active trends")

    parser.add_argument(
        "--sort",
        type=str,
        choices=SORT_OPTIONS,
        default="relevance",
        help="Sort by: relevance, title, volume, recency. Default: relevance",
    )

    parser.add_argument(
        "--visible", action="store_true", help="Run browser in visible mode (not headless)"
    )

    parser.add_argument("--output-dir", type=str, help="Output directory for downloaded file")

    args = parser.parse_args()

    print("=" * 70)
    print("Google Trends Configurable Downloader")
    print("=" * 70)

    filepath = download_google_trends_csv(
        geo=args.geo.upper(),
        hours=args.hours,
        category=args.category,
        active_only=args.active_only,
        sort_by=args.sort,
        headless=not args.visible,
        download_dir=args.output_dir,
    )

    print("=" * 70)

    if isinstance(filepath, str):
        size = os.path.getsize(filepath)
        print(f"File size: {size:,} bytes")
        print("\nDone!")
        exit(0)
    else:
        print("\nFailed to download")
        exit(1)


if __name__ == "__main__":
    main()
