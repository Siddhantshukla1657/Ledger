"""The searches that still failed at 42 of 55, on pages laid out like the live ones."""
import json
import re

import pytest

from test_multihop import FILL, PEOPLE, QID, WIKI, agent, art, link, world
from test_practice_flow import post
from test_regressions import app_with
from test_section_one import BS, IBM, LG, edgar, filing, r_page, sec_table, tbl, wiki

IBM2 = [("Assets", "", ""), ("Current assets", "", ""), ("Cash and cash equivalents", "13,068", "7,886"), ("Inventory", "1,161", "1,552"), *IBM[3:]]
COVER = "<html><head><title>10-K</title></head><body>" + "<p>Refer to the 2023 Annual Report to Stockholders, incorporated by reference, for the statements.</p>" * 200 + "</body></html>"


def exhibit():
    """Exhibit 13 with a Notes column, and the look-alike lines of the cash flow statement and tax note."""
    rows = [(a, "", b, c) for a, b, c in IBM2]
    return filing(sec_table("Consolidated Balance Sheet", "($ in millions except per share amounts)", ("At December 31:", ["Notes", "2023", "2022"]), rows),
                  sec_table("Consolidated Statement of Cash Flows", "($ in millions)", ("For the year ended December 31:", ["2023", "2022"]), [("Deferred taxes", "(1,114)", "(2,726)"), ("Inventory", "(390)", "71")]),
                  sec_table("Deferred tax assets", "($ in millions)", ("At December 31:", ["2023", "2022"]), [("Retirement benefits", "2,269", "1,954"), ("Net deferred tax assets", "15,103", "13,989")]))


def ibm(extra, index=True):
    web = edgar(51143, "IBM", "INTERNATIONAL BUSINESS MACHINES CORP", "0000051143-24-000012", "ibm-20231231.htm", "2023-12-31", "2024-02-26", COVER,
                "CONSOLIDATED BALANCE SHEET", r_page("CONSOLIDATED BALANCE SHEET", ["Dec. 31, 2023", "Dec. 31, 2022"], IBM2), extra)
    if not index:
        web = {u: b for u, b in web.items() if not u.endswith("index.json")}
    return web


D2 = {"ibm-20231231_d2.htm": exhibit()}
DAY = re.compile(r"\b(?:[A-Z][a-z]{2,8}\.? \d{1,2}, \d{4}|\d{1,2} [A-Z][a-z]+ \d{4})\b")


@pytest.mark.parametrize("web,where", [(ibm(D2), "_d2.htm"), (ibm(D2, index=False), "_d2.htm"), (ibm({}), "R4.htm")])
def test_ibm_statement_lines(web, where):
    c, _ = app_with(web)
    results, opened = agent(c, "IBM 2023 annual report Consolidated Balance Sheet asset Deferred taxes December 31 2023 face of balance sheet")
    assert len(results) == 1 and results[0]["url"].endswith(where)
    assert opened[0][1].splitlines()[1:] == [results[0]["why"]] and results[0]["why"].replace("$ ", "") == "Deferred taxes — 2023: 6,656"
    for tail in ("December 31 2023 and 2022", "December 31 2023 December 31 2022", "December 31 2023"):
        results, opened = agent(c, "IBM 2023 annual report Consolidated Balance Sheet Inventory Total current assets " + tail)
        assert results[0]["url"].endswith(where)
        lines = opened[0][1].replace("$", "").splitlines()[1:]
        assert re.search(r"2023 \| .*2022", lines[0]) and lines[0].startswith(("Item", "At December")), lines
        assert "Inventory | 1,161 | 1,552" in lines and "Total current assets | 32,908 | 29,118" in lines, lines


