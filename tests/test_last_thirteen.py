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


# ---- the last four

def test_croatia_beside_qualifying_and_group_pages():
    group = tbl("", LG, [(1, "Croatia", 3, 3, 0, 0, 7, 1, "+6", 9), (2, "Argentina", 3, 1, 1, 1, 3, 5, "−2", 4)])
    qual = tbl("", LG, [(1, "Iceland", 10, 7, 1, 2, 16, 7, "+9", 22), (2, "Croatia", 10, 6, 2, 2, 15, 4, "+11", 20)])
    final = tbl("", ["Pos", "Grp", *LG[1:], "Final result"], [(1, "C", "France", 7, 6, 1, 0, 14, 6, "+8", 19, "Champions"), (2, "D", "Croatia", 7, 4, 2, 1, 14, 9, "+5", 14, "Runners-up")])
    pages = {"2018 FIFA World Cup": f"<h2>Group stage</h2><h3>Group D</h3>{group}<h2>Statistics</h2><h3>Tournament ranking</h3>{final}",
             "2018 FIFA World Cup qualification – UEFA Group I": f"<h2>Standings</h2>{qual}", "2018 FIFA World Cup Group D": f"<h2>Standings</h2>{group}",
             "2018 FIFA World Cup knockout stage": f"<h2>Qualified teams</h2>{group}", "2018 FIFA World Cup final": f"<h2>Route to the final</h2><h3>Final standings</h3>{group}"}
    from ledger.config import Settings
    from ledger.exact import exact_rows, render_rows
    from ledger.extract import extract_page
    q = "2018 FIFA World Cup final standings all rounds Croatia GF goals for"
    hits = []
    for t, h in pages.items():
        u = "https://en.wikipedia.org/wiki/" + t.replace(" ", "_")
        page = extract_page(u, u, wiki(t, h), "anonymous", Settings(), False)
        hits.append((exact_rows(page, q), page))
    best, page = max(hits, key=lambda x: x[0].score)
    assert page.title.startswith("2018 FIFA World Cup - ") and render_rows(page, best.blocks, best.cols).splitlines()[1:] == ["Croatia — GF: 14"], [(h.score, p.title) for h, p in hits]


CORNELL = "https://www.law.cornell.edu/supremecourt/text/347/483"
LIST2 = LISTING.replace("<p>BROWN ET AL.", "<ul><li><a href='/supremecourt/text/347/483/USSC_PRO_347_483_1'>BROWN ET AL.</a></li><li><a href='/supremecourt/text/347/483/USSC_PRO_347_483_1-2'>BRIGGS</a></li></ul><p>BROWN ET AL.")
SYLLABUS = ["Segregation of white and Negro children in the public schools of a State solely on the basis of race, pursuant to state laws permitting or requiring such segregation, denies to Negro children the equal protection of the laws. Pp. 486-496.",
            "(d) Segregation of children in public schools solely on the basis of race deprives children of the minority group of equal educational opportunities, even though the physical facilities may be equal. Pp. 493-494.", "Robert L. Carter argued the cause for appellants in No. 1. " * 6, "MR. CHIEF JUSTICE WARREN delivered the opinion of the Court."]
NOTES = ["Footnotes:", "Segregation in Boston public schools was eliminated in 1855. Mass. Acts 1855, c. 256. But elsewhere in the North segregation in public education has persisted in some communities until recent years."]
KANSAS = ("\"Segregation of white and colored children in public schools has a detrimental effect upon the colored children. Segregation with the sanction of law, therefore, has a tendency to [retard] the educational and mental development of negro children "
          "and to deprive them of some of the benefits they would receive in a racial[ly] integrated school system.\"")
BROWN_FULL = BROWN.split("\n")[:-1] + [KANSAS] + ["Any language [347 U.S. 495] in Plessy v. Ferguson contrary to this finding is rejected. " + BROWN.split("\n")[-1].replace("We conclude that, in", "We conclude that in")]


