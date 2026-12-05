"""Price matching and the full report pipeline, with fake CoinGecko / Solana clients (no network)."""
import asyncio
import json
from pathlib import Path

import pytest

from slippage import pricing
from slippage.report import CandleStore, build_report, choose_pool, valid_wallet
from slippage.swaps import SOL, USDC_MINT
from slippage.tips import build_tips

FIX = Path(__file__).parent / "fixtures"
INDEX = json.loads((FIX / "index.json").read_text())
FPSP = "FpSp7g8MrSehhw4jQVEQWP1fR7n3C2qksiabQHN3pump"


def pool(addr, base, quote, reserve, base_px=None, quote_px=None, dex="raydium"):
    return {"id": f"solana_{addr}", "type": "pool",
            "attributes": {"address": addr, "name": f"{base[:4]} / {quote[:4]}", "reserve_in_usd": str(reserve),
                           "base_token_price_usd": base_px, "quote_token_price_usd": quote_px},
            "relationships": {"base_token": {"data": {"id": f"solana_{base}"}},
                              "quote_token": {"data": {"id": f"solana_{quote}"}},
                              "dex": {"data": {"id": dex}}}}


# ----------------------------------------------------------------- choose_pool
def test_choose_pool_prefers_traded_quote_then_depth():
    pools = [pool("P1", FPSP, SOL, 50_000), pool("P2", FPSP, USDC_MINT, 120_000), pool("P3", FPSP, SOL, 80_000)]
    p, c = choose_pool(pools, FPSP, (SOL, USDC_MINT))
    assert p["attributes"]["address"] == "P3" and c == SOL     # 80k >= 25% of 120k
    pools.append(pool("P4", FPSP, USDC_MINT, 1_000_000))
    p, c = choose_pool(pools, FPSP, (SOL, USDC_MINT))
    assert p["attributes"]["address"] == "P4" and c == USDC_MINT  # SOL pool too shallow now


def test_choose_pool_skips_spoofed_price_and_handles_token_as_quote():
    pools = [pool("FAKE", FPSP, SOL, 9_000_000_000, base_px="5.0"),
             pool("REAL", SOL, FPSP, 40_000, quote_px="0.0000101")]
    p, c = choose_pool(pools, FPSP, (SOL,), ref_price_usd=0.00001)
    assert p["attributes"]["address"] == "REAL" and c == SOL
    assert choose_pool([], FPSP, (SOL,)) is None


def test_valid_wallet():
    assert valid_wallet("DJGTKwa6b6h7wJW7XpyKLHyn51CSMo7G6iA788BYjAgL")
    assert not valid_wallet("0xabc")
    assert not valid_wallet("DJGTKwa6b6h7wJW7XpyKLHyn51CSMo7G6iA788BYjAgl0")  # 0 not base58


# ----------------------------------------------------------------- fakes
class FakeCG:
    plan = "demo"

    def __init__(self, candles_by_key, pools_by_token, tokens):
        self.candles = candles_by_key
        self.pools = pools_by_token
        self.tokens = tokens
        self.calls = 0
        self.endpoints_used = {}
        self.ohlcv_requests = []

    async def tokens_multi(self, addrs):
        self.calls += 1
        return [{"attributes": self.tokens[a]} for a in addrs if a in self.tokens]

    async def simple_price(self, ids):
        self.calls += 1
        return {"usd-coin": 0.9996, "tether": 0.9990}

    async def token_pools(self, addr):
        self.calls += 1
        return self.pools.get(addr, [])

    async def pool_ohlcv_minute(self, pool_addr, token, before_ts, limit=1000, currency="token"):
        self.calls += 1
        self.ohlcv_requests.append((pool_addr, token, before_ts))
        rows = [c for c in self.candles.get((pool_addr, token), []) if c[0] <= before_ts]
        return sorted(rows, key=lambda c: -c[0])[:limit]

    async def pool_trades(self, pool_addr):
        self.calls += 1
        return []


class FakeRPC:
    def __init__(self, wallet, names):
        self.calls = 0
        self.unread = 0
        self.txs = {}
        self.order = []
        for n in names:
            tx = json.loads((FIX / n).read_text())
            sig = tx["transaction"]["signatures"][0]
            self.txs[sig] = tx
            self.order.append({"signature": sig, "blockTime": tx["blockTime"], "err": None})
        self.order.sort(key=lambda s: -s["blockTime"])

    async def signatures(self, address, limit=100, before=None):
        self.calls += 1
        return [] if before else self.order[:limit]

    async def transactions(self, sigs):
        self.calls += 1
        return {s: self.txs.get(s) for s in sigs}


def flat(ts, price):
    return [ts, price, price, price, price, 100.0]


def test_candle_store_pages_back_for_old_swaps():
    t_new, t_old = 1_796_428_440, 1_796_000_000
    series = [flat(t_new - 60 * i, 1.0) for i in range(1000)] + [flat(t_old - 60 * i, 2.0) for i in range(1, 30)]
    cg = FakeCG({("P", "T"): series}, {}, {})
    store = CandleStore(cg)
    asyncio.run(store.load("P", "T", [t_new + 5, t_old + 5]))
    assert len(cg.ohlcv_requests) == 2                      # second page fetched for the old swap
    assert store.ref("P", "T", t_new + 5).price == 1.0
    assert store.ref("P", "T", t_old + 5).price == 2.0


