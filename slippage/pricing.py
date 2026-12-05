"""Pure functions: pick the reference price for a swap from minute candles, and do the slippage math.

Reference price rule (shown in the UI):
  market price = CLOSE of the last minute candle that ENDED BEFORE the swap's minute began,
  from the reference pool. Using the previous minute, not the swap's own minute, keeps the
  user's own trade (and its price impact) out of the reference.
  The swap's own minute candle (low..high) is shown next to it as the "noise band".
  If the newest earlier candle is older than MAX_REF_AGE_S, the swap is left unpriced
  rather than compared with a stale price.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict

MAX_REF_AGE_S = 15 * 60       # older reference candle -> unpriced
STALE_WARN_S = 5 * 60         # older than this -> "low confidence"

FLAG_HIGH = 3.0               # % hidden cost
FLAG_WATCH = 1.0
FLAG_BETTER = -1.0
SUSPECT_ABS = 50.0            # |cost| above this % of size: not a plain swap or broken price -> excluded


def minute_floor(ts: int) -> int:
    return int(ts) // 60 * 60


@dataclass
class Reference:
    price: float              # close of the reference candle
    candle_ts: int            # start of that candle (unix, UTC)
    age_s: int                # swap time - end of reference candle
    minute_low: float | None  # swap minute's low/high in the same pool, if the pool traded then
    minute_high: float | None

    def to_dict(self) -> dict:
        return asdict(self)


def normalize_candles(raw: list[list[float]]) -> list[tuple[int, float, float, float, float]]:
    """[[ts,o,h,l,c,v], ...] in any order -> sorted ascending tuples (ts,o,h,l,c), deduped."""
    seen: dict[int, tuple] = {}
    for c in raw or []:
        if len(c) < 5:
            continue
        ts = int(c[0])
        seen[ts] = (ts, float(c[1]), float(c[2]), float(c[3]), float(c[4]))
    return [seen[k] for k in sorted(seen)]


def reference_price(candles: list[tuple[int, float, float, float, float]], swap_ts: int,
                    max_age_s: int = MAX_REF_AGE_S) -> Reference | None:
    """candles must be ascending (see normalize_candles)."""
    m = minute_floor(swap_ts)
    prev = None
    same = None
    for c in candles:
        if c[0] < m:
            prev = c
        elif c[0] == m:
            same = c
        else:
            break
    if prev is None:
        return None
    age = int(swap_ts - (prev[0] + 60))
    if age > max_age_s or prev[4] <= 0:
        return None
    return Reference(price=prev[4], candle_ts=prev[0], age_s=max(age, 0),
                     minute_low=same[3] if same else None, minute_high=same[2] if same else None)


@dataclass
class Slippage:
    method: str              # "direct" (priced in the quote token) | "usd" (each leg in USD)
    side: str                # "buy" (spent quote, got token) | "sell" | "swap" (token-for-token)
    fill_price: float | None       # quote per token (direct) or USD per token bought (usd)
    market_price: float | None
    price_diff_pct: float | None   # (fill - market) / market * 100
    size_usd: float                # market value of what the wallet gave up
    received_usd: float            # market value of what it got
    cost_usd: float                # hidden cost = size - received (negative = better than reference)
    cost_pct: float                # cost / size * 100

    def to_dict(self) -> dict:
        return asdict(self)


def direct_slippage(side: str, amount_token: float, amount_quote: float, ref_quote_per_token: float,
                    quote_usd: float) -> Slippage:
    """Swap between `token` and its reference pool's quote asset; compare in quote units.

    buy : wallet paid amount_quote, got amount_token.  size = amount_quote
    sell: wallet paid amount_token, got amount_quote.  size = amount_token * ref
    hidden cost = market value given up - market value received (in quote, then x quote_usd).
    """
    if amount_token <= 0 or amount_quote <= 0 or ref_quote_per_token <= 0:
        raise ValueError("amounts and reference must be positive")
    fill = amount_quote / amount_token
    if side == "buy":
        size_q = amount_quote
        recv_q = amount_token * ref_quote_per_token
    elif side == "sell":
        size_q = amount_token * ref_quote_per_token
        recv_q = amount_quote
    else:
        raise ValueError(side)
    cost_q = size_q - recv_q
    return Slippage(
        method="direct", side=side, fill_price=fill, market_price=ref_quote_per_token,
        price_diff_pct=(fill - ref_quote_per_token) / ref_quote_per_token * 100,
        size_usd=size_q * quote_usd, received_usd=recv_q * quote_usd,
        cost_usd=cost_q * quote_usd, cost_pct=cost_q / size_q * 100,
    )


def usd_slippage(side: str, amount_token: float, usd_token: float, amount_quote: float,
                 usd_quote: float) -> Slippage:
    """Each leg valued in USD at its own reference price (token-for-token swaps, or no direct pool).

    buy / swap: wallet gave `amount_quote` of the quote asset and got `amount_token`.
    sell      : wallet gave `amount_token` and got `amount_quote`.
    fill / market price are USD per token.
    """
    if min(amount_token, usd_token, amount_quote, usd_quote) <= 0:
        raise ValueError("amounts and prices must be positive")
    token_val = amount_token * usd_token
    quote_val = amount_quote * usd_quote
    if side == "sell":
        size, recv = token_val, quote_val
    elif side in ("buy", "swap"):
        size, recv = quote_val, token_val
    else:
        raise ValueError(side)
    fill = quote_val / amount_token
    return Slippage(
        method="usd", side=side, fill_price=fill, market_price=usd_token,
        price_diff_pct=(fill - usd_token) / usd_token * 100,
        size_usd=size, received_usd=recv, cost_usd=size - recv, cost_pct=(size - recv) / size * 100,
    )


def flag_for(cost_pct: float | None) -> str:
    if cost_pct is None:
        return "unpriced"
    if abs(cost_pct) > SUSPECT_ABS:
        return "excluded"
    if cost_pct >= FLAG_HIGH:
        return "high"
    if cost_pct >= FLAG_WATCH:
        return "watch"
    if cost_pct <= FLAG_BETTER:
        return "better"
    return "ok"


def fill_in_band(fill: float | None, ref: Reference | None) -> bool | None:
    """Was the fill inside the swap minute's own low..high range in the reference pool?"""
    if fill is None or ref is None or ref.minute_low is None or ref.minute_high is None:
        return None
    lo, hi = sorted((ref.minute_low, ref.minute_high))
    return lo * 0.9999 <= fill <= hi * 1.0001


