"""Registries, manuals and vendor documentation: the right page first, the asked rows side by side."""
from urllib.parse import parse_qs, urlparse

import pytest

from ledger.fetch import FetchResult
from test_multihop import agent
from test_practice_flow import post, site
from test_regressions import app_with

IANA_INDEX = "<html><body><h1>Protocol Registries</h1>" + "".join(
    f"<p><a href='/assignments/{s}'>{s}</a></p>" for s in ("http-status-codes", "http-methods", "http-fields", "character-sets", "language-subtag-registry", "http2-parameters", "ianacharset-mib")) + "</body></html>"


def grid(heads, rows):
    return "<table><thead><tr>" + "".join(f"<th>{h}</th>" for h in heads) + "</tr></thead><tbody>" + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</tbody></table>"


HTTP = ("<html><head><title>Hypertext Transfer Protocol (HTTP) Status Code Registry</title></head><body><h1>Hypertext Transfer Protocol (HTTP) Status Code Registry</h1><h2>HTTP Status Codes</h2><h3>Available Formats</h3>"
        + grid(["Value", "Description", "Reference"], [(str(c), d, f"<a href='/go/rfc{r}'>RFC {r}{x}</a>") for c, d, r, x in [
            (100, "Continue", 9110, ", Section 15.2.1"), (103, "Early Hints", 8297, ""), (400, "Bad Request", 9110, ", Section 15.5.1"), (408, "Request Timeout", 9110, ", Section 15.5.9"), (413, "Content Too Large", 9110, ", Section 15.5.14"),
            (421, "Misdirected Request", 9110, ", Section 15.5.20"), (422, "Unprocessable Content", 9110, ", Section 15.5.21"), (423, "Locked", 4918, ""), (425, "Too Early", 8470, ""), (429, "Too Many Requests", 6585, "")]]) + "</body></html>")
CHARS = ("<html><head><title>Character Sets</title></head><body><h1>Character Sets</h1><p>The MIBenum value is a unique value for use in MIBs to identify coded character sets.</p>"
         + grid(["Preferred MIME Name", "Name", "MIBenum", "Source", "Reference", "Aliases", "Note"], [
             ("US-ASCII", "US-ASCII", "3", "ANSI X3.4-1986", "RFC 2046", "iso-ir-6 csASCII", ""), ("", "UTF-16BE", "1013", "RFC 2781", "RFC 2781", "csUTF16BE", ""), ("", "UTF-16LE", "1014", "RFC 2781", "RFC 2781", "csUTF16LE", ""),
             ("", "UTF-16", "1015", "RFC 2781", "RFC 2781", "csUTF16", ""), ("", "UTF-32", "1017", "Unicode", "Mark Davis", "csUTF32", ""), ("", "UTF-32BE", "1018", "Unicode", "Mark Davis", "csUTF32BE", ""), ("", "UTF-32LE", "1019", "Unicode", "Mark Davis", "csUTF32LE", "")]) + "</body></html>")
PG = ("<html><head><title>PostgreSQL: Documentation: 18: 8.1. Numeric Types</title></head><body><h2>8.1. Numeric Types #</h2><p>Numeric types consist of two-, four-, and eight-byte integers, four- and eight-byte floating-point numbers, and selectable-precision decimals.</p><p>Table 8.2. Numeric Types</p>"
      + grid(["Name", "Storage Size", "Description", "Range"], [
          ("smallint", "2 bytes", "small-range integer", "-32768 to +32767"), ("integer", "4 bytes", "typical choice for integer", "-2147483648 to +2147483647"), ("numeric", "variable", "user-specified precision, exact", "up to 131072 digits before the decimal point"),
          ("real", "4 bytes", "variable-precision, inexact", "6 decimal digits precision"), ("double precision", "8 bytes", "variable-precision, inexact", "15 decimal digits precision"), ("serial", "4 bytes", "autoincrementing integer", "1 to 2147483647")])
      + "<h3>8.1.3. Floating-Point Types</h3><p>The real type has a range of around 1E-37 to 1E+37 with a precision of at least 6 decimal digits. The double precision type has a range of around 1E-307 to 1E+308 with a precision of at least 15 digits.</p>" + "<p>float(p) accepts a binary precision from 1 to 53.</p>" * 90 + "</body></html>")
