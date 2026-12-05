# Superteam submission draft: Slippage Receipt

**Track:** Long Tail: Trading & Financial Markets (CoinGecko × Superteam)
**Deadline:** 15 Dec 2026, 23:59 UTC (= 16 Dec 00:59 WAT)

Fill these in before submitting:
- Live app: `https://slippage-receipt.onrender.com`
- Repo: `https://github.com/dayowin123/Slippage-receipt`
- Demo video: https://youtu.be/1b8XvFiXFcU
- X / Telegram handle:

---

## Title
Slippage Receipt: what your Solana swaps really cost, priced with CoinGecko data

## One-liner
Paste any Solana wallet and get a receipt for its recent DEX swaps. It compares every fill with the CoinGecko market price at that minute and shows the hidden cost in dollars, with the method printed beside the numbers.

## Description

Every swap has a cost the confirm screen never shows: the gap between your fill and the market price at that moment. Price impact, loose slippage settings, MEV, and fees that bots or front-ends take inside the swap all land there.

**Slippage Receipt** reads a wallet's recent swaps straight from Solana. It works from balance changes, so it handles any DEX or aggregator. For each swap it pulls the **CoinGecko onchain minute candle** for the token's deepest real pool, then prints:

- **A row per swap:** pair, route (Jupiter → Orca, Pump.fun, PumpSwap…), size in USD, fill price vs market price, slippage %, hidden cost in $, and a flag
- **Totals:** total hidden cost, volume-weighted and median slippage, worst swap, plus network fees and tips listed separately
- **Tips built only from the numbers.** For example, on the demo wallet: *"swaps via Pump.fun cost 6.43% on average vs 0.07% via Jupiter → Orca Whirlpool"*

**Are the numbers right? Is the risk handled?**
- **The reference can't include your own trade.** The market price is the close of the minute *before* the swap. The swap minute's own low–high range is shown as a noise band.
- **Prices are in quote-token terms** (`currency=token` on minute OHLCV), so a SOL/USDC swap is compared in USDC per SOL, with no USD-conversion noise.
- **Spoofed pools are filtered out.** We found $1.8B "MONERO/SOL" pools in SOL's pool list, and pools far from CoinGecko's token price are ignored.
- **"Swap and pay" transactions are caught.** Funds sent on to another wallet are detected and added back. Without that, a normal swap looks like a 98% loss.
- **Network fee, Jito tips and account rent are not counted as slippage.** Fees that bots or relayers take inside the swap *are* counted, because they are what the trade cost.
- **Suspect rows are shown, not hidden.** Stale references (>15 min) are left unpriced, ±50% outliers are excluded from totals, and every row lists its pool, candle, age and notes.
- **Checked by hand:** 3 live swaps verified line by line, and the parser matches CoinGecko's own trade decoding exactly on 5/5 one-way swaps (docs/VERIFY.md). 40 pytest tests run on real mainnet transaction fixtures.

Read-only: Phantom/Solflare connect just fills in the address. Nothing is signed, nothing is traded, and no profits are claimed.

## How CoinGecko API is used
- `/onchain/networks/solana/pools/{pool}/ohlcv/minute` (`currency=token`, `token`, `before_timestamp`): the market price at the swap minute, plus the noise band
- `/onchain/networks/solana/tokens/{address}/pools`: picks the reference pool (deepest real pool vs SOL/USDC/USDT)
- `/onchain/networks/solana/tokens/multi/{addresses}`: symbols, plus a price sanity check against spoofed pools
- `/simple/price` (usd-coin, tether): stablecoin USD values
- `/onchain/networks/solana/pools/{pool}/trades`: cross-checks recent swaps against CoinGecko's own trade record

All of these work on the free **Demo** key. An **Analyst** key (`COINGECKO_PLAN=pro`) adds swaps older than 180 days and about 16× the rate limit. "Data by CoinGecko" attribution is on the page and in every JSON report.

## How Solana is used
`getSignaturesForAddress` plus batched `getTransaction` (jsonParsed, legacy/v0/v1). The swap is derived from the owner's pre/post token balances and lamports: native SOL and wSOL count as one asset, and fee, tips and rent are pulled out. The route is labelled from Jupiter, Raydium, Orca, Meteora, Pump.fun and PumpSwap program IDs. Optional Phantom/Solflare connect reads the public key only.

## Built during the hackathon
New project, started 5 Dec 2026. Python (FastAPI + httpx), a no-build static front-end, and a Render free-tier deploy (render.yaml, /healthz, self-ping keepalive).

---

# Demo video script (≤ 3:00)

**Recording setup:** browser at the live app, 1280×800, zoomed to 110%. Before recording, open the demo wallet once so the report is cached and loads instantly.

| Time | Screen | Voice-over |
|---|---|---|
| 0:00–0:15 | Home page, receipt header | "Every Solana swap has a cost your wallet never shows you: the gap between your fill and the market price. Slippage Receipt prints that cost for any wallet, using CoinGecko market data." |
| 0:15–0:35 | Paste the demo wallet, click **Print receipt**; progress messages show | "Paste any address, or fill it from Phantom or Solflare. That's read-only: we never ask you to sign. It reads the last 20 swaps from Solana and fetches CoinGecko minute candles for each token." |
| 0:35–1:05 | Totals block | "Here's the receipt. Out of about two thousand dollars traded, this wallet paid about forty-six dollars in hidden costs, 2.35% volume-weighted. Network fees and tips are listed separately, because they aren't slippage." |
| 1:05–1:40 | Scroll the swap table. Point at the SOL→USDC row (OK, 0.05%), then the q/acc row (HIGH, 17%) | "Each row shows the fill price next to CoinGecko's market price. This SOL-to-USDC swap through Jupiter and Orca was tight: 0.05%. This memecoin sale on PumpSwap cost 17%, about thirty dollars." |
| 1:40–2:10 | Click the SOL/USDC row to open the detail | "Tap any row to see the method behind it: the exact pool, the minute candle, and how old it was. We use the close of the minute *before* the swap, so your own trade can't move the reference. This swap also sent USDC on to another wallet; we detect that and add it back, so it isn't counted as a loss." |
| 2:10–2:35 | "What this says" tips | "Then plain-language tips from your own numbers: Pump.fun routes cost 6.4% versus 0.07% through Jupiter and Orca, and ten swaps were bigger than 1% of the pool's liquidity." |
| 2:35–2:55 | "How these numbers are made", then the footer | "Every assumption is printed on the page, and outliers are flagged, not hidden. All of it runs on CoinGecko's onchain API with a free Demo key, and it works better with Analyst. Numbers were checked by hand against CoinGecko's own trade records." |
| 2:55–3:00 | Footer "Data by CoinGecko" | "Slippage Receipt: know what your swaps really cost." |
