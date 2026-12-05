"""Slippage math and reference-price matching."""
import pytest

from slippage import pricing as P

T0 = 1_796_428_440          # a minute boundary (…:00)


def candles(*rows):
    return P.normalize_candles([list(r) for r in rows])


def test_minute_floor():
    assert P.minute_floor(T0 + 59) == T0
    assert P.minute_floor(T0) == T0


def test_normalize_sorts_and_dedupes():
    c = P.normalize_candles([[T0, 1, 2, 0.5, 1.5, 9], [T0 - 60, 1, 1, 1, 1, 1], [T0, 1, 3, 0.5, 2, 9]])
    assert [x[0] for x in c] == [T0 - 60, T0]
    assert c[1][4] == 2  # later duplicate wins


def test_reference_uses_previous_minute_close_not_swap_minute():
    cs = candles((T0 - 120, 9, 9, 9, 9, 1), (T0 - 60, 10, 10.5, 9.5, 10.2, 1), (T0, 10.2, 11, 10.1, 10.9, 1))
    ref = P.reference_price(cs, T0 + 25)
    assert ref.price == 10.2               # close of the minute before, untouched by our own trade
    assert ref.candle_ts == T0 - 60
    assert ref.age_s == 25
    assert (ref.minute_low, ref.minute_high) == (10.1, 11)


def test_reference_gap_and_staleness():
    cs = candles((T0 - 600, 1, 1, 1, 2.0, 1))
    ref = P.reference_price(cs, T0 + 10)
    assert ref.price == 2.0 and ref.age_s == 550 and ref.minute_low is None
    assert P.reference_price(cs, T0 + 10, max_age_s=300) is None
    assert P.reference_price(candles((T0, 1, 1, 1, 1, 1)), T0 + 5) is None   # nothing before


def test_direct_buy_by_hand():
    # paid 10 SOL, got 1000 tokens; market 0.0098 SOL/token; SOL = $50
    s = P.direct_slippage("buy", 1000, 10, 0.0098, 50)
    assert s.fill_price == pytest.approx(0.01)
    assert s.size_usd == pytest.approx(500)          # 10 SOL
    assert s.received_usd == pytest.approx(490)      # 1000 * 0.0098 SOL * 50
    assert s.cost_usd == pytest.approx(10)
    assert s.cost_pct == pytest.approx(2.0)
    assert s.price_diff_pct == pytest.approx(2.0408163, rel=1e-6)


def test_direct_sell_by_hand():
    # sold 1000 tokens, got 9.7 USDC; market 0.01 USDC/token; USDC = $0.9996
    s = P.direct_slippage("sell", 1000, 9.7, 0.01, 0.9996)
    assert s.size_usd == pytest.approx(10 * 0.9996)
    assert s.cost_usd == pytest.approx(0.3 * 0.9996)
    assert s.cost_pct == pytest.approx(3.0)
    assert s.fill_price == pytest.approx(0.0097)


def test_better_than_reference_is_negative():
    s = P.direct_slippage("buy", 1000, 9.9, 0.01, 1)
    assert s.cost_pct == pytest.approx(-1.010101, rel=1e-5)
    assert s.cost_usd == pytest.approx(-0.1)


def test_usd_method():
    # token-for-token: gave 100 A ($2 each), got 50 B ($3.9 each)
    s = P.usd_slippage("swap", 50, 3.9, 100, 2.0)
    assert s.size_usd == 200 and s.received_usd == pytest.approx(195)
    assert s.cost_pct == pytest.approx(2.5)
    assert s.fill_price == pytest.approx(4.0) and s.market_price == 3.9
    sell = P.usd_slippage("sell", 50, 4.0, 98, 2.0)
    assert sell.size_usd == 200 and sell.cost_usd == pytest.approx(4)


@pytest.mark.parametrize("bad", [(0, 1, 1, 1), (1, 0, 1, 1), (1, 1, 0, 1)])
def test_direct_rejects_bad_input(bad):
    with pytest.raises(ValueError):
        P.direct_slippage("buy", *bad)


def test_flags():
    assert P.flag_for(None) == "unpriced"
    assert P.flag_for(3.0) == "high"
    assert P.flag_for(1.2) == "watch"
    assert P.flag_for(0.4) == "ok"
    assert P.flag_for(-1.5) == "better"
    assert P.flag_for(70) == "excluded" and P.flag_for(-80) == "excluded"


def test_fill_in_band():
    ref = P.Reference(price=10, candle_ts=T0 - 60, age_s=5, minute_low=9.8, minute_high=10.4)
    assert P.fill_in_band(10.1, ref) is True
    assert P.fill_in_band(10.9, ref) is False
    assert P.fill_in_band(10.1, P.Reference(10, 0, 0, None, None)) is None


def test_summarize_weighted_and_excluded():
    def row(sig, size, cost, flag):
        return {"signature": sig, "flag": flag,
                "slippage": {"size_usd": size, "cost_usd": cost, "cost_pct": cost / size * 100}}
    rows = [row("a", 100, 1, "ok"), row("b", 900, 27, "high"), row("c", 50, -1, "better"),
            row("d", 10, 9, "excluded"), {"signature": "e", "flag": "unpriced", "slippage": None}]
    s = P.summarize(rows)
    assert s["swaps_found"] == 5 and s["swaps_priced"] == 3
    assert s["volume_usd"] == 1050
    assert s["hidden_cost_usd"] == 27
    assert s["hidden_cost_gross_usd"] == 28
    assert s["avg_slippage_pct_weighted"] == pytest.approx(27 / 1050 * 100)
    assert s["worst_swap_signature"] == "b"
    assert s["median_slippage_pct"] == pytest.approx(1.0)
    assert s["flags"]["excluded"] == 1 and s["flags"]["unpriced"] == 1