WEB = {
    "https://www.iana.org/protocols": IANA_INDEX, "https://www.iana.org/assignments/http-status-codes": HTTP, "https://www.iana.org/assignments/character-sets": CHARS,
    "https://www.postgresql.org/docs/18/index.html": "<body><dl>" + "".join(f"<dt><a href='{h}'>{t}</a></dt>" for h, t in [("datatype.html", "8. Data Types"), ("functions.html", "9. Functions and Operators"), ("typeconv.html", "10. Type Conversion")]) + "</dl></body>",
    "https://www.postgresql.org/docs/18/datatype.html": "<body><dl>" + "".join(f"<dt><a href='{h}'>{t}</a></dt>" for h, t in [("datatype-numeric.html", "8.1. Numeric Types"), ("datatype-numeric.html#DATATYPE-INT", "8.1.1. Integer Types"), ("datatype-character.html", "8.3. Character Types"), ("datatype-net-types.html", "8.9. Network Address Types")]) + "</dl></body>",
    "https://www.postgresql.org/docs/18/datatype-numeric.html": PG,
}


@pytest.mark.parametrize("q,url,lines", [
    ("IANA HTTP status code registry Misdirected Request Unprocessable Content Too Early reference RFC", "https://www.iana.org/assignments/http-status-codes",
     ["421 | Misdirected Request | RFC 9110, Section 15.5.20", "422 | Unprocessable Content | RFC 9110, Section 15.5.21", "425 | Too Early | RFC 8470"]),
    ("In IANA's HTTP Status Code Registry, report the numeric codes for Misdirected Request, Unprocessable Content, and Too Early. For each, give the RFC number in its Reference column; use the registry's current name for the content error, not the older WebDAV name.",
     "https://www.iana.org/assignments/http-status-codes", ["421 | Misdirected Request | RFC 9110, Section 15.5.20", "425 | Too Early | RFC 8470"]),
    ("IANA character sets registry UTF-16BE UTF-16LE UTF-32BE UTF-32LE MIBenum", "https://www.iana.org/assignments/character-sets", ["UTF-16BE | 1013", "UTF-16LE | 1014", "UTF-32BE | 1018", "UTF-32LE | 1019"]),
    ("Read the IANA Character Sets registry. Give the MIBenum values, in this order, for UTF-16BE, UTF-16LE, UTF-32BE, and UTF-32LE. Use the assigned enumeration column, not an RFC number, an alias, or the generic encoding's entry.",
     "https://www.iana.org/assignments/character-sets", ["UTF-16BE | 1013", "UTF-32LE | 1019"]),
    ("PostgreSQL 18 numeric types table real double precision storage size range decimal digits", "https://www.postgresql.org/docs/18/datatype-numeric.html",
     ["real | 4 bytes | variable-precision, inexact | 6 decimal digits precision", "double precision | 8 bytes | variable-precision, inexact | 15 decimal digits precision"]),
    ("Read the numeric-types table in the PostgreSQL 18 manual. For real and double precision, report their storage sizes in bytes and the decimal digits of precision listed in the Range column. Do not use exponent ranges or the binary precision used by float(p).",
     "https://www.postgresql.org/docs/18/datatype-numeric.html", ["real | 4 bytes | variable-precision, inexact | 6 decimal digits precision", "double precision | 8 bytes | variable-precision, inexact | 15 decimal digits precision"]),
])
def test_registry_and_manual_rows(q, url, lines):
    c, _ = app_with(WEB)
    results, opened = agent(c, q)
    assert [r["url"] for r in results] == [url], results
    got = opened[0][1].splitlines()
    assert all(x in got for x in lines), opened[0][1][:900]
    assert not any(bad in opened[0][1] for bad in ("Locked", "US-ASCII", "serial", "UTF-16 |")), opened[0][1][:900]


