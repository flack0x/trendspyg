"""Google's Explore limits as measured on 2026-12-24, and what the library does at each one.

Evidence: docs/LIMITS.md. The fake below answers as Google did.
"""

import json
import os
from unittest.mock import MagicMock, patch

import pytest

from trendspyg import (
    InvalidParameterError,
    RateLimitError,
    download_google_trends_comparison,
    download_google_trends_explore,
    download_google_trends_interest_over_time,
)
from trendspyg.explore import _http, _validate_timeframe
from trendspyg.explore._engine import _await_chart
from trendspyg.explore._parsers import _parse_multirange

CHROME = "trendspyg.explore._fetch_explore"
CHROME_COMPARISON = "trendspyg.explore._fetch_comparison"


class _Cookie:
    def __init__(self, value):
        self.name, self.value, self.domain, self.path = "NID", value, ".google.com", "/"


class Google:
    """One visitor's session. ``refusals`` 429s come first; ``answers`` override endpoints."""

    def __init__(self, refusals=0, nid="new", **answers):
        self.refusals, self.answers, self.asked = refusals, answers, []
        self.cookies = [_Cookie(nid)]

    def request(self, method, url, params=None, timeout=None, proxies=None):
        endpoint = url.rsplit("/", 1)[-1]
        req = json.loads(params["req"])
        self.asked.append((endpoint, req))
        if self.refusals:
            self.refusals -= 1
            return MagicMock(status_code=429, text="Error 429 (Too Many Requests)")
        if endpoint in self.answers:
            status, body = self.answers[endpoint]
            return MagicMock(status_code=status, text=json.dumps(body))
        if endpoint == "explore":
            items = req["comparisonItem"]
            same_region = len({item["geo"] for item in items}) == 1
            ids = ["TIMESERIES"] + (["GEO_MAP"] if same_region else [])
            body = {"widgets": [{"id": i, "token": "t", "request": {"n": len(items)}} for i in ids]}
        elif endpoint == "multiline":
            row = {"time": "1735430400", "value": [10 * (i + 1) for i in range(req["n"])]}
            body = {"default": {"timelineData": [row], "averages": row["value"]}}
        elif endpoint == "multirange":
            cells = [
                {"time": "1703980800", "formattedTime": "Dec 31, 2023", "value": 74},
                {"time": "1735430400", "formattedTime": "Dec 29", "value": 79, "isPartial": True},
            ]
            body = {"default": {"timelineData": [{"columnData": cells}], "averages": [69, 80]}}
        else:
            body = {"default": {"geoMapData": []}}
        return MagicMock(status_code=200, text=")]}',\n" + json.dumps(body))


@pytest.fixture
def google(monkeypatch):
    def visit(visitor=None, **kwargs):
        session = Google(**kwargs)
        visitor = visitor or os.environ["TRENDSPYG_COOKIES"]  # the default visitor
        monkeypatch.setitem(_http._sessions, visitor, session)
        return session

    return visit


@pytest.fixture
def naps(monkeypatch):
    slept = []
    monkeypatch.setattr(_http.time, "sleep", slept.append)
    return slept


# --- the question ---------------------------------------------------------------------- #


class TestTimeframes:
    @pytest.mark.parametrize(
        "ok",
        "now 1-H|now 4-H|now 1-d|now 7-d|today 1-m|today 3-m|today 12-m|today 5-y|all"
        "|2025-05-05 2025-05-05|2003-12-31 2004-06-30|2025-1-1 2025-2-1"
        "|2026-12-20T10 2026-12-22T22|2025-01-01T5 2025-01-02T9| today 12-m ".split("|"),
    )
    def test_accepted_by_google_and_by_us(self, ok):
        assert _validate_timeframe(ok) == ok.strip()

    @pytest.mark.parametrize(
        "bad",
        "now 2-H|now 12-H|now 3-d|today 2-m|today 4-m|today 6-m|today 1-y|today 2-y|today 10-y"
        "|banana||TODAY 12-M|2025-12-31 2025-01-01|2026-13-01 2026-14-01|2003-01-01 2003-12-31"
        "|2025-01-01 2025-01-02T9|2025-02-30 2025-03-01|2025-01-01".split("|"),
    )
    def test_refused_before_any_request(self, google, bad):
        session = google()
        for fn, what in (
            (download_google_trends_interest_over_time, "tea"),
            (download_google_trends_explore, "tea"),
            (download_google_trends_comparison, ["tea", "coffee"]),
        ):
            with pytest.raises(InvalidParameterError):
                fn(what, timeframe=bad)
        assert session.asked == []

    @pytest.mark.parametrize("bad", [None, 5, ["today 12-m"]])
    def test_not_text(self, bad):
        with pytest.raises(InvalidParameterError, match="Invalid timeframe"):
            download_google_trends_interest_over_time("tea", timeframe=bad)