@pytest.mark.parametrize("tail", ["racially segregated public schools equal educational facilities", "racially segregated public schools", "racially segregated public education"])
def test_brown_opinion_behind_cornells_list(tail):
    opinion = "<html><head><title>BROWN ET AL. v. BOARD OF EDUCATION OF TOPEKA ET AL. | Supreme Court | US Law | LII / Legal Information Institute</title></head><body><h1>BROWN ET AL. v. BOARD OF EDUCATION OF TOPEKA ET AL.</h1>" + "".join(f"<p>{x}</p>" for x in SYLLABUS + BROWN_FULL + NOTES) + "</body></html>"
    c, _ = app_with({CORNELL: LIST2, CORNELL + "/USSC_PRO_347_483_1": opinion, **reported(347, 483, "Brown v. Board of Education", "\n".join(BROWN_FULL + NOTES[1:]))})
    results, opened = agent(c, "Brown v. Board of Education, 347 U.S. 483 (1954) majority opinion " + tail)
    assert [r["url"].rsplit("/", 1)[-1] for r in results] == ["USSC_PRO_347_483_1", "0483-01.json"]
    for _, text in opened:
        assert "Separate educational facilities are inherently unequal." in text.split("\n")[:5], text
    assert "Boston" not in opened[0][1].split("\n[")[0]  # a footnote, not the opinion
    assert "no place" in results[0]["why"] or "inherently unequal" in results[0]["why"], results[0]["why"]


def test_namesake_pages_only_and_short(monkeypatch):
    giacconi = art("Riccardo Giacconi", [("Born", "6 October 1931 Genoa, Italy"), ("Known for", "Astrophysics")], "Riccardo Giacconi (October 6, 1931 – December 9, 2018) was an Italian-American astrophysicist whose biography is tied to the Chandra X-ray Observatory, named in 1998.", *FILL)
    for t, b in {**HARD, "Riccardo Giacconi": giacconi}.items():
        monkeypatch.setitem(WIKI, t, b)
    c, _ = world()
    results, opened = agent(c, "birth year of the astrophysicist Chandra X-ray Observatory is named for biography")
    assert [r["url"].rsplit("/", 1)[-1] for r in results] == ["Subrahmanyan_Chandrasekhar", "Chandra_X-ray_Observatory"]
    assert results[0]["why"].startswith("Born: 19 October 1910") and "named after" in results[1]["why"], results
    results, _ = agent(c, "Chandra X-ray Observatory NASA namesake origin of name")
    assert [r["url"].rsplit("/", 1)[-1] for r in results] == ["Chandra_X-ray_Observatory", "Subrahmanyan_Chandrasekhar"]
    results, opened = agent(c, "Spitzer Space Telescope NASA launch year mission history")
    assert results[0]["why"].startswith("Launch date: 25 August 2003")


BR = "<div><p>The monthly request price is $0.20 per one million requests and the free tier provides 1 million requests per month.<br>Total requests – Free tier requests = monthly billable requests<br><span>3 million requests – 1 million free tier requests = 2 million monthly billable requests</span><br>Monthly request charges = 2M * $0.2/M = $0.40</p></div>"


def test_lambda_facts_come_first_for_each_reader():
    pad = "".join(f"<p>Lambda paragraph {i} about price, cost, requests per month, memory in MB, limits, keys, encryption at rest and patching, at ${i}.00 per million requests.</p>" for i in range(150))
    price = ("<title>AWS Lambda Pricing</title><body><h1>AWS Lambda pricing</h1><h2>Lambda Event Functions Pricing</h2><div>Lambda Event Functions are priced based on the number of requests served and the duration your code runs, measured in GB-seconds. "
             "You choose the memory allocated to your function and get proportional CPU and resources. The free tier includes one million requests and 400,000 GB-seconds per month.</div>" + pad + "<h2>Example 1</h2>" + BR + "</body>")
    quota = "<title>Lambda quotas - AWS Lambda</title><body><h1>Lambda quotas</h1><p>A single function can use up to 10,240 MB of memory.</p>" + pad + tbl("", ["Resource", "Quota"], [("Function memory allocation", "128 MB to 10,240 MB, in 1-MB increments."), ("/tmp directory storage", "Between 512 MB and 10,240 MB")]) + "</body>"
    rest = "<title>Data encryption at rest for AWS Lambda - AWS Lambda</title><body><h1>Data encryption at rest for AWS Lambda</h1><p>AWS Lambda always provides at-rest encryption.</p><p>You can optionally configure Lambda to use a customer managed key to encrypt your <a href='e'>environment variables</a>, <a href='z'>.zip deployment packages</a>, and durable execution data.</p><pre>{ \"kmsKeyArn\": \"arn\" }</pre></body>"
    c, _ = app_with({"https://aws.amazon.com/lambda/pricing/": price, "https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html": quota, "https://docs.aws.amazon.com/lambda/latest/dg/security-encryption-at-rest.html": rest})
    for role, facts in {"finance": ["one million requests", "free tier provides 1 million requests per month"], "engineering": ["Function memory allocation", "10,240 MB"], "security": ["optionally", "customer managed key", "environment variables"]}.items():
        f = post(c, "/find", query="AWS Lambda launch review", role=role, freshness=None)["results"][0]
        i = post(c, "/inspect", url=f["url"], query="AWS Lambda launch review")["outline"][0]
        text = post(c, "/open", url=f["url"], slice_id=i["slice_id"])["content"]
        for x in facts:
            assert x in text[:1100], (role, text[:1300])
        assert facts[0 if role != "security" else 1] in f["why"], (role, f["why"])


