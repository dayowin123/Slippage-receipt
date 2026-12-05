"""Swap parsing against real mainnet transactions saved as fixtures (getTransaction, jsonParsed).

Expected values were checked by hand from the raw balances in each file (see docs/VERIFY.md).
"""
import copy
import json
from pathlib import Path

import pytest

from slippage.swaps import (SOL, USDC_MINT, USDT_MINT, JITO_TIP_ACCOUNTS, Skip, Swap, account_keys,
                            balance_deltas, parse_swap, quote_side, third_party_transfers)

FIX = Path(__file__).parent / "fixtures"
INDEX = json.loads((FIX / "index.json").read_text())


def load(name):
    return json.loads((FIX / name).read_text()), INDEX[name]["wallet"]


FPSP = "FpSp7g8MrSehhw4jQVEQWP1fR7n3C2qksiabQHN3pump"
SIXA = "6aPXErchjfESVWejxNu4JWM4xdzCMSwooXtgZDrR4rtR"
SEVF = "7fRsmS6PhxnPuEAmM98FLu1T6XSSKhopLETiCyCSn74x"


@pytest.mark.parametrize("name,mint_in,amt_in,mint_out,amt_out,venue", [
    ("pumpfun_buy.json", SOL, 0.102, FPSP, 2556853.720541, "Pump.fun"),
    ("pumpfun_sell.json", FPSP, 4365228.445694, SOL, 0.170620522, "Pump.fun"),
    ("token_to_usdc_with_bot_fees.json", SEVF, 1166459.88138, USDC_MINT, 70.689822, "PumpSwap"),
    ("jupiter_sol_to_token_new_account.json", SOL, 2.70635465, SIXA, 1532354.639989, "Jupiter"),
    ("jupiter_sol_to_usdc_swap_and_pay.json", SOL, 8.618099898, USDC_MINT, 497.303725, "Jupiter"),
    ("v1_tx_large_sol_to_usdc_gasless.json", SOL, 107.215141327, USDC_MINT, 6184.163478, "Orca Whirlpool"),
])
def test_real_swaps(name, mint_in, amt_in, mint_out, amt_out, venue):
    tx, wallet = load(name)
    s = parse_swap(tx, wallet)
    assert isinstance(s, Swap), s
    assert s.mint_in == mint_in and s.mint_out == mint_out
    assert s.amount_in == pytest.approx(amt_in, rel=1e-9)
    assert s.amount_out == pytest.approx(amt_out, rel=1e-9)
    assert venue in s.venues
    assert s.signature == INDEX[name]["signature"]
    assert s.block_time > 1_700_000_000


def test_pumpfun_buy_sol_math_by_hand():
    tx, w = load("pumpfun_buy.json")
    keys = account_keys(tx)
    i = keys.index(w)
    m = tx["meta"]
    own = m["postBalances"][i] - m["preBalances"][i]          # -102_183_049 lamports
    assert own == -102_183_049 and m["fee"] == 183_049
    s = parse_swap(tx, w)
    # fee is not slippage; the 0.1 SOL to the curve and 2 x 0.001 SOL bot/relay fees are part of the trade
    assert s.amount_in == pytest.approx((-own - m["fee"]) / 1e9)
    assert s.network_fee_sol == pytest.approx(0.000183049)
    assert s.rent_sol == 0


def test_new_token_accounts_rent_not_counted():
    tx, w = load("jupiter_sol_to_token_new_account.json")
    s = parse_swap(tx, w)
    # two token accounts opened (1_559_560 + 1_574_800 lamports rent) stay the wallet's money
    assert s.rent_sol == pytest.approx(0.00313436)
    keys = account_keys(tx)
    i = keys.index(w)
    own = tx["meta"]["postBalances"][i] - tx["meta"]["preBalances"][i]
    assert s.amount_in == pytest.approx((-own - tx["meta"]["fee"] - 3_134_360) / 1e9)


def test_token_for_token_side_payment_in_sol():
    tx, w = load("token_to_usdc_with_bot_fees.json")
    s = parse_swap(tx, w)
    assert s.extra_sol == pytest.approx(0.001)       # 1_000_000 lamports to a fee wallet
    assert s.network_fee_sol == pytest.approx(0.001505019)
    assert s.forwarded == {}                          # 0.609 USDC fee (<5% of leg) stays in as cost


def test_swap_and_pay_payment_added_back():
    tx, w = load("jupiter_sol_to_usdc_swap_and_pay.json")
    s = parse_swap(tx, w)
    # 487.58 USDC went on to another wallet in the same tx; the wallet itself kept ~9.72
    assert s.forwarded[USDC_MINT] == pytest.approx(487.581218)
    deltas, _, _ = balance_deltas(tx, w)
    assert s.amount_out - s.forwarded[USDC_MINT] == pytest.approx(9.722507, abs=1e-6)
    # implied price is sane for SOL (~$57.7), which it would not be without the add-back
    assert 50 < s.amount_out / s.amount_in < 65


def test_third_party_transfer_detects_pool_vs_recipient():
    tx, w = load("jupiter_sol_to_usdc_swap_and_pay.json")
    tp = third_party_transfers(tx, w)
    assert set(tp) == {USDC_MINT}
    tx2, w2 = load("pumpfun_sell.json")
    assert third_party_transfers(tx2, w2) == {}       # bonding curve is pool-like (pays out SOL)


@pytest.mark.parametrize("name,reason", [
    ("not_a_swap_incoming_sol.json", "0 assets out, 1 in"),
    ("multi_output_not_simple.json", "1 assets out, 2 in"),
])
def test_non_swaps_skipped(name, reason):
    tx, w = load(name)
    r = parse_swap(tx, w)
    assert isinstance(r, Skip) and reason in r.reason


def test_failed_tx_skipped():
    tx, w = load("pumpfun_buy.json")
    tx = copy.deepcopy(tx)
    tx["meta"]["err"] = {"InstructionError": [3, {"Custom": 6001}]}
    r = parse_swap(tx, w)
    assert isinstance(r, Skip) and r.reason == "failed transaction"


def test_missing_tx_and_unrelated_wallet():
    assert isinstance(parse_swap(None, "x", "sig"), Skip)
    tx, _ = load("pumpfun_buy.json")
    r = parse_swap(tx, "11111111111111111111111111111111")
    assert isinstance(r, Skip)


def test_jito_tip_is_not_slippage():
    tx, w = load("pumpfun_buy.json")
    tx = copy.deepcopy(tx)
    tip_acct = sorted(JITO_TIP_ACCOUNTS)[0]
    tx["transaction"]["message"]["instructions"].append({
        "program": "system", "programId": "11111111111111111111111111111111",
        "parsed": {"type": "transfer", "info": {"source": w, "destination": tip_acct, "lamports": 50_000}}})
    i = account_keys(tx).index(w)
    tx["meta"]["postBalances"][i] -= 50_000
    s = parse_swap(tx, w)
    assert s.tip_sol == pytest.approx(0.00005)
    assert s.amount_in == pytest.approx(0.102)        # unchanged by the tip


def test_quote_side_priority():
    assert quote_side(SOL, USDC_MINT) == USDC_MINT
    assert quote_side(USDT_MINT, SOL) == USDT_MINT
    assert quote_side(FPSP, SOL) == SOL
    assert quote_side(FPSP, SIXA) == FPSP             # token-for-token: the sold asset
