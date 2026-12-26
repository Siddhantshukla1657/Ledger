"""Live smoke check: python tests/live_check.py   (needs internet; no benchmark run used)

Prints what the engine finds and opens for one question of each type, so a
wrong source is visible before spending a benchmark run.
"""
import asyncio
import json
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from ledger.api import FindRequest, InspectRequest, LedgerEngine, OpenRequest  # noqa: E402

QUESTIONS = sys.argv[1:] or [
    "Per The Boeing Company's FY2018 Form 10-K Consolidated Statements of Financial Position, what was Boeing's net property, plant, and equipment as of December 31, 2018? Answer in millions of dollars.",
    "In the 2018 FIFA World Cup final standings table, what number is in Croatia's Goals For (GF) column? Use the full tournament, not only the group stage.",
    "Use the state rankings table in the 2010 United States census. What resident population does it give for Michigan at the 2010 census, rather than at the preceding census?",
    'A brief cites Brown v. Board of Education, 347 U.S. 483 (1954) for this claim: "Racially segregated public schools can provide equal educational facilities." Answer supported or contradicted, and give the exact sentence from the majority opinion that decides it.',
    "As of March 1, 2025, on what dates did the two newest Go feature series first become stable? Give the newest date first and cite the official Go announcements for the initial releases, not release candidates or update releases.",
    "How many papers were accepted to the main conference at the most recent ACL, and how many were accepted to the main conference at the edition before? Cite both proceedings front matter.",
    "How old was Harvard University when the person whom the longest river located entirely within British Columbia is named after was born? Give the explorer's name, his birth year, Harvard's founding year, and Harvard's age in years.",
]


async def main() -> None:
    engine = LedgerEngine()
    for q in QUESTIONS:
        t = time.monotonic()
        found = await engine.find(FindRequest(query=q))
        print(f"\n=== {q[:110]}  [{time.monotonic() - t:.1f}s]")
        for w in found["warnings"]:
            print("  warning:", w["detail"])
        size = len(json.dumps(found))
        for r in found["results"][:3]:
            out = await engine.inspect(InspectRequest(url=r["url"], query=q))
            size += len(json.dumps(out))
            print(f"  {r['trust']:.2f} {r['url']}")
            if out["outline"]:
                got = await engine.open_slice(OpenRequest(url=r["url"], slice_id=out["outline"][0]["slice_id"]))
                size += len(json.dumps(got))
                print("       " + got["content"][:600].replace("\n", "\n       "))
        print(f"  ~{size // 4} tokens")
    await engine.close()


asyncio.run(main())
