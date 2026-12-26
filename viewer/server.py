#!/usr/bin/env python3
"""Static server + proxy for the Ledger Demo Evidence Viewer on 127.0.0.1:8788."""

from __future__ import annotations

import argparse
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

VIEWER_DIR = Path(__file__).parent


def create_viewer_app(engine_url: str = "http://127.0.0.1:8787") -> FastAPI:
    app = FastAPI(title="Ledger Demo Evidence Viewer")
    base = engine_url.rstrip("/")

    @app.post("/api/{endpoint}")
    async def proxy_post(endpoint: str, request: Request) -> Response:
        if endpoint not in ("find", "inspect", "open"):
            return JSONResponse({"warnings": [{"kind": "invalid_endpoint", "detail": "Unknown proxy route."}]}, status_code=404)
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
            return JSONResponse({"warnings": [{"kind": "engine_offline", "detail": "Engine unreachable."}]}, status_code=503)

    @app.get("/api/trace")
    async def proxy_trace() -> Response:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"{base}/trace")
            return Response(content=resp.content, status_code=resp.status_code, media_type="application/json")
        except httpx.HTTPError:
            return JSONResponse({"events": []})

    app.mount("/", StaticFiles(directory=str(VIEWER_DIR), html=True), name="viewer")
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the Ledger Demo Evidence Viewer.")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--engine", default="http://127.0.0.1:8787")
    args = parser.parse_args()
    print(f"Viewer ready at http://127.0.0.1:{args.port} (proxying to {args.engine})")
    uvicorn.run(create_viewer_app(args.engine), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
