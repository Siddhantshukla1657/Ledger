"""Kinds of question the practice set never asked. Every site, company and person below is invented unless it is a public reference."""
import json
from urllib.parse import parse_qs, urlparse

import pytest

from ledger.exact import _window, deciding_sentences
from ledger.extract import extract_page
from ledger.config import Settings
from ledger.fetch import FetchResult
from ledger.providers import flight_lists, manual_pages
from ledger.rank import copied_pages, other_model, role_searches, tokenize
from test_multihop import agent, art, link
from test_practice_flow import post
from test_reference_docs import grid
from test_regressions import app_with

S = Settings()


def page(html, url="https://x.org/a"):
    return extract_page(url, url, html, "anonymous", S)


# ------------------------------------------------------------ a site with its own search box, asked for different readers

PAGES = {
    "https://tarn.example/": ("Tarn Relay", "Tarn Relay moves your files where they need to be. Trusted by 400 teams."),
    "https://tarn.example/pricing": ("Pricing", "Plans for Tarn Relay, billed monthly. Starter: free for two seats. Team: $18 per seat each month, at least 4 seats. Enterprise: talk to us."),
    "https://docs-tarn.example/limits": ("API limits", "150 requests a minute for each key. Beyond that the API returns 429. The response headers show how many requests remain."),
    "https://tarn.example/trust": ("Security at Tarn", "An independent audit was completed in October 2026. All data is encrypted at rest. The March security incident affected no customer files, and access tokens were rotated."),
    "https://tarn.example/legal/terms": ("Customer agreement", "Under this agreement liability is limited to twelve months of fees. Data processing takes place in Norway and retention is 30 days after the contract ends."),
    "https://encyclo.example/tarn-relay": ("Tarn Relay", "Tarn Relay is a file company founded in 2016."),
    "https://saasnews.example/tarn-7": ("Tarn 7 upgrade: costs explained", "Prices double on 1 January. Switch to our partner today. The Tarn 7 upgrade is here and so is a bigger bill. Our readers get an exclusive discount."),
    "https://tarn.example/blog/tarn-7": ("Tarn 7 is here", "Our biggest upgrade yet. Faster and simpler. Tarn 7 is the result of two years of work."),
    "https://tarn.example/docs/7/migrate": ("Migrating to Tarn 7", "Breaking change: webhooks are now signed with Ed25519, and the old signature is removed from the API. Update your verifier first."),
    "https://tarn.example/docs/7-beta/migrate": ("Migrating to the Tarn 7 beta", "Breaking change: webhooks move to RSA in the API. This page describes the beta programme, which has ended."),
    "https://tarn.example/billing/tarn-7": ("Tarn 7 and your bill", "Storage is billed by the hour from 1 June 2027. Seats are billed as before. Your first invoice under the new storage price arrives in July."),
    "https://tarn.example/help/tarn-7-for-support": ("Tarn 7: a guide for support teams", "Customers see a one-time notice and must reload the page. Suggested reply: \"Please reload the page; your data is safe.\""),
} | {f"https://tarn.example/press/{i}": (f"Tarn opens office {i}", f"Announced by Tarn Relay this morning. Staff were told at a meeting. \"We are delighted,\" said a spokesperson {i}.") for i in range(14)}


def box():
    web = {u: f"<html><head><title>{t}</title></head><body><main><h1>{t}</h1><p><time datetime='2026-12-0{len(u) % 9 + 1}'>x</time></p><p>{b}</p></main></body></html>" for u, (t, b) in PAGES.items()}
    c, _ = app_with(web)
    inner = c.app.state.engine.fetcher.get

    async def get(url, **k):
        u = urlparse(url)
        if u.hostname == "find.example" and u.path == "/":
            words = set(tokenize(parse_qs(u.query).get("q", [""])[0]))
            rare = {w: 1 / (1 + sum(w in tokenize(t + " " + b) for t, b in PAGES.values())) ** 0.5 for w in words}
            hits = [(sum(rare[w] * (3 * (w in tokenize(t)) + (w in tokenize(b))) for w in words) / (len(tokenize(b)) + 12) ** 0.5, a) for a, (t, b) in PAGES.items()]
            top = [a for s, a in sorted(hits, reverse=True) if s > 0][:10]
            body = "<title>Results | Search</title><body><ul>" + "".join(f"<li><a href='{a}'>{PAGES[a][0]}</a><p>{PAGES[a][1][:90]}</p></li>" for a in top) + "</ul></body>"
            return FetchResult(url, url, 200, "text/html", body)
        return await inner(url, **k)

    c.app.state.engine.fetcher.get = get
    return c