def test_apple_and_intel_lines_carry_no_day_number():
    apple = [("ASSETS:", "", ""), ("Total current assets", "143,566", "135,405"), ("Property, plant and equipment, net", "43,715", "42,117"), ("Total assets", "352,583", "352,755")]
    html = filing(sec_table(BS, "(In millions, except number of shares, which are reflected in thousands, and par value)", ["September 30, 2023", "September 24, 2022"], apple)).replace("<title>10-K", "<title>aapl-20230930")
    c, _ = app_with(edgar(320193, "AAPL", "Apple Inc.", "0000320193-23-000106", "aapl-20230930.htm", "2023-09-30", "2023-11-03", html, BS, r_page(BS, ["Sep. 30, 2023", "Sep. 24, 2022"], apple)))
    results, opened = agent(c, "Apple Inc. FY2023 Form 10-K Consolidated Balance Sheets Property, plant and equipment, net as of September 30 2023")
    text = opened[0][1]
    assert len(results) == 1 and results[0]["url"].endswith("aapl-20230930.htm")
    assert text.splitlines()[-1] == "Property, plant and equipment, net — 2023: 43,715"
    assert set(re.findall(r"\d[\d,]*", text)) == {"2023", "43,715"} and "thousands" not in text and "millions" in text


def test_croatia_full_tournament():
    group = tbl("", [*LG, "Qualification"], [(1, "Croatia", 3, 3, 0, 0, 7, 1, "+6", 9, "Advance to knockout stage"), (2, "Argentina", 3, 1, 1, 1, 3, 5, "−2", 4, "")])
    final = tbl("", ["Pos", "Grp", *LG[1:], "Final result"], [(1, "C", "France", 7, 6, 1, 0, 14, 6, "+8", 19, "Champions"), (2, "D", "Croatia", 7, 4, 2, 1, 14, 9, "+5", 14, "Runners-up")])
    q = "2018 FIFA World Cup final standings all rounds Croatia GF goals for"
    pages = {"2018 FIFA World Cup": wiki("2018 FIFA World Cup", f"<h2>Group stage</h2><p>16 June 2018</p>{group}<h2>Statistics</h2><p>Per statistical convention, matches decided in extra time count as wins and losses.</p>{final}"),
             "2018 FIFA World Cup Group D": wiki("2018 FIFA World Cup Group D", "<h2>Final standings</h2>" + group)}
    from ledger.exact import exact_rows, render_rows
    from ledger.extract import extract_page
    from ledger.config import Settings
    hits = []
    for t, h in pages.items():
        u = "https://en.wikipedia.org/wiki/" + t.replace(" ", "_")
        page = extract_page(u, u, h, "anonymous", Settings(), False)
        hits.append((exact_rows(page, q), page))
    best, page = max(hits, key=lambda x: x[0].score)
    assert render_rows(page, best.blocks, best.cols).splitlines()[1:] == ["Croatia — GF: 14"]


