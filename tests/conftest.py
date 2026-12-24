"""
Pytest configuration and fixtures
"""

import pytest
import requests


@pytest.fixture(autouse=True)
def _direct_engine_offline(request, monkeypatch, tmp_path):
    """No test reaches Google through the browser-free engines or a real Chrome.

    Tests of those engines install their own fakes. Live tests (marked
    ``network``) keep the real ones.
    """
    if request.node.get_closest_marker("network"):
        return
    monkeypatch.setenv("TRENDSPYG_COOKIES", str(tmp_path / "default-jar.json"))
    from trendspyg.explore import _http

    class _Offline:
        def request(self, *args, **kwargs):
            raise requests.ConnectionError("tests do not reach Google")

        get = request

    class _Sessions(dict):
        def get(self, visitor, default=None):
            return super().get(visitor) or _Offline()

    monkeypatch.setattr(_http, "_sessions", _Sessions())

    def _no_chrome(*args, **kwargs):
        raise AssertionError("a test tried to start a real Chrome")

    monkeypatch.setattr("selenium.webdriver.Chrome", _no_chrome)
    monkeypatch.setattr("trendspyg.rss_downloader._REFUSAL_WAITS", ())

    from trendspyg import downloader
    from trendspyg.exceptions import DownloadError

    def _no_page(*args, **kwargs):
        raise DownloadError("tests do not reach Google")

    monkeypatch.setattr(downloader, "fetch_trending", _no_page)


@pytest.fixture
def sample_rss_trends():
    """Sample RSS trend data for testing"""
    return [
        {
            "trend": "test trend",
            "traffic": "200+",
            "published": "2025-11-04T10:00:00+00:00",
            "image": {"url": "https://example.com/image.jpg", "source": "Test Source"},
            "news_articles": [
                {
                    "headline": "Test headline",
                    "url": "https://example.com/article",
                    "source": "Test News",
                    "image": "https://example.com/news-image.jpg",
                }
            ],
            "explore_link": "https://trends.google.com/trends/explore?q=test",
        }
    ]


@pytest.fixture
def valid_geo_codes():
    """List of valid geo codes for testing"""
    return ["US", "GB", "CA", "AU", "DE", "FR", "JP", "US-CA", "US-NY"]


@pytest.fixture
def invalid_geo_codes():
    """List of invalid geo codes for testing"""
    return ["INVALID", "XX", "123", ""]