def test_full_report_pumpfun_round_trip_by_hand():
    """Buy then sell of the same pump.fun token, priced against synthetic CoinGecko candles."""
    wallet = INDEX["pumpfun_buy.json"]["wallet"]
    buy = json.loads((FIX / "pumpfun_buy.json").read_text())
    sell = json.loads((FIX / "pumpfun_sell.json").read_text())
    tb, ts = buy["blockTime"], sell["blockTime"]
    ref_sol_per_token = 3.9e-8        # market in SOL per FPSP, previous-minute close
    sol_usdc = 58.0
    candles = {
        ("FPSOL", FPSP): [flat(pricing.minute_floor(t) - 60, ref_sol_per_token) for t in (tb, ts)],
        ("SOLUSDC", SOL): [flat(pricing.minute_floor(t) - 60, sol_usdc) for t in (tb, ts)],
    }
    pools = {FPSP: [pool("FPSOL", FPSP, SOL, 30_000, base_px="0.0000023")],
             SOL: [pool("SOLUSDC", SOL, USDC_MINT, 10_000_000, base_px="58")]}
    tokens = {FPSP: {"address": FPSP, "symbol": "NIXY", "price_usd": "0.0000023"},
              SOL: {"address": SOL, "symbol": "SOL", "price_usd": "58"}}
    cg = FakeCG(candles, pools, tokens)
    rpc = FakeRPC(wallet, ["pumpfun_buy.json", "pumpfun_sell.json"])
    rep = asyncio.run(build_report(wallet, cg, rpc, max_swaps=5, cross_check=False))
    rows = {r["side"]: r for r in rep["rows"]}
    sol_usd = sol_usdc * 0.9996

    b = rows["buy"]
    amt_tok, amt_sol = 2556853.720541, 0.102
    exp_cost_sol = amt_sol - amt_tok * ref_sol_per_token
    assert b["slippage"]["method"] == "direct"
    assert b["slippage"]["size_usd"] == pytest.approx(amt_sol * sol_usd)
    assert b["slippage"]["cost_usd"] == pytest.approx(exp_cost_sol * sol_usd)
    assert b["slippage"]["cost_pct"] == pytest.approx(exp_cost_sol / amt_sol * 100)
    assert b["reference"]["pool"] == "FPSOL" and b["reference"]["unit"] == "SOL per NIXY"

    s = rows["sell"]
    amt_tok, amt_sol = 4365228.445694, 0.170620522
    exp_cost_sol = amt_tok * ref_sol_per_token - amt_sol
    assert s["slippage"]["cost_usd"] == pytest.approx(exp_cost_sol * sol_usd)
    assert s["slippage"]["cost_pct"] == pytest.approx(exp_cost_sol / (amt_tok * ref_sol_per_token) * 100)

    summ = rep["summary"]
    assert summ["swaps_priced"] == 2
    assert summ["hidden_cost_usd"] == pytest.approx(b["slippage"]["cost_usd"] + s["slippage"]["cost_usd"])
    assert rep["attribution"]["url"] == "https://www.coingecko.com"
    assert rep["tips"] and "hidden cost" in rep["tips"][0]


def test_full_report_swap_and_pay_uses_sol_usdc_pool():
    name = "jupiter_sol_to_usdc_swap_and_pay.json"
    wallet = INDEX[name]["wallet"]
    tx = json.loads((FIX / name).read_text())
    t = tx["blockTime"]
    candles = {("SOLUSDC", SOL): [flat(pricing.minute_floor(t) - 60, 57.734)]}
    pools = {SOL: [pool("SOLUSDC", SOL, USDC_MINT, 13_500_000, base_px="58")]}
    tokens = {SOL: {"address": SOL, "symbol": "SOL"}, USDC_MINT: {"address": USDC_MINT, "symbol": "USDC"}}
    rep = asyncio.run(build_report(wallet, FakeCG(candles, pools, tokens), FakeRPC(wallet, [name]), cross_check=False))
    r = rep["rows"][0]
    assert r["side"] == "sell" and r["token"]["symbol"] == "SOL" and r["quote"]["symbol"] == "USDC"
    fill = 497.303725 / 8.618099898
    assert r["slippage"]["fill_price"] == pytest.approx(fill)
    assert r["slippage"]["cost_pct"] == pytest.approx((1 - fill / 57.734) * 100)
    assert abs(r["slippage"]["cost_pct"]) < 0.2
    assert r["forwarded"]["USDC"] == pytest.approx(487.581218)


def test_report_unpriced_when_no_pool():
    wallet = INDEX["pumpfun_buy.json"]["wallet"]
    rep = asyncio.run(build_report(wallet, FakeCG({}, {}, {}), FakeRPC(wallet, ["pumpfun_buy.json"]),
                                   cross_check=False))
    assert rep["rows"][0]["flag"] == "unpriced"
    assert rep["summary"]["swaps_priced"] == 0
    assert "none could be priced" in rep["tips"][0]


def test_tips_empty_wallet():
    assert "No swaps" in build_tips([], pricing.summarize([]))[0]
