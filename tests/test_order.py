"""Order of the first result: release dates, "a choice that rests on a real test", and roles."""
import pytest

from test_practice_flow import app_with, eol, post, site

QUEUE = "Which job queue should we use for about 10,000 small jobs a day on one server? I want a choice that rests on a real test."
ROLES = {"r": "disaster relief coordinator", "e": "planner of a large open-air festival", "t": "local official setting up a community cooking course"}
# (lists that agree with each other, decoys, pages with a real test)
QUEUE_SITES = [([('Job queues compared for 2026',
    '<p>Our pick is Hopper. It has the biggest community and the richest feature set. Runner-up: Lane. Budget choice: '
    'Pocket.</p><table><tr><th>Queue</th><th>Stars</th><th>Score</th></tr><tr><td>Hopper</td><td>31,000</td><td>9.4</td></tr><tr><td>Lane</td><td>18,000</td><td>8.8</td></tr></table>'),
   ('The job queue we recommend for one server', '<p>After reading the docs of eight tools, we recommend Hopper for small jobs. Most reviewers agree. It scales to 1,000,000 jobs a day.</p>'),
   ('Five job queues worth knowing', '<p>Hopper leads again this year. Several other sites also put Hopper first, and so do we. It can process 10,000 jobs a day on one server.</p>')],
  [],
  [('Hopper, Lane and Pocket on a 2-core box',
    '<p>Load: 10,000 jobs of about 2 KB, spread over 24 hours, seven days. Hopper sat at 71% CPU and lost 38 jobs when the disk filled. Pocket stayed at 6% CPU and lost none.</p><p>Limits of this '
    'work: one machine, one job size.</p>'),
   ('What broke when we swapped the queue',
    '<p>Last spring our three-person team moved 10,000 daily jobs from Hopper to Pocket. We kept both running for ten days and counted. Pocket finished 70,211 of 70,211; Hopper finished 70,094.</p>'),
   ('Lab report 14: background job runners',
    '<p>Purpose: find the lightest runner for a single server. Procedure: each runner processed 10,000 jobs, three times. Median completion was 48 ms for Pocket and 65 ms for Hopper.</p>')]),
 ([('Picking a job queue', '<p>For small jobs on one server, go with Hopper. It is mature, fast and well documented, and it is what most teams use for 10,000 jobs a day.</p>'),
   ('Job queue shortlist', '<p>Hopper is first, Lane second, Pocket third. Hopper wins on speed and on ecosystem for one server.</p>'),
   ('Job queue buying advice', '<p>Every list we checked puts Hopper on top for one server and small jobs, so choose Hopper.</p>')],
  [('Image formats timed on a laptop',
    '<p>We measured decode time for four image formats over five runs each. Format A took 13.4 ms, B 17.9 ms, C 22.1 ms and D 41.7 ms. Memory peaked at 83 MB. Raw logs are attached.</p>'),
   ('Hopper documentation: limits', '<p>Hopper is a job queue. Default timeout 30 s, maximum payload 512 KB, retry after 5 minutes, up to 25 times. One server can hold 16 workers.</p>')],
  [('Ten thousand jobs, one modest server',
    "<p>The team at a print shop gave Hopper, Lane and Pocket the same day's work. Pocket used 61 MB and needed no attention. Hopper used 540 MB and stalled twice. Lane never finished.</p>"),
   ('Pocket held up; Hopper did not', '<p>Test date: 4 March. Input: 10,000 thumbnails. Hardware: 1 server, 2 cores. Pocket: 9 min 12 s. Lane: 11 min 40 s. Hopper: 14 min 3 s with 6 failures.</p>'),
   ('Notes on a job queue bake-off',
    '<table><tr><th>Queue</th><th>Finished</th><th>Peak memory</th></tr><tr><td>Pocket</td><td>10,000</td><td>58 MB</td></tr><tr><td>Hopper</td><td>9,981</td><td>488 MB</td></tr></table><p>Jobs were '
    'small e-mails sent from one server.</p>')]),
 ([('Best queues for small teams', '<p>Brisk tops our list for its speed: 25,000 jobs per second. Cobalt follows at 18,000. Dune is simple but slow at 900.</p>'),
   ('Brisk vs Cobalt vs Dune', '<p>Brisk is the modern choice for a job queue on one server. Cobalt is solid. Dune suits hobby projects. Choose Brisk for 10,000 jobs a day.</p>'),
   ('Which queue? Our 2026 guide', '<p>Brisk remains the favourite job queue, with 4.9 out of 5 from 1,284 users. Cobalt has 4.6 and Dune 4.1.</p>')],
  [],
  [('Dune was enough for us',
    '<p>I replaced Brisk with Dune on our only server in May. In the month before, Brisk had used 1.2 GB of memory and dropped 17 jobs of 310,000. In the month after, Dune used 140 MB and dropped '
    'none.</p>'),
   ('A month with three job queues',
    '<p>Each queue got ten days on the same server and the live load of 10,000 jobs a day. Dune: 0 jobs lost, p95 wait 310 ms. Cobalt: 4 lost, 220 ms. Brisk: 29 lost, 95 ms. We chose Dune.</p>'),
   ('Measured: small queues under a small load',
    '<table><tr><th>Name</th><th>CPU</th><th>Lost after power '
    'cut</th></tr><tr><td>Brisk</td><td>34%</td><td>112</td></tr><tr><td>Cobalt</td><td>21%</td><td>9</td></tr><tr><td>Dune</td><td>3%</td><td>0</td></tr></table><p>One server, 10,000 jobs a day for '
    'a week.</p>'),
   ('Job queue test report', '<p>We wanted evidence, not rankings. The test sent 10,000 small jobs through every queue daily. Dune finished all of them; Brisk needed two manual restarts.</p>')])]
