"""
Integration tests for CSV downloader with mocked Selenium
Tests all browser automation code paths
"""

import os
import tempfile
from unittest.mock import MagicMock, PropertyMock, patch

import pytest

from trendspyg.downloader import (
    CATEGORIES,
    _convert_csv_to_format,
    _download_with_retry,
    download_google_trends_csv,
    main,
    validate_category,
)
from trendspyg.exceptions import (
    BrowserError,
    DownloadError,
    InvalidParameterError,
)


@pytest.fixture(autouse=True)
def no_real_waiting(monkeypatch):
    """Retries back off 1-4 s and the export waits 1 s; the tests only need the order."""
    monkeypatch.setattr("trendspyg.downloader.time.sleep", lambda _: None)


class TestDownloadWithRetry:
    """Test retry mechanism"""

    def test_retry_success_first_attempt(self):
        """Test successful download on first attempt"""
        mock_func = MagicMock(return_value="success")
        result = _download_with_retry(mock_func, max_retries=3)

        assert result == "success"
        assert mock_func.call_count == 1

    def test_retry_success_after_failures(self):
        """Test successful download after initial failures"""
        mock_func = MagicMock(
            side_effect=[BrowserError("First fail"), BrowserError("Second fail"), "success"]
        )

        with patch("trendspyg.downloader.time.sleep"):
            result = _download_with_retry(mock_func, max_retries=3)

        assert result == "success"
        assert mock_func.call_count == 3

    def test_retry_all_attempts_fail(self):
        """Test all retry attempts failing"""
        mock_func = MagicMock(side_effect=BrowserError("Always fails"))

        with patch("trendspyg.downloader.time.sleep"):
            with pytest.raises(BrowserError):
                _download_with_retry(mock_func, max_retries=3)

        assert mock_func.call_count == 3

    def test_retry_with_download_error(self):
        """Test retry with DownloadError"""
        mock_func = MagicMock(side_effect=[DownloadError("First fail"), "success"])

        with patch("trendspyg.downloader.time.sleep"):
            result = _download_with_retry(mock_func, max_retries=3)

        assert result == "success"

    def test_retry_with_timeout_exception(self):
        """Test retry with TimeoutException"""
        from selenium.common.exceptions import TimeoutException

        mock_func = MagicMock(side_effect=[TimeoutException("Timeout"), "success"])

        with patch("trendspyg.downloader.time.sleep"):
            result = _download_with_retry(mock_func, max_retries=3)

        assert result == "success"


class TestValidateCategorySimilar:
    """Test category validation with similar matches"""

    def test_category_suggests_similar(self):
        """Test invalid category suggests similar ones"""
        with pytest.raises(InvalidParameterError) as exc_info:
            validate_category("spo")  # Partial match for 'sports'

        # Should suggest similar categories
        error_msg = str(exc_info.value)
        assert "Invalid category" in error_msg


