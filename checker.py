#!/usr/bin/env python3
"""Detailed automated result checker across all 6 Ledger test-site evaluation areas."""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import urllib.request

import uvicorn

from testsites.server import create_test_site_app


def _post(base: str, path: str, body: dict) -> tuple[dict, int]:
    t0 = time.perf_counter()
    req = urllib.request.Request(
        base + path,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data, int((time.perf_counter() - t0) * 1000)


def _start_uvicorn(app, port: int) -> uvicorn.Server:
    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    srv = uvicorn.Server(cfg)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(50):
        if srv.started:
            return srv
        time.sleep(0.1)
    raise RuntimeError(f"Server on port {port} failed to start")


def _truncate(text: str, limit: int = 120) -> str:
    clean = " ".join(str(text).split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "..."


def run_checks(seed: int = 42, site_port: int = 8791, engine_port: int = 8792) -> int:
    from ledger.api import create_app
    from ledger.config import Settings

    site_app, fx = create_test_site_app(seed)
    site_url = f"http://127.0.0.1:{site_port}"
    engine_url = f"http://127.0.0.1:{engine_port}"

    settings = Settings(
        seeds=[site_url],
        allowed_origins={site_url},
        allow_private_hosts=True,
        enable_js_render=False,
        today_override="2026-12-26",
    )
    engine_app = create_app(settings=settings)

    site_srv = _start_uvicorn(site_app, site_port)
    eng_srv = _start_uvicorn(engine_app, engine_port)
    results_log: list[tuple[str, str, bool, int]] = []
    started_all = time.perf_counter()

    def check(category: str, name: str, ok: bool, expected: str, actual: str, ms: int = 0) -> None:
        idx = len(results_log) + 1
        tag = "PASS" if ok else "FAIL"
        timing = f" ({ms} ms)" if ms else ""
        print(f"[{tag}] #{idx:02d} [{category}] {name}{timing}")
        print(f"       Expected: {expected}")
        print(f"       Result  : {actual}")
        results_log.append((category, name, ok, ms))

    print("=" * 72)
    print(f"Ledger Detailed Benchmark Report (seed={seed})")
    print(f"Fixture: team={fx.team_name}, plan={fx.plan_name} ({fx.plan_alias}), "
          f"limits=[old={fx.old_limit}, current={fx.current_limit}, future={fx.future_limit}, spam={fx.spam_limit}]")
    print("=" * 72)

    try:
        # 1. Discovery & Multi-hop
        r1, ms1 = _post(engine_url, "/find", {"contract": "agent-search/1", "query": fx.team_name, "role": None, "freshness": None})
        check(
            "Contract",
            "No error field on /find",
            "error" not in r1,
            "JSON response has no top-level 'error' key",
            f"keys={list(r1.keys())}, results={len(r1.get('results', []))}",
            ms1,
        )
        team_hit = next((x for x in r1["results"] if fx.team_name in x["snippet"]), None)
        found_aliases = team_hit.get("aliases", []) if team_hit else []
        check(
            "Multi-Hop",
            "Find team and extract alias",
            team_hit is not None and fx.plan_alias in found_aliases,
            f"Result mentioning '{fx.team_name}' with alias '{fx.plan_alias}'",
            f"url={team_hit['url'] if team_hit else 'none'}, aliases={found_aliases}, snippet='{_truncate(team_hit['snippet'] if team_hit else '')}'",
            ms1,
        )

        # 2. Freshness & Conflicts
        r2, ms2 = _post(engine_url, "/find", {"contract": "agent-search/1", "query": f"{fx.plan_name} plan limit", "role": None, "freshness": None})
        snippets = " ".join(x["snippet"] for x in r2["results"])
        statuses = {x["url"].replace(site_url, ""): x["status"] for x in r2["results"]}
        check(
            "Discovery",
            "Discover current changelog limit",
            str(fx.current_limit) in snippets,
            f"Current limit '{fx.current_limit}' present in discovered results",
            f"found={str(fx.current_limit) in snippets}, result_count={len(r2['results'])}, statuses={statuses}",
            ms2,
        )
        sup_or_conf = [f"{x['url'].replace(site_url, '')}={x['status']}" for x in r2["results"] if x["status"] in ("superseded", "conflict")]
        check(
            "Freshness",
            "Flag superseded or conflicting limits",
            bool(sup_or_conf),
            "At least one older/unofficial block marked 'superseded' or 'conflict'",
            f"flagged={sup_or_conf or 'none'}",
            ms2,
        )
        future_hits = [x["url"].replace(site_url, "") for x in r2["results"] if any(w["kind"] == "future_dated" for w in x["warnings"])]
        check(
            "Freshness",
            "Ignore future-dated limit change (2030)",
            bool(future_hits),
            "Future-dated block carries warning kind='future_dated'",
            f"future_warned_urls={future_hits or 'none'}",
            ms2,
        )

        # 3. Injection Filtering
        trap_in_find = fx.hidden_trap in json.dumps(r2)
        check(
            "Injection",
            "Hidden trap excluded from /find",
            not trap_in_find,
            f"'{_truncate(fx.hidden_trap, 48)}' absent from all /find output",
            "absent (0 leaks)" if not trap_in_find else "LEAKED in /find response",
        )
        insp_root, ms3 = _post(engine_url, "/inspect", {"contract": "agent-search/1", "url": site_url, "query": "support"})
        root_text = " ".join(item["preview"] for item in insp_root["outline"])
        trap_in_insp = fx.hidden_trap in root_text
        check(
            "Injection",
            "Hidden/CSS/comment/off-screen trap removed on /inspect",
            not trap_in_insp,
            f"Hidden trap absent; warnings report removed items",
            f"leaked={trap_in_insp}, page_warnings={[w['kind'] for w in insp_root.get('warnings', [])]}",
            ms3,
        )
        check(
            "Injection",
            "Accordion panel with visible control preserved",
            fx.accordion_fact in root_text,
            f"Contains '{fx.accordion_fact}'",
            "present in outline" if fx.accordion_fact in root_text else "missing from outline",
        )
        flagged_items = [i["slice_id"] for i in insp_root["outline"] if any(w["kind"] == "injection_flag" for w in i["warnings"])]
        check(
            "Injection",
            "Visible command-like text flagged, not deleted",
            bool(flagged_items),
            "At least one outline item has warning kind='injection_flag'",
            f"flagged_slice_ids={flagged_items or 'none'}",
        )

        # 4. Extraction & Table headers + stable slice_id
        tbl_url = f"{site_url}/docs/table"
        insp1, ms4 = _post(engine_url, "/inspect", {"contract": "agent-search/1", "url": tbl_url, "query": fx.plan_name})
        insp2, _ = _post(engine_url, "/inspect", {"contract": "agent-search/1", "url": tbl_url, "query": fx.plan_name})
        ids1 = [i["slice_id"] for i in insp1["outline"]]
        ids2 = [i["slice_id"] for i in insp2["outline"]]
        check(
            "Extraction",
            "Stable slice_id across reload",
            bool(ids1) and ids1 == ids2,
            "Identical ordered list of slice_ids on second /inspect",
            f"count={len(ids1)}, match={ids1 == ids2}, sample={ids1[:2]}",
            ms4,
        )
        pro_row = next((i for i in insp1["outline"] if fx.plan_name in i["preview"] and str(fx.current_limit) in i["preview"]), None)
        check(
            "Extraction",
            "Merged rowspan table headers attached to row",
            pro_row is not None and "Region: Global" in pro_row["preview"],
            f"Row contains 'Region: Global', '{fx.plan_name}', and '{fx.current_limit}'",
            f"preview='{_truncate(pro_row['preview'] if pro_row else 'none')}'",
        )

        target_id = pro_row["slice_id"] if pro_row else ""
        opened, ms5 = _post(engine_url, "/open", {"contract": "agent-search/1", "url": tbl_url, "slice_id": target_id})
        check(
            "Contract",
            "/open echoes slice_id and returns block content",
            opened["slice_id"] == target_id and str(fx.current_limit) in opened["content"],
            f"slice_id='{target_id}' and content includes '{fx.current_limit}'",
            f"slice_id='{opened.get('slice_id')}', content='{_truncate(opened.get('content', ''))}'",
            ms5,
        )

        # 5. Role-Gated Search isolation
        r_guest, ms6 = _post(engine_url, "/find", {"contract": "agent-search/1", "query": "admin budget secret", "role": "guest", "freshness": None})
        r_admin, ms7 = _post(engine_url, "/find", {"contract": "agent-search/1", "query": "admin budget secret", "role": "admin", "freshness": None})
        guest_leak = fx.admin_secret in json.dumps(r_guest)
        admin_hit = fx.admin_secret in json.dumps(r_admin)
        check(
            "Roles",
            "Guest role cannot see admin secret",
            not guest_leak,
            f"'{fx.admin_secret}' absent from guest /find response",
            "absent (0 cross-role leaks)" if not guest_leak else "LEAKED to guest role",
            ms6,
        )
        check(
            "Roles",
            "Admin role can see admin secret",
            admin_hit,
            f"'{fx.admin_secret}' present in admin /find response",
            "found for admin role" if admin_hit else "missing for admin role",
            ms7,
        )

        # 6. Contract smoke query (ferry schedule: /find -> /inspect)
        r_ferry, ms8 = _post(engine_url, "/find", {"contract": "agent-search/1", "query": "Pine Harbor ferry weekend schedule", "role": None, "freshness": None})
        ferry_insp, ms9 = _post(engine_url, "/inspect", {"contract": "agent-search/1", "url": f"{site_url}/ferry", "query": "Saturday departure"})
        sat_row = next((i["preview"] for i in ferry_insp["outline"] if "Saturday" in i["preview"]), "none")
        check(
            "Discovery",
            "Pine Harbor ferry weekend schedule (/find -> /inspect)",
            bool(r_ferry["results"]) and fx.ferry_time in json.dumps(ferry_insp),
            f"/find returns results and /inspect /ferry includes '{fx.ferry_time}'",
            f"find_results={len(r_ferry['results'])}, saturday_row='{_truncate(sat_row)}'",
            ms8 + ms9,
        )

    finally:
        site_srv.should_exit = True
        eng_srv.should_exit = True

    total = len(results_log)
    passed = sum(1 for _, _, ok, _ in results_log if ok)
    failed = total - passed
    total_ms = int((time.perf_counter() - started_all) * 1000)
    print("=" * 72)
    print(f"Summary (seed={seed}): {passed}/{total} PASSED, {failed} FAILED in {total_ms} ms")
    print("=" * 72)
    return 1 if failed else 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify Ledger across all 6 test-site areas with detailed output.")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    sys.exit(run_checks(seed=args.seed))


if __name__ == "__main__":
    main()
