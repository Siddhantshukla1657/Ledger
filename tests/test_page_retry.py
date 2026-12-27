"""A page that fails to load once must not be replaced by a lesser page."""

from ledger.fetch import FetchResult
from test_last_thirteen import LG, tbl
from test_multihop import STEPS, world
from test_practice_flow import play, post, wiki_app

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


def test_person_page_is_handed_over_when_time_runs_out():
    """Search, article, relation lookup, person: four waits in a row must not end without the person."""
    import asyncio
    import time

    step = next(s for s in STEPS if "engineer the Eiffel Tower is named for" in s[0])
    c, _ = world()
    engine = c.app.state.engine
    engine.settings.request_timeout_s = 3.0
    inner = engine.fetcher.get

    async def slow(url, **k):
        await asyncio.sleep(3.0 if "Gustave" in url else 0.35)
        return await inner(url, **k)

    engine.fetcher.get = slow
    t = time.monotonic()
    found = post(c, "/find", query=step[0], role=None, freshness=None)["results"]
    assert time.monotonic() - t < 3.6
    assert found and found[0]["url"].endswith("Gustave_Eiffel"), found
    engine.fetcher.get = inner
    sid = post(c, "/inspect", url=found[0]["url"], query=step[0])["outline"][0]["slice_id"]
    assert "1832" in post(c, "/open", url=found[0]["url"], slice_id=sid)["content"]


def test_search_waits_on_when_nothing_was_found_yet():
    import asyncio
    import time

    from ledger.websearch import WebDiscoverer

    async def after(s, urls):
        await asyncio.sleep(s)
        return urls

    async def go(at_most):
        t = time.monotonic()
        got = await WebDiscoverer._gather([after(0.1, []), after(0.8, ["https://a.org/x"]), after(5, ["https://b.org"])], 0.5, at_most)
        return got, time.monotonic() - t

    got, took = asyncio.run(go(3.0))
    assert got[1] == ["https://a.org/x"] and took < 1.5
    got, took = asyncio.run(go(0.0))
    assert got[1] == [] and took < 0.8
