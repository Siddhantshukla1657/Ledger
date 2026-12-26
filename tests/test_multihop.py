"""The agent's own search strings from a benchmark log, on pages laid out like the live ones."""
import json
from urllib.parse import parse_qs, unquote, urlparse

from ledger.fetch import FetchResult
from test_practice_flow import post
from test_regressions import app_with

LANGS = "".join(f"<li class='interlanguage-link'><a href='https://l{i}.wikipedia.org/wiki/X'>Language {i}</a></li>" for i in range(250))
CITES = "<div class='reflist'><ol class='references'>" + "".join(f"<li>Smith (19{i % 90 + 10}). \"{{t}} born architect designer history year biography\". Press.</li>" for i in range(80)) + "</ol></div>"


def art(title, box, *paras):
    rows = "".join(f"<tr><th>{a}</th><td>{b}</td></tr>" for a, b in box)
    text = "".join(f"<p>{p}</p>" if not p.startswith("<") else p for p in paras)
    return (f"<html><head><title>{title} - Wikipedia</title></head><body><div class='vector-header'><ul><li>Main page</li><li>Contents</li></ul></div>"
            f"<main id='content'><h1 id='firstHeading'>{title}</h1><div id='p-lang-btn'><ul>{LANGS}</ul></div><div id='bodyContent'><div id='siteSub'>From Wikipedia, the free encyclopedia</div>"
            f"<div class='mw-content-ltr mw-parser-output'><div class='hatnote'>For other uses, see {title} (disambiguation).</div><table class='infobox'>{rows}</table>{text}"
            f"{CITES.replace('{t}', title)}<table class='navbox'><tr><th>{title}</th><td>1998 2006 2018 2022</td></tr></table></div></div></main></body></html>")


def link(t, label=None):
    return f"<a href='/wiki/{t.replace(' ', '_')}'>{label or t}</a>"


