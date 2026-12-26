"""Lessons from run 3: near-miss rows, long menus and disagreeing sources."""
import json

from ledger.config import Settings
from ledger.evidence import build_outline, open_evidence
from ledger.exact import deciding_sentences, split_sentences
from ledger.extract import extract_page
from test_practice_flow import BROWN, eol, play, wiki_app
from test_regressions import BASE, app_with, post, sec_web


def lines(html, q, url="https://www.sec.gov/x.htm"):
    page = extract_page(url, url, html, "anonymous", Settings())
    out = build_outline(page, q, lambda p, b: b.text)
    return open_evidence(page, out[0]["slice_id"], q)[1].splitlines()[1:]


STATEMENT = ("<html><body><p>CONSOLIDATED BALANCE SHEETS</p><p>(in millions)</p><table><tr><td></td><td colspan=2>September 30,</td></tr><tr><td>(in millions)</td><td>2023</td><td>2022</td></tr>"
             "<tr><td>Inventories</td><td>6,331</td><td>4,946</td></tr><tr><td>Total current assets</td><td>143,566</td><td>135,405</td></tr>"
             "<tr><td>Total non-current assets</td><td>209,017</td><td>217,350</td></tr><tr><td>Total assets</td><td>352,583</td><td>352,755</td></tr>"
             "<tr><td>Total liabilities and equity</td><td>352,583</td><td>352,755</td></tr></table></body></html>")


def test_only_the_asked_row_and_date():
    q = "Per Acme Corporation's FY2023 Form 10-K Consolidated Balance Sheets, what were Acme's total assets as of September 30, 2023? Answer in millions of dollars."
    assert lines(STATEMENT, q) == ["Total assets — September 30, 2023: 352,583"]


def test_two_rows_two_dates_nothing_else():
    q = "From the Consolidated Balance Sheets in Acme Corporation FY2023 Form 10-K, give Inventories and Total current assets as of September 30, 2023 and September 30, 2022 (in millions of dollars)."
    assert lines(STATEMENT, q) == ["Inventories — September 30, 2023: 6,331; September 30, 2022: 4,946",
                                   "Total current assets — September 30, 2023: 143,566; September 30, 2022: 135,405"]


def test_census_columns():
    t = ("<html><body><h1>2016 Canadian census</h1><h2>Population by province and territory</h2><table><tr><th>Rank</th><th>Province or territory</th><th>Population as of 2016 census</th>"
         "<th>Population as of 2011 census</th><th>Change</th><th>Percent change</th></tr><tr><td>5</td><td><a>Manitoba</a></td><td>1,278,365</td><td>1,208,268</td><td>70,097</td><td>5.8%</td></tr>"
         "<tr><td>6</td><td><a>Saskatchewan</a></td><td>1,098,352</td><td>1,033,381</td><td>64,971</td><td>6.3%</td></tr></table></body></html>")
    q = ("In the 2016 Canadian census table for population by province and territory, what was Saskatchewan's absolute population increase from the previous census? "
         "Give the number of people, not the percentage change or either total.")
    assert lines(t, q, "https://en.wikipedia.org/wiki/2016_Canadian_census") == ["Saskatchewan — Change: 64,971"]
    t2 = ("<html><body><h1>2010 United States census</h1><h2>State rankings</h2><table><tr><th>Rank</th><th>State</th><th>Population as of 2000 census</th><th>Population as of 2010 census</th><th>Change</th></tr>"
          "<tr><td>8</td><td>Michigan</td><td>9,938,444</td><td>9,883,640</td><td>-54,804</td></tr></table></body></html>")
    q2 = "Use the state rankings table in the 2010 United States census. What resident population does it give for Michigan at the 2010 census, rather than at the preceding census?"
    assert lines(t2, q2, "https://en.wikipedia.org/wiki/2010_United_States_census") == ["Michigan — Population as of 2010 census: 9,883,640"]


def test_total_medals_row_is_the_country_not_the_totals_row():
    t = ("<html><body><h1>2000 Summer Olympics medal table</h1><table><caption>2000 Summer Olympics medal table</caption><tr><th>Rank</th><th>NOC</th><th>Gold</th><th>Silver</th><th>Bronze</th><th>Total</th></tr>"
         "<tr><td>21</td><th scope=row><a>Ukraine</a><span> (UKR)</span></th><td>3</td><td>10</td><td>10</td><td>23</td></tr><tr><th colspan=2>Totals (80 entries)</th><td>300</td><td>300</td><td>327</td><td>927</td></tr></table></body></html>")
    q = "In the Sydney 2000 Summer Olympics overall medal table, what is Ukraine's total number of medals? Use the overall country row, not a medal reallocation table or the total for a single medal color."
    assert lines(t, q, "https://en.wikipedia.org/wiki/M") == ["Ukraine (UKR) — Total: 23"]


