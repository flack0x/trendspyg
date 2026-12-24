"""Defects confirmed against 1.9.0 on 2026-12-24: 31 of these tests fail on it, 7 are controls."""

import asyncio
import json
import sys
import warnings
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
import requests

from trendspyg import (
    DownloadError,
    InvalidParameterError,
    RateLimitError,
    clear_rss_cache,
    download_google_trends_rss,
    download_google_trends_rss_batch,
    download_google_trends_rss_batch_async,
    filter_changes,
    prune_archive,
    read_archive,
    watch_google_trends_rss,
)
from trendspyg.archive import _store_snapshot

XML = b"<rss><channel><item><title>m&amp;s caf\xc3\xa9 #1</title></item></channel></rss>"


@pytest.fixture(autouse=True)
def clean_cache():
    clear_rss_cache()
    yield
    clear_rss_cache()


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "archive.sqlite3")
    for stamp in ("2026-08-05T09:00:00+00:00", "2026-08-05T21:00:00.5+00:00"):
        _store_snapshot(
            {
                "schema_version": "1.1",
                "source": "rss",
                "geo": "US",
                "fetched_at": stamp,
                "count": 0,
                "trends": [],
            },
            db_path=path,
        )
    return path


class TestArchiveDates:
    @pytest.mark.parametrize("bad", ["yesterday", "last week", "31/12/2026", "2026-8-5", "", 5])
    def test_a_non_date_never_deletes_or_filters(self, db, bad):
        with pytest.raises(InvalidParameterError, match="ISO 8601"):
            prune_archive(bad, db_path=db)
        with pytest.raises(InvalidParameterError, match="ISO 8601"):
            read_archive(start=bad, db_path=db)
        assert len(read_archive(db_path=db)) == 2

    @pytest.mark.parametrize(
        "cutoff, deleted",
        [
            ("2026-08-05", 0),
            ("2026-08-06", 2),
            ("2026-08-05T12:00:00Z", 1),
            ("2026-08-05T13:00:00+05:00", 0),  # 08:00 UTC: before both, though "13" > "09"
            (datetime(2026, 8, 5, 23, tzinfo=timezone(timedelta(hours=3))), 1),  # 20:00 UTC
            (datetime(2026, 8, 5, 12), 1),  # no zone means UTC
        ],
    )
    def test_cutoffs_compare_as_times(self, db, cutoff, deleted):
        assert prune_archive(cutoff, db_path=db) == deleted

    def test_region_filter_ignores_case(self, db):
        assert len(read_archive(geo="us", db_path=db)) == 2


def _answers(failing):
    """requests.get for RSS: ``failing`` maps geo -> status code or exception."""

    def get(url, **kwargs):
        geo = url.split("geo=")[1].split("&")[0]
        outcome = failing.get(geo, 200)
        get.asked.append(geo)
        if isinstance(outcome, Exception):
            raise outcome
        response = MagicMock(status_code=outcome, content=XML)
        if outcome != 200:
            response.raise_for_status.side_effect = requests.HTTPError(response=response)
        return response

    get.asked = []
    return get


class TestBatchKeepsWhatItFetched:
    def run(self, geos, failing, **kwargs):
        get = _answers(failing)
        with patch("trendspyg.rss_downloader.requests.get", get):
            try:
                return download_google_trends_rss_batch(geos, show_progress=False, **kwargs), get
            except Exception as exc:
                return exc, get

    def test_one_failure_does_not_lose_the_others(self):
        error, get = self.run(["US", "GB", "DE"], {"GB": requests.ConnectionError("down")})
        assert isinstance(error, DownloadError)
        assert set(error.results) == {"US", "DE"} and set(error.errors) == {"GB"}
        assert "Fetched 2 of 3 regions; missing: GB." in str(error)

    def test_skip_returns_the_rest_with_a_warning(self):
        with pytest.warns(RuntimeWarning, match="missing: GB"):
            results, _ = self.run(["US", "GB", "DE"], {"GB": 500}, on_error="skip")
        assert set(results) == {"US", "DE"}

    def test_a_refusal_stops_the_asking(self):
        error, get = self.run(["US", "GB", "DE", "FR"], {"GB": 429})
        assert isinstance(error, RateLimitError) and get.asked == ["US", "GB"]
        assert set(error.results) == {"US"} and "missing: GB, DE, FR" in str(error)

    def test_bad_input_is_refused_before_the_first_request(self):
        for geos, kwargs in (
            (["US", "NOPE"], {}),
            ("US", {}),
            (["US"], {"on_error": "ignore"}),
        ):
            error, get = self.run(geos, {}, **kwargs)
            assert isinstance(error, InvalidParameterError) and get.asked == []