FILL = [f"The site drew visitors in year {1900 + i}, and its history, engineering and design were described by several writers of the period in detail." for i in range(30)]
WIKI = {
    "Louvre Pyramid": art("Louvre Pyramid", [("Location", "Paris"), ("Completed", "1988"), ("Architect", link("I. M. Pei"))], f"The Louvre Pyramid is a large glass-and-metal entrance designed by the Chinese-American architect {link('I. M. Pei')}. It stands in the main courtyard of the Louvre.", *FILL),
    "I. M. Pei": art("I. M. Pei", [("Born", "Ieoh Ming Pei April 26, 1917 Canton, China"), ("Died", "May 16, 2019 New York City"), ("Occupation", "Architect")], "Ieoh Ming Pei (April 26, 1917 – May 16, 2019) was a Chinese-American architect. Born in Canton, he drew inspiration from the garden villas at Suzhou.", "The opening of the Louvre Pyramid coincided with four other projects on which Pei had been working, prompting a critic to declare 1989 the year of Pei.", *FILL),
    "Louvre": art("Louvre", [("Established", "10 August 1793")], "The Louvre is a national art museum in Paris, France, and one of the most famous museums in the world today.", *FILL),
    "Musée d'Orsay": art("Musée d'Orsay", [("Established", "1986"), ("Location", "Paris")], "The Musée d'Orsay is a museum in Paris, France, on the Left Bank of the Seine, in the former Gare d'Orsay railway station.", "The museum was officially opened in December 1986 by President François Mitterrand.", *FILL),
    "Eiffel Tower": art("Eiffel Tower", [("Named after", link("Gustave Eiffel")), ("Opening", "15 May 1889"), ("Architect", link("Stephen Sauvestre"))], f"The Eiffel Tower is a wrought-iron lattice tower in Paris, France. It is named after the engineer {link('Gustave Eiffel')}, whose company designed and built it.", *FILL),
    "Gustave Eiffel": art("Gustave Eiffel", [("Born", "Alexandre Gustave Bonickhausen dit Eiffel 15 December 1832 Dijon, France"), ("Died", "27 December 1923")], "Alexandre Gustave Eiffel (15 December 1832 – 27 December 1923) was a French civil engineer. He is best known for the Eiffel Tower.", *FILL),
    "Statue of Liberty": art("Statue of Liberty", [("Location", "Liberty Island"), ("Dedicated", "October 28, 1886"), ("Governing body", "U.S. National Park Service")], "The Statue of Liberty is a colossal neoclassical sculpture on Liberty Island in New York Harbor. The statue was dedicated on October 28, 1886.", *FILL),
    "Brooklyn Bridge": art("Brooklyn Bridge", [("Designer", link("John A. Roebling")), ("Opened", "May 24, 1883")], f"The Brooklyn Bridge is a hybrid cable-stayed suspension bridge in New York City, designed by {link('John A. Roebling')}. The project's chief engineer, his son {link('Washington Roebling')}, contributed further design work.", *FILL),
    "John A. Roebling": art("John A. Roebling", [("Born", "Johann August Röbling June 12, 1806 Mühlhausen"), ("Died", "July 22, 1869")], "John Augustus Roebling (June 12, 1806 – July 22, 1869) was a German-born American civil engineer. He designed and built wire rope suspension bridges.", *FILL),
    "Washington Roebling": art("Washington Roebling", [("Born", "May 26, 1837")], "Washington Augustus Roebling (May 26, 1837 – July 21, 1926) was an American civil engineer who supervised the construction of the Brooklyn Bridge, designed by his father John A. Roebling.", *FILL),
    "Golden Gate Bridge": art("Golden Gate Bridge", [("Opened", "May 27, 1937"), ("Designer", link("Joseph Strauss"))], "The Golden Gate Bridge is a suspension bridge spanning the Golden Gate, the strait connecting San Francisco Bay and the Pacific Ocean.", "Official invitation to the opening of the bridge. This copy was sent to the City of Seattle.", *FILL),
    "Chandra X-ray Observatory": art("Chandra X-ray Observatory", [("Names", "Advanced X-ray Astrophysics Facility"), ("Launch date", "July 23, 1999")], f"The Chandra X-ray Observatory is a Flagship-class space telescope launched aboard the Space Shuttle Columbia during STS-93 by NASA on July 23, 1999. It is named after the astrophysicist {link('Subrahmanyan Chandrasekhar')}.", *FILL),
    "Subrahmanyan Chandrasekhar": art("Subrahmanyan Chandrasekhar", [("Born", "19 October 1910 Lahore"), ("Died", "21 August 1995")], "Subrahmanyan Chandrasekhar (19 October 1910 – 21 August 1995) was an Indian-American theoretical physicist who made significant contributions to stellar structure.", *FILL),
    "Spitzer Space Telescope": art("Spitzer Space Telescope", [("Mission type", "Infrared space telescope"), ("Launch date", "25 August 2003, 05:35:39 UTC")], "The Spitzer Space Telescope was an infrared space telescope launched in 2003, that was deactivated when operations ended on 30 January 2020.", *FILL),
    "Harvard University": art("Harvard University", [("Motto", "Veritas"), ("Established", "October 28, 1636")], "Harvard University is a private Ivy League research university in Cambridge, Massachusetts, United States.", *FILL),
    "British Columbia": art("British Columbia", [("Capital", "Victoria")], f"British Columbia is the westernmost province of Canada, on the Pacific coast. The {link('Fraser River')} is the longest river within British Columbia, and many others drain the interior.", *FILL),
    "Fraser River": art("Fraser River", [("Etymology", "Simon Fraser"), ("Length", "1,375 km")], f"The Fraser River is the longest river within British Columbia, Canada, rising at Fraser Pass. The river is named after {link('Simon Fraser (explorer)', 'Simon Fraser')}, who led an expedition in 1808.", *FILL),
    "Simon Fraser (explorer)": art("Simon Fraser (explorer)", [("Born", "20 May 1776 Mapletown, New York"), ("Died", "18 August 1862")], "Simon Fraser (20 May 1776 – 18 August 1862) was a Canadian explorer and fur trader who charted much of what is now British Columbia.", *FILL),
    "Speer: Hitler's Architect": art("Speer: Hitler's Architect", [("Author", "Martin Kitchen")], "Speer: Hitler's Architect is a biography by the historian Martin Kitchen, first published by a university press in the year 2015.", *FILL),
    "International Committee of the Red Cross": art("International Committee of the Red Cross", [("Founded", "17 February 1863")], "The International Committee of the Red Cross is a humanitarian organization based in Geneva, Switzerland. It has won three Nobel Peace Prizes, in 1917, 1944 and 1963.", *FILL),
    "Nobel Peace Prize": art("Nobel Peace Prize", [("First award", "10 December 1901")], "The Nobel Peace Prize is one of the five Nobel Prizes established by the will of Alfred Nobel, a Swedish industrialist and inventor.", *FILL),
}
for name, born, what in [("Henry Dunant", "8 May 1828 Geneva", "a Swiss humanitarian"), ("Frédéric Passy", "20 May 1822 Paris", "a French economist"), ("William Shockley", "February 13, 1910 London", "an American physicist"),
                         ("Walter Brattain", "February 10, 1902 Amoy, China", "an American physicist"), ("John Bardeen", "May 23, 1908 Madison", "an American physicist"), ("Marie Curie", "7 November 1867 Warsaw", "a physicist and chemist"),
                         ("Irène Joliot-Curie", "12 September 1897 Paris", "a French chemist"), ("Frédéric Joliot-Curie", "19 March 1900 Paris", "a French chemist"), ("Alexander Fleming", "6 August 1881 Darvel", "a Scottish physician"),
                         ("Ernst Chain", "19 June 1906 Berlin", "a biochemist"), ("Howard Florey", "24 September 1898 Adelaide", "an Australian pharmacologist")]:
    WIKI[name] = art(name, [("Born", born)], f"{name} (born {born}) was {what} and a laureate of the Nobel Prize, remembered for work that shaped the field.", *FILL)

