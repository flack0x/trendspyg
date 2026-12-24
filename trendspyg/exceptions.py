"""Custom exceptions for trendspyg."""

from typing import Any, Dict


class TrendspygException(Exception):
    """Base exception for all trendspyg errors.

    Attributes:
        results: Set by the batch functions: ``{geo: data}`` for every region
            that was fetched, so one failure never loses the others.
        errors: Set by the batch functions: ``{geo: exception}`` for the rest.
    """

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.results: Dict[str, Any] = {}
        self.errors: Dict[str, Exception] = {}


class DownloadError(TrendspygException):
    """Raised when download fails.

    Common causes:
    - Network connectivity issues
    - Download timeout
    - File save permission errors
    """

    pass


class RateLimitError(TrendspygException):
    """Raised when rate limit is exceeded.

    Keyword analysis raises it only after waiting (80 seconds by default), since
    Google's refusals pass within about that time; ask again in a minute or two.
    ``cookies="disk"``, the default, avoids most of them and ``cache="disk"`` answers repeats
    without asking. On the other paths, wait a few minutes.
    """

    pass


class InvalidParameterError(TrendspygException):
    """Raised when invalid parameters are provided.

    Check that:
    - geo is a valid country code (e.g., 'US', 'CA', 'GB')
    - hours is one of: 4, 24, 48, 168
    - category is valid (e.g., 'all', 'sports', 'technology')
    """

    pass


class BrowserError(TrendspygException):
    """Raised when browser automation fails.

    Common causes:
    - Chrome browser not installed
    - ChromeDriver version mismatch
    - Page load timeout
    - UI element not found (Google may have changed their interface)

    Solutions:
    - Ensure Chrome browser is installed
    - Update trendspyg: pip install --upgrade trendspyg
    - Check GitHub issues for known UI changes
    """

    pass


class ParseError(TrendspygException):
    """Raised when parsing CSV/RSS data fails.

    The downloaded file may be corrupted or in unexpected format.
    """

    pass


class ArchiveError(TrendspygException):
    """Raised when reading the local trends archive fails.

    Common causes:
    - The archive database file is corrupted or not a trendspyg archive
    - The file was written by a newer trendspyg with a different layout
    - No read permission on the archive path

    Note: archive/cache WRITE failures during a download never raise — the
    download still returns its data and a warning is emitted instead.
    """

    pass
