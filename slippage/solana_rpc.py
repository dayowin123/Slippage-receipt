"""Minimal async Solana JSON-RPC client: signatures + parsed transactions, rate-limit aware.

The free public endpoint (api.mainnet-beta.solana.com) limits getTransaction per IP and
per method, answering HTTP 429 or a JSON-RPC error with code 429. We send small JSON-RPC
batches, retry only the items that were throttled, and back off exponentially. Parsed
transactions never change once confirmed, so they are cached on disk.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any

import httpx

log = logging.getLogger(__name__)


class SolanaRPCError(Exception):
    pass


class SolanaRPC:
    def __init__(self, url: str, cache_dir: str | None = None, batch_size: int = 4,
                 pause: float = 1.5, max_tx_version: int = 1,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.url = url
        self.batch_size = max(1, batch_size)
        self.pause = pause
        self.max_tx_version = max_tx_version
        self.cache_dir = cache_dir
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)
        self._http = httpx.AsyncClient(timeout=45, transport=transport,
                                       headers={"user-agent": "slippage-receipt/1.0"})
        self.calls = 0
        self.unread = 0  # transactions we gave up on because of rate limits

    async def close(self) -> None:
        await self._http.aclose()

    async def _post(self, payload: Any, attempts: int = 7) -> Any:
        backoff = 2.0
        for attempt in range(attempts):
            self.calls += 1
            try:
                r = await self._http.post(self.url, json=payload)
            except httpx.HTTPError as exc:
                if attempt == attempts - 1:
                    raise SolanaRPCError(f"network error: {exc}") from exc
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 16)
                continue
            if r.status_code == 429 or r.status_code >= 500:
                log.warning("Solana RPC HTTP %s, backing off %.1fs", r.status_code, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 16)
                continue
            if r.status_code != 200:
                raise SolanaRPCError(f"HTTP {r.status_code}: {r.text[:200]}")
            return r.json()
        raise SolanaRPCError("Solana RPC kept rate-limiting (HTTP 429). Try again in a minute "
                             "or set SOLANA_RPC_URL to a free Helius/QuickNode endpoint.")

    async def call(self, method: str, params: list) -> Any:
        backoff = 1.5
        for _ in range(6):
            j = await self._post({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            err = j.get("error")
            if not err:
                return j.get("result")
            if err.get("code") == 429:
                await asyncio.sleep(backoff)
                backoff *= 2
                continue
            raise SolanaRPCError(f"{method}: {err.get('message')}")
        raise SolanaRPCError(f"{method}: rate limited")

    async def signatures(self, address: str, limit: int = 100, before: str | None = None) -> list[dict]:
        opts: dict[str, Any] = {"limit": min(limit, 1000)}
        if before:
            opts["before"] = before
        return await self.call("getSignaturesForAddress", [address, opts]) or []

    # ------------------------------------------------------------ transactions
    def _cache_path(self, sig: str) -> str | None:
        return os.path.join(self.cache_dir, f"{sig}.json") if self.cache_dir else None

    def _cache_get(self, sig: str) -> dict | None:
        p = self._cache_path(sig)
        if p and os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as fh:
                    return json.load(fh)
            except (OSError, ValueError):
                return None
        return None

    def _cache_put(self, sig: str, tx: dict) -> None:
        p = self._cache_path(sig)
        if p:
            try:
                with open(p, "w", encoding="utf-8") as fh:
                    json.dump(tx, fh)
            except OSError:
                pass

    def _tx_params(self, sig: str) -> list:
        return [sig, {"encoding": "jsonParsed", "commitment": "confirmed",
                      "maxSupportedTransactionVersion": self.max_tx_version}]

    async def transactions(self, sigs: list[str]) -> dict[str, dict | None]:
        """Fetch parsed transactions for many signatures. Missing ones map to None."""
        out: dict[str, dict | None] = {}
        todo = []
        for s in sigs:
            cached = self._cache_get(s)
            if cached is not None:
                out[s] = cached
            else:
                todo.append(s)
        backoff = self.pause
        rounds = 0
        while todo and rounds < 12:
            rounds += 1
            retry: list[str] = []
            for i in range(0, len(todo), self.batch_size):
                chunk = todo[i:i + self.batch_size]
                payload = [{"jsonrpc": "2.0", "id": k, "method": "getTransaction",
                            "params": self._tx_params(s)} for k, s in enumerate(chunk)]
                try:
                    res = await self._post(payload)
                    if isinstance(res, dict):  # endpoint refused the batch: fall back to one by one
                        res = [await self._post({**p}) for p in payload]
                except SolanaRPCError as exc:
                    log.warning("batch failed, will retry: %s", exc)
                    retry += chunk
                    continue
                by_id = {r.get("id"): r for r in res}
                for k, s in enumerate(chunk):
                    r = by_id.get(k) or {}
                    err = r.get("error")
                    if err and err.get("code") == 429:
                        retry.append(s)
                    elif err and err.get("code") == -32015 and self.max_tx_version < 1:
                        out[s] = None  # newer tx version than we asked for
                    elif err:
                        log.warning("getTransaction %s: %s", s[:12], err.get("message"))
                        out[s] = None
                    else:
                        tx = r.get("result")
                        out[s] = tx
                        if tx is not None:
                            self._cache_put(s, tx)
                await asyncio.sleep(self.pause)
            if retry:
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 8)
            todo = retry
        for s in todo:
            out.setdefault(s, None)
            self.unread += 1
        return out