QID = {"Louvre Pyramid": ("Q1", {"P84": ["Q101"]}), "Eiffel Tower": ("Q2", {"P138": ["Q102"], "P84": ["Q108"]}), "Brooklyn Bridge": ("Q3", {"P84": ["Q103"], "P631": ["Q104"]}),
       "Chandra X-ray Observatory": ("Q4", {"P138": ["Q105"]}), "Fraser River": ("Q5", {"P138": ["Q106"]})}
PEOPLE = {"Q101": "I. M. Pei", "Q102": "Gustave Eiffel", "Q103": "John A. Roebling", "Q104": "Washington Roebling", "Q105": "Subrahmanyan Chandrasekhar", "Q106": "Simon Fraser (explorer)", "Q108": "Stephen Sauvestre"}


def claim(q):
    return {"rank": "normal", "mainsnak": {"datavalue": {"value": {"id": q}}}}


def wikidata(params):
    if "titles" in params:
        ents = {QID[t][0]: {"claims": {p: [claim(q) for q in v] for p, v in QID[t][1].items()}, "sitelinks": {"enwiki": {"title": t}}} for t in params["titles"][0].split("|") if t in QID}
        return {"entities": ents or {"-1": {"missing": ""}}}
    return {"entities": {q: {"claims": {"P31": [claim("Q5")]}, "sitelinks": {"enwiki": {"title": PEOPLE[q]}}} for q in params["ids"][0].split("|")}}


