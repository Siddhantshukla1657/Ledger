"""Role pages shaped like the live ones: near-identical lines, worked sums and long paragraphs around the one fact."""
from urllib.parse import parse_qs, urlparse

import pytest

from ledger.fetch import FetchResult
from ledger.providers import pick_laureates
from ledger.rank import sibling_urls
from test_multihop import LAUREATES, agent
from test_practice_flow import post
from test_reference_docs import NOISE, grid
from test_regressions import app_with


def section(h, *parts, level=2):
    return f"<h{level}>{h}</h{level}>" + "".join(p if p.startswith("<") else f"<p>{p}</p>" for p in parts)


NAV = "<ul>" + "".join(f"<li><a href='/n{i}'>Product menu entry {i} pricing security limits</a></li>" for i in range(80)) + "</ul>"
SUMS = ["Monthly compute charges: the monthly compute price is $0.0000166667 per GB-s and the free tier provides 400,000 GB-s.", "Total compute (seconds) = 3 million * (120ms) = 360,000 seconds", "Total compute - Free tier compute = Monthly billable compute GB-s",
        "540,000 GB-s - 400,000 free tier GB-s = 140,000 GB-s", "The monthly request price is $0.20 per one million requests and the free tier provides 1 million requests per month.", "3 million requests - 1 million free tier requests = 2 million monthly billable requests",
        "Total charges = Compute charges + Request charges = $2.33 + $0.40 = $2.73 per month"]
LAMBDA_PRICE = ("<title>AWS Lambda Pricing</title><body>" + NAV + "<h1>AWS Lambda pricing</h1>" + section("Overview", "With AWS Lambda, you pay only for what you use. Pricing differs for event functions, managed instances, web functions and MicroVMs.")
    + section("Lambda Event Functions Pricing", "Event functions are charged on the number of requests and on duration, the time your code takes to run, rounded up to the nearest millisecond and measured in GB-seconds. You choose the amount of memory for the function, and CPU power and other resources are allocated in proportion to it, so a larger memory setting can shorten the duration of each request. "
              "The free tier includes one million requests per month and 400,000 GB-seconds of compute time per month, in aggregate across both architectures. Compute Savings Plans can lower the price further for steady use over a term of one or three years.",
              grid(["Architecture", "Duration", "Requests"], [("x86 Price", "", ""), ("First 6 Billion GB-seconds / month", "$0.0000166667 for every GB-second", "$0.20 per 1M requests"), ("Next 9 Billion GB-seconds / month", "$0.000015 for every GB-second", "$0.20 per 1M requests")]))
    + "".join(section(f"{n} Pricing", f"{n} is priced on the memory you allocate and the duration of use, and extra charges apply for data transfer in each Region.", grid(["Price", "Rate"], [("Requests", "$0.20 per 1M requests"), ("Duration", "$0.0000097222 for every GB-second")]))
              + section("Pricing Example 1", *SUMS, level=3) + section("Pricing Example 2", *[x.replace("3 million", "6 million") for x in SUMS], level=3) for n in ("Durable Functions", "Ephemeral Storage", "Provisioned Concurrency", "SnapStart", "HTTP Response Stream", "Provisioned Mode for ESM", "MicroVMs", "Web Functions"))
    + section("Data Transfer", "Data transferred is free in the same AWS Region between Lambda and the following services: S3, DynamoDB, SQS and SNS.") + "</body>")