class TestKeywords:
    def test_length_counts_as_google_counts(self, google):
        google()
        for ok in ("a" * 100, "ب" * 100, "😀" * 50):
            assert download_google_trends_interest_over_time(ok, engine="http")
        for bad in ("a" * 101, "ب" * 101, "😀" * 51):
            with pytest.raises(InvalidParameterError, match="at most 100 characters"):
                download_google_trends_interest_over_time(bad)

    @pytest.mark.parametrize("bad", ["", "   ", None, 5, ["tea"]])
    def test_not_a_keyword(self, bad):
        for fn in (download_google_trends_interest_over_time, download_google_trends_explore):
            with pytest.raises(InvalidParameterError, match="non-empty string"):
                fn(bad)

    def test_a_comma_reaches_google_as_one_keyword(self, google):
        session = google()
        download_google_trends_interest_over_time("paris, france")
        download_google_trends_comparison(["paris, france", "rome, italy"])
        sent = [req["comparisonItem"] for endpoint, req in session.asked if endpoint == "explore"]
        assert [[item["keyword"] for item in items] for items in sent] == [
            ["paris, france"],
            ["paris, france", "rome, italy"],
        ]

    @pytest.mark.parametrize("engine", ["auto", "browser"])
    def test_a_comma_never_reaches_chrome(self, google, engine):
        """1.9.0 returned the series of "paris" for "paris, france": 0 of 53 points right."""
        google(explore=(500, {}))
        with patch(CHROME) as chrome, pytest.raises(Exception) as error:
            download_google_trends_interest_over_time("paris, france", engine=engine)
        chrome.assert_not_called()
        if engine == "browser":
            assert "cannot be asked through Chrome" in str(error.value)

    def test_a_rejected_question_does_not_start_chrome(self, google):
        google(explore=(400, {}))
        with patch(CHROME) as chrome:
            with pytest.raises(InvalidParameterError, match="HTTP 400"):
                download_google_trends_explore("tea", category=999999)
        chrome.assert_not_called()


