"""Section 1, "the whole page comes back": one figure from a very long page, and nothing that can be mistaken for it."""
import json
import re

import pytest

from test_multihop import LANGS
from test_practice_flow import post
from test_regressions import app_with


def sec_table(title, unit, heads, rows, note=""):
    """Laid out like inline-XBRL filings: a width row, spacer rows, "$" in its own cell, headings spanning two cells."""
    w = "<tr>" + "<td style='width:1%'></td>" * (1 + 3 * len(heads)) + "</tr>"
    sp = "<tr>" + "<td></td>" * (1 + 3 * len(heads)) + "</tr>"
    first, hs = (heads[0], heads[1]) if isinstance(heads, tuple) else ("", heads)
    h = f"<tr><td>{first}</td>" + "".join(f"<td></td><td colspan='2'>{x}</td>" for x in hs) + "</tr>"
    body = ""
    for i, (label, *vals) in enumerate(rows):
        body += f"<tr><td>{label}</td>" + "".join(f"<td></td><td>{'$' if v and i % 9 == 0 else ''}</td><td>{v}</td>" for v in vals) + "</tr>"
    return f"<p>{title}</p><p>{note}</p><table>{w}<tr><td>{unit}</td></tr>{sp}{h}{sp}{body}</table>"


def filing(statement, *others):
    pad = "".join(f"<p>Item {i}. The Company describes its business, its risks and the total current assets, goodwill and deferred taxes it reports, in general words.</p>" for i in range(300))
    return "<html><head><title>10-K</title></head><body>" + pad + "".join(others) + statement + pad + "</body></html>"


def r_page(title, dates, rows):
    return (f"<html><body><table><tr><th><strong>{title} - USD ($)<br> $ in Millions</strong></th>" + "".join(f"<th>{d}</th>" for d in dates) + "</tr>"
            + "".join(f"<tr><td>{a}</td>" + "".join(f"<td>$ {v}</td>" if v else "<td> </td>" for v in vs) + "</tr>" for a, *vs in rows) + "</table></body></html>")


def edgar(cik, ticker, name, acc, doc, report, filed, body, r_name, r_body, extra=None):
    base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}"
    return {
        "https://www.sec.gov/files/company_tickers.json": json.dumps({"0": {"cik_str": cik, "ticker": ticker, "title": name}}),
        f"https://data.sec.gov/submissions/CIK{cik:010d}.json": json.dumps({"filings": {"recent": dict(form=["10-K"], reportDate=[report], filingDate=[filed], accessionNumber=[acc], primaryDocument=[doc]), "files": []}}),
        f"{base}/index.json": json.dumps({"directory": {"item": [{"name": doc}, *({"name": k} for k in extra or {})]}}),
        f"{base}/FilingSummary.xml": f"<FilingSummary><MyReports><Report><HtmlFileName>R4.htm</HtmlFileName><ShortName>{r_name}</ShortName></Report></MyReports></FilingSummary>",
        f"{base}/R4.htm": r_body, f"{base}/{doc}": body, **{f"{base}/{k}": v for k, v in (extra or {}).items()},
    }