# ---- the last two

def test_spitzer_launch_is_said_in_prose(monkeypatch):
    spitzer = art("Spitzer Space Telescope", [("Mission type", "Infrared space telescope"), ("Launch mass", "950 kg"), ("Launch date", "25 August 2003, 05:35:39 UTC"), ("Launch site", "Cape Canaveral SLC-17B")],
                  "The Spitzer Space Telescope, formerly the Space Infrared Telescope Facility (SIRTF), was an infrared space telescope that was active between 2003 and 2020.[5][9] Spitzer was the third space telescope dedicated to infrared astronomy, following IRAS (1983) and ISO (1995–1998).",
                  "Most of the early concepts envisioned repeated flights aboard the NASA Space Shuttle. IRAS was launched in 1983 and carried a helium-cooled telescope for infrared astronomy.",
                  "The contest led to the telescope being named in honor of astronomer Lyman Spitzer. The US$776 million Spitzer was launched on 25 August 2003 at 05:35:39 UTC from Cape Canaveral SLC-17B aboard a Delta II 7920H-9.5 rocket.[17] It was placed into a heliocentric orbit.", *FILL)
    other = art("Space telescope", [], "A space telescope is a telescope in outer space. Suggested by Lyman Spitzer in 1946, the first operational space telescopes with a NASA mission history were launched in 1968 and 1971.", *FILL)
    monkeypatch.setitem(WIKI, "Spitzer Space Telescope", spitzer)
    monkeypatch.setitem(WIKI, "Space telescope", other)
    c, _ = world()
    results, opened = agent(c, "Spitzer Space Telescope NASA launch year mission history")
    assert [r["url"].rsplit("/", 1)[-1] for r in results] == ["Spitzer_Space_Telescope"], results
    assert "Spitzer was launched on 25 August 2003" in opened[0][1] and "Launch date | 25 August 2003" in opened[0][1], opened[0][1]
    assert "1968" not in opened[0][1]


def test_pricing_built_from_tab_panels_in_a_list():
    pad = "".join(f"<p>Paragraph {i} on tiers of duration, requests per month and price, at ${i}.00 per million requests for functions.</p>" for i in range(60))
    price = ("<title>AWS Lambda Pricing</title><body><h1>AWS Lambda pricing</h1><h2>Overview</h2><div>AWS Lambda is a serverless compute service that charges you only for what you use.</div>"
             "<div role='tablist'><button role='tab'>Event Functions</button><button role='tab'>Web Functions</button></div><ul>"
             "<li role='tabpanel'><div><h2>Lambda Event Functions Pricing</h2><div>Lambda Event Functions are priced based on the number of requests served and the duration your code runs. The free tier includes one million requests and 400,000 GB-seconds per month.</div>"
             + pad + "<ul><li><h3>Example 1</h3>" + BR + "<p>" + "More about this example and how it was worked out for the month. " * 30 + "</p></li></ul></div></li>"
             "<li role='tabpanel'><div><h2>Lambda Web Functions Pricing</h2><p>Requests: 5,000,000 × $0.30 per million = $1.50.</p>" + pad + "</div></li></ul></body>")
    rest = "<title>Data encryption at rest for AWS Lambda - AWS Lambda</title><body><h1>Data encryption at rest for AWS Lambda</h1><p>You can optionally configure Lambda to use a customer managed key to encrypt your environment variables.</p></body>"
    c, _ = app_with({"https://aws.amazon.com/lambda/pricing/": price, "https://docs.aws.amazon.com/lambda/latest/dg/security-encryption-at-rest.html": rest,
                     "https://docs.aws.amazon.com/lambda/latest/dg/configuration-envvars-encryption.html": "<title>Securing Lambda environment variables - AWS Lambda</title><body><h1>Securing Lambda environment variables</h1><p>Security at rest is provided.</p></body>"})
    f = post(c, "/find", query="AWS Lambda launch review", role="finance", freshness=None)["results"]
    text = post(c, "/open", url=f[0]["url"], slice_id=post(c, "/inspect", url=f[0]["url"], query="AWS Lambda launch review")["outline"][0]["slice_id"])["content"]
    head = text[:900]
    assert "Lambda Event Functions Pricing]" in head and "free tier includes one million requests and" in head and "[one million = 1,000,000]" in head and "free tier provides 1 million requests per month" in head, head
    assert "[one million = 1,000,000]" in f[0]["why"]
    assert len(post(c, "/find", query="AWS Lambda launch review", role="security", freshness=None)["results"]) == 1