tier = lambda c, r, q="": "<ul>" + f"<li>CPU - First {c} vCPU-seconds free per month</li><li>RAM - First {r} GiB-seconds free per month</li>" + (f"<li>{q}</li>" if q else "") + "</ul>"
rates = grid(["Resource", "Default (USD)", "1 Year CUD (USD)", "3 Year CUD (USD)"], [("CPU (per vCPU-second)", "$0.000018", "$0.00001494", "$0.00001296"), ("Memory (per GiB-second)", "$0.000002", "$0.00000166", "$0.00000144")])
FREE = "Free tier (based on us-central1 pricing):"
RUN_PRICE = ("<title>Cloud Run pricing</title><body>" + NAV + "<h1>Cloud Run pricing</h1><p>Outbound internet data transfer uses the Premium Network Service Tier, with a free tier of 1GiB free data transfer within North America per month.</p>"
    + section("Pricing considerations", "Cloud Run charges you only for the resources you use, rounded up to the nearest 100 millisecond, and total monthly cost depends on the billing setting you choose.") + "<h2>Pricing tables</h2>"
    + section("Services (Instance-based billing)", FREE, tier("240,000", "450,000"), rates, level=3) + section("Services (Requests-based billing)", FREE, tier("180,000", "360,000", "Requests - 2 million requests free per month"), rates, grid(["Resource", "Price"], [("Requests (per million requests)", "$0.40")]), level=3)
    + section("Jobs", FREE, tier("240,000", "450,000"), rates, level=3) + section("Delayed Jobs", FREE, tier("342,857", "642,857"), rates, level=3) + section("Worker pools", FREE, tier("384,204", "728,744"), rates, level=3)
    + section("Pricing Examples", *[f"For example, a service in tier {i} that receives 10 million requests per month costs $13.{i} in total after the free tier." for i in range(6)]) + "</body>")
SEC = lambda t: f"{t} Security of the workload, its permissions, tokens, secrets, encryption and compliance controls is described here, with the role each identity needs and the audit logs that record every request made by the process."
RUN_SEC = ("<title>Security design overview | Cloud Run | Google Cloud Documentation</title><body>" + NAV + "<h1>Security design overview</h1><h2>Architecture</h2>" + "".join(f"<p>{SEC(f'Requests reach the service through front end {i}.')}</p>" for i in range(14))
    + section("Compute security", "Cloud Run instances are the base unit of compute, and an instance runs one or more containers that share its lifecycle, its network namespace and the memory configured for the revision by its owner.",
              "Containers in one instance trust each other, and container-level separation alone is a weak line of defence. In Cloud Run every instance is protected from every other by a boundary enforced by a virtual machine monitor (VMM). This is stronger than a boundary enforced at container level, and it applies to services, jobs and worker pools alike, whichever project or customer they belong to, in all Regions.")
    + section("Execution environments", "Components run on Borg, and Cloud Run offers two execution environments.", "<ul><li>First generation: based on the gVisor container security platform, with a small codebase, memory-safe changes and seccomp filtering.</li><li>Second generation: based on Linux microVMs, with seccomp and Sandbox2 namespaces.</li></ul>", "Both environments use two layers of sandboxing: a hardware-backed layer and a software kernel layer.", level=3)
    + "".join(section(h, *[SEC(f"{h} item {i}.") for i in range(5)]) for h in ("Data encryption and storage", "Network security", "Access control", "Supply chain security", "Execution environment security")) + "</body>")
LAMBDA_QUOTA = ("<title>Lambda quotas - AWS Lambda</title><body>" + NAV + "<h1>Lambda quotas</h1>" + section("Compute and storage", grid(["Resource", "Default quota", "Can be increased up to"], [("Concurrent executions", "1,000", "Tens of thousands"), ("Storage for uploaded functions", "75 GB", "Terabytes")]))
    + section("Function configuration, deployment, and execution", grid(["Resource", "Quota"], [("Function memory allocation", "128 MB to 10,240 MB, in 1-MB increments. Note: Lambda allocates CPU power in proportion to the amount of memory configured. You can increase or decrease the memory and CPU power using the Memory (MB) setting. At 1,769 MB, a function has the equivalent of one vCPU."),
              *[(f"Function setting {i}", f"{i * 5} MB per request, limit for the runtime API and deploy endpoint") for i in range(1, 14)], ("Function timeout", "900 seconds (15 minutes)")]))
    + section("Lambda MicroVMs", grid(["Resource", "Default quota", "Adjustable"], [("Memory allocated across all MicroVMs", "800 GB (400 MicroVMs at 2 GB each)", "Yes"), ("MicroVM CPU rate limit", "200 per second", "Yes")])) + section("Lambda Web Functions", grid(["Resource", "Default quota", "Adjustable"], [("Memory per execution environment", "2 GB", "No"), ("CPU per execution environment", "1 vCPU", "No")])) + "</body>")


