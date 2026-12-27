"""A page that fails to load once must not be replaced by a lesser page."""

from ledger.fetch import FetchResult
from test_last_thirteen import LG, tbl
from test_practice_flow import play, wiki_app

GOALS = "2018 FIFA World Cup final standings all rounds Croatia GF goals for"
FULL = tbl("", ["Pos", "Grp", *LG[1:], "Final result"], [(1, "C", "France", 7, 6, 1, 0, 14, 6, "+8", 19, "Champions"), (2, "D", "Croatia", 7, 4, 2, 1, 14, 9, "+5", 14, "Runners-up")])
FOOT = "<h2>External links</h2><table><tr><th>FIFA World Cup finals</th><td>1998 2006 2018 2022</td></tr></table>"
PAGES = {"2018 FIFA World Cup": "<h2>Statistics</h2><h3>Tournament ranking</h3>" + FULL,
         "2018 FIFA World Cup final": "<p>The 2018 FIFA World Cup final was the final match of the 2018 World Cup, between France and Croatia.</p>" + FOOT}
FOUND = {"Croatia": ["2018 FIFA World Cup final"], "World": ["2018 FIFA World Cup final"]}


def broken(c, times, match, reason="timeout"):
    inner, seen = c.app.state.engine.fetcher.get, []

    async def get(url, **k):
        if match(url):
            seen.append(url)
            if len(seen) <= times:
                return FetchResult(url, url, 0, "", "", error_reason=reason)
        return await inner(url, **k)

    c.app.state.engine.fetcher.get = get
    return seen


def test_named_page_is_asked_again_after_one_failure():
    for reason in ("timeout", "http_error", "http_429"):
        c = wiki_app(PAGES, FOUND)
        broken(c, 1, lambda u: u.endswith("/2018_FIFA_World_Cup"), reason)
        seen = str(play(c, GOALS)[0])
        assert "Croatia" in seen and "14" in seen and "1998 2006" not in seen, reason


def test_event_page_is_found_when_the_title_lookup_fails():
    c = wiki_app(PAGES, FOUND)
    broken(c, 2, lambda u: "titles=" in u, "http_error")
    seen = str(play(c, GOALS)[0])
    assert "Croatia" in seen and "14" in seen and "1998 2006" not in seen


def test_a_missing_page_is_not_asked_for_again():
    c = wiki_app(PAGES, FOUND)
    seen = broken(c, 9, lambda u: u.endswith("/2018_FIFA_World_Cup_final"), "http_404")
    play(c, GOALS)
    assert len(seen) <= 1


def test_link_box_named_like_the_page_is_not_a_row():
    from ledger.config import Settings
    from ledger.exact import exact_rows
    from ledger.extract import extract_page
    u = "https://en.wikipedia.org/wiki/2018_FIFA_World_Cup_final"
    page = extract_page(u, u, "<title>2018 FIFA World Cup final - Wikipedia</title><body><h1>2018 FIFA World Cup final</h1>" + PAGES["2018 FIFA World Cup final"] + "</body>", "anonymous", Settings(), False)
    assert exact_rows(page, GOALS) is None