@pytest.mark.parametrize("q,role,first,never", [
    ("Tarn Relay", "sales", "tarn.example/pricing", "press"),
    ("Tarn Relay", "engineering", "docs-tarn.example/limits", "press"),
    ("Tarn Relay", "security", "tarn.example/trust", "press"),
    ("Tarn Relay", "legal", "tarn.example/legal/terms", "press"),
    ("Tarn 7 upgrade", "developer", "tarn.example/docs/7/migrate", "saasnews"),
    ("Tarn 7 upgrade", "finance", "tarn.example/billing/tarn-7", "saasnews"),
    ("Tarn 7 upgrade", "support", "tarn.example/help/tarn-7-for-support", "saasnews"),
])
def test_each_reader_gets_the_page_written_for_them(q, role, first, never):
    r = post(box(), "/find", query=q, role=role, source={"search_url": "https://find.example/"})
    urls = [x["url"] for x in r["results"]]
    assert first in urls[0], urls[:4]
    assert never not in urls[0]


def test_role_searches_use_the_words_of_the_trade():
    asked = role_searches("Tarn 7 upgrade", "finance")
    assert asked and all(a.startswith("tarn") and "upgrade" not in a for a in asked) and any("invoice" in a for a in asked)
    assert role_searches("Tarn Relay", None) == []


def test_many_sites_with_one_text_are_one_voice():
    same = "<title>{0}</title><body><p>Osk Brandt was born on 4 May 1871 in a small coastal town and studied engineering before he built his first bridge over the river near the mill.</p></body>"
    pages = [page(same.format(i), f"https://site{i}.example/osk") for i in range(4)]
    own = page("<title>Bridges</title><body><p>The parish register records the baptism of Osk Brandt on 9 May 1872, and gives his birth as 6 May of that year, two days before the great storm reached the coast.</p></body>", "https://bridges.example/osk")
    marked = copied_pages([*pages, own])
    assert len(marked) == 4 and own.url not in marked


def test_a_sister_model_is_not_the_model():
    assert other_model(page("<title>Test entry: Nordal KF-300S</title><p>Energy 9 kWh per day.</p>"), "Nordal KF-300 tested energy use")
    assert not other_model(page("<title>Test entry: Nordal KF-300</title><p>Energy 7 kWh per day.</p>"), "Nordal KF-300 tested energy use")


# ------------------------------------------------------------ courts

def test_a_dissent_on_the_same_page_never_speaks_for_the_court():
    html = ("<title>John DOE, Petitioner, v. Town of RIVERTON. | Supreme Court | US Law</title><body>" + "<p>Argued Nov. 12. Decided Feb. 24.</p>" * 3
            + "<p>Mr. Justice GREY delivered the opinion of the Court.</p>" + "<p>The facts of the matter are set out in the record below and need not be repeated here at length.</p>" * 12
            + "<p>A pupil does not lose the freedom of speech or expression on entering the school, and the ban on armbands cannot stand.</p><p>Reversed and remanded.</p>"
            + "<p>Mr. Justice STONE, concurring.</p><p>The Court holds, and I agree, that a pupil keeps freedom of speech and expression at school.</p>"
            + "<p>Mr. Justice BIRCH, dissenting.</p><p>I deny, therefore, that pupils take freedom of speech or expression into the school with them, whatever the Court holds.</p></body>")
    p = page(html, "https://www.law.cornell.edu/supremecourt/text/999/100")
    q = "Doe v. Riverton, 999 U.S. 100 (1969) majority opinion pupils freedom of speech or expression at school holding"
    text = " ".join(b.text for b, _ in deciding_sentences(p, q))
    assert "does not lose the freedom" in text and "I deny" not in text and "I agree" not in text


# ------------------------------------------------------------ filings

def test_both_lines_of_a_statement_are_found():
    q = ["current", "liabil", "total", "current", "liabil", "total", "liabil", "decemb"]
    assert _window(["total", "liabil"], q) == (5, 7)


