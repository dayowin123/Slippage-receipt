"""Async CoinGecko API client (onchain / GeckoTerminal endpoints + one coin endpoint).

Plans (env COINGECKO_PLAN):
  demo -> https://api.coingecko.com/api/v3       header x-cg-demo-api-key  (free Demo key, ~30 calls/min)
  pro  -> https://pro-api.coingecko.com/api/v3   header x-cg-pro-api-key   (Analyst and above, 500+/min)

If COINGECKO_API_KEY is empty the header is simply not sent. (In some hosted sandboxes the key
is injected by a proxy on the wire; elsewhere a key is required.)

Endpoints used (all available on Demo):
  GET /onchain/networks/solana/tokens/multi/{addresses}      names, symbols, decimals, price check
  GET /onchain/networks/solana/tokens/{address}/pools         candidate reference pools
  GET /onchain/networks/solana/pools/{pool}/ohlcv/minute      minute candles around each swap
  GET /onchain/networks/solana/pools/{pool}/trades            CoinGecko's own record of recent trades (cross-check)
  GET /simple/price?ids=usd-coin,tether                       USD value of the stablecoins
Analyst-only (used when COINGECKO_PLAN=pro): /onchain/networks/solana/pools/{pool}/trades/range
is not needed; the main Analyst gains are minute candles older than 180 days and a 16x higher
rate limit, so bigger wallets / more swaps per report.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

log = logging.getLogger(__name__)

NETWORK = "solana"
BASES = {
    "demo": ("https://api.coingecko.com/api/v3", "x-cg-demo-api-key"),
    "pro": ("https://pro-api.coingecko.com/api/v3", "x-cg-pro-api-key"),
}
# Seconds between calls, a little under each plan's per-minute limit (Demo 30/min, Analyst 500/min).
MIN_INTERVAL = {"demo": 2.1, "pro": 0.13}
MULTI_LIMIT = {"demo": 30, "pro": 50}
# Demo keys can read minute candles from the past 180 days only.
HISTORY_LIMIT_DAYS = {"demo": 180, "pro": None}


class CoingeckoError(Exception):
    pass


class PaidPlanRequired(CoingeckoError):
    pass


class NotFound(CoingeckoError):
    pass


class _TTLCache:
    def __init__(self):
        self._d: dict[Any, tuple[float, Any]] = {}

    def get(self, key):
        hit = self._d.get(key)
        if hit and hit[0] > time.time():
            return hit[1]
        return None

    def put(self, key, value, ttl: float):
        if len(self._d) > 2000:
            self._d.clear()
        self._d[key] = (time.time() + ttl, value)


class CoingeckoClient:
    def __init__(self, api_key: str = "", plan: str = "demo", timeout: float = 20.0,
                 transport: httpx.AsyncBaseTransport | None = None, min_interval: float | None = None):
        plan = (plan or "demo").lower().strip()
        if plan not in BASES:
            plan = "demo"
        self.plan = plan
        base, header = BASES[plan]
        headers = {"accept": "application/json", "user-agent": "slippage-receipt/1.0"}
        if api_key:
            headers[header] = api_key
        self._http = httpx.AsyncClient(base_url=base, headers=headers, timeout=timeout, transport=transport)
        self._lock = asyncio.Lock()
        self._last = 0.0
        self._min_interval = MIN_INTERVAL[plan] if min_interval is None else min_interval
        self.cache = _TTLCache()
        self.calls = 0
        self.endpoints_used: dict[str, int] = {}

    async def close(self) -> None:
        await self._http.aclose()

    async def _throttle(self) -> None:
        async with self._lock:
            wait = self._min_interval - (time.monotonic() - self._last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()

    async def get(self, path: str, params: dict | None = None, ttl: float = 0, label: str | None = None) -> dict:
        key = (path, tuple(sorted((params or {}).items())))
        if ttl:
            hit = self.cache.get(key)
            if hit is not None:
                return hit
        backoff = 4.0
        for attempt in range(4):
            await self._throttle()
            self.calls += 1
            lbl = label or path
            self.endpoints_used[lbl] = self.endpoints_used.get(lbl, 0) + 1
            try:
                resp = await self._http.get(path, params=params)
            except httpx.HTTPError as exc:
                if attempt == 3:
                    raise CoingeckoError(f"network error: {exc}") from exc
                await asyncio.sleep(backoff)
                backoff *= 2
                continue
            if resp.status_code == 200:
                data = resp.json()
                if ttl:
                    self.cache.put(key, data, ttl)
                return data
            if resp.status_code == 429:
                log.warning("CoinGecko rate limit on %s, backing off %.0fs", path, backoff)
                await asyncio.sleep(backoff)
                backoff *= 2
                continue
            if resp.status_code == 404:
                raise NotFound(path)
            body = resp.text[:300]
            if resp.status_code in (401, 403):
                raise PaidPlanRequired(f"{path}: HTTP {resp.status_code} {body}")
            if resp.status_code >= 500 and attempt < 3:
                await asyncio.sleep(backoff)
                continue
            raise CoingeckoError(f"{path}: HTTP {resp.status_code} {body}")
        raise CoingeckoError(f"{path}: rate limited after retries")

    # ------------------------------------------------------------------ endpoints
    async def tokens_multi(self, addresses: list[str]) -> list[dict]:
        out: list[dict] = []
        step = MULTI_LIMIT[self.plan]
        for i in range(0, len(addresses), step):
            chunk = addresses[i:i + step]
            try:
                d = await self.get(f"/onchain/networks/{NETWORK}/tokens/multi/{','.join(chunk)}",
                                   ttl=300, label="/onchain/networks/solana/tokens/multi/{addresses}")
                out.extend(d.get("data") or [])
            except NotFound:
                continue
        return out

    async def token_pools(self, address: str) -> list[dict]:
        try:
            d = await self.get(f"/onchain/networks/{NETWORK}/tokens/{address}/pools", {"page": 1},
                               ttl=1800, label="/onchain/networks/solana/tokens/{address}/pools")
        except NotFound:
            return []
        return d.get("data") or []

    async def pool_ohlcv_minute(self, pool: str, token: str, before_ts: int, limit: int = 1000,
                                currency: str = "token") -> list[list[float]]:
        """Minute candles [ts, o, h, l, c, v] for `token` in `pool`, newest first, ts <= before_ts.

        currency="token": prices are in units of the pool's other token. currency="usd": in USD.
        """
        params = {"aggregate": 1, "limit": limit, "before_timestamp": int(before_ts),
                  "currency": currency, "token": token}
        d = await self.get(f"/onchain/networks/{NETWORK}/pools/{pool}/ohlcv/minute", params,
                           ttl=3600, label="/onchain/networks/solana/pools/{pool}/ohlcv/minute")
        return ((d.get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []

    async def pool_trades(self, pool: str) -> list[dict]:
        try:
            d = await self.get(f"/onchain/networks/{NETWORK}/pools/{pool}/trades", ttl=60,
                               label="/onchain/networks/solana/pools/{pool}/trades")
        except NotFound:
            return []
        return d.get("data") or []

    async def simple_price(self, ids: list[str]) -> dict[str, float]:
        d = await self.get("/simple/price", {"ids": ",".join(ids), "vs_currencies": "usd"}, ttl=300,
                           label="/simple/price")
        return {k: float(v.get("usd")) for k, v in d.items() if v.get("usd") is not None}