class TestRefusedFeedIsAskedAgain:
    """Google refuses single feeds at random once an address has asked for hundreds."""

    @pytest.mark.parametrize("refusals, answered", [(1, True), (2, True), (3, False)])
    def test_sync(self, monkeypatch, refusals, answered):
        naps, codes = [], [429] * refusals + [200]
        monkeypatch.setattr("trendspyg.rss_downloader._REFUSAL_WAITS", (2.0, 5.0))
        monkeypatch.setattr("trendspyg.rss_downloader.time.sleep", naps.append)

        def get(url, **_):
            return _answers({"US": codes.pop(0)})(url)

        with patch("trendspyg.rss_downloader.requests.get", get):
            if answered:
                assert download_google_trends_rss(geo="US")[0]["trend"] == "m&s café #1"
            else:
                with pytest.raises(RateLimitError):
                    download_google_trends_rss(geo="US")
        assert naps == [2.0, 5.0][:refusals]

    @pytest.mark.parametrize("refusals, answered", [(2, True), (3, False)])
    def test_async(self, monkeypatch, refusals, answered):
        pytest.importorskip("aiohttp")
        from trendspyg import download_google_trends_rss_async

        codes = [429] * refusals + [200]
        monkeypatch.setattr("trendspyg.rss_downloader._REFUSAL_WAITS", (0.0, 0.0))

        class Response:
            async def __aenter__(self):
                self.status = codes.pop(0)
                return self

            async def __aexit__(self, *_):
                return False

            async def read(self):
                return XML

        session = MagicMock(get=lambda *_, **__: Response())
        fetch = download_google_trends_rss_async(geo="US", session=session)
        if answered:
            assert asyncio.run(fetch)[0]["trend"] == "m&s café #1"
        else:
            with pytest.raises(RateLimitError):
                asyncio.run(fetch)


class TestAsyncBatch:
    def run(self, geos, failing, **kwargs):
        pytest.importorskip("aiohttp")

        async def fetch(geo, **_):
            await asyncio.sleep(0)
            fetch.asked.append(geo)
            if geo in failing:
                raise failing[geo]
            return [{"trend": geo}]

        fetch.asked = []
        with patch("trendspyg.rss_downloader.download_google_trends_rss_async", fetch):
            batch = download_google_trends_rss_batch_async(geos, show_progress=False, **kwargs)
            try:
                return asyncio.run(batch), fetch
            except Exception as exc:
                return exc, fetch

    def test_one_failure_does_not_lose_the_others(self):
        error, _ = self.run(["US", "GB", "DE"], {"GB": DownloadError("down")})
        assert isinstance(error, DownloadError) and set(error.results) == {"US", "DE"}

    def test_a_refusal_stops_the_asking(self):
        geos = ["US", "GB", "DE", "FR", "JP"]
        failing = {geo: RateLimitError("429") for geo in geos}
        error, fetch = self.run(geos, failing, max_concurrent=1)
        assert isinstance(error, RateLimitError) and len(fetch.asked) == 1

    def test_zero_concurrency_is_refused_instead_of_hanging(self):
        with pytest.raises(InvalidParameterError, match="max_concurrent"):
            asyncio.run(
                asyncio.wait_for(
                    download_google_trends_rss_batch_async(
                        ["US"], max_concurrent=0, show_progress=False
                    ),
                    2,
                )
            )


