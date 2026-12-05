"""FastAPI web app: receipt page + JSON API + health + self-ping keepalive (Render free tier).

Run locally:  uvicorn slippage.app:app --reload
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .coingecko import CoingeckoClient
from .config import load_settings
from .report import ReportError, build_report, valid_wallet
from .solana_rpc import SolanaRPC

log = logging.getLogger("slippage")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
SAMPLE = ROOT / "docs" / "sample-report.json"
# Verified active wallet with recent swaps (see docs/VERIFY.md). Override with DEMO_WALLET.
DEFAULT_DEMO_WALLET = "DJGTKwa6b6h7wJW7XpyKLHyn51CSMo7G6iA788BYjAgL"
REPORT_TIMEOUT = 150     # hard cap per report so one slow wallet never blocks the queue
REPORT_TTL = 300          # seconds a finished report for a wallet is reused
KEEPALIVE_EVERY = 600     # Render free sleeps after ~15 min idle

settings = load_settings()
state: dict = {"jobs": {}, "by_wallet": {}, "lock": None}


@asynccontextmanager
async def lifespan(app: FastAPI):
    state["cg"] = CoingeckoClient(settings.coingecko_api_key, settings.coingecko_plan)
    state["rpc"] = SolanaRPC(settings.solana_rpc_url, cache_dir=os.path.join(settings.cache_dir, "tx"))
    state["lock"] = asyncio.Lock()  # one report at a time keeps us inside CoinGecko / RPC limits
    ka = asyncio.create_task(_keepalive()) if settings.keepalive_url else None
    yield
    if ka:
        ka.cancel()
    await state["cg"].close()
    await state["rpc"].close()


app = FastAPI(title="Slippage Receipt", version=__version__, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


async def _keepalive() -> None:
    url = settings.keepalive_url.rstrip("/") + "/healthz"
    while True:
        await asyncio.sleep(KEEPALIVE_EVERY)
        try:
            async with httpx.AsyncClient(timeout=15) as c:
                await c.get(url)
        except Exception as exc:  # never let a ping failure hurt the app
            log.warning("keepalive ping failed: %s", exc)


def demo_wallet() -> str:
    return settings.demo_wallet or DEFAULT_DEMO_WALLET


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/healthz")
async def healthz():
    return {"ok": True, "version": __version__}


@app.get("/api/config")
async def config():
    return {"demo_wallet": demo_wallet(), "coingecko_plan": state["cg"].plan,
            "max_swaps": settings.max_swaps, "has_sample": SAMPLE.exists(),
            "attribution": {"text": "Data by CoinGecko", "url": "https://www.coingecko.com"}}


@app.get("/api/sample")
async def sample():
    """The saved live run for the demo wallet (instant, no API calls)."""
    if not SAMPLE.exists():
        raise HTTPException(404, "no sample report saved")
    return JSONResponse(json.loads(SAMPLE.read_text(encoding="utf-8")))


async def _run(job_id: str, wallet: str, max_swaps: int) -> None:
    job = state["jobs"][job_id]

    async def progress(msg: str) -> None:
        job["progress"] = msg

    try:
        async with state["lock"]:
            job["status"] = "running"
            rep = await asyncio.wait_for(
                build_report(wallet, state["cg"], state["rpc"], max_swaps=max_swaps,
                             scan_limit=settings.scan_limit, cross_check=settings.cross_check,
                             progress=progress),
                timeout=REPORT_TIMEOUT)
        job.update(status="done", report=rep, finished=time.time())
        state["by_wallet"][(wallet, max_swaps)] = job_id
    except asyncio.TimeoutError:
        job.update(status="error", error="This wallet took too long to read (the free data plans are "
                   "rate-limited). Try again in a minute, or try a wallet with fewer transactions.")
    except ReportError as exc:
        job.update(status="error", error=str(exc))
    except Exception as exc:  # report the failure, keep the server alive
        log.exception("report failed")
        job.update(status="error", error=f"Something went wrong while building the report: {exc}")


@app.post("/api/report")
async def start_report(wallet: str = Query(...), max_swaps: int = Query(0)):
    wallet = wallet.strip()
    if not valid_wallet(wallet):
        raise HTTPException(400, "That doesn't look like a Solana wallet address.")
    n = max(1, min(max_swaps or settings.max_swaps, 50))
    prev = state["by_wallet"].get((wallet, n))
    if prev:
        job = state["jobs"].get(prev)
        if job and job["status"] == "done" and time.time() - job["finished"] < REPORT_TTL:
            return {"job": prev, "status": "done"}
    for jid, j in state["jobs"].items():  # same wallet already running
        if j["wallet"] == wallet and j["status"] in ("queued", "running"):
            return {"job": jid, "status": j["status"]}
    if len(state["jobs"]) > 200:
        for jid in sorted(state["jobs"], key=lambda k: state["jobs"][k]["created"])[:100]:
            state["jobs"].pop(jid, None)
    jid = uuid.uuid4().hex[:12]
    state["jobs"][jid] = {"wallet": wallet, "status": "queued", "progress": "In line behind another report…",
                          "created": time.time()}
    asyncio.create_task(_run(jid, wallet, n))
    return {"job": jid, "status": "queued"}


@app.get("/api/report/{job_id}")
async def get_report(job_id: str):
    job = state["jobs"].get(job_id)
    if not job:
        raise HTTPException(404, "unknown job")
    out = {"job": job_id, "status": job["status"], "progress": job.get("progress")}
    if job["status"] == "done":
        out["report"] = job["report"]
    if job["status"] == "error":
        out["error"] = job["error"]
    return out
