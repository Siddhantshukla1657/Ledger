"""A public page that stops answering is read from the copy made earlier."""
import asyncio, os, time
import pytest
from ledger.config import Settings
from ledger.fetch import AccountCreds, Fetcher, FetchResult
from ledger.guard import Deadline
from ledger.saved import MAX_AGE_S, SavedPages, may_save

URL = "https://en.wikipedia.org/wiki/Spitzer_Space_Telescope"


class Site:
    def __init__(self, f):
        self.fault, self.hang, self.body, self.calls = None, 0.0, "<p>Launched 25 August 2003</p>", 0
        f._fetch_impl = self
    async def __call__(self, url, role, deadline, allow_js, account):
        self.calls += 1
        if self.hang:
            await asyncio.sleep(self.hang)
        if self.fault:
            return FetchResult(url, url, 404 if self.fault == "http_404" else 0, "", "", error_reason=self.fault)
        return FetchResult(url, url, 200, "text/html", self.body)


def make(tmp_path):
    f = Fetcher(Settings()); f.saved = SavedPages(tmp_path)
    return f, Site(f)


async def settle(f):
    for _ in range(100):
        if not f._saving:
            return
        await asyncio.sleep(0.02)


def test_copy_used_when_site_is_down(tmp_path):
    async def go():
        f, site = make(tmp_path)
        await f.get(URL, deadline=Deadline(18)); await settle(f)
        site.fault = "timeout"
        assert "25 August 2003" in (await f.get(URL, deadline=Deadline(18))).body
    asyncio.run(go())


def test_live_page_wins(tmp_path):
    async def go():
        f, site = make(tmp_path)
        await f.get(URL, deadline=Deadline(18)); await settle(f)
        site.body = "<p>new text</p>"
        assert "new text" in (await f.get(URL, deadline=Deadline(18))).body
    asyncio.run(go())


def test_removed_page_is_not_brought_back(tmp_path):
    async def go():
        f, site = make(tmp_path)
        await f.get(URL, deadline=Deadline(18)); await settle(f)
        site.fault = "http_404"
        assert (await f.get(URL, deadline=Deadline(18))).error_reason == "http_404"
    asyncio.run(go())


def test_slow_page_does_not_hold_up_the_answer(tmp_path):
    async def go():
        f, site = make(tmp_path)
        await f.get(URL, deadline=Deadline(18)); await settle(f)
        site.hang = 6
        t = time.monotonic()
        assert "25 August" in (await f.get(URL, deadline=Deadline(5))).body
        assert time.monotonic() - t < 3
    asyncio.run(go())


def test_old_copy_is_ignored_and_pruned(tmp_path):
    async def go():
        f, site = make(tmp_path)
        await f.get(URL, deadline=Deadline(18)); await settle(f)
        p = next((tmp_path / "pages").glob("*.gz")); old = time.time() - MAX_AGE_S - 60; os.utime(p, (old, old))
        site.fault = "timeout"
        assert (await f.get(URL, deadline=Deadline(18))).error_reason == "timeout"
        f.saved.prune(); assert not list((tmp_path / "pages").glob("*.gz"))
    asyncio.run(go())


def test_signed_in_pages_are_never_saved(tmp_path):
    async def go():
        f, _ = make(tmp_path)
        await f.get(URL, deadline=Deadline(18), account=AccountCreds("u", "p", "https://en.wikipedia.org/login")); await settle(f)
        assert not (tmp_path / "pages").exists()
    asyncio.run(go())


@pytest.mark.parametrize("url", ["http://127.0.0.1:8000/a", "http://localhost/a", "https://x.sites.hack.produck.dev/a", "https://u:p@example.com/"])
def test_private_and_test_sites_are_never_saved(url):
    assert not may_save(url)