APPLE = [("ASSETS:", "", ""), ("Current assets:", "", ""), ("Cash and cash equivalents", "29,965", "23,646"), ("Inventories", "6,331", "4,946"), ("Total current assets", "143,566", "135,405"), ("Non-current assets:", "", ""), ("Property, plant and equipment, net", "43,715", "42,117"), ("Total assets", "352,583", "352,755")]
INTEL = [("Assets", "", ""), ("Current assets:", "", ""), ("Cash and cash equivalents", "11,144", "4,827"), ("Inventories", "13,224", "10,776"), ("Other current assets", "4,712", "2,130"), ("Total current assets", "50,407", "58,558"), ("Goodwill", "27,591", "26,963"), ("Total assets", "182,103", "168,406")]
MSFT = [("Assets", "", ""), ("Current assets:", "", ""), ("Cash and cash equivalents", "34,704", "13,931"), ("Short-term investments", "76,558", "90,826"), ("Total cash, cash equivalents, and short-term investments", "111,262", "104,757"), ("Total current assets", "184,257", "169,684"), ("Goodwill", "67,886", "67,524"), ("Total assets", "411,976", "364,840")]
IBM = [("Assets", "", ""), ("Current assets", "", ""), ("Cash and cash equivalents", "13,068", "7,886"), ("Total current assets", "32,908", "29,118"), ("Deferred taxes", "6,656", "6,256"), ("Goodwill", "60,178", "55,949"), ("Total assets", "135,241", "127,243"), ("Liabilities", "", ""), ("Total liabilities", "112,628", "105,222")]
BOEING = [("Assets", "", ""), ("Cash and cash equivalents", "7,637", "8,813"), ("Total current assets", "87,830", "85,194"), ("Property, plant and equipment, net", "12,645", "12,672"), ("Goodwill", "7,840", "5,559"), ("Total assets", "117,359", "112,362")]
COSTCO = [("CURRENT ASSETS", "", ""), ("Cash and cash equivalents", "11,258", "12,277"), ("Total current assets", "29,505", "28,120"), ("OTHER LONG-TERM ASSETS", "3,381", "2,841"), ("TOTAL ASSETS", "59,268", "55,556")]
BS = "CONSOLIDATED BALANCE SHEETS"
CASES = [
    ("Apple Inc. FY2023 Form 10-K Consolidated Balance Sheets property plant and equipment net as of September 30 2023", "43,715", "42,117", "Property, plant and equipment, net",
     edgar(320193, "AAPL", "Apple Inc.", "0000320193-23-000106", "aapl-20230930.htm", "2023-09-30", "2023-11-03", filing(sec_table(BS, "(In millions, except number of shares)", ["September 30, 2023", "September 24, 2022"], APPLE)), BS, r_page(BS, ["Sep. 30, 2023", "Sep. 24, 2022"], APPLE))),
    ("From the Consolidated Balance Sheets in Apple Inc. FY2023 Form 10-K, what was property, plant and equipment, net as of September 30, 2023? Answer in millions of dollars.", "43,715", "42,117", "Property, plant and equipment, net", None),
    ("Intel Corporation FY2022 Form 10-K Consolidated Balance Sheets Total current assets as of December 31 2022", "50,407", "58,558", "Total current assets",
     edgar(50863, "INTC", "INTEL CORP", "0000050863-23-000006", "intc-20221231.htm", "2022-12-31", "2023-01-27", filing(sec_table("Consolidated Balance Sheets", "", ("(In Millions, Except Par Value)", ["Dec 31, 2022", "Dec 25, 2021"]), INTEL)), "Consolidated Balance Sheets", r_page("Consolidated Balance Sheets", ["Dec. 31, 2022", "Dec. 25, 2021"], INTEL))),
    ("From the Consolidated Balance Sheets in Intel Corporation FY2022 Form 10-K, what was total current assets as of December 31, 2022? Answer in millions of dollars.", "50,407", "58,558", "Total current assets", None),
    ("Microsoft FY2023 annual report Balance Sheets Goodwill June 30 2023 millions", "67,886", "67,524", "Goodwill",
     edgar(789019, "MSFT", "MICROSOFT CORP", "0000950170-23-035122", "msft-20230630.htm", "2023-06-30", "2023-07-27", filing(sec_table("BALANCE SHEETS", "(In millions)", ("June 30,", ["2023", "2022"]), MSFT), sec_table("NOTE 9 GOODWILL", "(In millions)", ["June 30, 2021", "Acquisitions", "June 30, 2022", "June 30, 2023"], [("Productivity and Business Processes", "24,317", "599", "24,811", "24,775"), ("Total", "49,711", "16,000", "67,524", "67,886")])), "BALANCE SHEETS", r_page("BALANCE SHEETS", ["Jun. 30, 2023", "Jun. 30, 2022"], MSFT))),
    ("In Microsoft's FY2023 annual report Balance Sheets, what was the carrying amount of goodwill at June 30, 2023? Use the balance sheet line, not the goodwill note, and answer in millions of dollars.", "67,886", "67,524", "Goodwill", None),
    ("IBM 2023 annual report Consolidated Balance Sheet asset Deferred taxes December 31 2023 face of balance sheet", "6,656", "6,256", "Deferred taxes",
     edgar(51143, "IBM", "INTERNATIONAL BUSINESS MACHINES CORP", "0000051143-24-000012", "ibm-20231231.htm", "2023-12-31", "2024-02-26", "<html><head><title>10-K</title></head><body>" + "<p>Refer to the 2023 Annual Report to Stockholders, incorporated by reference, for the consolidated statements.</p>" * 200 + "</body></html>",
           "CONSOLIDATED BALANCE SHEET", r_page("CONSOLIDATED BALANCE SHEET", ["Dec. 31, 2023", "Dec. 31, 2022"], IBM), {"ibm-20231231_d2.htm": filing(sec_table("Consolidated Balance Sheet", "($ in millions except per share amounts)", ("At December 31:", ["2023", "2022"]), IBM), sec_table("Income taxes note", "($ in millions)", ("At December 31:", ["2023", "2022"]), [("Deferred tax assets", "14,000", "13,900"), ("Net deferred tax assets", "5,955", "3,969")]))})),
    ("On IBM's Consolidated Balance Sheet at December 31, 2023, what amount is on the asset side's Deferred taxes line? Use the face of the balance sheet, not the income tax note. Answer in millions of dollars.", "6,656", "6,256", "Deferred taxes", None),
    ("The Boeing Company FY2018 Form 10-K Consolidated Statements of Financial Position property plant and equipment net December 31 2018", "12,645", "12,672", "Property, plant and equipment, net",
     edgar(12927, "BA", "BOEING CO", "0000012927-19-000010", "a201812dec3110k.htm", "2018-12-31", "2019-02-08", filing(sec_table("Consolidated Statements of Financial Position", "(Dollars in millions, except per share data)", ("December 31,", ["2018", "2017"]), BOEING)), "Consolidated Statements of Financial Position", r_page("Consolidated Statements of Financial Position", ["Dec. 31, 2018", "Dec. 31, 2017"], BOEING))),
    ("Costco Wholesale Corporation FY2021 Form 10-K Consolidated Balance Sheets total assets August 29 2021", "59,268", "55,556", "TOTAL ASSETS",
     edgar(909832, "COST", "COSTCO WHOLESALE CORP /NEW", "0000909832-21-000014", "cost-20210829.htm", "2021-08-29", "2021-10-06", filing(sec_table(BS, "(amounts in millions, except par value and share data)", ["August 29, 2021", "August 30, 2020"], COSTCO)), BS, r_page(BS, ["Aug. 29, 2021", "Aug. 30, 2020"], COSTCO))),
]
_last = None
for _i, _c in enumerate(CASES):
    _last = _c[4] or _last
    CASES[_i] = (*_c[:4], _last)