def summarize(rows: list[dict]) -> dict:
    """Totals over priced rows (dicts with 'slippage' and 'flag')."""
    priced = [r for r in rows if r.get("slippage") and r.get("flag") not in ("excluded", "dust")]
    total_size = sum(r["slippage"]["size_usd"] for r in priced)
    total_cost = sum(r["slippage"]["cost_usd"] for r in priced)
    gross_cost = sum(max(r["slippage"]["cost_usd"], 0) for r in priced)
    worst = max(priced, key=lambda r: r["slippage"]["cost_usd"], default=None)
    worst_pct = max(priced, key=lambda r: r["slippage"]["cost_pct"], default=None)
    pcts = [r["slippage"]["cost_pct"] for r in priced]
    return {
        "swaps_found": len(rows),
        "swaps_priced": len(priced),
        "volume_usd": total_size,
        "hidden_cost_usd": total_cost,
        "hidden_cost_gross_usd": gross_cost,
        "avg_slippage_pct_weighted": (total_cost / total_size * 100) if total_size else None,
        "avg_slippage_pct_simple": (sum(pcts) / len(pcts)) if pcts else None,
        "median_slippage_pct": _median(pcts),
        "worst_swap_signature": worst["signature"] if worst else None,
        "worst_swap_cost_usd": worst["slippage"]["cost_usd"] if worst else None,
        "worst_pct_signature": worst_pct["signature"] if worst_pct else None,
        "worst_pct": worst_pct["slippage"]["cost_pct"] if worst_pct else None,
        "flags": {f: sum(1 for r in rows if r.get("flag") == f)
                  for f in ("high", "watch", "ok", "better", "unpriced", "excluded", "dust")},
        "network_costs_sol": sum(r.get("network_fee_sol", 0) + r.get("tip_sol", 0) for r in rows),
    }


def _median(xs: list[float]) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2