BROWN = """These cases come to us from the States of Kansas, South Carolina, Virginia, and Delaware. They are premised on different facts and different local conditions, but a common legal question justifies their consideration together in this consolidated opinion.
In each of the cases, minors of the Negro race, through their legal representatives, seek the aid of the courts in obtaining admission to the public schools of their community on a nonsegregated basis. In each instance, they had been denied admission to schools attended by white children under laws requiring or permitting segregation according to race.
Pursuant to that authority, the Topeka Board of Education elected to establish segregated elementary schools. Other public schools in the community, however, are operated on a nonsegregated basis. The three-judge District Court found that segregation in public education has a detrimental effect upon Negro children, but denied relief on the ground that the Negro and white schools were substantially equal with respect to buildings, transportation, curricula, and educational qualifications of teachers.
The plaintiffs contend that segregated public schools are not "equal" and cannot be made "equal," and that hence they are deprived of the equal protection of the laws. Because of the obvious importance of the question presented, the Court took jurisdiction.
Here, unlike Sweatt v. Painter, there are findings below that the Negro and white schools involved have been equalized, or are being equalized, with respect to buildings, curricula, qualifications and salaries of teachers, and other "tangible" factors.
Today, education is perhaps the most important function of state and local governments. Compulsory school attendance laws and the great expenditures for education both demonstrate our recognition of the importance of education to our democratic society.
We come then to the question presented: Does segregation of children in public schools solely on the basis of race, even though the physical facilities and other "tangible" factors may be equal, deprive the children of the minority group of equal educational opportunities? We believe that it does.
We conclude that, in the field of public education, the doctrine of "separate but equal" has no place. Separate educational facilities are inherently unequal. Therefore, we hold that the plaintiffs and others similarly situated for whom the actions have been brought are, by reason of the segregation complained of, deprived of the equal protection of the laws guaranteed by the Fourteenth Amendment."""
GIDEON = """Petitioner was charged in a Florida state court with having broken and entered a poolroom with intent to commit a misdemeanor. This offense is a felony under Florida law. Appearing in court without funds and without a lawyer, petitioner asked the court to appoint counsel for him.
Put to trial before a jury, Gideon conducted his defense about as well as could be expected from a layman. The jury returned a verdict of guilty, and petitioner was sentenced to serve five years in the state prison.
The Sixth Amendment provides, "In all criminal prosecutions, the accused shall enjoy the right to have the Assistance of Counsel for his defence." We have construed this to mean that in federal courts counsel must be provided for defendants unable to employ counsel unless the right is competently and intelligently waived.
We think the Court in Betts was wrong, however, in concluding that the Sixth Amendment's guarantee of counsel is not one of these fundamental rights. The fact is that in deciding as it did, that appointment of counsel is not a fundamental right, essential to a fair trial, the Court in Betts v. Brady made an abrupt break with its own well-considered precedents.
Not only these precedents, but also reason and reflection, require us to recognize that, in our adversary system of criminal justice, any person haled into court, who is too poor to hire a lawyer, cannot be assured a fair trial unless counsel is provided for him. This seems to us to be an obvious truth.
Governments, both state and federal, quite properly spend vast sums of money to establish machinery to try defendants accused of crime. Lawyers to prosecute are everywhere deemed essential to protect the public's interest in an orderly society. Similarly, there are few defendants charged with crime, few indeed, who fail to hire the best lawyers they can get to prepare and present their defenses. That government hires lawyers to prosecute and defendants who have the money hire lawyers to defend are the strongest indications of the widespread belief that lawyers in criminal courts are necessities, not luxuries. The right of one charged with crime to counsel may not be deemed fundamental and essential to fair trials in some countries, but it is in ours. From the very beginning, our state and national constitutions and laws have laid great emphasis on procedural and substantive safeguards designed to assure fair trials before impartial tribunals in which every defendant stands equal before the law. This noble ideal cannot be realized if the poor man charged with crime has to face his accusers without a lawyer to assist him."""
LISTING = "<html><head><title>Cases for 347 U.S. 483 | Supreme Court | US Law | LII / Legal Information Institute</title></head><body><h1>Cases for 347 U.S. 483</h1><p>BROWN ET AL. v. BOARD OF EDUCATION OF TOPEKA ET AL.</p><p>BRIGGS ET AL. v. ELLIOTT ET AL.</p><p>DAVIS ET AL. v. COUNTY SCHOOL BOARD.</p></body></html>"


def reported(vol, page, name, text):
    doc = {"name_abbreviation": name, "decision_date": "1954-05-17", "citations": [{"cite": f"{vol} U.S. {page}"}],
           "casebody": {"head_matter": f"{name}. Segregation of children in public schools on the basis of race. Argued and decided.", "opinions": [{"type": "majority", "author": "The Court", "text": text}, {"type": "dissent", "author": "X", "text": "Separate schools can be equal, in my view, and a fair trial needs no lawyer."}]}}
    return {f"https://static.case.law/us/{vol}/CasesMetadata.json": json.dumps([{"first_page": str(page), "file_name": f"{page:04d}-01"}]), f"https://static.case.law/us/{vol}/cases/{page:04d}-01.json": json.dumps(doc)}