class TestWatch:
    def test_unknown_event_is_refused_at_the_call(self):
        for bad in (["nope"], ["new", "NEW"], "new"):
            with pytest.raises(InvalidParameterError, match="Pass a list of: new, dropped"):
                watch_google_trends_rss(events=bad)
            with pytest.raises(InvalidParameterError):
                filter_changes([], events=bad)

    def test_cli_reports_an_unknown_event(self):
        from click.testing import CliRunner

        from trendspyg.cli import cli

        with patch("trendspyg.monitor.download_google_trends_rss", return_value=[]):
            result = CliRunner().invoke(cli, ["watch", "--events", "nope", "--iterations", "1"])
        assert result.exit_code == 1 and "Invalid events: 'nope'" in result.output

    @pytest.mark.parametrize("interval", [-1, float("nan"), "60", None, True])
    def test_bad_interval_is_refused(self, interval):
        with pytest.raises(InvalidParameterError, match="interval"):
            watch_google_trends_rss(interval=interval)

    def _polls(self, outcomes, iterations=None):
        with patch("trendspyg.monitor.download_google_trends_rss", side_effect=outcomes):
            return list(watch_google_trends_rss(iterations=iterations, sleep=lambda _: None))

    def test_a_failed_poll_does_not_end_a_long_watch(self):
        with pytest.warns(RuntimeWarning, match="a poll of US failed"):
            changes = self._polls(
                [[{"trend": "a"}], DownloadError("blip"), [{"trend": "a"}, {"trend": "b"}]], 3
            )
        assert [(c["event"], c["keyword"]) for c in changes] == [("new", "b")]

    def test_it_still_gives_up(self):
        """Holds on 1.9.0 too: a dead feed must not be polled forever."""
        with pytest.raises(DownloadError):
            self._polls([DownloadError("first poll")])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with pytest.raises(RateLimitError):
                self._polls([[{"trend": "a"}]] + [RateLimitError("429")] * 5)


def test_rss_explore_link_is_safe_for_any_keyword():
    with patch("trendspyg.rss_downloader.requests.get", _answers({})):
        link = download_google_trends_rss(geo="GB-ENG")[0]["explore_link"]
    assert link == (
        "https://trends.google.com/trends/explore?q=m%26s%20caf%C3%A9%20%231&geo=GB-ENG&hl=en-US"
    )


@pytest.mark.parametrize("bad", [None, 5])
def test_non_text_region_is_a_parameter_error(bad):
    with pytest.raises(InvalidParameterError):
        download_google_trends_rss(geo=bad)


@pytest.mark.skipif(sys.version_info < (3, 10), reason="the MCP SDK needs Python 3.10+")
def test_an_agent_is_told_why_a_tool_failed():
    """SDK v2 hid every message behind "Error executing tool NAME"; v1 never did."""
    pytest.importorskip("mcp")
    from trendspyg.mcp_server import build_server

    async def call(name, arguments):
        try:
            result = await build_server().call_tool(name, arguments)
        except Exception as exc:
            return str(exc)
        return json.dumps(result, default=str)

    refusal = RateLimitError("Google is refusing; stop for tens of minutes")
    with patch("trendspyg.mcp_server.download_google_trends_rss", side_effect=refusal):
        text = asyncio.run(call("get_trending_now", {"geo": "US"}))
    assert "RateLimitError: Google is refusing" in text
    text = asyncio.run(call("get_trend_changes", {"geo": "UK"}))
    assert "InvalidParameterError: Invalid geo code 'UK'" in text
    text = asyncio.run(call("get_trending_history", {"limit": 0}))
    assert "limit must be between 1 and 100" in text