def sec(cik, name, former=(), ticker_title="Other Corp"):
    acc = "0001-21-000001"
    base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}"
    t = "<table><tr><th>CONSOLIDATED STATEMENTS OF CASH FLOWS - USD ($) $ in Thousands</th><th>12 Months Ended Dec. 31, 2020</th></tr><tr><td>Net cash provided by operating activities</td><td>381,603</td></tr><tr><td>Net income</td><td>213,105</td></tr></table>"
    return {
        "https://www.sec.gov/files/company_tickers.json": json.dumps({"0": {"cik_str": 5, "ticker": "OTH", "title": ticker_title}}),
        f"https://data.sec.gov/submissions/CIK{cik:010d}.json": json.dumps({"name": name, "formerNames": [{"name": n} for n in former], "filings": {"recent": {"form": ["10-K"], "reportDate": ["2020-12-31"], "filingDate": ["2021-02-23"], "accessionNumber": [acc], "primaryDocument": ["d10k.htm"]}, "files": []}}),
        f"{base}/FilingSummary.xml": "<FilingSummary><MyReports><Report><HtmlFileName>R8.htm</HtmlFileName><ShortName>CONSOLIDATED STATEMENTS OF CASH FLOWS</ShortName></Report></MyReports></FilingSummary>",
        f"{base}/R8.htm": f"<body>{t}</body>",
        f"{base}/d10k.htm": f"<title>10-K</title><body><p>CONSOLIDATED STATEMENTS OF CASH FLOWS</p>{t}</body>",
    }


CASH = "Square Inc FY2020 Form 10-K Consolidated Statements of Cash Flows net cash provided by operating activities December 31 2020"


def test_a_company_is_found_under_the_name_it_filed_with():
    c, _ = app_with(sec(1512673, "Block, Inc.", ["Square, Inc."]))
    results, opened = agent(c, CASH)
    assert "/1512673/" in results[0]["url"] and "381,603" in opened[0][1]


def test_the_register_must_confirm_the_old_name():
    c, _ = app_with(sec(1512673, "Something Else Ltd"))
    assert not any("/1512673/" in r["url"] for r in post(c, "/find", query=CASH)["results"])


# ------------------------------------------------------------ conference front matter

def test_sister_conferences_have_their_own_front_matter():
    front = lambda y, r: f"<title>Proceedings of the {y} Conference on Empirical Methods in Natural Language Processing</title><body><p>Message from the Program Chairs of {y}.</p><p>The main conference acceptance rate was {r}%.</p></body>"
    web = {"https://aclanthology.org/venues/emnlp/": "".join(f"<a href='/volumes/{y}.emnlp-main/'>x</a><a href='/volumes/{y}.findings-emnlp/'>y</a>" for y in (2025, 2024, 2023)),
           "https://aclanthology.org/2025.emnlp-main.0.pdf": front(2025, "22.2"), "https://aclanthology.org/2024.emnlp-main.0.pdf": front(2024, "20.8")}
    c, _ = app_with(web)
    urls = lambda q: [r["url"].split("/")[-1][:17] for r in post(c, "/find", query=q)["results"]]
    assert urls("most recent EMNLP main conference proceedings front matter: main conference acceptance rate") == ["2025.emnlp-main.0", "2024.emnlp-main.0"]
    assert urls("EMNLP main conference proceedings front matter of the edition before the most recent: main conference acceptance rate")[0] == "2024.emnlp-main.0"
    assert urls("EMNLP 2024 proceedings front matter accepted papers") == ["2024.emnlp-main.0"]


# ------------------------------------------------------------ manuals and specifications

@pytest.mark.parametrize("q,url", [
    ("Go language specification range clause iteration variables language version", "https://go.dev/ref/spec"),
    ("official git stash reference untracked files option", "https://git-scm.com/docs/git-stash"),
    ("W3C CSS Grid Level 2 subgrid line names", "https://www.w3.org/TR/css-grid-2/"),
    ("Linux kernel cgroup v2 memory.high", "https://docs.kernel.org/admin-guide/cgroup-v2.html"),
    ("Go release notes newest version release date", None),
    ("git release history", None),
])
def test_a_named_manual_is_opened_directly(q, url):
    assert manual_pages(q) == ([url] if url else [])


def test_an_option_keeps_its_name():
    dl = "<h2>OPTIONS</h2><dl>" + "".join(f"<dt>--opt-{i}</dt><dd><p>Sets thing {i} for the run.</p></dd>" for i in range(60)) + "<dt>--update-refs</dt><dt>--no-update-refs</dt><dd><p>Move branches that point to rewritten commits, except those checked out in a worktree.</p><p>The setting rebase.updateRefs turns this on.</p></dd></dl>"
    c, _ = app_with({"https://git-scm.com/docs/git-rebase": f"<title>Git - git-rebase Documentation</title><body><h1>git-rebase</h1>{dl}{'<p>Longer notes about the command and its use in daily work, with several cases.</p>' * 90}</body>"})
    _, o = agent(c, "official git rebase reference branches that point to rewritten commits worktree exception")
    assert "--update-refs" in o[0][1] and "worktree" in o[0][1]