@pytest.mark.parametrize("q,web,sentence", [
    ("Brown v. Board of Education, 347 U.S. 483 (1954) majority opinion racially segregated public schools equal educational facilities", {**reported(347, 483, "Brown v. Board of Education", BROWN), "https://www.law.cornell.edu/supremecourt/text/347/483": LISTING}, "Separate educational facilities are inherently unequal."),
    ("Brown v. Board of Education, 347 U.S. 483 (1954) majority opinion racially segregated public schools", {**reported(347, 483, "Brown v. Board of Education", BROWN), "https://www.law.cornell.edu/supremecourt/text/347/483": LISTING}, "Separate educational facilities are inherently unequal."),
    ("Gideon v. Wainwright, 372 U.S. 335 (1963) majority opinion indigent defendant fair trial counsel lawyer", reported(372, 335, "Gideon v. Wainwright", GIDEON), "cannot be assured a fair trial unless counsel is provided for him."),
    ("Gideon v. Wainwright, 372 U.S. 335 (1963) majority opinion appointing counsel fair trial", reported(372, 335, "Gideon v. Wainwright", GIDEON), "cannot be assured a fair trial unless counsel is provided for him."),
    ("Gideon v. Wainwright, 372 U.S. 335 (1963) majority opinion right to counsel poor person", reported(372, 335, "Gideon v. Wainwright", GIDEON), "cannot be assured a fair trial unless counsel is provided for him."),
])
def test_cited_opinion_shows_the_deciding_sentence(q, web, sentence):
    c, _ = app_with(web)
    results, opened = agent(c, q)
    assert "static.case.law" in results[0]["url"] and not any("law.cornell" in r["url"] for r in results), [r["url"] for r in results]
    assert sentence in opened[0][1], opened[0][1]
    assert "in my view" not in opened[0][1].split("\n[")[0]