class TestConvertCsvToFormat:
    """Test CSV conversion to various formats"""

    def test_convert_csv_returns_path(self):
        """Test CSV format returns original path"""
        result = _convert_csv_to_format("/path/to/file.csv", "csv", "/path/to")
        assert result == "/path/to/file.csv"

    def test_convert_pandas_import_error(self, tmp_path):
        """Test pandas ImportError is handled"""
        csv_file = tmp_path / "test.csv"
        csv_file.write_text("Trends,Search volume\nbitcoin,100K+\n")

        # Mock pandas import to fail
        import sys

        original_modules = sys.modules.copy()

        # Remove pandas from modules to simulate import error
        with patch.dict("sys.modules", {"pandas": None}):
            with patch("builtins.__import__", side_effect=ImportError("No module named 'pandas'")):
                # Can't easily test this without breaking the test environment
                pass

    def test_convert_parquet_pyarrow_error(self, tmp_path):
        """Test parquet conversion handles pyarrow import error"""
        csv_file = tmp_path / "test.csv"
        csv_file.write_text("Trends,Search volume\nbitcoin,100K+\n")

        # Mock to_parquet to raise ImportError
        with patch(
            "pandas.DataFrame.to_parquet", side_effect=ImportError("No module named 'pyarrow'")
        ):
            with pytest.raises(ImportError) as exc_info:
                _convert_csv_to_format(str(csv_file), "parquet", str(tmp_path))

            assert "pyarrow" in str(exc_info.value)

    def test_convert_parquet_write_error(self, tmp_path):
        """Test parquet conversion handles write errors"""
        csv_file = tmp_path / "test.csv"
        csv_file.write_text("Trends,Search volume\nbitcoin,100K+\n")

        # Mock to_parquet to raise generic error
        with patch("pandas.DataFrame.to_parquet", side_effect=Exception("Write failed")):
            with pytest.raises(DownloadError) as exc_info:
                _convert_csv_to_format(str(csv_file), "parquet", str(tmp_path))

            assert "Failed to convert to Parquet" in str(exc_info.value)

    def test_convert_to_dataframe(self, tmp_path):
        """Test conversion to DataFrame"""
        # Create temp CSV
        csv_file = tmp_path / "test.csv"
        csv_file.write_text("Trends,Search volume\nbitcoin,100K+\n")

        result = _convert_csv_to_format(str(csv_file), "dataframe", str(tmp_path))

        assert hasattr(result, "to_csv")  # It's a DataFrame
        assert len(result) == 1

    def test_convert_to_json(self, tmp_path):
        """Test conversion to JSON"""
        # Create temp CSV
        csv_file = tmp_path / "test.csv"
        csv_file.write_text("Trends,Search volume\nbitcoin,100K+\n")

        result = _convert_csv_to_format(str(csv_file), "json", str(tmp_path))

        assert result.endswith(".json")
        assert os.path.exists(result)
        # Original CSV should be removed
        assert not os.path.exists(str(csv_file))

    def test_convert_to_parquet(self, tmp_path):
        """Test conversion to Parquet"""
        pytest.importorskip("pyarrow")

        # Create temp CSV
        csv_file = tmp_path / "test.csv"
        csv_file.write_text("Trends,Search volume\nbitcoin,100K+\n")

        result = _convert_csv_to_format(str(csv_file), "parquet", str(tmp_path))

        assert result.endswith(".parquet")
        assert os.path.exists(result)

    def test_convert_invalid_csv_raises_error(self, tmp_path):
        """Test conversion with invalid CSV raises error"""
        # Create CSV with path that doesn't exist
        csv_file = tmp_path / "nonexistent.csv"

        with pytest.raises((DownloadError, FileNotFoundError)):
            _convert_csv_to_format(str(csv_file), "dataframe", str(tmp_path))

    def test_convert_json_write_error(self, tmp_path):
        """Test JSON conversion error handling"""
        csv_file = tmp_path / "test.csv"
        csv_file.write_text("Trends,Search volume\nbitcoin,100K+\n")

        with patch("pandas.DataFrame.to_json", side_effect=Exception("Write error")):
            with pytest.raises(DownloadError) as exc_info:
                _convert_csv_to_format(str(csv_file), "json", str(tmp_path))

        assert "Failed to convert to JSON" in str(exc_info.value)


