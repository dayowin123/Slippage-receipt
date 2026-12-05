# 🧾 Slippage Receipt

**Live app:** https://slippage-receipt.onrender.com

**Demo video (2:51):** https://youtu.be/1b8XvFiXFcU

**An execution-quality report for any Solana wallet.** Paste a wallet address and Slippage Receipt finds its recent DEX swaps. It compares each fill with the **CoinGecko market price at that minute** and prints a receipt: what every swap really cost, the total hidden cost, the worst fills, and plain-language tips on which routes, sizes and tokens cost the most.

> Built for the CoinGecko × Superteam **Long Tail: Trading & Financial Markets** track.
> **New project, built from 5 Dec 2026.** No code existed before then. Some small patterns (an API client with plan switching, Render keepalive) were adapted from our own earlier hackathon entry.

| Home | Receipt | Swap detail | Tips + method |
|---|---|---|---|
| ![home](docs/screenshots/1-home.png) | ![receipt](docs/screenshots/2-receipt-top.png) | ![detail](docs/screenshots/3-swaps-detail.png) | ![tips](docs/screenshots/4-tips-method.png) |

---

## What it is and who it's for

Every DEX swap has a cost you never see on the confirm screen: the gap between the price you got and the market price at that moment. That gap includes price impact, slippage tolerance, MEV, and fees that trading bots or front-ends take inside the swap. Over dozens of swaps it adds up.

**For:** Solana traders who use Jupiter, Pump.fun, PumpSwap, Raydium or Telegram trading bots, and who want to know *where* their execution leaks money. It also suits anyone checking whether a bot or route is quietly expensive.

**What you get:**
* **A row per swap:** time, pair, route (Jupiter → Orca, Pump.fun, …), size in USD, your fill price, the CoinGecko market price, slippage %, hidden cost in $, and a flag (OK / WATCH / HIGH / BETTER* / EXCLUDED / N/A).
* **Totals:** total hidden cost, volume-weighted and median slippage, worst swap, and network fees and tips listed separately.
* **Tips built only from your numbers.** For example: "Route matters: swaps via Pump.fun cost 6.43% on average vs 0.07% via Jupiter → Orca Whirlpool." Or: "10 swaps were larger than 1% of the token's deepest pool."
* **The method sits next to the results:** which pool, which minute candle, how old it was, the swap minute's price range, and what is and isn't counted.

**What it isn't:** it doesn't trade, sign, predict or claim profits. Connecting Phantom or Solflare only copies your public address into the box; nothing is ever signed.

## Quick start

```bash
cd slippage-receipt
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                   # add your CoinGecko key
uvicorn slippage.app:app --reload                      # open http://127.0.0.1:8000
```

* Click **Try the demo wallet** for a live report (about 1 minute on a Demo key), or **Saved demo run** for an instant one.
* CLI: `python -m slippage.cli <wallet> --max 20 --out report.json`
* JSON API: `POST /api/report?wallet=<addr>` → `{job}`, then poll `GET /api/report/{job}`. Also `GET /api/sample`, `GET /api/config`, `GET /healthz`.
* Tests: `pip install -r requirements-dev.txt && python -m pytest -q` → **40 passed**

### `.env.example`

```ini
COINGECKO_API_KEY=            # Demo or Analyst/Pro key
COINGECKO_PLAN=demo           # demo -> api.coingecko.com + x-cg-demo-api-key
                              # pro  -> pro-api.coingecko.com + x-cg-pro-api-key
SOLANA_RPC_URL=https://solana-rpc.publicnode.com   # a free Helius/QuickNode URL is much faster
MAX_SWAPS=20                  # swaps per report (max 50)
SCAN_LIMIT=150                # signatures scanned to find them
DEMO_WALLET=                  # override the demo button
CROSS_CHECK=1                 # look up recent swaps in CoinGecko's own trade list
CACHE_DIR=/tmp/slippage-cache
KEEPALIVE_URL=                # off by default so the free instance can sleep (750 free hours a month)
```

Keys never go in code or git: `.env` is in `.gitignore`, and only `.env.example` is committed.

### Deploy on Render (free)