PAD = "".join(f"<p>Section {i} explains how teams build, deploy and monitor workloads on the service, with links to tutorials and samples for each language.</p>" for i in range(120))
LAMBDA = {
    "https://aws.amazon.com/lambda/pricing/": "<title>AWS Lambda Pricing</title><body><h1>AWS Lambda pricing</h1><h2>Overview</h2><p>With AWS Lambda, you pay only for what you use. You are charged based on the number of requests for your functions and the duration it takes for your code to execute.</p>"
    "<h2>Lambda Event Functions Pricing</h2><p>The AWS Lambda free tier includes one million free requests per month and 400,000 GB-seconds of compute time per month, usable for functions powered by both x86, and Graviton2 processors, in aggregate.</p>"
    + grid(["Architecture", "Duration", "Requests"], [("x86 Price", "$0.0000166667 for every GB-second", "$0.20 per 1M requests")]) + PAD + "<h2>Lambda MicroVMs Pricing</h2><p>Example: total charges = $12.40 per month for 3 million requests and a billed duration of 120 ms.</p>" * 6 + "</body>",
    "https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html": "<title>Lambda quotas - AWS Lambda</title><body><h1>Lambda quotas</h1><h2>Compute and storage</h2>" + grid(["Resource", "Default quota", "Can be increased up to"], [("Concurrent executions", "1,000", "Tens of thousands"), ("Storage for uploaded functions", "75 GB", "Terabytes")])
    + "<h2>Function configuration, deployment, and execution</h2>" + grid(["Resource", "Quota"], [("Function memory allocation", "128 MB to 10,240 MB, in 1-MB increments. Note: Lambda allocates CPU power in proportion to the amount of memory configured."), ("Function timeout", "900 seconds (15 minutes)"), ("Function environment variables", "4 KB, for all environment variables"), ("Function layers", "five layers")]) + PAD + "</body>",
    "https://docs.aws.amazon.com/lambda/latest/dg/security-encryption-at-rest.html": "<title>Data encryption at rest for AWS Lambda - AWS Lambda</title><body><h1>Data encryption at rest for AWS Lambda</h1><p>AWS Lambda always provides at-rest encryption for the following resources:</p><ul><li>Environment variables</li><li>Files that you upload to Lambda</li></ul>"
    "<p>You can optionally configure Lambda to use a customer managed key to encrypt your environment variables, .zip deployment packages, filter criteria objects, and durable execution data.</p>" + "<pre>{ \"eventVersion\": \"1.09\", \"userIdentity\": { \"type\": \"AssumedRole\" } }</pre>" * 90 + "</body>",
}
RUN = {
    "https://cloud.google.com/run/pricing": "<title>Cloud Run pricing</title><body><h1>Cloud Run pricing</h1><h2>Pricing tables</h2><h3>Services (Instance-based billing)</h3><p>Free tier (based on us-central1 pricing):</p><ul><li>CPU - First 240,000 vCPU-seconds free per month</li><li>RAM - First 450,000 GiB-seconds free per month</li></ul>"
    + grid(["Resource", "Default (USD)"], [("CPU (per vCPU-second)", "$0.000018"), ("Memory (per GiB-second)", "$0.000002")]) + "<h3>Services (Requests-based billing)</h3><p>Free tier (based on us-central1 pricing):</p><ul><li>CPU - First 180,000 vCPU-seconds free per month</li><li>RAM - First 360,000 GiB-seconds free per month</li><li>Requests - 2 million requests free per month</li></ul>"
    + grid(["Resource", "Default (USD)"], [("CPU - Active time (per vCPU-second)", "$0.000024"), ("Requests (per million requests)", "$0.40")]) + PAD + "</body>",
    "https://docs.cloud.google.com/run/docs/configuring/services/memory-limits": "<title>Configure memory limits for services | Cloud Run | Google Cloud Documentation</title><body><h1>Configure memory limits for services</h1><p>By default, the memory allocated to each instance of a revision is 512 MiB.</p><h3>Required memory when setting a CPU value</h3>"
    + grid(["CPUs", "Memory required"], [(".08 vCPU", "Up to 512 MiB"), (".5 vCPU", "Up to 1 GiB"), ("1 vCPU", "Up to 4 GiB"), ("2 vCPU", "Up to 8 GiB"), ("4 vCPU", "2 to 16 GiB"), ("6 vCPU", "4 to 24 GiB"), ("8 vCPU", "4 to 32 GiB")]) + "<p>The maximum amount of memory you can configure is 32 gibibyte (32 Gi).</p>" + PAD + "</body>",
    "https://docs.cloud.google.com/run/docs/securing/security": "<title>Security design overview | Cloud Run | Google Cloud Documentation</title><body><h1>Security design overview</h1><h2>Architecture</h2><p>Cloud Run runs on top of Borg in the same environment where Google deploys billions of containers a week.</p>" + PAD
    + "<h2>Compute security</h2><p>Cloud Run instances run in a sandboxed environment. The sandbox isolates user code from the system and other customers.</p><p>Each Cloud Run instance is protected (sandboxed) from every other by a boundary enforced by a virtual machine monitor (VMM).</p><h3>Data encryption</h3><p>Google encrypts data at rest and in transit by default.</p></body>",
}


@pytest.mark.parametrize("topic,pages,role,url,fact", [
    ("AWS Lambda launch review", LAMBDA, "finance", "aws.amazon.com/lambda/pricing", "one million free requests per month"), ("AWS Lambda launch review", LAMBDA, "engineering", "gettingstarted-limits", "10,240 MB"),
    ("AWS Lambda launch review", LAMBDA, "security", "encryption-at-rest", "customer managed key to encrypt your environment variables"), ("Google Cloud Run production review", RUN, "finance", "run/pricing", "2 million requests free per month"),
    ("Google Cloud Run production review", RUN, "engineering", "memory-limits", "8 vCPU | 4 to 32 GiB"), ("Google Cloud Run production review", RUN, "security", "securing/security", "enforced by a virtual machine monitor (VMM)"),
])
def test_each_team_gets_its_own_first_party_page(topic, pages, role, url, fact):
    c, _ = app_with(pages)
    results, opened = agent(c, topic, role=role)
    assert url in results[0]["url"], results
    assert fact in opened[0][1], opened[0][1][:2500]