def medals(title, japan, spain):
    return wiki(title, "<h2>Medal table</h2>" + tbl(title, ["Rank", "NOC", "Gold", "Silver", "Bronze", "Total"], [(5, "Japan", 16, *japan, 37), (20, "Spain", 3, *spain, 20)]))


@pytest.mark.parametrize("api_down", [False, True])
def test_medals_of_the_year_asked_for(api_down):
    """The run in which a lookup failed was answered from the all-time table."""
    W = "https://en.wikipedia.org/wiki/"
    pages = {W + "All-time_Olympic_Games_medal_table": medals("All-time Olympic Games medal table", (162, 191), (76, 58)).replace("Medal table</h2>", "Summer Olympics (1896–2024)</h2>"),
             W + "2004_Summer_Olympics_medal_table": medals("2004 Summer Olympics medal table", (9, 12), (11, 6))}
    c, _ = app_with(pages)
    inner = c.app.state.engine.fetcher.get
    from ledger.fetch import FetchResult

    async def get(url, **k):
        if "w/api.php" in url:
            if api_down:
                return FetchResult(url, url, 429, "", "", error_reason="http_429")
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(url).query)
            if "titles" in q:
                have = {u.rsplit("/", 1)[1].replace("_", " ") for u in pages}
                return FetchResult(url, url, 200, "application/json", json.dumps({"query": {"pages": [{"title": t, **({} if t in have else {"missing": True})} for t in q["titles"][0].split("|")]}}))
            return FetchResult(url, url, 200, "application/json", json.dumps({"query": {"search": [{"title": "All-time Olympic Games medal table"}]}}))
        if "bing.com" in url:
            return FetchResult(url, url, 200, "text/xml", f"<rss><channel><item><link>{W}All-time_Olympic_Games_medal_table</link></item></channel></rss>")
        return await inner(url, **k)

    c.app.state.engine.fetcher.get = get
    results, opened = agent(c, "2004 Athens Summer Olympics overall medal table Japan Spain silver bronze medals")
    assert results[0]["url"].endswith("2004_Summer_Olympics_medal_table"), results
    assert "Japan | 9 | 12" in opened[0][1] and "Spain | 11 | 6" in opened[0][1] and "162" not in opened[0][1], opened[0][1]