FILL = [f"Paragraph {i}: visitors came in year {1900 + i % 90}, and the history, engineering and design of the place were described by several writers of period {i} in detail." for i in range(140)]
HARD = {
    "Eiffel Tower": art("Eiffel Tower", [("Architectural", "300 m (984 ft)"), ("Architect", link("Stephen Sauvestre")), ("Structural engineer", "Maurice Koechlin")], *FILL).replace(
        "<div class='hatnote'>For other uses, see Eiffel Tower (disambiguation).</div>",
        "<p>This article is about the landmark in Paris, France. For other uses, see Eiffel Tower (disambiguation) and several further pages.</p><p>The view from the Champ de Mars at dusk during the summer season, photographed from the south east side in 2015.</p>")
    .replace("</table><p>", f"</table><p>The Eiffel Tower is a wrought-iron lattice tower on the Champ de Mars in Paris, France. It is named after the engineer {link('Gustave Eiffel')}, whose company designed and built the tower from 1887 to 1889.</p><p>", 1),
    "Chandra X-ray Observatory": art("Chandra X-ray Observatory", [("Names", "Advanced X-ray Astrophysics Facility"), ("Launch mass", "5,860 kg"), ("Dry mass", "4,790 kg"), ("Mission duration", "Planned: 5 years"), ("Launch date", "July 23, 1999")],
        "The Chandra X-ray Observatory (CXO), previously known as the Advanced X-ray Astrophysics Facility (AXAF), is a space telescope launched aboard the Space Shuttle Columbia during STS-93 by NASA on July 23, 1999. Chandra is sensitive to X-ray sources 100 times fainter than any previous X-ray telescope, enabled by the high angular resolution of its mirrors. Since the Earth's atmosphere absorbs the vast majority of X-rays, they are not detectable from Earth-based telescopes; therefore space-based telescopes are required to make these observations.",
        f"Chandra was renamed in 1998 by the space agency. The telescope is named after the Nobel Prize-winning Indian-American astrophysicist {link('Subrahmanyan Chandrasekhar')}. Its mission is similar to that of ESA's XMM-Newton spacecraft, also launched in 1999.", *FILL),
    "Spitzer Space Telescope": art("Spitzer Space Telescope", [("Names", "SIRTF"), ("Mission type", "Infrared space telescope"), ("Mission duration", "Planned: 2.5 to 5+ years Primary mission: 5 years, 8 months, 19 days"), ("Launch mass", "950 kg"), ("Dry mass", "884 kg"), ("Payload mass", "851 kg"), ("Power", "427 W"), ("Launch date", "25 August 2003, 05:35:39 UTC"), ("Rocket", "Delta II 7920H"), ("Launch site", "Cape Canaveral, SLC-17B"), ("Entered service", "18 December 2003")],
        "Infrared observations can see objects hidden in visible light, such as HUDF-JD2, shown. This shows how the Spitzer IRAC camera was able to see beyond the wavelengths of Hubble's instruments.",
        "The Spitzer Space Telescope, formerly the Space Infrared Telescope Facility (SIRTF), was an infrared space telescope launched in 2003, that was deactivated when operations ended on 30 January 2020.", *FILL),
    "George Vancouver": art("George Vancouver", [("Born", "22 June 1757 King's Lynn")], "Captain George Vancouver (22 June 1757 – 10 May 1798) was a Royal Navy officer and explorer best known for leading the Vancouver Expedition, which charted the coast of British Columbia.", *FILL),
    "Mount Robson Provincial Park": art("Mount Robson Provincial Park", [("Location", "British Columbia, Canada")], "Mount Robson Provincial Park is a provincial park in the Canadian Rockies. The park is located entirely within British Columbia, and the headwaters of the longest river in the province lie inside it.", *FILL),
}
CASES = [
    ("Eiffel Tower Paris namesake engineer history", "Eiffel_Tower", ["named after the engineer Gustave Eiffel"]),
    ("biography birth year of the engineer the Eiffel Tower is named for", "Gustave_Eiffel", ["1832"]),
    ("Chandra X-ray Observatory NASA namesake origin of name", "Chandra_X-ray_Observatory", ["named after the Nobel Prize-winning Indian-American astrophysicist Subrahmanyan Chandrasekhar"]),
    ("birth year of the astrophysicist Chandra X-ray Observatory is named for biography", "Subrahmanyan_Chandrasekhar", ["1910"]),
    ("Spitzer Space Telescope NASA launch year mission history", "Spitzer_Space_Telescope", ["25 August 2003", "launched in 2003"]),
    ("longest river located entirely within British Columbia namesake", "Fraser_River", ["longest river within British Columbia", "named after Simon Fraser"]),
    ("explorer who gave his name to the longest river entirely within British Columbia birth date biography", "Simon_Fraser", ["20 May 1776"]),
]


@pytest.mark.parametrize("q,first,facts", CASES)
def test_namesake_steps_on_hard_pages(q, first, facts, monkeypatch):
    for t, b in HARD.items():
        monkeypatch.setitem(WIKI, t, b)
    c, _ = world()
    results, opened = agent(c, q)
    assert first in results[0]["url"], [r["url"] for r in results]
    for f in facts:
        assert f in opened[0][1], opened[0][1]
    assert "This article is about" not in opened[0][1] and "Infrared observations can see" not in opened[0][1]


TITLES = {4: "Deprecation of Standard Modules", 484: "Type Hints", 563: "Postponed Evaluation of Annotations", 585: "Type Hinting Generics In Standard Collections", 594: "Removing dead batteries from the standard library",
          613: "Explicit Type Aliases", 646: "Variadic Generics", 649: "Deferred Evaluation Of Annotations Using Descriptors", 695: "Type Parameter Syntax", 696: "Type Defaults for Type Parameters", 760: "No More Bare Excepts"}