def test_second_source_must_agree():
    web = sec_web()
    web[f"{BASE}/ibm-20231231_d2.htm"] = web[f"{BASE}/ibm-20231231_d2.htm"].replace("3,333", "9,876")
    c, _ = app_with(web)
    f = post(c, "/find", query="On IBM's Consolidated Balance Sheet at December 31, 2023, what were total current assets? Answer in millions of dollars.", role=None, freshness=None)
    assert len(f["results"]) == 1 and "3,333" in f["results"][0]["why"] and "4,444" not in f["results"][0]["why"]


def _opinion(paras):
    from ledger.extract import extract_json_document
    doc = {"name_abbreviation": "X v. Y", "casebody": {"opinions": [{"type": "majority", "author": "A", "text": "\n".join(paras)},
                                                                 {"type": "dissent", "author": "B", "text": "In my view segregated public schools can provide equal educational facilities under the law."}]}}
    return extract_json_document("u", "u", json.dumps(doc), "anonymous", Settings())


def top_sentences(paras, q, n=6):
    return [split_sentences(b.text)[i] for b, i in deciding_sentences(_opinion(paras), q, n)]


def test_deciding_sentences():
    filler = ["The case was argued twice before the court below and the record is long."] * 5
    q = 'A brief cites A v. B, 347 U.S. 483 (1954) for this claim: "{}" Answer supported or contradicted, and quote the exact sentence from the majority opinion about {}.'
    got = top_sentences(BROWN + filler, q.format("Racially segregated public schools can provide equal educational facilities.", "separate facilities"))
    assert "Separate educational facilities are inherently unequal." in got and not any("In my view" in s for s in got)
    gideon = ["Governments, both state and federal, quite properly spend vast sums of money to establish machinery to try defendants accused of crime. Lawyers to prosecute are everywhere deemed essential to protect the public's interest in an orderly society.",
              "Not only these precedents but also reason and reflection require us to recognize that in our adversary system of criminal justice, any person haled into court, who is too poor to hire a lawyer, cannot be assured a fair trial unless counsel is provided for him. This seems to us to be an obvious truth.",
              "The right of one charged with crime to counsel may not be deemed fundamental and essential to fair trials in some countries, but it is in ours."]
    got = top_sentences(gideon + filler, q.format("An indigent person accused of a crime can be assured a fair trial without being provided a lawyer.", "the link between appointing counsel and a fair trial"))
    assert any("cannot be assured a fair trial unless counsel is provided for him." in s for s in got)
    barnette = ["The Board of Education adopted a resolution ordering that the salute to the flag become a regular part of the program of activities in the public schools.",
                "If there is any fixed star in our constitutional constellation, it is that no official, high or petty, can prescribe what shall be orthodox in politics, nationalism, religion, or other matters of opinion or force citizens to confess by word or act their faith therein."]
    got = top_sentences(barnette + filler, q.format("Public officials can prescribe orthodox political beliefs as long as they do not require a statement under oath.", "the rule about officials prescribing orthodoxy"), 2)
    assert any(s.startswith("If there is any fixed star") for s in got)
    miranda = ["The warning of the right to remain silent must be accompanied by the explanation that anything said can and will be used against the individual in court. This warning is needed in order to make him aware not only of the privilege, but also of the consequences of forgoing it."]
    got = top_sentences(miranda + filler, q.format("To explain the right to remain silent, police need not tell a suspect that their statements can be used against them in court.", "what must accompany the warning of the right to remain silent"), 2)
    assert any(s.endswith("used against the individual in court.") for s in got)


