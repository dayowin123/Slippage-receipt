"""Build an execution-quality report for one wallet: Solana swaps x CoinGecko minute prices."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from typing import Awaitable, Callable

from . import pricing
from .coingecko import CoingeckoClient, CoingeckoError, HISTORY_LIMIT_DAYS, PaidPlanRequired
from .pricing import Reference, normalize_candles, reference_price
from .solana_rpc import SolanaRPC
from .swaps import SOL, USDC_MINT, USDT_MINT, Skip, Swap, parse_swap, quote_side
from .tips import build_tips

log = logging.getLogger(__name__)

BASE58 = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
STABLES = {USDC_MINT: "usd-coin", USDT_MINT: "tether"}
QUOTES = (USDC_MINT, USDT_MINT, SOL)
DUST_USD = 0.05
# Fallback reference pool for SOL if the pool list has no SOL/USDC pool (Orca SOL/USDC whirlpool).
SOL_USDC_FALLBACK = "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE"
FALLBACK_SYMBOLS = {SOL: "SOL", USDC_MINT: "USDC", USDT_MINT: "USDT"}

ATTRIBUTION = {"text": "Data by CoinGecko", "url": "https://www.coingecko.com"}

METHOD = [
    "Swaps: the wallet's own balance changes in each successful transaction (Solana RPC getTransaction, jsonParsed). "
    "Exactly one asset down and one asset up = a swap. SOL and wrapped SOL count as one asset.",
    "Not counted as slippage (shown separately): the network fee, Jito tips, rent for token accounts, "
    "and small SOL side-payments on token-for-token swaps. Fees a trading bot, front-end or relayer takes inside the swap ARE counted, "
    "because they are part of what the trade cost. A payment to another wallet in the same transaction (more than 5% of the leg, "
    "e.g. 'swap and pay') is added back so only the swap is measured.",
    "Market price: CoinGecko onchain minute OHLCV (in quote-token terms) of the token's deepest pool against the asset it was traded for "
    "(SOL, USDC or USDT); a deeper pool against another of those is used if the direct one holds under 25% of its liquidity. "
    "Pools whose price is more than 25% off CoinGecko's token price are ignored (spoofed/broken pools). "
    "We use the CLOSE of the last minute candle before the swap's minute, so your own trade is not in the reference. "
    "The swap minute's own low-high range is shown as the noise band.",
    "Hidden cost = market value of what you gave up - market value of what you got. Slippage % = hidden cost / market value given up. "
    "Direct method: priced in the quote asset of the pool (no USD conversion noise), then converted to USD. "
    "USD method (token-for-token, or no pool against the quote): each leg valued in USD.",
    "USD values: SOL from the SOL/USDC pool candle in USDC terms x CoinGecko's USDC price; USDC and USDT from CoinGecko /simple/price at report time.",
    "Flags: >= 3% high, >= 1% watch, <= -1% better than reference (usually price movement within the minute, not luck). "
    "Anything beyond +/-50% is shown but excluded from totals (not a plain swap, or a broken price). "
    "References older than 15 minutes are not used (swap left unpriced). One-minute candles cannot see moves inside the minute, "
    "so treat single swaps under ~0.5% as noise.",
]


class ReportError(Exception):
    pass


ProgressFn = Callable[[str], Awaitable[None] | None]


async def _progress(cb: ProgressFn | None, msg: str) -> None:
    log.info(msg)
    if cb:
        res = cb(msg)
        if asyncio.iscoroutine(res):
            await res


def valid_wallet(addr: str) -> bool:
    return bool(addr) and bool(BASE58.match(addr.strip()))


def _iso(ts: int | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


def _pool_tokens(pool: dict) -> tuple[str, str]:
    rel = pool.get("relationships") or {}
    b = ((rel.get("base_token") or {}).get("data") or {}).get("id", "")
    q = ((rel.get("quote_token") or {}).get("data") or {}).get("id", "")
    return b.split("_", 1)[-1], q.split("_", 1)[-1]


def _pool_dex(pool: dict) -> str:
    return (((pool.get("relationships") or {}).get("dex") or {}).get("data") or {}).get("id", "")


def choose_pool(pools: list[dict], token: str, counters: tuple[str, ...],
                ref_price_usd: float | None = None, max_dev: float = 0.25,
                min_share: float = 0.25) -> tuple[dict, str] | None:
    """Pick the reference pool for `token` among pools that pair it with one of `counters`.

    counters[0] is the preferred counter asset (the quote the wallet actually traded against,
    which allows the direct method). It is used when its deepest pool holds at least
    `min_share` of the liquidity of the deepest acceptable pool overall; otherwise the deepest
    pool overall wins. Pools whose USD price for the token is more than `max_dev` away from
    CoinGecko's token price are skipped (protects against spoofed or broken pools).
    """
    best: dict[str, tuple[float, dict]] = {}
    for p in pools:
        b, q = _pool_tokens(p)
        if token not in (b, q):
            continue
        counter = q if b == token else b
        if counter not in counters:
            continue
        a = p.get("attributes") or {}
        if ref_price_usd:
            px = a.get("base_token_price_usd") if b == token else a.get("quote_token_price_usd")
            try:
                if px and abs(float(px) / ref_price_usd - 1) > max_dev:
                    continue
            except (TypeError, ValueError, ZeroDivisionError):
                pass
        try:
            reserve = float(a.get("reserve_in_usd") or 0)
        except (TypeError, ValueError):
            reserve = 0.0
        if counter not in best or reserve > best[counter][0]:
            best[counter] = (reserve, p)
    if not best:
        return None
    top_counter = max(best, key=lambda c: best[c][0])
    pref = counters[0]
    if pref in best and best[pref][0] >= min_share * best[top_counter][0]:
        return best[pref][1], pref
    return best[top_counter][1], top_counter


class CandleStore:
    """Fetches and caches minute candles per (pool, token) for a set of swap times."""

    def __init__(self, cg: CoingeckoClient, max_fetches_per_series: int = 4):
        self.cg = cg
        self.max_fetches = max_fetches_per_series
        self.series: dict[tuple[str, str], list[tuple]] = {}
        self.covered: dict[tuple[str, str], list[tuple[int, int]]] = {}
        self.errors: list[str] = []

    def _is_covered(self, key, minute: int) -> bool:
        return any(lo <= minute - pricing.MAX_REF_AGE_S and minute <= hi for lo, hi in self.covered.get(key, []))

    async def load(self, pool: str, token: str, times: list[int]) -> None:
        key = (pool, token)
        pending = sorted({pricing.minute_floor(t) for t in times}, reverse=True)
        fetches = 0
        while pending and fetches < self.max_fetches:
            pending = [m for m in pending if not self._is_covered(key, m)]
            if not pending:
                break
            before = pending[0]
            fetches += 1
            try:
                raw = await self.cg.pool_ohlcv_minute(pool, token, before_ts=before)
            except PaidPlanRequired as exc:
                self.errors.append(f"minute candles for {pool[:6]}… need a paid plan for this date: {exc}")
                break
            except CoingeckoError as exc:
                self.errors.append(f"candles for pool {pool[:6]}…: {exc}")
                break
            candles = normalize_candles(raw)
            merged = {c[0]: c for c in self.series.get(key, [])}
            merged.update({c[0]: c for c in candles})
            self.series[key] = [merged[k] for k in sorted(merged)]
            if len(raw) < 1000:
                lo = -1  # the pool has no older candles
            else:
                lo = candles[0][0] if candles else before
            self.covered.setdefault(key, []).append((lo, before))
            pending = pending[1:] if not candles else pending

    def ref(self, pool: str, token: str, ts: int) -> Reference | None:
        return reference_price(self.series.get((pool, token), []), ts)


async def collect_swaps(rpc: SolanaRPC, wallet: str, want: int, scan_limit: int,
                        progress: ProgressFn | None = None) -> tuple[list[Swap], list[Skip], int]:
    swaps: list[Swap] = []
    skips: list[Skip] = []
    scanned = 0
    before = None
    while len(swaps) < want and scanned < scan_limit:
        page = await rpc.signatures(wallet, limit=min(100, scan_limit - scanned), before=before)
        if not page:
            break
        before = page[-1]["signature"]
        ok = [s for s in page if not s.get("err")]
        skips += [Skip(s["signature"], "failed transaction") for s in page if s.get("err")]
        scanned += len(page)
        for i in range(0, len(ok), 20):
            chunk = ok[i:i + 20]
            await _progress(progress, f"Reading transactions… {len(swaps)} swaps found so far")
            txs = await rpc.transactions([s["signature"] for s in chunk])
            for s in chunk:
                r = parse_swap(txs.get(s["signature"]), wallet, s["signature"])
                if isinstance(r, Swap):
                    if not r.block_time:
                        r.block_time = int(s.get("blockTime") or 0)
                    swaps.append(r)
                else:
                    skips.append(r)
                if len(swaps) >= want:
                    break
            if len(swaps) >= want:
                break
        if len(page) < 100:
            break
    return swaps, skips, scanned


async def build_report(wallet: str, cg: CoingeckoClient, rpc: SolanaRPC, max_swaps: int = 20,
                       scan_limit: int = 150, cross_check: bool = True,
                       progress: ProgressFn | None = None) -> dict:
    wallet = (wallet or "").strip()
    if not valid_wallet(wallet):
        raise ReportError("That doesn't look like a Solana wallet address.")
    t0 = time.time()
    cg_calls0, rpc_calls0, unread0 = cg.calls, rpc.calls, rpc.unread

    await _progress(progress, "Reading recent transactions from Solana…")
    swaps, skips, scanned = await collect_swaps(rpc, wallet, max_swaps, scan_limit, progress)

    rows: list[dict] = []
    notes: list[str] = []
    tokens_meta: dict[str, dict] = {}
    pools_used: dict[str, dict] = {}

    if swaps:
        mints = sorted({m for s in swaps for m in (s.mint_in, s.mint_out)} | {SOL})
        await _progress(progress, f"Found {len(swaps)} swaps. Looking up {len(mints)} tokens on CoinGecko…")
        for t in await cg.tokens_multi(mints):
            a = t.get("attributes") or {}
            if a.get("address"):
                tokens_meta[a["address"]] = a
        stable_usd = {}
        try:
            sp = await cg.simple_price(list(STABLES.values()))
            stable_usd = {m: sp[cid] for m, cid in STABLES.items() if cid in sp}
        except CoingeckoError as exc:
            notes.append(f"Stablecoin USD price unavailable ({exc}); USDC/USDT valued at $1.00.")
        for m in STABLES:
            stable_usd.setdefault(m, 1.0)

        def sym(m: str) -> str:
            return (tokens_meta.get(m) or {}).get("symbol") or FALLBACK_SYMBOLS.get(m) or m[:4] + "…"

        def price_hint(m: str) -> float | None:
            try:
                return float((tokens_meta.get(m) or {}).get("price_usd") or 0) or None
            except (TypeError, ValueError):
                return None

        # --- reference pools -------------------------------------------------
        await _progress(progress, "Choosing reference pools on CoinGecko…")
        pool_lists: dict[str, list[dict]] = {}

        async def pools_for(m: str) -> list[dict]:
            if m not in pool_lists:
                try:
                    pool_lists[m] = await cg.token_pools(m)
                except CoingeckoError as exc:
                    notes.append(f"Pools for {sym(m)} unavailable: {exc}")
                    pool_lists[m] = []
            return pool_lists[m]

        sol_choice = choose_pool(await pools_for(SOL), SOL, (USDC_MINT,))
        sol_pool = sol_choice[0]["attributes"]["address"] if sol_choice else SOL_USDC_FALLBACK
        pools_used[sol_pool] = _pool_info(sol_choice[0] if sol_choice else None, sol_pool)

        plan_rows = []
        for s in swaps:
            q = quote_side(s.mint_in, s.mint_out)
            x = s.mint_out if q == s.mint_in else s.mint_in
            direct_q = q if q in QUOTES else None
            if x == SOL and q == USDC_MINT:
                choice = (sol_choice[0], USDC_MINT) if sol_choice else None
            else:
                counters = ((direct_q,) if direct_q else ()) + tuple(c for c in QUOTES if c not in (direct_q, x))
                choice = choose_pool(await pools_for(x), x, counters, price_hint(x))
            plan_rows.append((s, x, q, choice))
            if choice:
                addr = choice[0]["attributes"]["address"]
                pools_used.setdefault(addr, _pool_info(choice[0], addr))
            # In USD mode the quote leg also needs its own USD price.
            if choice and choice[1] != q and q not in STABLES and q != SOL:
                qc = choose_pool(await pools_for(q), q, QUOTES, price_hint(q))
                if qc:
                    pools_used.setdefault(qc[0]["attributes"]["address"], _pool_info(qc[0], qc[0]["attributes"]["address"]))
                plan_rows[-1] = (s, x, q, choice, qc)

        # --- candles -----------------------------------------------------------
        store = CandleStore(cg)
        need: dict[tuple[str, str], set[int]] = {}
        oldest_ok = None
        days = HISTORY_LIMIT_DAYS.get(cg.plan)
        if days:
            oldest_ok = int(time.time()) - days * 86400 + 3600
        for pr in plan_rows:
            s, x, q, choice = pr[:4]
            if oldest_ok and s.block_time < oldest_ok:
                continue
            if choice:
                need.setdefault((choice[0]["attributes"]["address"], x), set()).add(s.block_time)
                if choice[1] == SOL:
                    need.setdefault((sol_pool, SOL), set()).add(s.block_time)
            if len(pr) > 4 and pr[4]:
                need.setdefault((pr[4][0]["attributes"]["address"], q), set()).add(s.block_time)
                if pr[4][1] == SOL:
                    need.setdefault((sol_pool, SOL), set()).add(s.block_time)
            if SOL in (s.mint_in, s.mint_out):
                need.setdefault((sol_pool, SOL), set()).add(s.block_time)
        await _progress(progress, f"Fetching CoinGecko minute candles for {len(need)} pool series…")
        for (pool, tok), times in need.items():
            await store.load(pool, tok, sorted(times))
        notes += store.errors

        def usd_of(m: str, ts: int, choice=None) -> tuple[float | None, str]:
            if m in STABLES:
                return stable_usd[m], "CoinGecko /simple/price"
            if m == SOL:
                r = store.ref(sol_pool, SOL, ts)
                return (r.price * stable_usd[USDC_MINT], "SOL/USDC minute close") if r else (None, "no SOL candle")
            if choice:
                pool_addr = choice[0]["attributes"]["address"]
                r = store.ref(pool_addr, m, ts)
                if not r:
                    return None, "no candle"
                cu, _ = usd_of(choice[1], ts)
                return (r.price * cu, f"minute close vs {sym(choice[1])}") if cu else (None, "no counter price")
            return None, "no CoinGecko pool"

        # --- rows -----------------------------------------------------------------
        for pr in plan_rows:
            s, x, q, choice = pr[:4]
            qchoice = pr[4] if len(pr) > 4 else None
            side = "buy" if s.mint_out == x else "sell"
            if q not in QUOTES:
                side = "swap"
            amt_x = s.amount_out if side in ("buy", "swap") else s.amount_in
            amt_q = s.amount_in if side in ("buy", "swap") else s.amount_out
            row = {
                "signature": s.signature, "time": s.block_time, "time_utc": _iso(s.block_time),
                "side": side,
                "token": {"mint": x, "symbol": sym(x)},
                "quote": {"mint": q, "symbol": sym(q)},
                "sold": {"mint": s.mint_in, "symbol": sym(s.mint_in), "amount": s.amount_in},
                "bought": {"mint": s.mint_out, "symbol": sym(s.mint_out), "amount": s.amount_out},
                "venues": s.venues,
                "network_fee_sol": s.network_fee_sol, "tip_sol": s.tip_sol, "rent_sol": s.rent_sol,
                "extra_sol": s.extra_sol,
                "reference": None, "slippage": None, "flag": "unpriced", "confidence": None, "notes": [],
                "explorer": f"https://solscan.io/tx/{s.signature}",
            }
            if oldest_ok and s.block_time < oldest_ok:
                row["notes"].append("Older than 180 days: Demo key cannot read these candles (Analyst can).")
            elif not choice:
                row["notes"].append(f"No CoinGecko pool for {sym(x)} against SOL/USDC/USDT.")
            else:
                pool_addr = choice[0]["attributes"]["address"]
                ref = store.ref(pool_addr, x, s.block_time)
                ref_pool = pools_used.get(pool_addr, {})
                if ref is None:
                    row["notes"].append("No minute candle in the 15 minutes before this swap.")
                elif choice[1] == q:
                    qusd, qsrc = usd_of(q, s.block_time)
                    if qusd:
                        sl = pricing.direct_slippage(side, amt_x, amt_q, ref.price, qusd)
                        row["slippage"] = sl.to_dict()
                        row["reference"] = {**ref.to_dict(), "pool": pool_addr, "pool_name": ref_pool.get("name"),
                                            "dex": ref_pool.get("dex"), "unit": f"{sym(q)} per {sym(x)}",
                                            "candle_utc": _iso(ref.candle_ts), "quote_usd": qusd,
                                            "quote_usd_source": qsrc,
                                            "pool_liquidity_usd": ref_pool.get("reserve_in_usd")}
                        row["in_minute_band"] = pricing.fill_in_band(sl.fill_price, ref)
                    else:
                        row["notes"].append(f"No USD price for {sym(q)} at that minute.")
                else:
                    ux, srcx = usd_of(x, s.block_time, choice)
                    uq, srcq = usd_of(q, s.block_time, qchoice)
                    if ux and uq:
                        sl = pricing.usd_slippage(side, amt_x, ux, amt_q, uq)
                        row["slippage"] = sl.to_dict()
                        row["reference"] = {**ref.to_dict(), "pool": pool_addr, "pool_name": ref_pool.get("name"),
                                            "dex": ref_pool.get("dex"), "unit": "USD",
                                            "candle_utc": _iso(ref.candle_ts),
                                            "leg_prices_usd": {sym(x): ux, sym(q): uq},
                                            "leg_sources": {sym(x): srcx, sym(q): srcq},
                                            "pool_liquidity_usd": ref_pool.get("reserve_in_usd")}
                        row["notes"].append("USD method: legs priced separately (noisier than the direct method).")
                    else:
                        row["notes"].append("Could not value both legs in USD at that minute.")
                if row["slippage"] and row["slippage"]["size_usd"] < DUST_USD:
                    row["flag"] = "dust"
                    row["notes"].append(f"Dust-sized swap (under ${DUST_USD}); not counted in totals.")
                elif row["slippage"]:
                    row["flag"] = pricing.flag_for(row["slippage"]["cost_pct"])
                    if row["flag"] == "excluded":
                        row["notes"].append("Excluded from totals: the two sides differ by more than 50% at market prices. "
                                            "Usually funds also went to another wallet in this transaction, or the token "
                                            "crashed/pumped inside the minute.")
                    age = row["reference"]["age_s"]
                    row["confidence"] = "low" if age > pricing.STALE_WARN_S else "normal"
                    if age > pricing.STALE_WARN_S:
                        row["notes"].append(f"Reference candle is {age // 60} min old (thinly traded pool).")
                    if row.get("in_minute_band") and abs(row["slippage"]["cost_pct"]) >= 1:
                        row["notes"].append("Fill is inside that minute's price range: part of this may be market movement.")
            if s.forwarded:
                row["forwarded"] = {sym(m): a for m, a in s.forwarded.items()}
                row["notes"].append("Tokens sent to/received from another wallet in the same transaction were "
                                    "added back so only the swap is measured.")
            rows.append(row)

        if cross_check:
            await _cross_check(cg, rows, pools_used, notes)

    unread = rpc.unread - unread0
    if unread:
        notes.append(f"{unread} transactions could not be read (Solana RPC rate limit); they are left out. "
                     "A private RPC URL (SOLANA_RPC_URL) avoids this.")
    rows.sort(key=lambda r: r["time"], reverse=True)
    summary = pricing.summarize(rows)
    sol_usd_now = None
    sol_rows = [r for r in rows if r.get("reference") and r["quote"]["mint"] == SOL and r["reference"].get("quote_usd")]
    if sol_rows:
        sol_usd_now = sol_rows[0]["reference"]["quote_usd"]
    summary["network_costs_usd_approx"] = (summary["network_costs_sol"] * sol_usd_now) if sol_usd_now else None
    summary["side_costs_sol"] = sum(r.get("extra_sol", 0) for r in rows)

    return {
        "wallet": wallet,
        "generated_at": _iso(int(time.time())),
        "coingecko_plan": cg.plan,
        "rows": rows,
        "summary": summary,
        "tips": build_tips(rows, summary),
        "method": METHOD,
        "notes": notes,
        "scan": {"signatures_scanned": scanned, "swaps": len(swaps),
                 "skipped": _count_reasons(skips), "max_swaps": max_swaps},
        "pools": pools_used,
        "usage": {"coingecko_calls": cg.calls - cg_calls0, "solana_rpc_calls": rpc.calls - rpc_calls0,
                  "seconds": round(time.time() - t0, 1),
                  "coingecko_endpoints": dict(cg.endpoints_used)},
        "attribution": ATTRIBUTION,
    }


def _pool_info(pool: dict | None, addr: str) -> dict:
    if not pool:
        return {"address": addr, "name": "SOL / USDC (fallback)", "dex": "orca", "reserve_in_usd": None,
                "url": f"https://www.geckoterminal.com/solana/pools/{addr}"}
    a = pool.get("attributes") or {}
    try:
        reserve = float(a.get("reserve_in_usd") or 0)
    except (TypeError, ValueError):
        reserve = None
    return {"address": addr, "name": a.get("name"), "dex": _pool_dex(pool), "reserve_in_usd": reserve,
            "url": f"https://www.geckoterminal.com/solana/pools/{addr}"}


def _count_reasons(skips: list[Skip]) -> dict[str, int]:
    out: dict[str, int] = {}
    for s in skips:
        k = s.reason.split(" (")[0]
        out[k] = out.get(k, 0) + 1
    return out


async def _cross_check(cg: CoingeckoClient, rows: list[dict], pools: dict, notes: list[str],
                       max_pools: int = 3) -> None:
    """For swaps in the last 24h, look for the same tx in CoinGecko's trade list of the reference
    pool. When found, record CoinGecko's own USD value of the trade next to ours."""
    now = time.time()
    recent = [r for r in rows if r.get("reference") and r.get("slippage") and now - r["time"] < 23 * 3600]
    by_pool: dict[str, list[dict]] = {}
    for r in recent:
        by_pool.setdefault(r["reference"]["pool"], []).append(r)
    for pool in list(by_pool)[:max_pools]:
        try:
            trades = await cg.pool_trades(pool)
        except CoingeckoError as exc:
            notes.append(f"Cross-check skipped for {pool[:6]}…: {exc}")
            continue
        index = {((t.get("attributes") or {}).get("tx_hash")): t.get("attributes") or {} for t in trades}
        for r in by_pool[pool]:
            a = index.get(r["signature"])
            if not a:
                continue
            try:
                cg_vol = float(a.get("volume_in_usd") or 0)
            except (TypeError, ValueError):
                continue
            sl = r["slippage"]
            # The real dollar value of the trade is its quote leg at fill (what was paid on a buy,
            # what was received on a sell); CoinGecko's volume_in_usd measures the same thing.
            ours = sl["received_usd"] if r["side"] == "sell" else sl["size_usd"]
            x = r["token"]["mint"]
            our_amt = r["bought"]["amount"] if r["bought"]["mint"] == x else r["sold"]["amount"]
            cg_amt = None
            try:
                if a.get("to_token_address") == x:
                    cg_amt = float(a.get("to_token_amount"))
                elif a.get("from_token_address") == x:
                    cg_amt = float(a.get("from_token_amount"))
            except (TypeError, ValueError):
                cg_amt = None
            r["cross_check"] = {
                "source": "/onchain/networks/solana/pools/{pool}/trades",
                "coingecko_volume_usd": cg_vol,
                "our_value_usd": ours,
                "value_diff_pct": (ours - cg_vol) / cg_vol * 100 if cg_vol else None,
                "coingecko_token_amount": cg_amt,
                "our_token_amount": our_amt,
                "amount_match": (abs(cg_amt - our_amt) / our_amt < 0.001) if cg_amt and our_amt else None,
                "coingecko_kind": a.get("kind"),
            }