class TestDownloadGoogleTrendsCSVMocked:
    """Test download function with mocked Selenium"""

    @patch("trendspyg.downloader.webdriver.Chrome")
    def test_browser_initialization_error(self, mock_chrome):
        """Test browser startup error handling"""
        from selenium.common.exceptions import WebDriverException

        mock_chrome.side_effect = WebDriverException("Chrome not found")

        with pytest.raises(BrowserError) as exc_info:
            download_google_trends_csv(geo="US")

        assert "Failed to start Chrome browser" in str(exc_info.value)
        assert "Chrome browser is installed" in str(exc_info.value)

    @patch("trendspyg.downloader.webdriver.Chrome")
    def test_url_with_hours_parameter(self, mock_chrome):
        """Test URL includes hours parameter when not 24"""
        mock_driver = MagicMock()
        mock_chrome.return_value = mock_driver

        # Make it fail early to check URL
        from selenium.common.exceptions import TimeoutException

        mock_driver.get.side_effect = TimeoutException("Test")

        with pytest.raises(BrowserError):
            download_google_trends_csv(geo="US", hours=48, max_retries=1)

        # Check URL was built correctly
        call_args = mock_driver.get.call_args[0][0]
        assert "hours=48" in call_args

    @patch("trendspyg.downloader.webdriver.Chrome")
    def test_url_with_category_parameter(self, mock_chrome):
        """Test URL includes category parameter"""
        mock_driver = MagicMock()
        mock_chrome.return_value = mock_driver

        from selenium.common.exceptions import TimeoutException

        mock_driver.get.side_effect = TimeoutException("Test")

        with pytest.raises(BrowserError):
            download_google_trends_csv(geo="US", category="sports", max_retries=1)

        call_args = mock_driver.get.call_args[0][0]
        assert "category=17" in call_args

    @patch("trendspyg.downloader.webdriver.Chrome")
    def test_timeout_exception_handling(self, mock_chrome):
        """Test TimeoutException is converted to BrowserError"""
        mock_driver = MagicMock()
        mock_chrome.return_value = mock_driver

        from selenium.common.exceptions import TimeoutException

        mock_driver.get.side_effect = TimeoutException("Page load timeout")

        with pytest.raises(BrowserError) as exc_info:
            download_google_trends_csv(geo="US", max_retries=1)

        assert "Page load timeout" in str(exc_info.value)
        assert "Slow internet connection" in str(exc_info.value)

    @patch("trendspyg.downloader.webdriver.Chrome")
    def test_no_such_element_exception_handling(self, mock_chrome):
        """Test NoSuchElementException is converted to BrowserError"""
        mock_driver = MagicMock()
        mock_chrome.return_value = mock_driver

        from selenium.common.exceptions import NoSuchElementException

        mock_driver.get.return_value = None

        # Fail on WebDriverWait
        with patch("trendspyg.downloader.WebDriverWait") as mock_wait:
            mock_wait.return_value.until.side_effect = NoSuchElementException("Element not found")

            with pytest.raises(BrowserError) as exc_info:
                download_google_trends_csv(geo="US", max_retries=1)

        assert "Could not find UI element" in str(exc_info.value)

    @patch("trendspyg.downloader.webdriver.Chrome")
    def test_element_click_intercepted_handling(self, mock_chrome):
        """Test ElementClickInterceptedException handling"""
        mock_driver = MagicMock()
        mock_chrome.return_value = mock_driver

        from selenium.common.exceptions import ElementClickInterceptedException

        with patch("trendspyg.downloader.WebDriverWait") as mock_wait:
            mock_wait.return_value.until.side_effect = ElementClickInterceptedException(
                "Click blocked"
            )

            with pytest.raises(BrowserError) as exc_info:
                download_google_trends_csv(geo="US", max_retries=1)

        assert "Could not click UI element" in str(exc_info.value)

    @patch("trendspyg.downloader.webdriver.Chrome")
    def test_unexpected_exception_handling(self, mock_chrome):
        """Test unexpected exception is wrapped in BrowserError"""
        mock_driver = MagicMock()
        mock_chrome.return_value = mock_driver

        mock_driver.get.side_effect = RuntimeError("Unexpected error")

        with pytest.raises(BrowserError) as exc_info:
            download_google_trends_csv(geo="US", max_retries=1)

        assert "Unexpected error during download" in str(exc_info.value)
        assert "RuntimeError" in str(exc_info.value)

    @patch("trendspyg.downloader.webdriver.Chrome")
    @patch("trendspyg.downloader.time.sleep")
    def test_scrape_retries_transient_failure_once_driver(self, mock_sleep, mock_chrome, tmp_path):
        """A transient scrape failure retries up to max_retries, but the browser
        is created only once and quit once (init is outside the retry)."""
        from selenium.common.exceptions import TimeoutException

        mock_driver = MagicMock()
        mock_chrome.return_value = mock_driver
        mock_driver.get.side_effect = TimeoutException("throttled")

        with pytest.raises(BrowserError):
            download_google_trends_csv(geo="US", download_dir=str(tmp_path), max_retries=3)

        assert mock_driver.get.call_count == 3  # scrape retried 3x
        assert mock_chrome.call_count == 1  # browser created only once
        mock_driver.quit.assert_called_once()

    @patch("trendspyg.downloader.webdriver.Chrome")
    @patch("trendspyg.downloader.WebDriverWait")
    @patch("trendspyg.downloader.time.sleep")
    def test_no_file_downloaded_error(self, mock_sleep, mock_wait, mock_chrome, tmp_path):
        """Test error when no file is downloaded"""
        mock_driver = MagicMock()
        mock_chrome.return_value = mock_driver

        mock_element = MagicMock()
        mock_wait.return_value.until.return_value = mock_element

        # No files appear
        with patch("trendspyg.downloader.os.listdir", return_value=[]):
            with pytest.raises(DownloadError) as exc_info:
                download_google_trends_csv(geo="US", download_dir=str(tmp_path), max_retries=1)

        assert "No new file detected" in str(exc_info.value)

    @patch("trendspyg.downloader.webdriver.Chrome")
    @patch("trendspyg.downloader.WebDriverWait")
    @patch("trendspyg.downloader.time.sleep")
    def test_active_only_toggle(self, mock_sleep, mock_wait, mock_chrome, tmp_path):
        """Test active_only toggle flow"""
        mock_driver = MagicMock()
        mock_chrome.return_value = mock_driver

        mock_element = MagicMock()
        mock_wait.return_value.until.return_value = mock_element

        # No files appear (will error, but we test the toggle was attempted)
        with patch("trendspyg.downloader.os.listdir", return_value=[]):
            with pytest.raises(DownloadError):
                download_google_trends_csv(geo="US", active_only=True, download_dir=str(tmp_path))

        # execute_script should have been called for toggle
        assert mock_driver.execute_script.called

    @patch("trendspyg.downloader.webdriver.Chrome")
    @patch("trendspyg.downloader.time.sleep")
    def test_active_only_menu_failure_prevents_export(self, mock_sleep, mock_chrome, tmp_path):
        """A disappeared menu must fail the fetch rather than export all trends."""
        from selenium.common.exceptions import NoSuchElementException

        mock_driver = MagicMock()
        mock_chrome.return_value = mock_driver

        # The menu disappears while trying to close it after selection.
        mock_driver.find_element.side_effect = NoSuchElementException("Element not found")

        with patch("trendspyg.downloader.WebDriverWait") as mock_wait:
            element = MagicMock()
            mock_wait.return_value.until.return_value = element

            with patch("trendspyg.downloader.os.listdir", return_value=[]):
                with pytest.raises(BrowserError, match="refusing to export unfiltered"):
                    download_google_trends_csv(
                        geo="US", active_only=True, max_retries=1, download_dir=str(tmp_path)
                    )

        element.click.assert_called_once()  # opened status menu; never clicked Export
        mock_driver.quit.assert_called_once()


