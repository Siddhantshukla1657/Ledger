"""The Nobel lists must survive a slow or failing first answer from the service."""

import asyncio
import json

from ledger.fetch import FetchResult
from ledger.guard import Deadline
from test_multihop import LAUREATES, agent, world

TRANSISTOR = [
    ("Nobel transistor effect physics London born laureate birth and award year", "shockley", ["1910", "1956"]),
    ("Nobel transistor effect physics Amoy born co-laureate birth", "brattain", ["1902"]),
    ("Nobel transistor co-laureate later physics prize BCS superconductivity year", "bardeen", ["1972"]),
]


def flaky(c, fail=0, slow=0.0):
    engine = c.app.state.engine
    inner = engine.fetcher.get
    seen = []

    async def get(url, **k):
        if "api.nobelprize.org" in url:
            seen.append(url)
            if len(seen) <= fail:
                return FetchResult(url, url, 503, "text/html", "")
            if slow:
                await asyncio.sleep(slow)
        return await inner(url, **k)

    engine.fetcher.get = get
    return seen


def play(c):
    lost = []
    for q, first, facts in TRANSISTOR:
        results, opened = agent(c, q)
        if not results or first not in results[0]["url"].lower() or any(f not in opened[0][1] for f in facts):
            lost.append(first)
    return lost


def test_one_failed_answer_does_not_lose_the_laureates():
    c, _ = world()
    flaky(c, fail=1)
    assert play(c) == []


def test_a_search_that_is_cut_off_leaves_the_download_running():
    c, _ = world()
    nobel = c.app.state.engine.web_discoverer._nobel
    seen = flaky(c, slow=0.4)

    async def run():
        cut = asyncio.ensure_future(nobel.find(TRANSISTOR[0][0], Deadline(10)))
        await asyncio.sleep(0.1)
        cut.cancel()  # the search ran out of time
        return await asyncio.gather(*(nobel.find(q, Deadline(10)) for q, _, _ in TRANSISTOR))

    got = asyncio.run(run())
    assert [first in urls[0].lower() for (_, first, _), urls in zip(TRANSISTOR, got)] == [True, True, True]
    assert len(seen) == 1  # one download for all of them


def test_last_saved_list_answers_when_the_service_is_down(tmp_path):
    c, _ = world()
    nobel = c.app.state.engine.web_discoverer._nobel
    nobel._dir = tmp_path
    (tmp_path / "nobel-phy.json").write_text(json.dumps([p for p in LAUREATES if any(z["category"]["en"] == "Physics" for z in p["nobelPrizes"])]), encoding="utf-8")
    flaky(c, fail=99)
    assert play(c) == []