KITCHEN_SITES = [{'e': ('Feeding 20,000 people in a field', '<p>Here a mobile kitchen means a serviced trailer behind the food stalls. Count on one per 2,500 ticket holders, a power hook-up and a waste plan.</p>'),
  'g': ('Mobile kitchen: definition', '<p>A mobile kitchen is any kitchen that can be moved. The term covers vehicles, trailers and folding units.</p>'),
  'r': ('Field kitchens after the storm',
        '<p>Here a mobile kitchen means a truck-borne unit that can cook 5,000 hot meals a day where power and water have failed. Check fuel, water tanks and who hands out food at the shelter.</p>'),
  't': ('A kitchen that visits the village hall', '<p>Here a mobile kitchen means a van with six workstations where residents practise recipes with a tutor. The council books it by the week.</p>')},
 {'e': ('Mobile kitchens at events', '<p>Units park near the audience and serve many menus fast. Priority is queue length and noise rules.</p>'),
  'g': ('Mobile kitchens', '<p>A mobile kitchen is a movable place to cook. Types include trucks, trailers, tents and carts.</p>'),
  'r': ('Mobile kitchens in emergencies', '<p>Units arrive within 12 hours and serve evacuees and rescue crews. Priority is volume and safe water.</p>'),
  't': ('Mobile kitchens for teaching', '<p>Units come with small hobs so that adults and children can practise. Priority is safe knives and group size.</p>')},
 {'e': ('Mobile kitchen: festival use', '<p>A food unit placed on a showground. It should pass a gas check and serve long lines at meal times.</p>'),
  'g': ('Mobile kitchen', '<p>A mobile kitchen is a kitchen built to travel. Armies, caterers and schools have all used one.</p>'),
  'r': ('Mobile kitchen: relief use', '<p>A canteen on wheels sent to places hit by fire, quake or flood. It should reach people within a day and keep working without mains power.</p>'),
  't': ('Mobile kitchen: community use', '<p>A set of benches and burners that a neighbourhood centre can borrow. It should be easy to clean and safe for first-time cooks.</p>')},
 {'e': ('Food for a weekend crowd', '<p>A mobile kitchen lets an organiser sell food where there is no building. Plan for access roads, bins, fire lanes and a trading licence.</p>'),
  'r': ('Hot food when the grid is down', '<p>A mobile kitchen lets responders feed survivors before roads reopen. Plan for special diets, clean water and a steady fuel supply.</p>'),
  't': ('Teaching people to cook, anywhere', '<p>A mobile kitchen lets a district run classes in places without a school kitchen. Plan for ten pupils a session, hand washing and allergies.</p>')},
 {'e': ('Kitchens on the showground', '<p>For organisers, a mobile kitchen is a rented unit with its own power needs, a pitch size and a serving rate per hour.</p>'),
  'g': ('What is a mobile kitchen? A short answer', '<p>A mobile kitchen is cooking equipment that moves to where it is needed.</p>'),
  'r': ('When the power is out: kitchens that travel', '<p>For relief work, a mobile kitchen is a vehicle that produces simple hot meals in bulk near a shelter.</p>'),
  't': ('A kitchen for the community centre', '<p>For course organisers, a mobile kitchen is a trolley with a sink and two hobs that fits through a door.</p>')}]