def test_lambda_first_slice_holds_the_fact_and_no_look_alike():
    import re as _re
    quota = ("<title>Lambda quotas - AWS Lambda</title><body><h1>Lambda quotas</h1><p>Code can run for up to 30 minutes in a single invocation (up to 90 minutes for Lambda Managed Instances functions) and a single function can use up to 10,240 MB of memory.</p>"
             + tbl("", ["Resource", "Quota"], [("Function memory allocation", "128 MB to 10,240 MB, in 1-MB increments.<p><b>Note:</b> Lambda allocates CPU power in proportion to memory. At 1,769 MB, a function has the equivalent of one vCPU.</p>"), ("Function timeout", "1,800 seconds")])
             + tbl("", ["Resource", "Quota"], [("Memory allocated across all MicroVMs", "800 GB")]) + "<p>Memory, CPU and timeout limits of other kinds.</p>" * 40 + "</body>")
    price = ("<title>AWS Lambda Pricing</title><body><svg><title>facebook</title></svg><h1>AWS Lambda pricing</h1><h2>Lambda Event Functions Pricing</h2><div>Lambda Event Functions are priced based on the number of requests served. You choose the memory allocated to your function. "
             "The free tier includes one million requests and 400,000 GB-seconds per month.</div><h2>Example 1</h2>" + BR + "".join(f"<p>Unrelated paragraph {i} about price per month.</p>" for i in range(200)) + "</body>")
    c, _ = app_with({"https://aws.amazon.com/lambda/pricing/": price, "https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html": quota})
    seen = {}
    for role in ("finance", "engineering"):
        f = post(c, "/find", query="AWS Lambda launch review", role=role, freshness=None)["results"][0]
        out = post(c, "/inspect", url=f["url"], query="AWS Lambda launch review")["outline"]
        seen[role] = (f["why"], post(c, "/open", url=f["url"], slice_id=out[0]["slice_id"])["content"])
        assert len(out) > 1  # the wider evidence is still one step away
    why, text = seen["finance"]
    assert "free tier includes one million requests" in why and "facebook" not in text and "2 million" not in text and "3 million" not in text, text
    assert "free tier provides 1 million requests per month" in text
    why, text = seen["engineering"]
    assert "10,240 MB" in why and "function can use up to 10,240 MB of memory" in text and "1,769" not in text and "800 GB" not in text, text


def test_lambda_pages_open_on_the_fact_each_reader_asks_for():
    base = "https://docs.aws.amazon.com/lambda/latest/dg/"
    env = ("<title>Securing Lambda environment variables - AWS Lambda</title><body><h1>Securing Lambda environment variables</h1><h6>Security at rest</h6>"
           "<p>Lambda always provides server-side encryption at rest with an AWS KMS key. By default, Lambda uses an AWS managed key. If this default behavior suits your workflow, you don't need to set up anything else.</p>"
           "<p>If you prefer, you can provide an AWS KMS customer managed key instead. When you use a customer managed key, only users in your account with access to the KMS key can view or manage environment variables on the function.</p>"
           "<ol><li><p>(Optional) Specify your customer managed key for encryption at rest.</p></li></ol></body>")
    rest = "<title>Data encryption at rest for AWS Lambda - AWS Lambda</title><body><h1>Data encryption at rest for AWS Lambda</h1><p>You can optionally configure Lambda to use a customer managed key to encrypt your environment variables.</p></body>"
    limits = "<title>Lambda quotas - AWS Lambda</title><body><h1>Lambda quotas</h1><table><tr><th>Resource</th><th>Quota</th></tr><tr><td>Function memory allocation</td><td>128 MB to 10,240 MB, in 1-MB increments.</td></tr><tr><td>Function timeout</td><td>1,800 seconds</td></tr></table></body>"
    memory = "<title>Configure Lambda Event Function memory - AWS Lambda</title><body><h1>Configure Lambda Event Function memory</h1><p>You can configure memory between 128 MB and 10,240 MB in 1-MB increments.</p></body>"
    q = "AWS Lambda launch review"
    c, _ = app_with({base + "configuration-envvars-encryption.html": env, base + "security-encryption-at-rest.html": rest, base + "gettingstarted-limits.html": limits, base + "configuration-memory.html": memory})

    def first_slices(role):
        got = post(c, "/find", query=q, role=role, freshness=None)["results"]
        return got, [post(c, "/open", url=r["url"], slice_id=post(c, "/inspect", url=r["url"], query=q)["outline"][0]["slice_id"])["content"] for r in got]

    got, text = first_slices("security")
    assert [r["url"].rsplit("/", 1)[1] for r in got] == ["security-encryption-at-rest.html", "configuration-envvars-encryption.html"]
    assert "customer managed key instead" in got[1]["why"] and "environment variables" in got[1]["why"] and len(got[1]["why"]) <= 300
    assert "By default, Lambda uses an AWS managed key" in text[1] and "(Optional) Specify your customer managed key" in text[1] and "environment variables on the function" in text[1]
    assert "optionally configure Lambda to use a customer managed key to encrypt your environment variables" in text[0]
    got, text = first_slices("engineering")
    assert [r["url"].rsplit("/", 1)[1] for r in got] == ["configuration-memory.html", "gettingstarted-limits.html"]
    assert "Function memory allocation | 128 MB to 10,240 MB" in text[1] and "between 128 MB and 10,240 MB" in text[0]


