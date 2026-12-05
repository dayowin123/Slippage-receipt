"""Plain-language tips built only from the numbers in the report (no advice to trade, no profit claims)."""
from __future__ import annotations

SIZE_BUCKETS = [(0, 100, "under $100"), (100, 1_000, "$100-$1k"), (1_000, 10_000, "$1k-$10k"),
                (10_000, float("inf"), "over $10k")]
MIN_GROUP = 2  # only talk about a group with at least this many priced swaps


def _usd(x: float) -> str:
    sign = "-" if x < 0 else ""
    x = abs(x)
    if x >= 1000:
        return f"{sign}${x:,.0f}"
    if x >= 1:
        return f"{sign}${x:,.2f}"
    return f"{sign}${x:.4f}"


def _venue(row: dict) -> str:
    v = [x for x in row.get("venues") or [] if x not in ("Jupiter", "Jupiter v4", "OKX DEX", "Raydium Router")]
    agg = [x for x in row.get("venues") or [] if x not in v]
    if agg and v:
        return f"{agg[0]} → {v[0]}"
    return (agg or v or ["unknown route"])[0]


def _group(rows: list[dict], key) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in rows:
        k = key(r)
        g = out.setdefault(k, {"n": 0, "size": 0.0, "cost": 0.0})
        g["n"] += 1
        g["size"] += r["slippage"]["size_usd"]
        g["cost"] += r["slippage"]["cost_usd"]
    for g in out.values():
        g["pct"] = g["cost"] / g["size"] * 100 if g["size"] else 0.0
    return out


def _bucket(size: float) -> str:
    for lo, hi, name in SIZE_BUCKETS:
        if lo <= size < hi:
            return name
    return SIZE_BUCKETS[-1][2]


def build_tips(rows: list[dict], summary: dict) -> list[str]:
    priced = [r for r in rows if r.get("slippage") and r.get("flag") not in ("excluded", "dust")]
    tips: list[str] = []
    if not rows:
        return ["No swaps found in this wallet's recent transactions. Transfers, NFT activity and failed "
                "transactions are not swaps, so they are skipped."]
    if not priced:
        return ["Swaps were found but none could be priced against a CoinGecko pool in the 15 minutes before "
                "the trade, so no slippage is reported. This happens with brand-new or very thin tokens."]

    total, vol = summary["hidden_cost_usd"], summary["volume_usd"]
    pct = summary["avg_slippage_pct_weighted"] or 0
    tips.append(f"Across {len(priced)} priced swaps worth {_usd(vol)}, the hidden cost was {_usd(total)} "
                f"({pct:.2f}% of the value you traded).")

    worst = max(priced, key=lambda r: r["slippage"]["cost_pct"])
    if worst["slippage"]["cost_pct"] >= 1:
        ref = worst.get("reference") or {}
        liq = ref.get("pool_liquidity_usd")
        line = (f"Worst fill: {worst['side']} {worst['token']['symbol']} for {_usd(worst['slippage']['size_usd'])} "
                f"cost {worst['slippage']['cost_pct']:.2f}% ({_usd(worst['slippage']['cost_usd'])}).")
        if liq:
            share = worst["slippage"]["size_usd"] / liq * 100 if liq else 0
            line += (f" Its deepest CoinGecko pool holds {_usd(liq)} today, so this trade was {share:.2f}% of that "
                     f"(liquidity at trade time may have been different).")
        tips.append(line)

    by_venue = {k: g for k, g in _group(priced, _venue).items() if g["n"] >= MIN_GROUP}
    if len(by_venue) >= 2:
        hi = max(by_venue.items(), key=lambda kv: kv[1]["pct"])
        lo = min(by_venue.items(), key=lambda kv: kv[1]["pct"])
        if hi[1]["pct"] - lo[1]["pct"] >= 0.5:
            tips.append(f"Route matters: swaps via {hi[0]} cost {hi[1]['pct']:.2f}% on average ({hi[1]['n']} swaps) "
                        f"vs {lo[1]['pct']:.2f}% via {lo[0]} ({lo[1]['n']} swaps).")

    by_size = {k: g for k, g in _group(priced, lambda r: _bucket(r["slippage"]["size_usd"])).items()
               if g["n"] >= MIN_GROUP}
    if len(by_size) >= 2:
        hi = max(by_size.items(), key=lambda kv: kv[1]["pct"])
        lo = min(by_size.items(), key=lambda kv: kv[1]["pct"])
        if hi[1]["pct"] - lo[1]["pct"] >= 0.5:
            tips.append(f"Size matters: trades {hi[0]} cost {hi[1]['pct']:.2f}% on average vs {lo[1]['pct']:.2f}% "
                        f"for trades {lo[0]}" + (" (negative = filled better than the reference on average)." if lo[1]['pct'] < 0 else "."))

    by_token = _group(priced, lambda r: r["token"]["symbol"])
    costly = sorted(((k, g) for k, g in by_token.items() if g["pct"] >= 1), key=lambda kv: -kv[1]["cost"])
    if costly:
        k, g = costly[0]
        tips.append(f"{k} was your most expensive token to trade: {g['pct']:.2f}% average hidden cost over "
                    f"{g['n']} swap{'s' if g['n'] > 1 else ''}. On thin tokens, a lower max-slippage setting, "
                    f"a limit order, or splitting the order usually narrows this.")

    big = [r for r in priced if (r.get("reference") or {}).get("pool_liquidity_usd")
           and r["slippage"]["size_usd"] > 0.01 * r["reference"]["pool_liquidity_usd"]]
    if big:
        tips.append(f"{len(big)} swap{'s were' if len(big) > 1 else ' was'} larger than 1% of the liquidity in the token's "
                    f"deepest pool (as CoinGecko shows it today). Price impact grows quickly past that point.")

    better = [r for r in priced if r["flag"] == "better"]
    if better:
        tips.append(f"{len(better)} swap{'s' if len(better) > 1 else ''} filled better than the reference. "
                    "That is usually the price moving within the minute (the reference is the previous minute's close), "
                    "not an edge, and it is netted into the total.")

    side = summary.get("side_costs_sol") or 0
    net = summary.get("network_costs_sol") or 0
    if net or side:
        usd = summary.get("network_costs_usd_approx")
        extra = f" (about {_usd(usd)})" if usd else ""
        tips.append(f"Separately, network fees and Jito tips came to {net:.5f} SOL{extra}"
                    + (f", plus {side:.5f} SOL of side-payments (bot fees / relay tips) on token-for-token swaps" if side else "")
                    + ". These are not in the slippage numbers.")
    excl = [r for r in rows if r.get("flag") == "excluded"]
    if excl:
        tips.append(f"{len(excl)} transaction{'s are' if len(excl) > 1 else ' is'} shown but left out of the totals because "
                    "the two sides differ by more than 50% at market prices (funds also moved elsewhere, or a price broke).")
    if pct < 0.3 and worst["slippage"]["cost_pct"] < 1:
        tips.append("Execution looks tight: nothing here stands out as costly.")
    return tips