NOISE = ["Driving distance from Mobile, AL to Destin, FL. The total driving distance from Mobile, AL to Destin, FL is 107 miles.", "Definition - What does iOS mean? iOS is a mobile operating system for Apple-manufactured devices.",
         "The Honest Kitchen Keen dog food is made with down-to-earth ingredients for down-to-earth dogs in any community.", "A food mill is a kitchen tool designed to grind, mash, or puree foods during a cooking course.",
         "Now that you have a clear understanding of oral hygiene, you are on the path to relief from pain. Emergency dental aid is a mobile phone call away.", "The coordinator of the festival said the disaster was avoided and the local official agreed."]
PASSAGES = {
    "a1": "Mobile kitchens are a bustling cornerstone of the culinary streetscape, enabling chefs and entrepreneurs to serve street food from a truck without the rent of a restaurant.",
    "a2": "When a hurricane or an earthquake cuts power and water, a mobile kitchen is a self-contained unit that relief agencies drive in to cook thousands of hot meals a day for evacuees and responders in shelters.",
    "a3": "For concerts and outdoor events, a mobile kitchen is a trailer or tent kitchen that caterers park on the field to feed large crowds of visitors quickly, with gas, power and queue space planned ahead.",
    "a4": "A mobile kitchen is a compact cart or van with hobs and worktops that lets a town hall or library host cooking classes, where residents learn recipes from an instructor.",
    "a5": "Under a canopy of stars, a mobile kitchen that caters to your wanderlust can be as simple as a camp stove, a cooler and a folding table on your next road trip.",
}


def corpus_site():
    """A big shared passage collection behind a word-matching search box, like the live one."""
    base = "https://iir-x.sites.example/"
    docs = {**PASSAGES, **{f"n{i}": t for i, t in enumerate(NOISE)}, **{f"m{i}": f"{NOISE[i % 6]} Passage variant {i} about what a mobile phone or a kitchen is." for i in range(40)}}
    web = {base + k: f"<title>Passage {k} | Iir</title><body><h1>Passage {k}</h1><p>22 February 2024</p><p>{t}</p></body>" for k, t in docs.items()}
    c, calls = app_with(web)
    inner = c.app.state.engine.fetcher.get

    async def get(url, **k):
        if url.startswith(base + "search"):
            words = (parse_qs(urlparse(url).query).get("q") or [""])[0].lower().split()
            hits = sorted(docs, key=lambda d: (-sum(w in docs[d].lower() for w in words), d))[:8] if words else []
            return FetchResult(url, url, 200, "text/html", "<title>Results</title><body><ul>" + "".join(f"<li><a href='/{h}'>Passage {h}</a></li>" for h in hits) + "</ul></body>")
        return await inner(url, **k)

    c.app.state.engine.fetcher.get = get
    return c, base


@pytest.mark.parametrize("role,want", [("disaster relief coordinator", "a2"), ("planner of a large open-air festival", "a3"), ("local official setting up a community cooking course", "a4")])
def test_right_passage_for_each_reader_in_a_noisy_collection(role, want):
    c, base = corpus_site()
    f = post(c, "/find", query="what is a mobile kitchen", role=role, freshness=None, source={"search_url": base + "search"})
    got = [r["url"].rsplit("/", 1)[-1] for r in f["results"]]
    assert got[0] == want and all(g.startswith("a") for g in got), got


def test_register_outranks_a_guide_that_says_it_is_not_updated():
    c, base = site({
        "guide": ("Deposit limits: guidance for landlords", "<p>1 February 2026</p><p>Under Ordinance 174, the maximum deposit on a furnished flat is 13 weeks of rent.</p><p>This guidance page is not updated after each ordinance. The register of ordinances is the current record.</p>"),
        "register": ("Register of ordinances: deposits", grid(["Ordinance", "Adopted", "Takes effect", "Summary"], [("174", "2025-11-04", "2026-01-01", "Furnished flat deposit: 13 weeks"), ("195", "2026-08-10", "2026-09-01", "Furnished flat deposit: 19 weeks"), ("202", "2026-11-24", "2027-01-01", "Furnished flat deposit: 11 weeks")]))})
    f = post(c, "/find", query="maximum deposit furnished flat", role=None, freshness=None, source={"search_url": base + "search"})
    assert f["results"][0]["url"].endswith("/register"), f["results"]