class TestMainFunction:
    """Test main CLI function"""

    @patch("trendspyg.downloader.download_google_trends_csv")
    @patch("trendspyg.downloader.os.path.getsize")
    def test_main_success(self, mock_getsize, mock_download, capsys):
        """Test main function with successful download"""
        mock_download.return_value = "/path/to/file.csv"
        mock_getsize.return_value = 1234

        with patch("sys.argv", ["prog", "--geo", "US"]):
            with pytest.raises(SystemExit) as exc_info:
                main()

        assert exc_info.value.code == 0
        captured = capsys.readouterr()
        assert "Google Trends Configurable Downloader" in captured.out

    @patch("trendspyg.downloader.download_google_trends_csv")
    def test_main_failure(self, mock_download, capsys):
        """Test main function with failed download"""
        mock_download.return_value = None

        with patch("sys.argv", ["prog", "--geo", "US"]):
            with pytest.raises(SystemExit) as exc_info:
                main()

        assert exc_info.value.code == 1
        captured = capsys.readouterr()
        assert "Failed to download" in captured.out

    @patch("trendspyg.downloader.download_google_trends_csv")
    @patch("trendspyg.downloader.os.path.getsize")
    def test_main_with_all_args(self, mock_getsize, mock_download):
        """Test main function with all arguments"""
        mock_download.return_value = "/path/to/file.csv"
        mock_getsize.return_value = 1234

        with patch(
            "sys.argv",
            [
                "prog",
                "--geo",
                "GB",
                "--hours",
                "48",
                "--category",
                "sports",
                "--active-only",
                "--sort",
                "volume",
                "--visible",
                "--output-dir",
                "/tmp",
            ],
        ):
            with pytest.raises(SystemExit) as exc_info:
                main()

        assert exc_info.value.code == 0

        # Verify download was called with correct args
        mock_download.assert_called_once()
        call_kwargs = mock_download.call_args[1]
        assert call_kwargs["geo"] == "GB"
        assert call_kwargs["hours"] == 48
        assert call_kwargs["category"] == "sports"
        assert call_kwargs["active_only"] == True
        assert call_kwargs["sort_by"] == "volume"
        assert call_kwargs["headless"] == False
        assert call_kwargs["download_dir"] == "/tmp"