def laureate(name, city, country, year, gender, prizes, city_now=None, org=False):
    def prize(y, cat, why):
        slug = {"Physics": "physics", "Chemistry": "chemistry", "Peace": "peace", "Physiology or Medicine": "medicine"}[cat]
        return {"awardYear": str(y), "category": {"en": cat}, "motivation": {"en": why},
                "links": [{"class": ["laureate facts"], "href": f"https://www.nobelprize.org/prizes/{slug}/{y}/{name.split()[-1].lower()}/facts/"}, {"class": ["prize summary"], "href": "x"}]}
    out = {"nobelPrizes": [prize(*p) for p in prizes], "wikipedia": {"english": "https://en.wikipedia.org/wiki/" + name.replace(" ", "_")}}
    if org:
        return {**out, "orgName": {"en": name}}
    return {**out, "gender": gender, "fullName": {"en": name}, "knownName": {"en": name}, "birth": {"year": str(year), "place": {"city": {"en": city}, "country": {"en": country}, "cityNow": {"en": city_now or city}}}}


TRANS = (1956, "Physics", "for their researches on semiconductors and their discovery of the transistor effect")
RAD = (1935, "Chemistry", "in recognition of their synthesis of new radioactive elements")
PEN = (1945, "Physiology or Medicine", "for the discovery of penicillin and its curative effect in various infectious diseases")
LAUREATES = [
    laureate("William Shockley", "London", "United Kingdom", 1910, "male", [TRANS]), laureate("Walter Brattain", "Amoy", "China", 1902, "male", [TRANS], "Xiamen"),
    laureate("John Bardeen", "Madison, WI", "USA", 1908, "male", [TRANS, (1972, "Physics", "for their jointly developed theory of superconductivity, usually called the BCS-theory")]),
    laureate("Leon Cooper", "New York, NY", "USA", 1930, "male", [(1972, "Physics", "for their jointly developed theory of superconductivity, usually called the BCS-theory")]),
    laureate("Heike Kamerlingh Onnes", "Groningen", "the Netherlands", 1853, "male", [(1913, "Physics", "for his investigations on the properties of matter at low temperatures")]),
    laureate("Henry Dunant", "Geneva", "Switzerland", 1828, "male", [(1901, "Peace", "for his humanitarian efforts to help wounded soldiers and create international understanding")]),
    laureate("Frédéric Passy", "Paris", "France", 1822, "male", [(1901, "Peace", "for his lifelong work for international peace conferences, diplomacy and arbitration")]),
    laureate("Léon Jouhaux", "Paris", "France", 1879, "male", [(1951, "Peace", "for having devoted his life to the fight against war through the promotion of social justice")]),
    laureate("Élie Ducommun", "Geneva", "Switzerland", 1833, "male", [(1902, "Peace", "for his untiring and skilful directorship of the Bern Peace Bureau")]),
    laureate("International Committee of the Red Cross", "", "", 0, "", [(1917, "Peace", "for the efforts to take care of wounded soldiers"), (1944, "Peace", "for the great work it has performed during the war"), (1963, "Peace", "for promoting the principles of the Geneva Convention")], org=True),
    laureate("League of Red Cross Societies", "", "", 0, "", [(1963, "Peace", "for promoting the principles of the Geneva Convention and cooperation with the UN")], org=True),
    laureate("Marie Curie", "Warsaw", "Russian Empire", 1867, "female", [(1911, "Chemistry", "in recognition of her services by the discovery of the elements radium and polonium, by the isolation of radium and the study of its nature")]),
    laureate("Irène Joliot-Curie", "Paris", "France", 1897, "female", [RAD]), laureate("Frédéric Joliot", "Paris", "France", 1900, "male", [RAD]),
    laureate("Alexander Fleming", "Lochfield", "Scotland", 1881, "male", [PEN]), laureate("Ernst Chain", "Berlin", "Germany", 1906, "male", [PEN]), laureate("Howard Florey", "Adelaide", "Australia", 1898, "male", [PEN]),
]