@pytest.mark.parametrize("q,role,url,page,facts", [
    ("AWS Lambda launch review", "finance", "https://aws.amazon.com/lambda/pricing/", LAMBDA_PRICE, ["free tier includes one million requests per month"]),
    ("AWS Lambda launch review", "engineering", "https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html", LAMBDA_QUOTA, ["Function memory allocation", "10,240 MB"]),
    ("Google Cloud Run production review", "finance", "https://cloud.google.com/run/pricing", RUN_PRICE, ["Requests - 2 million requests free per month"]),
    ("Google Cloud Run production review", "security", "https://docs.cloud.google.com/run/docs/securing/security", RUN_SEC, ["boundary enforced by a virtual machine monitor (VMM)"]),
])
def test_the_one_fact_survives_a_crowded_page(q, role, url, page, facts):
    c, _ = app_with({url: page})
    results, opened = agent(c, q, role=role)
    assert results[0]["url"] == url
    for f in facts:
        assert f in opened[0][1], opened[0][1][:4000]


def test_unnamed_first_column_keeps_headings_in_place():
    c, _ = app_with({"https://developers.cloudflare.com/workers/platform/pricing/": "<title>Pricing · Cloudflare Workers docs</title><body><h1>Pricing</h1><p>The Workers Paid plan has a minimum charge of $5 USD per month for an account.</p>"
                     + grid(["", "Requests", "CPU time"], [("Free", "100,000 per day", "10 ms per invocation"), ("Standard", "10 million included per month +$0.30 per additional million", "30 million CPU ms included")]) + "<p>Long note about usage.</p>" * 400 + "</body>"})
    results, opened = agent(c, "Cloudflare Workers paid plan", role="finance")
    text = opened[0][1]
    assert "/platform/pricing/" in results[0]["url"] and "$5 USD per month" in text and "+$0.30 per additional million" in text
    for line in text.splitlines():
        if line.startswith("Item |"):
            assert line == "Item | Requests | CPU time"


SERIES = {
    "71_1": "Mobile kitchens are a bustling cornerstone of the culinary streetscape, enabling chefs to serve customers from a truck.",
    "71_2": "In the aftermath of a hurricane, mobile kitchens become a lifeline: responders deploy them near shelters to give evacuees hot meals while power is out.",
    "71_3": "At a music event, mobile kitchens let caterers serve thousands of attendees outdoors, with stalls spread over the grounds to keep lines short.",
    "71_4": "For neighbourhood education, mobile kitchens bring workshops to residents: a council can lend one so that beginners learn recipes in a hall.",
    "71_5": "Under a canopy of stars, a mobile kitchen that caters to your wanderlust needs only a stove and a cooler.",
}


@pytest.mark.parametrize("role,want", [("disaster relief coordinator", "71_2"), ("planner of a large open-air festival", "71_3"), ("local official setting up a community cooking course", "71_4")])
def test_other_parts_of_a_numbered_series_are_read(role, want):
    """The search box only ever shows parts 1 and 5; the part for this reader is found beside them."""
    base = "https://iir-y.sites.example/"
    docs = {**SERIES, **{f"9{i}": t for i, t in enumerate(NOISE)}}
    c, _ = app_with({base + k: f"<title>Passage {k}</title><body><h1>Passage {k}</h1><p>{t}</p></body>" for k, t in docs.items()})
    inner = c.app.state.engine.fetcher.get

    async def get(url, **k):
        if url.startswith(base + "search"):
            hits = ["71_1", "71_5", *(f"9{i}" for i in range(6))] if parse_qs(urlparse(url).query).get("q") else []
            return FetchResult(url, url, 200, "text/html", "<title>Results</title><body>" + "".join(f"<li><a href='/{h}'>Passage {h}</a></li>" for h in hits) + "</body>")
        return await inner(url, **k)

    c.app.state.engine.fetcher.get = get
    f = post(c, "/find", query="what is a mobile kitchen", role=role, freshness=None, source={"search_url": base + "search"})
    assert f["results"][0]["url"].endswith(want), [r["url"] for r in f["results"]]


