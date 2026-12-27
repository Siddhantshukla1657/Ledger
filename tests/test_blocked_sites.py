"""The run in which Morocco's row and three Nobel years went missing (27 December, 09:12)."""

import asyncio
import re

import pytest

from ledger.fetch import FetchResult
from test_last_thirteen import LG, tbl
from test_multihop import STEPS, agent, world
from test_practice_flow import play, wiki_app

MOROCCO = "2022 FIFA World Cup final standings all rounds Morocco GA goals against"
ESPN = "https://www.espn.com/soccer/team/results/_/id/2869/league/FIFA.WORLD/season/2022"
ESPN_PAGE = "<title>Morocco 2022 FIFA World Cup Results - ESPN</title><body><h1>Morocco</h1><table><tr><th>Team</th><th>Team</th></tr><tr><td>Morocco</td><td>Morocco</td></tr></table></body>"
TABLE = tbl("", ["Pos", "Grp", *LG[1:], "Final result"], [(1, "C", "Argentina", 7, 4, 2, 1, 15, 8, "+7", 14, "Champions"), (4, "F", "Morocco", 7, 3, 2, 2, 6, 5, "+1", 11, "Fourth place")])


def espn_app(match, reason, wait=0.0, limit=None):
    c = wiki_app({"2022 FIFA World Cup": "<h2>Final standings</h2>" + TABLE})
    engine = c.app.state.engine
    if limit:
        engine.settings.request_timeout_s = limit
    inner = engine.fetcher.get

    async def get(url, **k):
        if "bing.com" in url:
            return FetchResult(url, url, 200, "text/xml", f"<rss><channel><item><link>{ESPN}</link></item></channel></rss>")
        if url == ESPN:
            return FetchResult(url, url, 200, "text/html", ESPN_PAGE)
        if match(url):
            await asyncio.sleep(wait)
            return FetchResult(url, url, 0, "", "", error_reason=reason)
        return await inner(url, **k)

    engine.fetcher.get = get
    return c, inner


def test_a_row_without_figures_does_not_end_the_search():
    c, _ = espn_app(lambda u: "w/api.php" in u, "http_429")
    seen, _ = play(c, MOROCCO)
    assert seen[0][0].endswith("/2022_FIFA_World_Cup") and re.search(r"Morocco.*\b5\b", seen[0][1]), seen


def test_event_page_that_did_not_load_is_handed_over():
    from test_practice_flow import post
    c, inner = espn_app(lambda u: "wikipedia.org" in u, "timeout", wait=0.6, limit=3.0)
    found = post(c, "/find", query=MOROCCO, role=None, freshness=None)["results"]
    assert found[0]["url"].endswith("/2022_FIFA_World_Cup"), found
    c.app.state.engine.fetcher.get = inner
    sid = post(c, "/inspect", url=found[0]["url"], query=MOROCCO)["outline"][0]["slice_id"]
    assert re.search(r"Morocco.*\b5\b", post(c, "/open", url=found[0]["url"], slice_id=sid)["content"])


def blocked(match):
    c, _ = world()
    inner = c.app.state.engine.fetcher.get

    async def get(url, **k):
        return FetchResult(url, url, 0, "", "", error_reason="http_error") if match(url) else await inner(url, **k)

    c.app.state.engine.fetcher.get = get
    return c


@pytest.mark.parametrize("step", [s for s in STEPS if "obel" in s[0]], ids=lambda s: s[0][:40])
def test_prize_year_when_the_facts_page_is_down(step):
    results, opened = agent(blocked(lambda u: "www.nobelprize.org" in u), step[0])
    text = "\n".join(t for _, t in opened)
    assert all(f in text for f in step[2]), (results, text)


def test_most_articles_are_found_without_the_lookup_service():
    lost = []
    for q, _, facts, _ in STEPS:
        _, opened = agent(blocked(lambda u: "wikipedia.org/w/api.php" in u), q)
        if not all(f in "\n".join(t for _, t in opened) for f in facts):
            lost.append(q)
    assert len(lost) <= 1, lost


def test_the_record_reads_like_the_facts_page():
    """Field names and values as api.nobelprize.org gives them for John Bardeen."""
    from ledger.config import Settings
    from ledger.evidence import labelled_facts
    from ledger.extract import extract_page
    from ledger.providers import record_html
    person = {"knownName": {"en": "John Bardeen"}, "birth": {"date": "1908-05-23", "year": "1908", "place": {"locationString": {"en": "Madison, WI, USA"}}},
              "death": {"date": "1991-01-30", "place": {"locationString": {"en": "Boston, MA, USA"}}}}
    prize = {"awardYear": "1972", "category": {"en": "Physics"}, "categoryFullName": {"en": "The Nobel Prize in Physics"},
             "motivation": {"en": "for their jointly developed theory of superconductivity, usually called the BCS-theory"}}
    u = "https://www.nobelprize.org/prizes/physics/1972/bardeen/facts/"
    page = extract_page(u, u, record_html(person, prize), "anonymous", Settings(), False)
    text = "\n".join(b.text for b in labelled_facts(page))
    assert "The Nobel Prize in Physics 1972" in text and "Born: 23 May 1908, Madison, WI, USA" in text and "BCS-theory" in text, text
    assert "Born: 1878, X" in record_html({"knownName": {"en": "A"}, "birth": {"date": "1878-00-00", "place": {"city": {"en": "X"}}}}, prize)