`render.yaml` is included: one free web service with `healthCheckPath: /healthz`. On Render, add `COINGECKO_API_KEY` as a secret. The app pings its own `/healthz` every 10 minutes (from `RENDER_EXTERNAL_URL`), so the free instance doesn't fall asleep. Start command: `uvicorn slippage.app:app --host 0.0.0.0 --port $PORT`.

---

## How CoinGecko API is used

CoinGecko is the **only price source**. Everything comes from the onchain (GeckoTerminal) endpoints on network `solana`, plus one coin endpoint:

| Endpoint | Used for | Plan |
|---|---|---|
| `GET /onchain/networks/solana/pools/{pool}/ohlcv/minute?currency=token&token={mint}&before_timestamp=…&limit=1000` | **The market price at the swap's minute.** Candles are in quote-token terms (e.g. SOL per token), so there is no USD conversion noise. | Demo ✅ (last 180 days) |
| `GET /onchain/networks/solana/tokens/{mint}/pools` | Picks the reference pool for each token: the deepest pool against SOL/USDC/USDT, skipping spoofed pools | Demo ✅ |
| `GET /onchain/networks/solana/tokens/multi/{mints}` | Symbols and names, plus a price sanity check used to reject broken or spoofed pools (one batched call per report) | Demo ✅ |
| `GET /simple/price?ids=usd-coin,tether&vs_currencies=usd` | USD value of USDC/USDT | Demo ✅ |
| `GET /onchain/networks/solana/pools/{pool}/trades` | Cross-check: when a swap is under 24h old and appears in its pool's trade list, CoinGecko's own USD value and token amount are shown next to ours | Demo ✅ |

**Demo vs Analyst**

* **Everything works on a free Demo key.** All calls above were verified live on Demo (see [docs/VERIFY.md](docs/VERIFY.md)).
* **Analyst (`COINGECKO_PLAN=pro`) is better in two ways, with no code change:**
  * Minute candles older than 180 days. Demo answers 401 "past 180 days", and those swaps are shown as unpriced with that reason.
  * About 16× the rate limit (500/min vs 30/min), so reports finish in seconds and `MAX_SWAPS` can go to 50.
* `/pools/{pool}/trades/range` is Analyst-only (401 on Demo). The app doesn't depend on it.

**Rate limits:** one global throttle per plan (2.1 s between calls on Demo, 0.13 s on Analyst), exponential backoff on 429, an in-memory TTL cache (pools 30 min, candles 1 h), and one report at a time. One minute-OHLCV call (1,000 candles) covers every swap of a token within ~16 h, and older swaps page back. A typical 20-swap report costs about 25–30 CoinGecko calls.

**Attribution:** the page footer reads **"Data by CoinGecko"**, linked to https://www.coingecko.com. Every JSON report carries `"attribution": {"text": "Data by CoinGecko", "url": "https://www.coingecko.com"}`. Each reference pool links to its GeckoTerminal page.

## How Solana is used

* **`getSignaturesForAddress`** finds the wallet's recent transactions (failed ones are dropped).
* **`getTransaction`** (`jsonParsed`, `maxSupportedTransactionVersion: 1`, so legacy, v0 and v1 transactions all parse) fetches them in small JSON-RPC batches. Only rate-limited items are retried, with backoff. Confirmed transactions are cached on disk because they never change.
* **The swap parser** (`slippage/swaps.py`) works from the wallet's own **pre/post token balances and lamports**, so it works on any DEX or aggregator without decoding program instructions:
  * Native SOL and wSOL count as one asset. The network fee, Jito tips and token-account rent are pulled out and reported separately.
  * A payment to another wallet in the same transaction (a "swap and pay" through a gasless relayer) is detected and added back. The counterparty counts as a pool when it moved another asset the opposite way.
  * Exactly one asset down and one asset up means a swap. Multi-output transactions and arbitrage round trips are skipped, with the reason.
* **The route label** comes from known program IDs: Jupiter, Raydium AMM/CLMM/CPMM/LaunchLab, Orca, Meteora DLMM/DAMM/DBC, Pump.fun, PumpSwap, Phoenix, OKX and others.
* **Wallet connect** (Phantom / Solflare) calls `connect()` only, to read the public key. No signing.

