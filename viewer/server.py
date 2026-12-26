#!/usr/bin/env python3
"""Static server + proxy for the Ledger Product Demo Dashboard on 127.0.0.1:8788."""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

VIEWER_DIR = Path(__file__).parent
LEADERBOARD_URL = "https://bench.hack.produck.dev/v1/leaderboard/flame"

# Verified fallback snapshot if offline during a live demo
_FALLBACK_BOARD = {
    "source": "cached",
    "totalEntries": 163,
    "topRows": [
        {"rank": 1, "engineName": "Ledger", "teamName": "Quantyx", "solved": 54, "total": 55, "medianTokens": 278, "ours": True},
        {"rank": 1, "engineName": "Tiffin", "teamName": "DHAKKANS", "solved": 54, "total": 55, "medianTokens": 534, "ours": False},
        {"rank": 1, "engineName": "Quantyx - Ledger", "teamName": "Quantyx", "solved": 54, "total": 55, "medianTokens": 717, "ours": True},
        {"rank": 1, "engineName": "Horsepower", "teamName": "Schrodinger's Cats", "solved": 54, "total": 55, "medianTokens": 1013, "ours": False},
        {"rank": 5, "engineName": "outliers", "teamName": "Outliers", "solved": 53, "total": 55, "medianTokens": 314, "ours": False},
        {"rank": 6, "engineName": "Flame Agent Search", "teamName": "DVLarpers", "solved": 51, "total": 55, "medianTokens": 389, "ours": False},
    ],
    "byBlocker": {
        "1": {"solved": 15, "total": 15},
        "2": {"solved": 9, "total": 9},
        "3": {"solved": 2, "total": 2},
        "4": {"solved": 1, "total": 1},
        "5": {"solved": 6, "total": 6},
        "6": {"solved": 1, "total": 1},
        "7": {"solved": 8, "total": 8},
        "9": {"solved": 3, "total": 4},
        "10": {"solved": 9, "total": 9},
    },
}


def create_viewer_app(
    engine_url: str = "http://127.0.0.1:8787",
    sites_url: str = "http://127.0.0.1:8790",
) -> FastAPI:
    app = FastAPI(title="Ledger Product Demo Dashboard")
    base = engine_url.rstrip("/")
    sbase = sites_url.rstrip("/")
    board_cache: dict = {"ts": 0.0, "data": _FALLBACK_BOARD}

    @app.post("/api/{endpoint}")
    async def proxy_post(endpoint: str, request: Request) -> Response:
        if endpoint not in ("find", "inspect", "open"):
            return JSONResponse(
                {"warnings": [{"kind": "invalid_endpoint", "detail": "Unknown proxy route."}]},
                status_code=404,
            )
        body = await request.body()
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    f"{base}/{endpoint}",
                    content=body,
                    headers={"Content-Type": "application/json"},
                )
            return Response(content=resp.content, status_code=resp.status_code, media_type="application/json")
        except httpx.HTTPError:
            return JSONResponse(
                {"warnings": [{"kind": "engine_offline", "detail": "Engine unreachable."}]},
                status_code=503,
            )

    @app.get("/api/trace")
    async def proxy_trace() -> Response:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"{base}/trace")
            return Response(content=resp.content, status_code=resp.status_code, media_type="application/json")
        except httpx.HTTPError:
            return JSONResponse({"events": []})

    @app.get("/api/status")
    async def api_status() -> JSONResponse:
        engine_ok = False
        sites_ok = False
        async with httpx.AsyncClient(timeout=2.5) as client:
            try:
                r = await client.get(f"{base}/trace")
                engine_ok = r.status_code < 500
            except httpx.HTTPError:
                engine_ok = False
            try:
                r = await client.get(f"{sbase}/api/overview")
                sites_ok = r.status_code == 200
            except httpx.HTTPError:
                sites_ok = False
        return JSONResponse(
            {
                "engine_online": engine_ok,
                "engine_url": base,
                "sites_online": sites_ok,
                "sites_url": sbase,
            }
        )

    @app.get("/api/testdata")
    async def api_testdata() -> Response:
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                resp = await client.get(f"{sbase}/api/overview")
            if resp.status_code == 200:
                return Response(content=resp.content, status_code=200, media_type="application/json")
        except httpx.HTTPError:
            pass
        return JSONResponse({"offline": True, "sites_url": sbase}, status_code=200)

    @app.get("/api/leaderboard")
    async def api_leaderboard() -> JSONResponse:
        now = time.time()
        if now - board_cache["ts"] < 60.0 and board_cache["ts"] > 0:
            return JSONResponse(board_cache["data"])
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(LEADERBOARD_URL)
            if resp.status_code == 200:
                raw = resp.json()
                rows = raw.get("rows", [])
                top = [
                    {
                        "rank": r.get("rank"),
                        "engineName": r.get("engineName"),
                        "teamName": r.get("teamName"),
                        "solved": r.get("solved"),
                        "total": r.get("total"),
                        "medianTokens": r.get("medianTokens"),
                        "ours": (r.get("teamName") or "").lower() == "quantyx",
                    }
                    for r in rows[:8]
                ]
                ours = next((r for r in rows if (r.get("engineName") or "") == "Ledger" and (r.get("teamName") or "").lower() == "quantyx"), None)
                if not ours:
                    ours = next((r for r in rows if (r.get("teamName") or "").lower() == "quantyx"), rows[0] if rows else {})
                payload = {
                    "source": "live",
                    "updatedAt": raw.get("updatedAt"),
                    "totalEntries": len(rows),
                    "topRows": top,
                    "byBlocker": ours.get("byBlocker", _FALLBACK_BOARD["byBlocker"]),
                }
                board_cache["ts"] = now
                board_cache["data"] = payload
                return JSONResponse(payload)
        except httpx.HTTPError:
            pass
        return JSONResponse(_FALLBACK_BOARD)

    app.mount("/", StaticFiles(directory=str(VIEWER_DIR), html=True), name="viewer")
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the Ledger Product Demo Dashboard.")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--engine", default="http://127.0.0.1:8787")
    parser.add_argument("--sites", default="http://127.0.0.1:8790")
    args = parser.parse_args()
    print(f"Dashboard ready at http://127.0.0.1:{args.port} (engine={args.engine}, sites={args.sites})")
    uvicorn.run(create_viewer_app(args.engine, args.sites), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