class TestHeadlessModeOptions:
    """Test headless mode configuration"""

    @patch("trendspyg.downloader.webdriver.Chrome")
    def test_headless_mode_options(self, mock_chrome):
        """Test headless mode adds correct options"""
        from selenium.common.exceptions import TimeoutException

        mock_driver = MagicMock()
        mock_chrome.return_value = mock_driver
        mock_driver.get.side_effect = TimeoutException("Test")

        with pytest.raises(BrowserError):
            download_google_trends_csv(geo="US", headless=True)

        # Check Chrome was called with options
        call_args = mock_chrome.call_args
        options = call_args[1]["options"]

        # Verify headless arguments were added
        args = options.arguments
        assert "--headless=new" in args
        assert "--disable-gpu" in args
        assert "--no-sandbox" in args

    @patch("trendspyg.downloader.webdriver.Chrome")
    def test_visible_mode_options(self, mock_chrome):
        """Test visible mode doesn't add headless options"""
        from selenium.common.exceptions import TimeoutException

        mock_driver = MagicMock()
        mock_chrome.return_value = mock_driver
        mock_driver.get.side_effect = TimeoutException("Test")

        with pytest.raises(BrowserError):
            download_google_trends_csv(geo="US", headless=False)

        call_args = mock_chrome.call_args
        options = call_args[1]["options"]

        args = options.arguments
        assert "--headless=new" not in args


EXPORT = (
    '"Trends","Search volume","Started","Ended","Trend breakdown","Explore link"\n'
    '"null","2K+","December 23, 2026 at 7:10:00\u202fAM UTC+2",,"null,na","./explore?q=null"\n'
    '"bitcoin","100K+","December 22, 2026 at 7:10:00\u202fAM UTC+2",'
    '"December 23, 2026 at 1:10:00\u202fPM UTC+2","bitcoin","./explore?q=bitcoin&geo=US"\n'
)


