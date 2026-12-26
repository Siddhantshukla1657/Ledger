"""Live smoke check: python tests/live_check.py   (needs internet; no benchmark run used)

Prints what the engine finds and opens for one question of each type, so a
wrong source is visible before spending a benchmark run.
"""
import asyncio
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from ledger.api import FindRequest, LedgerEngine, OpenRequest  # noqa: E402

QUESTIONS = sys.argv[1:] or [
    "What was Boeing's net property, plant and equipment in its 2018 10-K?",
    "What were IBM's inventory and total current assets on its 2023 balance sheet?",
    "What was Michigan's population in the 2010 United States census?",
    "How many silver and bronze medals did Japan and Spain win at the 2004 Summer Olympics?",
    "Does Miranda v. Arizona, 384 U.S. 436 (1966), hold that suspects must be warned of their rights?",
    "What are the release dates of the two newest Django LTS series?",
    "Who was the architect of the Louvre Pyramid and when did the Musee d'Orsay open?",
]


async def main() -> None:
    engine = LedgerEngine()
    for q in QUESTIONS:
        t = time.monotonic()
        found = await engine.find(FindRequest(query=q))
        print(f"\n=== {q}  [{time.monotonic() - t:.1f}s]")
        for w in found["warnings"][:3]:
            print("  warning:", w["detail"])
        for r in found["results"][:4]:
            print(f"  {r['trust']:.2f} {r['url']}\n       {r['why'][:220]}")
        if found["results"]:
            top = found["results"][0]
            opened = await engine.open_slice(OpenRequest(url=top["url"], slice_id=top["slice_id"]))
            print("  OPEN:", opened["content"][:500].replace("\n", "\n        "))
    await engine.close()


asyncio.run(main())