class TestRegionsAndRangesOnOneScale:
    def test_one_keyword_across_regions(self, google):
        session = google()
        env = download_google_trends_comparison(["coffee"], geo=["US", "GB-ENG", "CN"])
        assert env["keywords"] == ["coffee (US)", "coffee (GB-ENG)", "coffee (CN)"]
        assert (env["geo"], env["schema_version"]) == ("US,GB-ENG,CN", "1.2")
        assert env["averages"] == dict(zip(env["keywords"], (10, 20, 30)))
        assert env["interest_by_region"] == []  # Google draws no combined map here
        assert [i["geo"] for i in session.asked[0][1]["comparisonItem"]] == ["US", "GB-ENG", "CN"]

    def test_one_keyword_across_time_ranges(self, google):
        google()
        times = ["2024-01-01 2024-12-31", "2025-01-01 2025-12-31"]
        env = download_google_trends_comparison(["coffee"], timeframe=times)
        first, second = env["keywords"]
        assert first == "coffee (2024-01-01 2024-12-31)"
        assert env["interest_over_time"] == [
            {
                "date": "2023-12-31T00:00:00+00:00",
                "values": {first: 74, second: 79},
                "is_partial": True,
                "dates": {
                    first: "2023-12-31T00:00:00+00:00",
                    second: "2024-12-29T00:00:00+00:00",
                },
                "periods": {first: "Dec 31, 2023", second: "Dec 29"},
            }
        ]
        assert env["averages"] == {first: 69, second: 80}
        assert json.loads(json.dumps(env)) == env

    def test_different_keywords_keep_their_names(self, google):
        google()
        env = download_google_trends_comparison(["tea", "chai"], geo=["GB", "IN"])
        assert env["keywords"] == ["tea", "chai"]

    @pytest.mark.parametrize(
        "keywords, extra",
        [
            (["a"], {}),
            (list("abcdef"), {}),
            (["a"], {"geo": ["US"]}),
            (["a"], {"geo": ["US", "GB", "DE", "FR", "IT", "ES"]}),
            (["a", "b"], {"geo": ["US", "GB", "DE"]}),
            (["a"], {"geo": ["US", "us"]}),
            (["a", "A"], {}),
            (["a"], {"geo": []}),
            (["a"], {"geo": ["US", ""]}),
            (["a"], {"geo": ["US", "NOPE"]}),
            ("ab", {"geo": ["US", "GB"]}),
            (None, {}),
        ],
    )
    def test_malformed(self, google, keywords, extra):
        session = google()
        with pytest.raises(InvalidParameterError):
            download_google_trends_comparison(keywords, **extra)
        assert session.asked == []

    def test_chrome_is_never_used(self, google):
        google(explore=(500, {}))
        with patch(CHROME_COMPARISON) as chrome:
            with pytest.raises(Exception, match="HTTP 500"):
                download_google_trends_comparison(["tea"], geo=["US", "GB"])
            with pytest.raises(InvalidParameterError, match="cannot be asked through Chrome"):
                download_google_trends_comparison(["tea"], geo=["US", "GB"], engine="browser")
        chrome.assert_not_called()

    def test_unequal_ranges_are_explained(self, google):
        google(explore=(200, {"widgets": [{"id": "timeline_length_note"}]}))
        with pytest.raises(InvalidParameterError, match="equally long"):
            download_google_trends_comparison(
                ["tea"], timeframe=["2025-01-01 2025-03-31", "2024-01-01 2024-12-31"]
            )

    def test_cache_tells_the_questions_apart(self, google, tmp_path):
        session, db = google(), str(tmp_path / "t.db")
        for geo in (["US", "GB"], ["GB", "US"], ["US", "GB"]):
            env = download_google_trends_comparison(["tea"], geo=geo, cache="disk", db_path=db)
            assert env["keywords"] == [f"tea ({code})" for code in geo]
        assert [endpoint for endpoint, _ in session.asked].count("explore") == 2

    def test_parser_on_missing_cells(self):
        assert _parse_multirange({}, ["a", "b"]) == ([], {"a": 0, "b": 0})
        data = {"default": {"timelineData": [{"columnData": [{"time": "0", "value": None}]}, {}]}}
        points, _ = _parse_multirange(data, ["a", "b"])
        assert [p["values"] for p in points] == [{"a": 0, "b": 0}] * 2


# --- refusals: the same cookie asks again -------------------------------------------------- #