def first_figure(line, label):
    """What a strict reader takes: the first number after the row's name, bare years aside."""
    rest = line[line.lower().index(label.lower()) + len(label):]
    nums = [n for n in re.findall(r"\d[\d,]*(?:\.\d+)?", rest)]
    return next(n.rstrip(",") for n in nums if not re.fullmatch(r"(?:19|20)\d\d", n.rstrip(",")))


def read_first(c, q):
    f = post(c, "/find", query=q, role=None, freshness=None)
    assert f["results"], f
    out = []
    for r in f["results"][:3]:
        i = post(c, "/inspect", url=r["url"], query=q)
        out.append((r, post(c, "/open", url=r["url"], slice_id=i["outline"][0]["slice_id"])["content"]))
    return out


@pytest.mark.parametrize("q,value,other,label,web", CASES)
def test_filing_line(q, value, other, label, web):
    c, _ = app_with(web)
    opened = read_first(c, q)
    url = opened[0][0]["url"]
    assert not re.search(r"/R\d+\.htm$", url), url  # the filing, not EDGAR's generated view
    for r, text in opened:
        line = next(ln for ln in text.splitlines()[1:] if label.lower() in ln.lower())
        assert first_figure(line, label) == value, text
        assert other not in text and other not in r["why"], text
        assert first_figure(r["why"], label) == value, r["why"]