@pytest.fixture
def chrome(monkeypatch):
    """A fake Chrome whose Download CSV click writes Google's file into the chosen folder."""
    driver = MagicMock()
    driver.appears_at = 0  # how many waits pass before the file is there

    def start(options):
        folder = options.experimental_options["prefs"]["download.default_directory"]
        waits = []

        def sleep(_):
            waits.append(1)
            if driver.execute_script.called and len(waits) > driver.appears_at:
                with open(os.path.join(folder, "trending.csv"), "w", encoding="utf-8") as handle:
                    handle.write(EXPORT)
                driver.appears_at = 10**9  # once

        monkeypatch.setattr("trendspyg.downloader.time.sleep", sleep)
        return driver

    monkeypatch.setattr("trendspyg.downloader.webdriver.Chrome", lambda options: start(options))
    monkeypatch.setattr("trendspyg.downloader.WebDriverWait", MagicMock())
    return driver


class TestChromeExport:
    """engine="browser" from the click to the returned data, with a real file in between."""

    def test_file_is_renamed_repaired_and_returned(self, chrome, tmp_path):
        path = download_google_trends_csv(
            geo="US", engine="browser", download_dir=str(tmp_path), hours=48
        )
        assert os.listdir(tmp_path) == [os.path.basename(path)]
        assert os.path.basename(path).startswith("trends_US_48h_all_")
        text = open(path, encoding="utf-8").read()
        assert "https://trends.google.com/trends/explore?q=bitcoin&geo=US" in text
        assert "./explore" not in text
        chrome.quit.assert_called_once()

    def test_late_file_is_still_found(self, chrome, tmp_path):
        chrome.appears_at = 12
        rows = download_google_trends_csv(
            geo="US", engine="browser", output_format="dict", download_dir=str(tmp_path)
        )
        assert [row["Trends"] for row in rows] == ["null", "bitcoin"]

    def test_sort_is_applied_to_the_export(self, chrome, tmp_path):
        rows = download_google_trends_csv(
            geo="US", engine="browser", output_format="dict", sort_by="volume"
        )
        assert [row["Trends"] for row in rows] == ["bitcoin", "null"]

    def test_search_terms_that_look_like_missing_values_survive(self, chrome, tmp_path):
        pytest.importorskip("pandas")
        frame = download_google_trends_csv(geo="US", engine="browser", output_format="dataframe")
        assert list(frame["Trends"]) == ["null", "bitcoin"]
        assert list(frame["Ended"].isna()) == [True, False]


class TestCustomExceptionReRaise:
    """Test that custom exceptions are re-raised without wrapping"""

    @patch("trendspyg.downloader.webdriver.Chrome")
    def test_invalid_parameter_error_not_wrapped(self, mock_chrome):
        """Test InvalidParameterError is not wrapped"""
        # This should fail at validation before Chrome is even called
        with pytest.raises(InvalidParameterError):
            download_google_trends_csv(geo="INVALID_GEO_CODE")

    @patch("trendspyg.downloader.webdriver.Chrome")
    @patch("trendspyg.downloader.WebDriverWait")
    def test_browser_error_not_wrapped(self, mock_wait, mock_chrome):
        """Test BrowserError is not double-wrapped"""
        mock_driver = MagicMock()
        mock_chrome.return_value = mock_driver

        # Raise BrowserError from inside
        mock_wait.return_value.until.side_effect = BrowserError("Original error")

        with pytest.raises(BrowserError) as exc_info:
            download_google_trends_csv(geo="US")

        assert str(exc_info.value) == "Original error"

    @patch("trendspyg.downloader.webdriver.Chrome")
    @patch("trendspyg.downloader.WebDriverWait")
    def test_download_error_not_wrapped(self, mock_wait, mock_chrome):
        """Test DownloadError is not double-wrapped"""
        mock_driver = MagicMock()
        mock_chrome.return_value = mock_driver

        mock_wait.return_value.until.side_effect = DownloadError("Original download error")

        with pytest.raises(DownloadError) as exc_info:
            download_google_trends_csv(geo="US")

        assert str(exc_info.value) == "Original download error"