## Method and assumptions (also shown in the app)

1. **What counts as a swap:** the wallet's own balance changes in a successful transaction, with exactly one asset down (sold) and one up (bought).
2. **Market price:** the **close of the last minute candle that ended before the swap's minute**, from the token's reference pool. The swap's own minute is not used, so your own trade and its price impact can't leak into the reference. The swap minute's low–high range is shown as the noise band.
3. **Reference pool:** the deepest CoinGecko pool pairing the token with the asset it was traded for (SOL, USDC or USDT). If that pool holds less than 25% of the liquidity of a deeper pool against another of those, the deeper one is used. Pools whose price is more than 25% off CoinGecko's token price are ignored.
4. **Direct method** (token vs its own quote): fill and market are compared in quote units, then converted to USD. **USD method** (token-for-token, or no pool against the quote): each leg is valued in USD. SOL's USD value comes from the SOL/USDC candle × CoinGecko's USDC price; USDC and USDT come from `/simple/price`.
5. **Hidden cost** = market value of what you gave up − market value of what you got. **Slippage %** = hidden cost ÷ market value given up. Totals are net (fills better than the reference count as negative), and the gross loss is shown too.
6. **Not counted as slippage:** the network fee, Jito tips, token-account rent, small SOL side-payments on token-for-token swaps, and payments to other wallets (over 5% of the leg).
7. **Counted:** fees that bots, front-ends or relayers take inside the swap (≤ 5% of the leg). They are part of what the trade cost.
8. **Flags:**
   * ≥ 3% is HIGH, ≥ 1% is WATCH, ≤ −1% is BETTER*.
   * Beyond ±50%, the swap is **shown but excluded** from totals: usually funds also moved elsewhere, or a price broke.
   * Swaps under $0.05 are dust.
   * A reference candle older than 15 minutes is not used (the swap is left unpriced). One older than 5 minutes is marked low confidence.

**Verified by hand** on 3 live swaps, and the parser was checked against CoinGecko's own trade decoding: see [docs/VERIFY.md](docs/VERIFY.md). The full live output is in [docs/sample-report.json](docs/sample-report.json).

## Limits (known and visible)

* **One-minute resolution.** A candle can't see moves inside the minute, so treat single swaps under ~0.5% as noise. Fast memecoins can move 20%+ within a minute. Those rows say when the fill was inside the minute's own range.
* **"Liquidity today."** Pool liquidity in the tips is CoinGecko's current value, not the value at trade time.
* **Brand-new or very thin tokens** often have no candle in the 15 minutes before the trade, so they are left unpriced rather than guessed.
* **The public Solana RPC is heavily rate-limited.** Reports take about a minute and can skip unreadable transactions; the report says so. A free Helius or QuickNode URL fixes this.
* **Demo key:** swaps older than 180 days stay unpriced (Analyst fixes this).
* **Parsing scope:** complex transactions (several assets out or in, arbitrage loops, LP adds and removes) are skipped, not guessed. A token payment to another wallet that is ≤ 5% of the leg is treated as a fee.
* **Totals are net** of fills better than the reference. The gross loss on losing swaps is shown next to them.
* **Not financial advice.** It measures past execution only.

## Project layout

```
slippage/
  swaps.py        swap parser (balances, wSOL, rent, tips, payments) – pure
  pricing.py      reference-candle matching, slippage math, flags, totals – pure
  report.py       pipeline: signatures → swaps → pools → candles → rows → tips
  coingecko.py    async CoinGecko client (demo/pro, throttle, cache, backoff)
  solana_rpc.py   async Solana RPC (batched getTransaction, 429 handling, disk cache)
  tips.py         plain-language tips from the numbers
  app.py          FastAPI: page, JSON API, /healthz, keepalive
  cli.py          command line
static/           receipt page (HTML/CSS/JS, no build step)
tests/            40 pytest tests; fixtures = 8 real mainnet transactions
docs/             VERIFY.md, sample-report.json, screenshots, CoinGecko parse cross-check
scripts/screenshots.py   headless Chromium screenshots
render.yaml · requirements.txt · .env.example · Procfile
```

## License

MIT