def test_one_release_asked_one_page_returned():
    from test_practice_flow import eol
    page = lambda v, d: f"<title>Go {v} is released! - The Go Programming Language</title><body><h1>Go {v} is released!</h1><p>The Go team</p><p>{d}</p><p>Today the Go team is happy to release Go {v}. You can find its binaries on the download page.</p></body>"
    web = {"https://endoflife.date/api/v1/products/go/": eol(("1.25", "2025-08-12", False), ("1.24", "2025-02-11", False), ("1.23", "2024-08-13", False)),
           "https://go.dev/blog/go1.24": page("1.24", "11 February 2025"), "https://go.dev/blog/go1.23": page("1.23", "13 August 2024")}
    c, _ = app_with(web)
    urls = lambda q: [r["url"] for r in post(c, "/find", query=q, role=None, freshness=None)["results"]]
    assert urls("newest Go first stable feature series release as of March 1 2025 official Go blog") == ["https://go.dev/blog/go1.24"]
    assert urls("previous to newest Go first stable feature series release as of March 1 2025 official Go blog") == ["https://go.dev/blog/go1.23"]
    assert urls("As of March 1, 2025, on what dates did the two newest Go feature series first become stable? Newest first.") == ["https://go.dev/blog/go1.24", "https://go.dev/blog/go1.23"]


def test_holding_that_answers_the_claim_stands_alone():
    from ledger.exact import plain_holding, split_sentences
    from types import SimpleNamespace as NS
    text = ("Consistent with Obleshchenko and Habchy, we hold that there is no constitutional right under the Fifth Amendment to effective assistance of counsel in a removal proceeding. "
            "Removal proceedings are civil; there is no constitutional right to an attorney, so an alien cannot claim constitutionally ineffective assistance of counsel.")
    b, other = NS(text=text, position=34), NS(text="The government responds that an alien has no such right.", position=30)
    picks = [(b, 0), (b, 1), (other, 0)]
    q = "Rafiyev v. Mukasey, 536 F.3d 853 (8th Cir. 2008) Fifth Amendment right to effective assistance of counsel in removal proceedings"
    assert plain_holding(None, q, picks) == picks[:2]
    brown = NS(text='We conclude that in the field of public education the doctrine of "separate but equal" has no place. Separate educational facilities are inherently unequal.', position=1)
    assert plain_holding(None, "Brown v. Board of Education, 347 U.S. 483 (1954) majority opinion racially segregated public school facilities holding", [(brown, 0), (brown, 1)]) == []


def test_open_web_page_lists_only_the_slice_that_answers():
    pad = "".join(f"<h2>Part {i}</h2><p>Paragraph {i} about caches, proxies and other matters of the protocol, long enough to stand as evidence.</p>" for i in range(12))
    spec = ("<title>RFC 9110: HTTP Semantics</title><body><h1>HTTP Semantics</h1><h2>203 Non-Authoritative Information</h2>"
            "<p>The 203 status code indicates that the enclosed content has been modified from that of the origin server's 200 (OK) response by a transforming proxy. Future cache validation requests might only be applicable along the same request path (through the same proxies).</p>"
            "<h2>Message Transformations</h2><p>A transforming proxy modifies messages. Transformations by a proxy are presumed to be desired.</p>" + "<p>A proxy that transforms messages may convert between image formats to save space or to reduce the amount of traffic on a slow link.</p>" * 9 + pad + "</body>")
    c, _ = app_with({"https://www.rfc-editor.org/rfc/rfc9110.html": spec})
    q = "RFC 9110 HTTP semantics proxy transformed success cache validation section"
    f = post(c, "/find", query=q, role=None, freshness=None)["results"]
    i = post(c, "/inspect", url=f[0]["url"], query=q)
    assert len(i["outline"]) == 1 and len(f[0]["why"]) <= 160
    text = post(c, "/open", url=f[0]["url"], slice_id=i["outline"][0]["slice_id"])["content"]
    assert "200 (OK)" in text and "same request path (through the same proxies)" in text and "presumed to be desired" not in text