NAV = "<title>PEP {n} – {t} | peps.python.org</title><body><ul><li>PEP Index</li></ul><h1>PEP {n} – {t}</h1><h2>Abstract</h2><p>This PEP proposes a change to the language and explains why it is wanted by its users.</p><h2>Motivation</h2><p>Some background on the history of the subject.</p><h2>Rationale</h2><p>Reasons for the choice made.</p><h2>Rejected ideas</h2><p>Other ideas were looked at.</p>"
PEP585 = NAV.format(n=585, t=TITLES[585]) + "<h2>Implementation</h2><p>Starting with Python 3.7, when from __future__ import annotations is used, function and variable annotations can parameterize standard collections directly.</p><p>This is why starting with Python 3.9, the following collections become generic using __class_getitem__() to parameterize contained types:</p><ul><li>tuple</li><li>list</li></ul>" + "<h2>Update history</h2>" + "<p>Edited for clarity in one of many small revisions.</p>" * 200 + "</body>"
PEP594 = NAV.format(n=594, t=TITLES[594]) + "<h2>Deprecated modules</h2>" + tbl("Table 1: Proposed modules deprecations", ["Module", "Deprecated in", "To be removed", "Added in", "Has maintainer?", "Replacement"],
    [("aifc", "3.11 (3.0*)", "3.13", "1993", "yes (inactive)", "-"), ("asynchat", "3.6 (3.0*)", "3.12", "1999", "yes", "asyncio"), ("asyncore", "3.6 (3.0*)", "3.12", "1999", "yes", "asyncio"), ("audioop", "3.11 (3.0*)", "3.13", "1992", "yes", "-")]) + "<h2>Update history</h2>" + "<p>Deprecate asyncore, asynchat and smtpd in an earlier update of the modules table.</p>" * 200 + "</body>"


@pytest.mark.parametrize("q,n,facts", [
    ("Python built-in collection generics enhancement proposal runtime version future annotations", 585, ["Python 3.7", "Python 3.9"]),
    ("accepted Python removing dead batteries standard library modules deprecation table asynchat audioop replacement", 594, ["asynchat | 3.6 (3.0*) | 3.12 | 1999 | yes | asyncio", "audioop | 3.11 (3.0*) | 3.13", "Module | Deprecated in | To be removed"]),
    ("accepted Python removing dead batteries standard library modules deprecation table asynchat", 594, ["asynchat | 3.6 (3.0*) | 3.12 | 1999 | yes | asyncio", "audioop | 3.11 (3.0*) | 3.13"]),
])
def test_proposal_found_by_its_subject(q, n, facts):
    index = {str(k): {"number": k, "title": t, "status": "Final", "url": f"https://peps.python.org/pep-{k:04d}/"} for k, t in TITLES.items()}
    c, calls = app_with({"https://peps.python.org/api/peps.json": json.dumps(index), "https://peps.python.org/pep-0585/": PEP585, "https://peps.python.org/pep-0594/": PEP594})
    results, opened = agent(c, q)
    assert [r["url"] for r in results] == [f"https://peps.python.org/pep-{n:04d}/"]
    for f in facts:
        assert f in opened[0][1], opened[0][1]
    assert not any("endoflife" in u for u in calls)


def test_type_parameter_proposal_is_695():
    from ledger.providers import best_pep
    items = [{"number": k, "title": t, "status": "Final"} for k, t in TITLES.items()]
    assert best_pep(items, "accepted Python type parameter syntax generic alias statement runtime class evaluated value") == 695


def test_panel_of_a_visible_tab_row_is_page_text():
    from ledger.config import Settings
    from ledger.extract import extract_page
    body = "<h1>Pricing</h1>{tabs}<div {role} style='display:none'><p>The free tier includes one million requests per month.</p></div><p>Ordinary closing text.</p>"
    tabs = "<button role='tab'>Event Functions</button><button role='tab'>MicroVMs</button>"
    seen = lambda h: "one million" in " ".join(b.text for b in extract_page("https://a.org/", "https://a.org/", h, "anonymous", Settings(), False).blocks)
    assert seen(body.format(tabs=tabs, role="role='tabpanel'"))
    assert not seen(body.format(tabs="", role="role='tabpanel'")) and not seen(body.format(tabs=tabs, role=""))