def facts(p, z):
    name = (p.get("fullName") or p.get("orgName"))["en"]
    place = (p.get("birth") or {}).get("place") or {}
    born = f"<p><strong>Born:</strong> 1 May {p['birth']['year']}, {place['city']['en']}, {place['country']['en']}</p>" if place else ""
    return (f"<html><head><title>{name} – Facts - NobelPrize.org</title></head><body><ul>" + "".join(f"<li><a href='/p{i}'>Menu item {i}</a></li>" for i in range(60)) + f"</ul><main><h1>{name} Facts</h1><p>{name}<br>The Nobel Prize in {z['category']['en']} {z['awardYear']}</p>{born}"
            f"<p><strong>Prize motivation:</strong> “{z['motivation']['en']}”</p><p>Prize share: 1/2</p><h2>Life</h2><p>A short account of the life of the laureate, from school to first post, with the family background of the time.</p>"
            + "<p>In the years that followed the work was taken up elsewhere, and the prize committee described how the ideas gained acceptance.</p>" * 70
            + "<h3>Play a game!</h3></main><footer><p>Copyright © Nobel Prize Outreach 2026</p></footer></body></html>")


FACTS = {next(lk["href"] for lk in z["links"] if lk["class"] == ["laureate facts"]): facts(p, z) for p in LAUREATES for z in p["nobelPrizes"]}


def world(extra=None):
    c, calls = app_with({"https://en.wikipedia.org/wiki/" + t.replace(" ", "_"): b for t, b in WIKI.items()} | FACTS | (extra or {}))
    inner = c.app.state.engine.fetcher.get

    async def get(url, **k):
        q = parse_qs(urlparse(url).query)
        data = None
        if "wikidata.org" in url:
            data = wikidata(q)
        elif "api.nobelprize.org" in url:
            code = {"phy": "Physics", "che": "Chemistry", "pea": "Peace", "med": "Physiology or Medicine"}.get(q.get("nobelPrizeCategory", [""])[0])
            hit = [p for p in LAUREATES if not code or any(z["category"]["en"] == code for z in p["nobelPrizes"])]
            data = {"laureates": hit, "meta": {"count": len(hit)}}
        elif "titles=" in url:
            data = {"query": {"pages": [{"title": n, **({} if n in WIKI else {"missing": True})} for n in q["titles"][0].split("|")]}}
        elif "srsearch=" in url:
            words = set(q["srsearch"][0].lower().replace('"', "").split()) - {"or"}
            score = {t: sum(w in (t + b[b.index("mw-parser"):]).lower() for w in words) + 3 * sum(w in t.lower() for w in words) for t, b in WIKI.items()}
            data = {"query": {"search": [{"title": t} for t in sorted(score, key=lambda t: -score[t])[:3]]}}
        if data is not None:
            calls.append(url)
            return FetchResult(url, url, 200, "application/json", json.dumps(data))
        return await inner(url, **k)

    c.app.state.engine.fetcher.get = get
    return c, calls


def agent(c, q, role=None, opens=3):
    """Like the benchmark agent: search, then open the first slice of the first three results."""
    f = post(c, "/find", query=q, role=role, freshness=None)
    out = []
    for r in f["results"][:opens]:
        i = post(c, "/inspect", url=r["url"], query=q)
        if i["outline"]:
            out.append((unquote(r["url"]), post(c, "/open", url=r["url"], slice_id=i["outline"][0]["slice_id"])["content"]))
    return f["results"], out