def wiki(title, body):
    links = "".join(f"<p>Paragraph {i} on the subject, its history and its many tables, long enough to be read as text.</p>" for i in range(120))
    return f"<html><head><title>{title} - Wikipedia</title></head><body><h1 id='firstHeading'>{title}</h1><ul>{LANGS}</ul><div class='mw-parser-output'>{links}{body}<table class='navbox'><tr><th>FIFA World Cup finals Croatia</th><td>1998 2006 2018 2022</td></tr></table></div></body></html>"


def tbl(caption, heads, rows):
    return f"<table class='wikitable'><caption>{caption}</caption><tr>" + "".join(f"<th>{h}</th>" for h in heads) + "</tr>" + "".join("<tr>" + "".join(f"<td>{x}</td>" for x in r) + "</tr>" for r in rows) + "</table>"


LG = ["Pos", "Team", "Pld", "W", "D", "L", "GF", "GA", "GD", "Pts"]
WC = lambda y, group, final: wiki(f"{y} FIFA World Cup", "<h2>Group stage</h2><h3>Group D</h3>" + tbl("", LG, group) + "<h2>Statistics</h2><h3>Final standings</h3>" + tbl("", ["Pos", "Grp", *LG[1:]], final))
MED = lambda t, rows: wiki(t, "<h2>Medal table</h2>" + tbl("Medal table", ["Rank", "Nation", "Gold", "Silver", "Bronze", "Total"], rows))
PAGES = {
    "2016 Canadian census": wiki("2016 Canadian census", "<h2>Results</h2><h3>Population</h3>" + tbl("", ["Rank", "Province or territory", "Population as of<br>2016 census", "Population as of<br>2011 census", "Change", "Percent<br>change"], [
        (5, "Manitoba", "1,278,365", "1,208,268", "70,097 <img alt='Increase'>", "5.8 <img alt='Increase'>"), (6, "Saskatchewan", "1,098,352", "1,033,381", "64,971 <img alt='Increase'>", "6.3 <img alt='Increase'>"), (7, "Nova Scotia", "923,598", "921,727", "1,871", "0.2"), ("—", "Canada", "35,151,728", "33,476,688", "1,675,040", "5.0")])),
    "Saskatchewan": wiki("Saskatchewan", tbl("", ["Year", "Population", "±%"], [(2011, "1,033,381", "+6.7%"), (2016, "1,098,352", "+6.3%")])),
    "Population of Canada by province and territory": wiki("Population of Canada by province and territory", tbl("", ["Rank", "Name", "2021 census Pop.", "2016 census Pop."], [(6, "Saskatchewan", "1,132,505", "1,098,352")])),
    "2010 United States census": wiki("2010 United States census", "<h2>State rankings</h2>" + tbl("Population and population change in the United States by state", ["Rank", "State", "Population as of<br>2000 census", "Population as of<br>2010 census", "Change", "Percent<br>change"], [
        (7, "Ohio", "11,353,140", "11,536,504", "183,364", "1.6%"), (8, "Michigan", "9,938,444", "9,883,640", "-54,804", "-0.6%"), ("—", "United States", "281,421,906", "308,745,538", "27,323,632", "9.7%")])),
    "2018 FIFA World Cup": WC(2018, [(1, "Croatia", 3, 3, 0, 0, 7, 1, "+6", 9), (2, "Argentina", 3, 1, 1, 1, 3, 5, "-2", 4)], [(1, "C", "France", 7, 6, 1, 0, 14, 6, "+8", 19), (2, "D", "Croatia", 7, 4, 2, 1, "14", 9, "+5", 14), (3, "G", "Belgium", 7, 6, 0, 1, 16, 6, "+10", 18)]),
    "2018 FIFA World Cup final": wiki("2018 FIFA World Cup final", "<h2>Route to the final</h2>" + tbl("", ["France", "Round", "Croatia"], [("Australia 2–1", "Match 1", "Nigeria 2–0")]) + tbl("Statistics", ["Statistic", "France", "Croatia"], [("Goals scored", 4, 2), ("Total shots", 8, 15)])),
    "2018 FIFA World Cup Group D": wiki("2018 FIFA World Cup Group D", "<h2>Standings</h2>" + tbl("", LG, [(1, "Croatia", 3, 3, 0, 0, 7, 1, "+6", 9)])),
    "2022 FIFA World Cup": WC(2022, [(1, "Morocco", 3, 2, 1, 0, 4, 1, "+3", 7)], [(3, "F", "Croatia", 7, 2, 4, 1, 8, 7, "+1", 10), (4, "F", "Morocco", 7, 3, 2, 2, 6, 5, "+1", 11)]),
    "1992 Summer Olympics medal table": MED("1992 Summer Olympics medal table", [(8, "Hungary", 11, 12, 7, 30), (9, "France", 8, 5, 16, 29), ("Totals (64 entries)", "", 260, 257, 298, 815)]),
    "2000 Summer Olympics medal table": MED("2000 Summer Olympics medal table", [(20, "Poland", 6, 5, 3, 14), (21, "Ukraine", 3, 10, 10, 23), ("Totals (80 entries)", "", 300, 300, 327, 927)]),
}


