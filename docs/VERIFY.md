# VERIFY: are the numbers right?

Live end-to-end run against the real APIs, then hand checks on 3 swaps. Done 5 Dec 2026.

* **Wallet:** `DJGTKwa6b6h7wJW7XpyKLHyn51CSMo7G6iA788BYjAgL` (the demo wallet; found in CoinGecko's trade list of a busy SOL/USDC pool, `tx_from_address`)
* **Run:** `POST /api/report?wallet=…` on the local app, CoinGecko **Demo** key, public Solana RPC
* **Output:** [`docs/sample-report.json`](sample-report.json) (generated `2026-12-05T00:07:56Z`)
* **Cost of the run:** 29 CoinGecko calls (1 tokens/multi, 1 simple/price, 12 token pools, 14 minute-OHLCV, 1 pool trades), 64.5 s
* **Result:** 100 signatures scanned → 20 swaps → 15 priced, 3 unpriced (no candle within 15 min), 1 excluded (>50%), 1 dust
  * volume priced **$1,954.47**, hidden cost **$45.86**, volume-weighted slippage **2.35%**, median 2.31%, worst 17.11%

> After the run I only changed wording: the tips text and the method list in the saved JSON were regenerated
> from the same rows with the final phrasing. No number in the file was changed.

All times are UTC. Candle timestamps are the **start** of the minute.

---

## Check 1: SOL → USDC through Jupiter → Orca (direct method)

Tx `5acFJPF2ynkZh76ZTc9okABBkqzMHGyvjcy8BL7sPL8EQ2eRkjRTh92icn7E6QZ4RMNtPaGpD84JsVY3GhvHUWEq`, block time 1796428446 = 23:54:06.

**Swap amounts, from the raw transaction (also saved as `tests/fixtures/jupiter_sol_to_usdc_swap_and_pay.json`):**
* The wallet wrapped 8.618099898 SOL into a temporary wSOL account.
* Inner transfers: 8.247521602 SOL → Orca SOL/USDC (Czfq3x…) for 475.922398 USDC, and 0.370578296 SOL → a second pool for 21.385233 USDC. 8.247521602 + 0.370578296 = **8.618099898 SOL** ✓
* 475.922398 + 21.385233 = 497.307631 USDC came back. 0.003906 USDC went to the gasless relayer (fee, < 5% of the leg, so it stays in as cost), and **487.581218 USDC went on to another wallet** in the same transaction (a "swap and pay"). The wallet's own USDC balance rose only 9.722507.
* Parser result: **8.618099898 SOL in, 497.303725 USDC out**, 487.581218 USDC marked as forwarded and added back. ✓ (497.307631 − 0.003906 = 497.303725)
* Without the add-back the report would have shown a ~98% "loss". This is why payments to non-pool parties are detected.

**Reference price, fetched again by hand:** `GET /onchain/networks/solana/pools/Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE/ohlcv/minute?aggregate=1&limit=5&before_timestamp=1796428440&currency=token&token=So111…112`

| candle start | open | high | low | close |
|---|---|---|---|---|
| 23:54 (swap minute) | 57.734008 | 57.787862 | 57.500134 | 57.514609 |
| **23:53 (reference)** | 57.591087 | 57.774078 | 57.423146 | **57.734008** |

* Fill = 497.303725 / 8.618099898 = **57.704567 USDC/SOL**. Report: 57.70456723 ✓
* Market = close of 23:53 = **57.734008**. Report: 57.73400821 ✓. Age = 23:54:06 − 23:54:00 = 6 s ✓
* Market value given up = 8.618099898 × 57.734008 = 497.557448 USDC. Got 497.303725. Cost = **0.253723 USDC = 0.0510%** ✓ (report 0.0510%)
* USD: × 0.99994 (CoinGecko `/simple/price` usd-coin) = **$0.2537** ✓ (report $0.2537)
* The fill 57.7046 sits inside the swap minute's 57.5001–57.7879 range (shown in the UI). Verdict: a tight fill, flagged OK.

## Check 2: q/acc → SOL on PumpSwap (direct method, a high-cost swap)

Tx `21F2rwcMzF9vzJFuHktD3eQiQRM8UkrV8eM7CmooCCmRhv4LXJ8QndgRUyVxBqvXLe8iatrGrT9eXQ2vvKtFgLRD`, block time 1796292868 = 2026-12-03 10:14:28.

* Sold **690,363.389517 q/acc**, got **2.200875761 SOL**.
* Reference pool: q/acc / SOL `2EMkvytHzY1ixK3A2WFqzpQQjPVz9CV8EwbpixoYADiW` (deepest q/acc pool, ~$9.1k liquidity today).

| candle start | open | high | low | close |
|---|---|---|---|---|
| 10:14 (swap minute) | 3.8459248e-06 | 3.8459248e-06 | 2.6624478e-06 | 3.2214607e-06 |
| **10:13 (reference)** | 4.4821521e-06 | 4.4821521e-06 | 3.8459248e-06 | **3.8459248e-06** |

* Fill = 2.200875761 / 690,363.389517 = **3.18800e-06 SOL/q/acc**. Report 3.187996e-06 ✓
* Market value = 690,363.389517 × 3.8459248e-06 = 2.655086 SOL. Cost = 2.655086 − 2.200876 = **0.454210 SOL = 17.107%** ✓ (report 17.1072%)
* SOL in USD = close of the 10:13 SOL/USDC candle 65.667727 × 0.99994 = 65.6638. Cost = 0.454210 × 65.6638 = **$29.83** ✓ (report $29.8251)
* Context the UI shows: the token fell from 3.85e-06 to a 2.66e-06 low *within that same minute*, and the fill is inside that range. The report says so ("part of this may be market movement"). It still counts the 17% (the wallet sold into a crash), but does not claim it was all slippage.

## Check 3: SPCXx → SOL via Jupiter → Orca (USD method)

Tx `2REnAv4TS8q6H7USoRKLGtFfhQCtw9JQcpUNBd2axjzSJCmUaXFS8MqDk6QWCE5Tu3Q6zHWi3K9sXfyHcdrkj2eY`, block time 1796273447 = 2026-12-03 04:50:47.

* Sold **0.14318519 SPCXx**, got **0.283954513 SOL**. SPCXx's deepest pool is against **USDC** (`AHNN6Jmv…`, ~$1.19M), and no SOL pool holds ≥ 25% of that. So both legs are valued in USD.
* SPCXx close of the 04:49 candle = 141.14359 USDC × 0.99994 = **$141.1351** ✓ (report 141.13511806)
* SOL close of the 04:49 SOL/USDC candle = 70.774171 × 0.99994 = **$70.7699** ✓ (report 70.76992473)
* Given = 0.14318519 × 141.1351 = $20.2085. Got = 0.283954513 × 70.7699 = $20.0954. Cost = **$0.1130 = 0.559%** ✓ (report 0.5593%)

---

## Parser vs CoinGecko's own trade decoding

[`docs/coingecko-parse-crosscheck.json`](coingecko-parse-crosscheck.json): the 8 latest trades over $20 in the deepest JUP pool, from `/onchain/networks/solana/pools/{pool}/trades`. We parsed each transaction for its `tx_from_address`:

* **5 one-way swaps:** our amounts equal CoinGecko's `from_token_amount` / `to_token_amount` exactly. One differs by 0.00001 SOL: a 10,000-lamport payment in the same tx, which we count as part of the cost.
* **3 arbitrage round trips** (SOL→JUP→SOL in one tx): CoinGecko lists the JUP-pool leg. The wallet's net change is only a little SOL, so there is no one-way swap and we correctly skip it as "not a simple swap".

## Endpoint plan checks (live, Demo key)

| Call | Result on Demo |
|---|---|
| `/onchain/networks/solana/tokens/multi/{addrs}` | 200 ✓ |
| `/onchain/networks/solana/tokens/{addr}/pools` | 200 ✓ |
| `/onchain/networks/solana/pools/{pool}/ohlcv/minute` (`currency=token`, `token=…`, `before_timestamp`) | 200 ✓ |
| `/onchain/networks/solana/pools/{pool}/trades` | 200 ✓ (last 24 h, 300 trades) |
| `/simple/price?ids=usd-coin,tether` | 200 ✓ |
| `/onchain/simple/networks/solana/token_price/{addr}` | 200 ✓ (not needed by the app) |
| minute OHLCV with `before_timestamp` older than 180 days | **401** "past 180 days… upgrade to Analyst" |
| `/onchain/networks/solana/pools/{pool}/trades/range` | **401** Analyst-only |

## A pitfall the method avoids

`/tokens/multi` returned SOL `price_usd` = 60.79 at a moment when the SOL/USDC pool's own candle closed at 58.01. That is a 4.8% gap, likely from the aggregate USD routing (the SOL pool list also holds spoofed "MONERO/SOL" pools reporting $1.8B in liquidity). So Slippage Receipt never takes USD prices from that field. It prices in quote-token terms from a chosen real pool (`currency=token`), converts with the SOL/USDC candle and CoinGecko's USDC price, and uses `price_usd` only as a ±25% sanity filter when choosing pools.

## Automated tests

`python -m pytest -q` → **40 passed**. They cover: swap parsing on 8 real mainnet transactions; the slippage math by hand; reference-candle matching; pool choice, including the spoofed-pool skip; candle paging; and the full pipeline with fake clients.
