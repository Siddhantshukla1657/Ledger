"""Replies cost what the agent reads: the same evidence, without repeats around it."""
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

from ledger import thin
from ledger.exact import plain_holding
from ledger.fetch import FetchResult
from test_last_thirteen import medals
from test_practice_flow import app_with, post

GO = "Go 1.24 is released! - The Go Programming Language"


def test_site_names_leave_the_title():
    assert thin.plain_title("PEP 695 – Type Parameter Syntax | peps.python.org") == "PEP 695 – Type Parameter Syntax"
    assert thin.plain_title("2016 Canadian census - Wikipedia") == "2016 Canadian census"
    assert thin.plain_title(GO, ["Go 1.24 is released!"]) == "Go 1.24 is released!"
    assert thin.plain_title(GO) == GO  # no heading confirms where the site name starts
    assert thin.plain_title("RFC 9113 - HTTP/2") == "RFC 9113 - HTTP/2"


def test_only_headings_change_never_the_evidence():
    body = "The initial value is 214 (16,384) octets.\n[not a heading] but text | with | bars\nlast line"
    got = thin.content(f"RFC 9113: HTTP/2\n[6.5. SETTINGS > 6.5.2. Defined Settings]\n{body}", "RFC 9113: HTTP/2")
    assert got == f"RFC 9113: HTTP/2\n[6.5.2. Defined Settings]\n{body}"
    assert thin.content(f"{GO}\n[Go 1.24 is released!]\n11 February 2025", GO) == "Go 1.24 is released!\n11 February 2025"
    assert thin.content("one line only", "x") == "one line only"
    table = "2004 Summer Olympics medal table - Wikipedia · Medal table\nNOC | Silver | Bronze\nJapan | 9 | 12"
    assert thin.content(table, "2004 Summer Olympics medal table - Wikipedia") == table.replace(" - Wikipedia", "")


def test_short_ids_are_stable_and_lead_back():
    ids = thin.ShortIds()
    a, b = ids.give("p", "ev-107.108-w"), ids.give("p", "row-5-c2")
    assert a != b and ids.give("p", "ev-107.108-w") == a and ids.give("p", "page") == "page"
    assert ids.full("p", a) == "ev-107.108-w" and ids.full("p", "row-9") == "row-9" and ids.full("other", a) == a


def test_table_answer_from_one_page_with_an_echoed_id():
    """Two pages show the same row: one is sent, under a short id that /open takes back."""
    W = "https://en.wikipedia.org/wiki/"
    pages = {W + n.replace(" ", "_"): medals(n, (9, 12), (11, 6)) for n in ("2004 Summer Olympics medal table", "2004 Summer Olympics")}
    c, _ = app_with(pages)
    inner = c.app.state.engine.fetcher.get

    async def get(url, **k):
        if "titles=" in url:
            have = {u.rsplit("/", 1)[1].replace("_", " ") for u in pages}
            asked = parse_qs(urlparse(url).query)["titles"][0].split("|")
            return FetchResult(url, url, 200, "application/json", json.dumps({"query": {"pages": [{"title": t, **({} if t in have else {"missing": True})} for t in asked]}}))
        return await inner(url, **k)

    c.app.state.engine.fetcher.get = get
    q = "2004 Athens Summer Olympics overall medal table Japan Spain silver bronze medals"
    f = post(c, "/find", query=q, role=None, freshness=None)
    assert len(f["results"]) == 1, f["results"]
    i = post(c, "/inspect", url=f["results"][0]["url"], query=q)
    sid = i["outline"][0]["slice_id"]
    o = post(c, "/open", url=f["results"][0]["url"], slice_id=sid)
    assert sid == o["slice_id"] == "s1"
    assert "Japan | 9 | 12" in o["content"] and "Spain | 11 | 6" in o["content"] and "Wikipedia" not in o["content"], o
    lost = post(c, "/open", url=f["results"][0]["url"], slice_id="s9")
    assert lost["content"] == "" and lost["warnings"][0]["code"] == "not_found" and lost["slice_id"] == "s9"


def test_a_citation_after_the_holding_is_left_out():
    text = ("We hold that there is no constitutional right under the Fifth Amendment to effective assistance of counsel in a removal proceeding. "
            "Removal proceedings are civil; there is no constitutional right to an attorney. See Coleman v. Thompson, 501 U.S. 722, 752 (1991).")
    b = SimpleNamespace(text=text, position=34)
    q = "Rafiyev v. Mukasey, 536 F.3d 853 (8th Cir. 2008) Fifth Amendment right to effective assistance of counsel in removal proceedings"
    assert plain_holding(None, q, [(b, 0), (b, 1), (b, 2)]) == [(b, 0), (b, 1)]


def test_the_page_the_question_names_is_the_one_kept():
    q = "2010 United States census state rankings Michigan population 2010 compared to preceding census"
    assert thin.title_fit("2010 United States census - Wikipedia", q) > thin.title_fit("List of U.S. states and territories by population - Wikipedia", q)
    q = "1992 Barcelona Summer Olympics overall medal table France bronze medals country row"
    assert thin.title_fit("1992 Summer Olympics medal table - Wikipedia", q) > thin.title_fit("1992 Summer Olympics - Wikipedia", q)
