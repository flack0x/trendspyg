"""The full Trending Now list read from Google's page, without a browser (2.0.0)."""

import csv
import json
import os
from datetime import datetime
from unittest.mock import MagicMock

import pytest
import requests

import trendspyg._trending as page
from trendspyg import (
    BrowserError,
    DownloadError,
    InvalidParameterError,
    ParseError,
    RateLimitError,
    download_google_trends_csv,
    read_archive,
)
from trendspyg.regions import region_names, validate_explore_geo, validate_geo

# Two rows cut from Google's page of 2026-12-24 (news ids shortened) and one with awkward text.
ROWS = [
    ["bruce willis", None, "US", [1798071600], [1798099800], None, 20000, None, 300]
    + [["bruce willis"], [4, 7], [[5018022761, "en", "US"]], "bruce willis"],
    ["warriors vs clippers", None, "US", [1798079400], None, None, 1500000, None, 1000]
    + [["warriors vs clippers", "clippers"], [17], [], "warriors vs clippers"],
    ['m&s "sale", null', None, "US", [1798079000], None, None, 200, None, 50]
    + [["m&s, sale", "null"], [16], [], "m&s"],
]


def html(data):
    return (
        "<script>var AF_dataServiceRequests = {'ds:0' : {id:'/FeTrendingService.ListTrends'},"
        "'ds:1' : {id:'wAgrOe',request:[\"US\",\"en-US\"]}}; var x = 1;</script>"
        "<script>AF_initDataCallback({key: 'ds:1', hash: '1', data:[\"United States\"], "
        "sideChannel: {}});</script>"
        "<script>AF_initDataCallback({key: 'ds:0', hash: '2', data:"
        + json.dumps(data)
        + ", sideChannel: {}});</script>"
    )


@pytest.fixture
def google(monkeypatch):
    """Serve ``google.text`` / ``google.status`` as Google's page; no Chrome may start."""
    answer = MagicMock(status=200, text=html([None, ROWS]), calls=[])

    def get(url, params=None, headers=None, timeout=None, proxies=None):
        answer.calls.append((url, params))
        if isinstance(answer.text, Exception):
            raise answer.text
        return MagicMock(status_code=answer.status, text=answer.text)

    monkeypatch.setattr(page.requests, "get", get)
    monkeypatch.setattr("trendspyg.downloader.fetch_trending", page.fetch_trending)
    monkeypatch.setattr("trendspyg.downloader.time.sleep", lambda _: None)
    answer.chrome = MagicMock(side_effect=AssertionError("Chrome must not start"))
    monkeypatch.setattr("trendspyg.downloader.webdriver.Chrome", answer.chrome)
    return answer


def names(**kwargs):
    rows = download_google_trends_csv(geo="US", output_format="dict", **kwargs)
    return [row["Trends"] for row in rows]