def wiki_world():
    from urllib.parse import parse_qs, urlparse

    from ledger.fetch import FetchResult
    c, _ = app_with({"https://en.wikipedia.org/wiki/" + t.replace(" ", "_"): b for t, b in PAGES.items()})
    inner = c.app.state.engine.fetcher.get

    async def get(url, **k):
        q = parse_qs(urlparse(url).query)
        if "titles=" in url and "wikipedia" in url:
            return FetchResult(url, url, 200, "application/json", json.dumps({"query": {"pages": [{"title": n, **({} if n in PAGES else {"missing": True})} for n in q["titles"][0].split("|")]}}))
        if "srsearch=" in url:
            words = q["srsearch"][0].lower().replace('"', "").split()
            best = sorted(PAGES, key=lambda t: -sum(w in t.lower() for w in words))[:3]
            return FetchResult(url, url, 200, "application/json", json.dumps({"query": {"search": [{"title": t} for t in best]}}))
        return await inner(url, **k)

    c.app.state.engine.fetcher.get = get
    return c


@pytest.mark.parametrize("q,label,value,never", [
    ("2016 Canadian census population by province and territory Saskatchewan absolute population increase", "Saskatchewan", "64,971", ["1,098,352", "1,033,381", "6.3"]),
    ("2016 Canadian census population by province and territory Saskatchewan absolute population change from previous census", "Saskatchewan", "64,971", ["1,098,352", "6.3"]),
    ("In the 2016 Canadian census table for population by province and territory, what was Saskatchewan's absolute population increase from the previous census? Give the number of people, not the percentage change or either total.", "Saskatchewan", "64,971", ["1,098,352", "6.3"]),
    ("2010 United States census state rankings Michigan population 2010 compared to preceding census", "Michigan", "9,883,640", ["9,938,444", "54,804"]),
    ("Use the state rankings table in the 2010 United States census. What resident population does it give for Michigan at the 2010 census, rather than at the preceding census?", "Michigan", "9,883,640", ["9,938,444"]),
    ("2018 FIFA World Cup final standings all rounds Croatia GF goals for", "Croatia", "14", ["| 7", ": 7", ": 9"]),
    ("In the 2018 FIFA World Cup final standings table, what number is in Croatia's Goals For (GF) column? Use the full tournament, not only the group stage.", "Croatia", "14", [": 7", ": 9"]),
    ("2022 FIFA World Cup final standings all rounds Morocco GA goals against", "Morocco", "5", [": 1", ": 6"]),
    ("1992 Barcelona Summer Olympics overall medal table France bronze medals country row", "France", "16", ["298", ": 8", ": 29"]),
    ("2000 Sydney Summer Olympics overall medal table Ukraine total medals country row", "Ukraine", "23", ["927", ": 10"]),
])
def test_encyclopedia_cell(q, label, value, never):
    opened = read_first(wiki_world(), q)
    r, text = opened[0]
    line = next(ln for ln in text.splitlines()[1:] if label in ln)
    assert re.search(rf"(?<![\d,.]){re.escape(value)}(?![\d,.])", line), (r["url"], text)
    assert not any(x in line for x in never), text
    for _, t in opened[1:]:
        assert value in t, t  # a second source is shown only if it says the same