def test_release_date_below_long_menus():
    menu = "<ul>" + "".join(f"<li>Language option {i}</li>" for i in range(45)) + "<li>Updated January 1, 2026</li></ul>"
    page = "<title>Django {v} release notes | Django documentation</title><body>" + menu + "<h1>Django {v} release notes¶</h1><p><em>{d}</em></p><p>Welcome to Django {v}!</p>" + "<p>Long feature text about models and forms and views.</p>" * 5 + "".join(f"<p>Unique feature paragraph {i} describing one change in detail for readers.</p>" for i in range(150)) + "</body>"
    c, _ = app_with({
        "https://endoflife.date/api/v1/products/django/": eol(("5.2", "2025-04-02", True), ("4.2", "2023-04-03", True)),
        "https://docs.djangoproject.com/en/5.2/releases/5.2/": page.replace("{v}", "5.2").replace("{d}", "April 2, 2025"),
        "https://docs.djangoproject.com/en/4.2/releases/4.2/": page.replace("{v}", "4.2").replace("{d}", "April 3, 2023")})
    q = "As of December 31, 2025, when were the newest Django LTS series and the one before it first released? Give both dates, newest first, and cite the official release notes for both."
    seen, _ = play(c, q, top=2)
    assert "April 2, 2025" in seen[0][1] and "April 3, 2023" in seen[1][1]
    f = post(c, "/find", query=q, role=None, freshness=None)["results"]
    assert "2025-04-02" in f[0]["why"] or "April 2, 2025" in f[0]["why"]
    assert f[0]["trust"] >= f[1]["trust"]


def test_person_page_shows_birth_year():
    c = wiki_app({"Eiffel Tower": "<p>The Eiffel Tower is a wrought-iron lattice tower on the Champ de Mars in Paris, France, completed for a fair.</p><p>It is named after the engineer <a href='/wiki/Gustave_Eiffel'>Gustave Eiffel</a>, whose company built it.</p>",
                  "Gustave Eiffel": "<p>Alexandre Gustave Eiffel (15 December 1832 – 27 December 1923) was a French civil engineer. He built many things.</p>" + "".join(f"<p>He was named in year {i} and the tower was named and born again in history {i}.</p>" for i in range(150)),
                  "Statue of Liberty": "<table><tr><th>Dedicated</th><td>October 28, 1886</td></tr></table><p>The Statue of Liberty is a colossal neoclassical sculpture on Liberty Island in New York Harbor, in New York City.</p>" + "<p>Text.</p>" * 200})
    seen, _ = play(c, "Who was the Eiffel Tower named for, in what year was that person born, and how many calendar years separate that birth year from the Statue of Liberty’s dedication year? Give the namesake, both years, and the difference.", top=5)
    text = " ".join(t for _, t in seen)
    assert "1832" in text and "1886" in text


def test_real_world_cup_layout():
    """Section names and columns as on the live 2018 article."""
    def t(h, rows, extra=""):
        head = "".join(f"<th scope=col><abbr title='{b}'>{a}</abbr></th>" for a, b in [("Pos", "Position"), ("Pld", "Played"), ("W", "Won"), ("D", "Drawn"), ("L", "Lost"), ("GF", "Goals for"), ("GA", "Goals against"), ("GD", "Goal difference"), ("Pts", "Points")])
        head = head.replace("<th scope=col><abbr title='Played'>", "<th scope=col>Team</th><th scope=col><abbr title='Played'>")
        return h + "<table class=wikitable><tr>" + head + extra + "</tr>" + "".join("<tr>" + "".join(f"<td>{c}</td>" if i != 1 else f"<th scope=row><a>{c}</a></th>" for i, c in enumerate(r)) + "</tr>" for r in rows) + "</table>"
    html = ("<html><head><title>2018 FIFA World Cup - Wikipedia</title></head><body><h1>2018 FIFA World Cup</h1>"
            + t("<h2>Group stage</h2><h3>Group D</h3>", [(1, "Croatia", 3, 3, 0, 0, 7, 1, "+6", 9), (2, "Argentina", 3, 1, 1, 1, 3, 5, "−2", 4)])
            + t("<h2>Statistics</h2><h3>Tournament ranking</h3>", [(1, "France", 7, 6, 1, 0, 14, 6, "+8", 19, "Champions"), (2, "Croatia", 7, 4, 2, 1, 14, 9, "+5", 14, "Runners-up")], "<th scope=col>Final result</th>") + "</body></html>")
    u = "https://en.wikipedia.org/wiki/2018_FIFA_World_Cup"
    q = "In the 2018 FIFA World Cup final standings table, what number is in Croatia's {} column? Use the full tournament, not only the group stage."
    assert lines(html, q.format("Goals For (GF)"), u) == ["Croatia — GF (Goals for): 14"]
    assert lines(html, q.format("Goals Against (GA)"), u) == ["Croatia — GA (Goals against): 9"]