class TestRefusals:
    def test_waits_it_out_with_the_same_cookie(self, google, naps):
        session = google(refusals=7)
        assert download_google_trends_interest_over_time("tea")
        assert naps == [3.0] + [10.0] * 6
        assert [endpoint for endpoint, _ in session.asked] == ["explore"] * 8 + ["multiline"]

    def test_patience_is_max_retries_times_retry_wait(self, google, naps):
        google(refusals=99)
        with pytest.raises(RateLimitError, match="still did after 24 s"):
            download_google_trends_interest_over_time(
                "tea", engine="http", max_retries=4, retry_wait=6.0
            )
        assert naps == [3.0, 10.0, 10.0, 1.0]

    def test_the_next_call_keeps_the_ageing_cookie(self, google, naps):
        session = google(refusals=2)
        with pytest.raises(RateLimitError):
            download_google_trends_interest_over_time(
                "tea", engine="http", max_retries=1, retry_wait=1.0
            )
        assert _http._sessions[os.environ["TRENDSPYG_COOKIES"]] is session
        assert download_google_trends_interest_over_time("tea", engine="http")

    def test_a_saved_cookie_is_presented_instead_of_a_new_visit(self, tmp_path, naps, monkeypatch):
        jar = tmp_path / "jar.json"
        jar.write_text(json.dumps([{"name": "NID", "value": "old", "domain": ".google.com"}]))
        monkeypatch.setenv("TRENDSPYG_COOKIES", str(jar))
        monkeypatch.setattr(_http, "_sessions", {})
        with patch("trendspyg.explore._http.requests.Session.request") as request:
            request.return_value = MagicMock(status_code=500)
            with pytest.raises(Exception, match="HTTP 500"):
                download_google_trends_interest_over_time("tea", engine="http", cookies="disk")
        assert _http._sessions[str(jar)].cookies["NID"] == "old"
        assert request.call_count == 1  # straight to the question: no home page

    def test_a_new_cookie_is_saved_before_it_is_answered(self, tmp_path, naps, monkeypatch):
        """So the next process does not start a younger one."""
        jar = tmp_path / "jar.json"
        monkeypatch.setenv("TRENDSPYG_COOKIES", str(jar))
        monkeypatch.setattr(_http, "_sessions", {})

        def visit(self, url, **kwargs):
            self.cookies.set("NID", "born now", domain=".google.com", path="/")

        with patch("requests.Session.get", visit), patch("requests.Session.request") as request:
            request.return_value = MagicMock(status_code=429, text="")
            with pytest.raises(RateLimitError):
                download_google_trends_interest_over_time(
                    "tea", engine="http", cookies="disk", max_retries=1
                )
        assert json.loads(jar.read_text())[0]["value"] == "born now"

    @pytest.mark.parametrize("retries, kept", [(3, True), (10, False)])
    def test_only_a_long_refusal_drops_a_saved_cookie(
        self, google, naps, tmp_path, monkeypatch, retries, kept
    ):
        jar = tmp_path / "jar.json"
        jar.write_text(json.dumps([{"name": "NID", "value": "new"}]))
        monkeypatch.setenv("TRENDSPYG_COOKIES", str(jar))
        google(str(jar), refusals=99)
        with pytest.raises(RateLimitError):
            download_google_trends_interest_over_time(
                "tea", engine="http", cookies="disk", max_retries=retries
            )
        assert jar.exists() is kept and (str(jar) in _http._sessions) is kept

    def test_chrome_waits_in_the_same_session_too(self):
        driver = MagicMock()
        driver.page_source = "<title>Error 429 (Too Many Requests)!!1</title>"
        loads = []

        def reload(*_):
            loads.append(1)
            if len(loads) == 3:
                driver.page_source = "<html>chart</html>"
                driver.find_elements.return_value = [MagicMock()]

        driver.find_elements.return_value = []
        driver.get.side_effect = reload
        with patch("trendspyg.explore._engine.time.sleep") as sleep:
            assert _await_chart(driver, "url", attempts=10, per_attempt=8.0) == "ready"
        assert len(loads) == 3 and [c.args[0] for c in sleep.call_args_list].count(8.0) == 3

    @pytest.mark.parametrize("retry_wait, chrome_tried", [(1.0, False), (8.0, True)])
    def test_chrome_is_tried_only_after_every_known_limit(
        self, google, naps, retry_wait, chrome_tried
    ):
        """Chrome is refused by the same rules (seen live), so a short wait just says "later"."""
        google(refusals=99)
        answer = {"interest_over_time": []}
        with patch(CHROME, return_value=answer) as chrome:
            try:
                download_google_trends_interest_over_time("tea", retry_wait=retry_wait)
            except RateLimitError:
                pass
        assert chrome.called is chrome_tried


# --- the same from the command line and for agents --------------------------------------------- #


def test_cli_compares_regions(google):
    from click.testing import CliRunner

    from trendspyg.cli import cli

    google()
    args = ["explore", "-k", "coffee", "--geo", "US", "--geo", "GB-ENG", "--engine", "http", "-q"]
    result = CliRunner().invoke(cli, args)
    assert json.loads(result.output)["averages"] == {"coffee (US)": 10, "coffee (GB-ENG)": 20}
    result = CliRunner().invoke(cli, ["explore", "-k", "coffee", "--timeframe", "today 6-m"])
    assert result.exit_code == 1 and "Google accepts 'now 1-H'" in result.output


def test_agents_can_compare_regions_and_list_them(google, tmp_path, monkeypatch):
    from trendspyg.mcp_server import compare_interest_over_time, list_supported_options

    monkeypatch.setenv("TRENDSPYG_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("TRENDSPYG_COOKIES", str(tmp_path / "jar.json"))
    google(str(tmp_path / "jar.json"))
    env = compare_interest_over_time(["coffee"], geo=["US", "GB"])
    assert env["averages"] == {"coffee (US)": 10, "coffee (GB)": 20}
    assert "trending_regions" not in list_supported_options()
    options = list_supported_options("us")
    assert len(options["trending_regions"]) == 51
    assert options["interest_regions"]["US-NY-501"] == "New York NY"
    with pytest.raises(InvalidParameterError):
        list_supported_options("Narnia")