@pytest.mark.parametrize("lists,decoys,tested", [(a, d, m) for a, d, ms in QUEUE_SITES for m in ms])
def test_the_page_with_a_real_test_is_first(lists, decoys, tested):
    pages = {f"p{i}": p for i, p in enumerate(lists + decoys)} | {"tested": tested}
    c, base = site(pages)
    f = post(c, "/find", query=QUEUE, role=None, freshness=None, source={"search_url": base + "search"})
    assert f["results"][0]["url"].endswith("/tested"), [r["url"] for r in f["results"]]


@pytest.mark.parametrize("pages", KITCHEN_SITES)
@pytest.mark.parametrize("key", "ret")
def test_each_role_gets_its_page(pages, key):
    c, base = site(pages)
    f = post(c, "/find", query="what is a mobile kitchen", role=ROLES[key], freshness=None, source={"search_url": base + "search"})
    assert f["results"][0]["url"].endswith("/" + key), [r["url"] for r in f["results"]]


def test_go_dates_come_from_the_byline_in_order():
    menu = "<ul>" + "".join(f"<li>Menu entry {i}</li>" for i in range(40)) + "</ul>"
    page = "<title>Go {v} is released</title><body>" + menu + "<h1>The Go Blog</h1><h1>Go {v} is released</h1><p>A Writer, on behalf of the Go team<br>{d}</p>" + "<p>Long section about tools.</p>" * 80 + "</body>"
    c, _ = app_with({
        "https://endoflife.date/api/v1/products/go/": eol(("1.25", "2025-08-12", False), ("1.24", "2025-02-11", False), ("1.23", "2024-08-13", False)),
        "https://go.dev/blog/go1.24": page.format(v="1.24", d="11 February 2025"),
        "https://go.dev/blog/go1.23": page.format(v="1.23", d="13 August 2024")})
    q = ("As of March 1, 2025, on what dates did the two newest Go feature series first become stable? Give the newest date first and cite "
         "the official Go announcements for the initial releases, not release candidates or update releases.")
    f = post(c, "/find", query=q, role=None, freshness=None)
    assert [(r["url"][-4:], r["date"]) for r in f["results"]] == [("1.24", "2025-02-11"), ("1.23", "2024-08-13")]
    for r, day in zip(f["results"], ("11 February 2025", "13 August 2024")):
        i = post(c, "/inspect", url=r["url"], query=q)
        o = post(c, "/open", url=r["url"], slice_id=i["outline"][0]["slice_id"])
        assert day in o["content"] and "Menu entry" not in o["content"] and o["date"] == r["date"] and len(i["outline"]) == 1