def test_series_addresses():
    assert sibling_urls("https://x.org/7158428_5")[:2] == ["https://x.org/7158428_1", "https://x.org/7158428_2"] and len(sibling_urls("https://x.org/7158428_5")) == 9
    assert sibling_urls("https://x.org/1265701") == [] and sibling_urls("https://x.org/s?p=1_2") == []


@pytest.mark.parametrize("q,cat,want", [
    ("co-laureate of Irène Joliot-Curie 1935 Nobel chemistry birth year", "che", "Frédéric Joliot"), ("Irène Joliot-Curie Nobel Prize in Chemistry co-laureate husband birth", "che", "Frédéric Joliot"),
    ("chemistry Nobel laureate credited with isolated radium", "che", "Marie Curie"), ("Marie Curie Nobel Prize in Chemistry year", "che", "Marie Curie"),
    ("daughter of Marie Curie Nobel chemistry new radioactive elements", "che", "Irène Joliot-Curie"), ("Alexander Fleming penicillin Nobel co-laureate born in Berlin", "med", "Ernst Chain"),
    ("Nobel penicillin medicine co-laureate Adelaide", "med", "Howard Florey"), ("Henry Dunant first Nobel Peace Prize co-recipient", "pea", "Frédéric Passy"),
    ("William Shockley co-laureate born in Amoy transistor Nobel physics", "phy", "Walter Brattain"), ("Nobel Peace Prize International Committee of the Red Cross first award year", "pea", "International Committee of the Red Cross"),
])
def test_other_ways_to_ask_for_a_laureate(q, cat, want):
    codes = {"che": "Chemistry", "med": "Physiology or Medicine", "pea": "Peace", "phy": "Physics"}
    items = [p for p in LAUREATES if any(z["category"]["en"] == codes[cat] for z in p["nobelPrizes"])]
    got = pick_laureates(items, q, [cat])
    assert got and (got[0][0].get("fullName") or got[0][0].get("orgName"))["en"] == want, [(p.get("fullName") or p.get("orgName"))["en"] for p, _ in got]


@pytest.mark.parametrize("q", ["British Columbia longest river namesake explorer birth year biography", "biography birth year of the explorer British Columbia's longest river is named after"])
def test_longest_river_asked_the_other_way_round(q):
    from test_multihop import world
    c, _ = world()
    results, opened = agent(c, q)
    assert "Simon_Fraser" in results[0]["url"] and "1776" in opened[0][1], [r["url"] for r in results]


def test_group_total_takes_the_name_of_its_group():
    from test_precision import lines
    page = ("<html><body><h1>Consolidated Balance Sheet</h1>" + grid(["($ in millions)", "December 31, 2023", "December 31, 2022"], [
        ("Assets", "", ""), ("Current assets", "", ""), ("Cash and cash equivalents", "$13,068", "$7,886"), ("Inventory, at lower of average cost or net realizable value", "", ""), ("Finished goods", "78", "158"), ("Work in process and raw materials", "1,083", "1,394"),
        ("Total", "1,161", "1,552"), ("Prepaid expenses", "2,639", "2,745"), ("Total current assets", "32,908", "29,118"), ("Total assets", "$135,241", "$127,243")]) + "</body></html>")
    q = "From IBM's 2023 annual report Consolidated Balance Sheet, give Inventory and Total current assets as of December 31, 2023 and December 31, 2022. Report each amount in millions of dollars with its year."
    assert lines(page, q) == ["($ in millions) | December 31, 2023 | December 31, 2022", "Inventory | 1,161 | 1,552", "Total current assets | 32,908 | 29,118"]