SPEC = "<html><head><title>RFC 9110 - HTTP Semantics</title></head><body><h1>RFC 9110 - HTTP Semantics</h1>{}</body></html>"


def test_a_rule_and_its_example_stay_together():
    para = ("The 203 (Non-Authoritative Information) status code indicates that the request was successful but the enclosed content has been modified from that of the origin server's 200 (OK) response by a transforming proxy (Section 7.7). "
            "This status code allows the proxy to notify recipients when a transformation has been applied, since that knowledge might impact later decisions regarding the content. For example, future cache validation requests for the content might only be applicable along the same request path (through the same proxies).")
    other = "".join(f"<h2>{i}. Field {i}</h2><p>A recipient of field {i} uses cache validation and a proxy forwards the field without changes, whatever the section says about the semantics.</p>" for i in range(20))
    c, _ = app_with({"https://www.rfc-editor.org/rfc/rfc9110.html": SPEC.format(other + f"<h2>15.3. Successful 2xx</h2><h3>15.3.4. 203 Non-Authoritative Information</h3><p>{para}</p>")})
    (r, text), *rest = read_first(c, "RFC 9110 HTTP semantics proxy transformed success cache validation section")
    assert r["url"].endswith("/rfc9110.html") and not rest and para in text


def test_an_identifier_is_read_where_it_is_defined():
    other = "".join(f"<h2>{i}. Part {i}</h2><p>An endpoint advertises SETTINGS_MAX_FRAME_SIZE and a frame larger than its value is a connection error of maximum severity.</p>" for i in range(9))
    c, _ = app_with({"https://www.rfc-editor.org/rfc/rfc9113.html": SPEC.replace("9110 - HTTP Semantics", "9113 - HTTP/2").format(other + "<h2>6.5.2. Defined Settings</h2><dl><dt>SETTINGS_MAX_FRAME_SIZE (0x05):</dt><dd>This setting indicates the size of the largest frame payload. The initial value is 2^14 (16,384) octets. Values outside this range MUST be treated as a connection error of type PROTOCOL_ERROR.</dd><dt>SETTINGS_OTHER (0x06):</dt><dd>This advisory setting informs a peer of the maximum field section size of 65,535 octets.</dd></dl>")})
    text = read_first(c, "RFC 9113 HTTP/2 SETTINGS_MAX_FRAME_SIZE initial value maximum allowed connection error")[0][1]
    assert "16,384" in text and "PROTOCOL_ERROR" in text and "65,535" not in text