def test_rows_match_googles_export_columns(google, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rows = download_google_trends_csv(geo="us", hours=48, output_format="dict")
    assert google.calls == [(page._PAGE_URL, {"geo": "US", "hours": "48", "hl": "en-US"})]
    assert rows[0] == {
        "Trends": "bruce willis",
        "Search volume": "20K+",
        "Started": "December 24, 2026 at 12:20:00 AM UTC",
        "Ended": "December 24, 2026 at 8:10:00 AM UTC",
        "Trend breakdown": "bruce willis",
        "Explore link": "https://trends.google.com/trends/explore"
        "?q=bruce%20willis&geo=US&hl=en-US",
    }
    assert rows[1]["Search volume"] == "1.5M+" and rows[1]["Ended"] is None
    assert os.listdir(tmp_path) == []  # data returned in memory leaves no file behind


def test_filters_and_sorting_are_applied(google):
    assert names(category="sports") == ["warriors vs clippers"]
    assert names(category="health") == ["bruce willis"]
    assert names(category="pets") == []
    assert names(active_only=True) == ["warriors vs clippers", 'm&s "sale", null']
    assert names(sort_by="title") == ["bruce willis", 'm&s "sale", null', "warriors vs clippers"]
    assert names(sort_by="volume")[0] == "warriors vs clippers"
    assert names(sort_by="recency") == ["warriors vs clippers", 'm&s "sale", null', "bruce willis"]
    with pytest.raises(InvalidParameterError, match="sort_by"):
        names(sort_by="loudest")


def test_normalized_values_survive_commas_and_quotes(google, tmp_path):
    db = str(tmp_path / "a.db")
    envelope = download_google_trends_csv(geo="US", normalize=True, archive=True, db_path=db)
    odd = envelope["trends"][2]
    assert odd["keyword"] == 'm&s "sale", null'
    assert odd["related_queries"] == ["m&s, sale", "null"]  # the comma inside one is not a split
    assert "q=m%26s%20%22sale%22%2C%20null&geo=US" in odd["explore_url"]
    first = envelope["trends"][0]
    assert datetime.fromisoformat(first["started_at"]).timestamp() == 1798071600
    assert datetime.fromisoformat(first["ended_at"]).timestamp() == 1798099800
    assert [t["is_active"] for t in envelope["trends"]] == [False, True, True]
    assert read_archive(db_path=db) == [envelope]


def test_files_never_overwrite_each_other(google, tmp_path):
    paths = [
        download_google_trends_csv(geo="US", download_dir=str(tmp_path), active_only=active)
        for active in (False, True)
    ]
    assert len(set(paths)) == 2
    counts = [len(list(csv.reader(open(p, encoding="utf-8", newline="")))) for p in paths]
    assert counts == [4, 3]  # header + rows


@pytest.mark.parametrize("output_format", ["csv", "json", "parquet", "dataframe", "dict"])
def test_quiet_region_is_an_empty_result_not_an_error(google, tmp_path, output_format):
    if output_format not in ("csv", "dict"):
        pytest.importorskip("pandas")
    if output_format == "parquet":
        pytest.importorskip("pyarrow")
    google.text = html([])
    result = download_google_trends_csv(
        geo="US-WY", engine="http", output_format=output_format, download_dir=str(tmp_path)
    )
    if isinstance(result, str):
        assert os.path.exists(result)
    else:
        assert len(result) == 0


LEBANON = [["x", None, "LB"] + ROWS[0][3:]]


@pytest.mark.parametrize(
    "status, text, error",
    [
        (200, "<html>consent</html>", ParseError),
        (200, html([None, ROWS]).replace("ListTrends", "Renamed"), ParseError),
        (200, html([None, ROWS])[:-200], ParseError),
        (200, html([None, [["only", "three", "US"]]]), ParseError),
        (200, html([None, [["x", None, "US", None] + ROWS[0][4:]]]), ParseError),
        (200, html({"new": "layout"}), ParseError),
        (200, html([None, LEBANON]), ParseError),  # Google ignored the region
        (200, html(["er"]), DownloadError),
        (404, "", DownloadError),
        (429, "", RateLimitError),
        (403, "", RateLimitError),
        (200, requests.ConnectionError("down"), DownloadError),
    ],
)
def test_a_bad_answer_is_an_error_and_auto_falls_back_to_chrome(google, status, text, error):
    google.status, google.text = status, text
    with pytest.raises(error):
        download_google_trends_csv(geo="US", engine="http", max_retries=1)
    google.chrome.assert_not_called()

    from selenium.common.exceptions import WebDriverException

    google.chrome.side_effect = WebDriverException("no chrome here")
    with pytest.raises(BrowserError):
        download_google_trends_csv(geo="US")
    google.chrome.assert_called_once()


def test_engine_is_validated_and_browser_skips_the_page(google):
    with pytest.raises(InvalidParameterError, match="engine"):
        download_google_trends_csv(geo="US", engine="ftp")
    with pytest.raises(AssertionError, match="Chrome must not start"):
        download_google_trends_csv(geo="US", engine="browser")
    assert google.calls == []


@pytest.mark.parametrize("epoch, text", [(1798059600, "December 23, 2026 at 9:00:00 PM UTC")])
def test_time_text_round_trips(epoch, text):
    from trendspyg.normalize import _parse_csv_datetime

    assert page._time_text(epoch) == text
    assert datetime.fromisoformat(_parse_csv_datetime(text)).timestamp() == epoch
    for hour in range(24):
        moment = 1798070400 + hour * 3600
        parsed = _parse_csv_datetime(page._time_text(moment))
        assert datetime.fromisoformat(parsed).timestamp() == moment


class TestRegions:
    def test_googles_lists(self):
        trending, explore = region_names(), region_names(explore=True)
        assert (len(trending), len(explore)) == (1138, 3681)
        assert set(trending) < set(explore)
        assert trending["GB-ENG"] == "England" and explore["US-NY-501"] == "New York NY"

    def test_configured_countries_and_states_are_all_there(self):
        from trendspyg.config import COUNTRIES, US_STATES

        assert set(COUNTRIES) | set(US_STATES) <= set(region_names())

    def test_explore_takes_more_regions_than_trending(self):
        assert validate_geo(" gb-eng ") == "GB-ENG"
        assert validate_explore_geo("cn") == "CN"
        assert validate_explore_geo(None) == validate_explore_geo(" ") == ""
        with pytest.raises(InvalidParameterError, match="no Trending Now list for 'CN'"):
            validate_geo("CN")

    @pytest.mark.parametrize("bad", ["XX", "", None, 5, ["US"], "US-ZZ", "../US"])
    def test_junk_is_refused(self, bad):
        with pytest.raises(InvalidParameterError):
            validate_geo(bad)

    @pytest.mark.parametrize(
        "typed, meant", [("UK", "GB"), ("England", "GB-ENG"), ("califorina", "US-CA")]
    )
    def test_suggestions(self, typed, meant):
        with pytest.raises(InvalidParameterError, match=f"Did you mean.*{meant} "):
            validate_geo(typed)