def test_the_standard_itself_answers_not_the_proposal():
    toc = "<a href='indexed-collections.html#sec-array.prototype.tosorted'>23.1.3.34 Array.prototype.toSorted ( comparator )</a><a href='indexed-collections.html#sec-array.prototype.sort'>23.1.3.30 Array.prototype.sort ( comparator )</a><a href='keyed-collections.html#x'>24.1 Map Objects</a>"
    ch = "<title>ECMAScript Language Specification</title><body><h1>23 Indexed Collections</h1><h2>23.1.3.34 Array.prototype.toSorted ( comparator )</h2><p>Let sortedList be ? SortIndexedProperties(O, len, SortCompare, read-through-holes).</p></body>"
    c, _ = app_with({"https://tc39.es/ecma262/multipage/": toc, "https://tc39.es/ecma262/multipage/indexed-collections.html": ch})
    r, o = agent(c, "TC39 ECMAScript Array.prototype.sort Array.prototype.toSorted abstract operation holes")
    assert r[0]["url"].endswith("indexed-collections.html") and "read-through-holes" in o[0][1]


def test_powers_of_ten_stay_powers():
    p = page("<title>Prefixes</title>" + grid(["Name", "Factor"], [("quetta", "10<sup>30</sup>"), ("deci", "10<sup>−1</sup>"), ("kilo", "10<sup>3</sup>")]) + "<p>The fee is $10<sup>2</sup> and the note 310<sup>1</sup> stays as printed on the page.</p>")
    text = " ".join(b.text for b in p.blocks)
    assert "10^30" in text and "10^-1" in text and "$10^" not in text and "310^" not in text


# ------------------------------------------------------------ flights described, not named

ROWS = [("Apollo 7", "October 11, 1968", "Schirra, Eisele, Cunningham", "Test of the spacecraft in Earth orbit"), ("Apollo 8", "December 21, 1968", "Borman, Lovell, Anders", "First crewed flight to lunar orbit"),
        ("Apollo 9", "March 3, 1969", "McDivitt, Scott, Schweickart", "First crewed flight test of the lander"), ("Apollo 11", "July 16, 1969", "Armstrong, Collins, Aldrin", "First crewed landing"),
        ("Apollo 12", "November 14, 1969", "Conrad, Gordon, Bean", "Precise landing near a probe"), ("Apollo 13", "April 11, 1970", "Lovell, Swigert, Haise", "Landing aborted after a tank failure"),
        ("Apollo 15", "July 26, 1971", "Scott, Worden, Irwin", "Extended stay; first rover on the surface")]


def test_a_described_flight_leads_to_its_own_page():
    table = grid(["Mission", "Launch date", "Crew", "Remarks"], [(link(a), b, c, d) for a, b, c, d in ROWS])
    wiki = {"List of Apollo missions": art("List of Apollo missions", [("Agency", "NASA")], table, "<p>The programme flew from 1968 to 1972.</p>"),
            "NASA": art("NASA", [("Formed", "1958")], "<p>NASA runs the space programme of the United States, from Apollo to today, and launched crews to lunar orbit.</p>" * 20)}
    wiki |= {a: art(a, [("Launch date", f"{b}, 12:51:00 UTC"), ("Members", c)], f"{a} was a crewed flight of the Apollo program. {d}.") for a, b, c, d in ROWS}
    c, _ = app_with({"https://en.wikipedia.org/wiki/" + t.replace(" ", "_"): b for t, b in wiki.items()})
    r, o = agent(c, "NASA first crewed Apollo lunar orbit mission launch date")
    assert any("Apollo_8" in u and "December 21, 1968" in t for u, t in o), [x["url"] for x in r]
    r, o = agent(c, "NASA Apollo mission first rover launch date")
    assert any("Apollo_15" in u and "July 26, 1971" in t for u, t in o), [x["url"] for x in r]


def test_a_named_flight_needs_no_list():
    assert flight_lists("Apollo 11 launch date NASA") == [] and flight_lists("Gemini zodiac dates") == []


def test_a_list_of_meanings_is_no_answer():
    wiki = {"Copy": "<title>Copy - Wikipedia</title><body><p>Copy may refer to:</p><ul><li>Copying, a layer of text in a file</li><li>Copy (song), the linked layer</li></ul></body>",
            "Docker (software)": art("Docker (software)", [("Written in", "Go")], "<p>Docker builds images in layers, and a copy step adds one layer to the file.</p>")}
    c, _ = app_with({"https://en.wikipedia.org/wiki/" + t.replace(" ", "_"): b for t, b in wiki.items()}, wiki={"Docker copy layer file": list(wiki)})
    urls = [r["url"] for r in post(c, "/find", query="Docker copy layer file")["results"]]
    assert urls and not any(u.endswith("/Copy") for u in urls), urls