# (search string, page that must be first or None, facts the opened slices must hold, facts the FIRST slice must hold)
STEPS = [
    ("Harvard University year founded history", "Harvard_University", ["1636"], ["1636"]),
    ("longest river entirely within British Columbia namesake explorer", None, ["Simon Fraser"], []),
    ("biography birth year of the explorer the longest river entirely within British Columbia is named for", "Simon_Fraser", ["1776"], ["1776"]),
    ("Eiffel Tower Paris namesake engineer history", "Eiffel_Tower", ["Gustave Eiffel"], ["Gustave Eiffel"]),
    ("biography birth year of the engineer the Eiffel Tower is named for", "Gustave_Eiffel", ["1832"], ["1832"]),
    ("Statue of Liberty dedication year National Park Service history", "Statue_of_Liberty", ["October 28, 1886"], ["1886"]),
    ("Chandra X-ray Observatory NASA namesake origin of name", "Chandra_X-ray", ["Subrahmanyan Chandrasekhar"], ["Chandrasekhar"]),
    ("birth year of the astrophysicist Chandra X-ray Observatory is named for biography", "Subrahmanyan_Chandrasekhar", ["1910"], ["1910"]),
    ("Spitzer Space Telescope NASA launch year mission history", "Spitzer", ["25 August 2003"], ["2003"]),
    ("Louvre glass entrance pyramid architect design", "Louvre", ["I. M. Pei"], []),
    ("biography birth year of the architect who designed the Louvre Pyramid", "I._M._Pei", ["1917"], ["1917"]),
    ("Musée d'Orsay officially opened as museum year history", "Musée_d'Orsay", ["1986"], ["1986"]),
    ("Brooklyn Bridge original designer father of chief engineer", "Brooklyn_Bridge", ["Roebling"], ["John A. Roebling"]),
    ("biography birth year of the original Brooklyn Bridge designer", "John_A._Roebling", ["1806"], ["1806"]),
    ("Golden Gate Bridge opening year bridge history", "Golden_Gate_Bridge", ["May 27, 1937"], ["1937"]),
    ("first Nobel Peace Prize Geneva born Red Cross founder birth award year", "dunant", ["1828", "1901"], ["1828", "1901"]),
    ("first Nobel Peace Prize Paris born co-recipient Paris birth arbitration", "passy", ["1822", "1901"], ["1822", "1901"]),
    ("International Committee of the Red Cross first Nobel Peace Prize before joint award", "peace/1917", ["1917"], ["1917"]),
    ("Nobel transistor effect physics London born laureate birth and award year", "shockley", ["1910", "1956"], ["1910", "1956"]),
    ("Nobel transistor effect physics Amoy born co-laureate birth", "brattain", ["1902"], ["1902"]),
    ("Nobel transistor co-laureate later physics prize BCS superconductivity year", "bardeen", ["1972"], ["1972", "John Bardeen"]),
    ("Nobel chemistry isolating radium scientist prize year", "curie", ["Marie Curie", "1911"], ["1911"]),
    ("Nobel chemistry daughter synthesis of new radioactive elements prize year", "joliot-curie", ["1935"], ["Irène Joliot-Curie", "1935"]),
    ("Nobel chemistry synthesis of new radioactive elements son-in-law co-laureate birth year", "joliot/", ["1900"], ["Frédéric Joliot", "1900"]),
    ("Nobel medicine penicillin Scottish-born discoverer birth year", "fleming", ["1881"], ["1881"]),
    ("Nobel medicine penicillin Berlin-born co-laureate birth year", "chain", ["1906"], ["1906"]),
    ("Nobel medicine penicillin Adelaide-born co-laureate birth year", "florey", ["1898"], ["1898"]),
]


def check(step):
    c, _ = world()
    q, first, anywhere, in_first = step
    results, opened = agent(c, q)
    urls = [unquote(r["url"]) for r in results]
    problems = []
    if first and (not urls or first.lower() not in urls[0].lower()):
        problems.append(f"first result {urls[:3]}")
    text = "\n".join(t for _, t in opened)
    problems += [f"missing {f!r}" for f in anywhere if f not in text]
    problems += [f"first slice lacks {f!r}" for f in in_first if not opened or f not in opened[0][1]]
    return problems, opened


def test_every_logged_search_opens_the_fact():
    bad = {s[0]: p for s in STEPS if (p := check(s)[0])}
    assert not bad, bad
