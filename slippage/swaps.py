"""Turn a raw Solana transaction (getTransaction, jsonParsed) into a swap for one wallet.

Method (also shown in the UI and README):

* Only successful transactions are considered.
* Token side: sum the wallet's SPL / Token-2022 balance changes per mint, using
  meta.preTokenBalances / meta.postTokenBalances entries whose ``owner`` is the wallet.
* SOL side: native SOL and wrapped SOL (wSOL) are treated as one asset "SOL".
  SOL change = change of the wallet's own lamports
             + the network fee (when the wallet paid it)
             + the change in lamports held by the wallet's token accounts
               (rent for token accounts opened/closed is the wallet's own money moving
               between its accounts, and wSOL balances live there too)
             + Jito tips the wallet sent to known tip accounts.
  So the network fee, account rent and Jito tips are NOT counted as slippage; they are
  reported separately as "network costs". Small SOL side-payments on token-for-token swaps
  (bot fee / relay tip) are reported separately too. Any fee a trading bot / front-end charges in
  the swap itself stays in, because it is part of what the trade really cost.
* SPL token transfers to/from another party that is not a pool (e.g. "swap and pay" through a
  gasless relayer) are added back, so only the swap itself is measured. Small ones (<= 5% of the
  leg) are fees charged by a bot, front-end or relayer and stay in as part of the cost. A counterparty counts
  as a pool when it moved another asset the opposite way in the same transaction.
* A transaction is a swap when, after ignoring dust, exactly one asset went down
  (the asset sold) and exactly one went up (the asset bought).
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any

WSOL_MINT = "So11111111111111111111111111111111111111112"
SOL = WSOL_MINT  # we key SOL under the wSOL mint so it prices like any other token
LAMPORTS = 1_000_000_000

USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"

# Order in which a side is treated as the "quote" (money) side of a pair.
QUOTE_PRIORITY = [USDC_MINT, USDT_MINT, SOL]

# Changes smaller than this are dust (rounding, lamport refunds), not a swap leg.
SOL_DUST = 0.0001          # SOL
# Largest SOL amount we accept as a side fee on a token-for-token swap.
EXTRA_SOL_MAX = 0.05
# A transfer to a non-pool party larger than this share of the swap leg is a payment, not a fee.
PAYMENT_MIN_SHARE = 0.05
TOKEN_DUST_RAW = 0         # raw units: any non-zero token change counts

# Well-known Jito tip accounts (https://docs.jito.wtf/lowlatencytxnsend/#tips)
JITO_TIP_ACCOUNTS = {
    "96gYZGLnJYVFmbjzopPSU6QiEV5fGqZNyN9nmNhvrZU5",
    "HFqU5x63VTqvQss8hp11i4wVV8bD44PvwucfZ2bU7gRe",
    "Cw8CFyM9FkoMi7K7Crf6HNQqf4uEMzpKw6QNghXLvLkY",
    "ADaUMid9yfUytqMBgopwjb2DTLSokTSzL1zt6iGPaS49",
    "DfXygSm4jCyNCybVYYK6DwvWqjKee8pbDmJGcLWNDXjh",
    "ADuUkR4vqLUMWXxW9gh6D6L8pMSawimctcNZ5pGwDcEt",
    "DttWaMuVvTiduZRnguLF7jNxTgiMBZ1hyAumKUiL2KRL",
    "3AVi9Tg9Uo68tJfuvoKvqKNWKkC5wPdSSdeBnizKZ6jT",
}

# Program id -> human name. Used only as a label ("routed via ..."); unknown programs are fine.
DEX_PROGRAMS = {
    "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4": "Jupiter",
    "JUP4Fb2cqiRUcaTHdrPC8h2gNsA2ETXiPDD33WcGuJB": "Jupiter v4",
    "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8": "Raydium AMM",
    "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK": "Raydium CLMM",
    "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C": "Raydium CPMM",
    "LanMV9sAd7wArD4vJFi2qDdfnVhFxYSUg6eADduJ3uj": "Raydium LaunchLab",
    "routeUGWgWzqBWFcrCfv8tritsqukccJPu3q5GPP3xS": "Raydium Router",
    "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc": "Orca Whirlpool",
    "9W959DqEETiGZocYWCQPaJ6sBmUzgfxXfqGeTEdp3aQP": "Orca",
    "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo": "Meteora DLMM",
    "Eo7WjKq67rjJQSZxS6z3YkapzY3eMj6Xy8X5EQVn5UaB": "Meteora AMM",
    "cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG": "Meteora DAMM v2",
    "dbcij3LWUppWqq96dh6gJWwBifmcGfLSB5D4DuSMaqN": "Meteora DBC",
    "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P": "Pump.fun",
    "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA": "PumpSwap",
    "PhoeNiXZ8ByJGLkxNfZRnkUfjvmuYqLR89jjFHGqdXY": "Phoenix",
    "2wT8Yq49kHgDzXuPxZSaeLaH1qbmGXtEyPy64bL7aD3c": "Lifinity",
    "SoLFiHG9TfgtdUXUjWAxi3LtvYuFyDLVhBWxdMZxyCe": "SolFi",
    "ZERor4xhbUycZ6gb9ntrhqscUcZmAbQDjEAtCf4hbZY": "ZeroFi",
    "obriQD1zbpyLz95G5n7nJe6a4DPjpFwa5XYPoNm113y": "Obric",
    "HyaB3W9q6XdA5xwpU4XnSZV94htfmbmqJXZcEbRaJutt": "Invariant",
    "6m2CDdhRgxpH4WjvdzxAYbGxwdGUz5MziiL5jek2kBma": "OKX DEX",
}
# Aggregators are listed first in labels; the venues they route through follow.
AGGREGATORS = {"Jupiter", "Jupiter v4", "OKX DEX", "Raydium Router"}


@dataclass
class Swap:
    signature: str
    block_time: int                 # unix seconds (UTC)
    slot: int
    mint_in: str                    # asset the wallet gave up (sold)
    amount_in: float                # UI units
    mint_out: str                   # asset the wallet received (bought)
    amount_out: float
    venues: list[str] = field(default_factory=list)   # e.g. ["Jupiter", "Raydium CLMM"]
    network_fee_sol: float = 0.0    # tx fee paid by the wallet
    tip_sol: float = 0.0            # Jito tips paid by the wallet
    rent_sol: float = 0.0           # rent moved into (+) / out of (-) the wallet's token accounts
    extra_sol: float = 0.0          # small SOL paid outside a token-for-token swap (bot fee / relay tip)
    forwarded: dict[str, float] = field(default_factory=dict)  # tokens sent to (+) / received from (-) other wallets in the same tx
    decimals: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Skip:
    signature: str
    reason: str


def _key_str(k: Any) -> str:
    return k["pubkey"] if isinstance(k, dict) else str(k)


def account_keys(tx: dict) -> list[str]:
    """All account keys in order, including address-lookup-table loaded ones (v0 txs)."""
    msg = tx["transaction"]["message"]
    keys = [_key_str(k) for k in msg.get("accountKeys", [])]
    loaded = (tx.get("meta") or {}).get("loadedAddresses") or {}
    # jsonParsed already merges loaded addresses into accountKeys; only append if missing.
    if len(keys) < len((tx.get("meta") or {}).get("preBalances", [])):
        keys += list(loaded.get("writable", [])) + list(loaded.get("readonly", []))
    return keys


def _iter_instructions(tx: dict):
    msg = tx["transaction"]["message"]
    for ix in msg.get("instructions", []):
        yield ix
    for group in (tx.get("meta") or {}).get("innerInstructions") or []:
        for ix in group.get("instructions", []):
            yield ix


def detect_venues(tx: dict) -> list[str]:
    keys = set(account_keys(tx))
    seen: list[str] = []
    for ix in _iter_instructions(tx):
        pid = ix.get("programId")
        name = DEX_PROGRAMS.get(pid or "")
        if name and name not in seen:
            seen.append(name)
    if not seen:  # fall back to any known program in the account list
        for pid, name in DEX_PROGRAMS.items():
            if pid in keys and name not in seen:
                seen.append(name)
    seen.sort(key=lambda n: 0 if n in AGGREGATORS else 1)
    return seen


def jito_tips_lamports(tx: dict, wallet: str) -> int:
    total = 0
    for ix in _iter_instructions(tx):
        parsed = ix.get("parsed")
        if not isinstance(parsed, dict) or ix.get("program") != "system":
            continue
        if parsed.get("type") not in ("transfer", "transferWithSeed"):
            continue
        info = parsed.get("info") or {}
        if info.get("source") == wallet and info.get("destination") in JITO_TIP_ACCOUNTS:
            total += int(info.get("lamports") or 0)
    return total


def _owner_changes(tx: dict) -> dict[str, dict[str, int]]:
    """owner -> {mint or "lamports": net raw change} across the transaction."""
    meta = tx.get("meta") or {}
    keys = account_keys(tx)
    out: dict[str, dict[str, int]] = {}
    for sign, entries in ((-1, meta.get("preTokenBalances") or []), (1, meta.get("postTokenBalances") or [])):
        for b in entries:
            o = b.get("owner")
            if not o:
                continue
            d = out.setdefault(o, {})
            d[b["mint"]] = d.get(b["mint"], 0) + sign * _raw(b)
    pre, post = meta.get("preBalances") or [], meta.get("postBalances") or []
    for i, k in enumerate(keys[:len(pre)]):
        if k in out and i < len(post):
            out[k]["lamports"] = post[i] - pre[i]
    return out


def third_party_transfers(tx: dict, wallet: str) -> dict[str, int]:
    """SPL token transfers between the wallet and another party that is NOT a liquidity pool.

    Returns raw amount per mint: positive = the wallet sent tokens away (a payment, e.g. a
    "swap and pay" through a gasless relayer), negative = someone sent tokens in.
    The counterparty is treated as a pool (so the transfer is a swap leg) when, in the same
    transaction, it moved some OTHER asset the opposite way: a pool vault owner receives token A
    and pays out token B; a bonding curve receives tokens and pays out SOL. A plain recipient
    only receives. Adding payments back isolates the swap itself.
    """
    keys = account_keys(tx)
    meta = tx.get("meta") or {}
    owner_of: dict[str, str] = {}
    mint_of: dict[str, str] = {}
    for b in (meta.get("preTokenBalances") or []) + (meta.get("postTokenBalances") or []):
        acct = keys[b["accountIndex"]] if b["accountIndex"] < len(keys) else None
        if acct:
            owner_of[acct] = b.get("owner", "")
            mint_of[acct] = b.get("mint", "")
    changes = _owner_changes(tx)

    def pool_like(owner: str, mint: str, owner_gets: bool) -> bool:
        for asset, d in changes.get(owner, {}).items():
            if asset == mint or d == 0:
                continue
            if (d < 0) == owner_gets:  # moved the other way
                return True
        return False

    out: dict[str, int] = {}
    for ix in _iter_instructions(tx):
        if ix.get("program") not in ("spl-token", "spl-token-2022"):
            continue
        parsed = ix.get("parsed")
        if not isinstance(parsed, dict) or parsed.get("type") not in ("transfer", "transferChecked"):
            continue
        info = parsed.get("info") or {}
        src, dst = info.get("source"), info.get("destination")
        auth = info.get("authority") or info.get("multisigAuthority")
        mint = info.get("mint") or mint_of.get(src or "") or mint_of.get(dst or "")
        raw = info.get("amount") or (info.get("tokenAmount") or {}).get("amount")
        if not mint or raw is None or mint == WSOL_MINT:
            continue
        src_owner = owner_of.get(src or "") or auth or ""
        dst_owner = owner_of.get(dst or "", "")
        if src_owner == wallet and dst_owner and dst_owner != wallet:
            if not pool_like(dst_owner, mint, owner_gets=True):
                out[mint] = out.get(mint, 0) + int(raw)
        elif dst_owner == wallet and src_owner and src_owner != wallet:
            if not pool_like(src_owner, mint, owner_gets=False):
                out[mint] = out.get(mint, 0) - int(raw)
    return {m: v for m, v in out.items() if v}


def _raw(entry: dict) -> int:
    return int((entry.get("uiTokenAmount") or {}).get("amount") or 0)


def balance_deltas(tx: dict, wallet: str) -> tuple[dict[str, float], dict[str, int], dict[str, float]]:
    """Return (deltas in UI units per mint incl. SOL, decimals per mint, cost breakdown in SOL)."""
    meta = tx["meta"]
    keys = account_keys(tx)
    pre_l, post_l = meta["preBalances"], meta["postBalances"]

    pre_tok = [b for b in meta.get("preTokenBalances") or [] if b.get("owner") == wallet]
    post_tok = [b for b in meta.get("postTokenBalances") or [] if b.get("owner") == wallet]

    raw: dict[str, int] = {}
    decimals: dict[str, int] = {}
    for sign, entries in ((-1, pre_tok), (1, post_tok)):
        for b in entries:
            mint = b["mint"]
            decimals[mint] = int((b.get("uiTokenAmount") or {}).get("decimals") or 0)
            if mint == WSOL_MINT:
                continue  # wSOL is captured through the token accounts' lamports below
            raw[mint] = raw.get(mint, 0) + sign * _raw(b)

    forwarded = {}
    for mint, amt in third_party_transfers(tx, wallet).items():
        after = raw.get(mint, 0) + amt
        # A small transfer next to the swap is a fee (bot / front-end / relayer) and stays in as
        # cost. Only a payment that is a real share of the leg is added back.
        if abs(amt) > PAYMENT_MIN_SHARE * abs(after):
            raw[mint] = after
            forwarded[mint] = amt

    # Lamports sitting in the wallet's token accounts (rent + any wSOL).
    token_acct_idx = {b["accountIndex"] for b in pre_tok + post_tok}
    token_acct_lamports = sum(post_l[i] - pre_l[i] for i in token_acct_idx)
    wsol_raw = sum(_raw(b) for b in post_tok if b["mint"] == WSOL_MINT) - \
        sum(_raw(b) for b in pre_tok if b["mint"] == WSOL_MINT)
    rent_lamports = token_acct_lamports - wsol_raw

    if wallet not in keys:
        own_delta = 0
    else:
        i = keys.index(wallet)
        own_delta = post_l[i] - pre_l[i]
    fee = int(meta.get("fee") or 0) if keys and keys[0] == wallet else 0
    tips = jito_tips_lamports(tx, wallet)

    sol_lamports = own_delta + fee + tips + token_acct_lamports
    deltas = {m: r / (10 ** decimals.get(m, 0)) for m, r in raw.items() if r != 0}
    if sol_lamports != 0:
        deltas[SOL] = sol_lamports / LAMPORTS
    decimals[SOL] = 9
    costs = {"fee_sol": fee / LAMPORTS, "tip_sol": tips / LAMPORTS, "rent_sol": rent_lamports / LAMPORTS,
             "forwarded": {m: a / (10 ** decimals.get(m, 0)) for m, a in forwarded.items()}}
    return deltas, decimals, costs


def parse_swap(tx: dict | None, wallet: str, signature: str | None = None) -> Swap | Skip:
    if not tx:
        return Skip(signature or "?", "transaction not found")
    sig = signature or tx["transaction"]["signatures"][0]
    meta = tx.get("meta")
    if meta is None:
        return Skip(sig, "no metadata")
    if meta.get("err"):
        return Skip(sig, "failed transaction")
    deltas, decimals, costs = balance_deltas(tx, wallet)
    legs = {m: d for m, d in deltas.items() if not (m == SOL and abs(d) < SOL_DUST)}
    outs = [(m, d) for m, d in legs.items() if d < 0]
    ins = [(m, d) for m, d in legs.items() if d > 0]
    extra_sol = 0.0
    # Token-for-token swap that also paid a little SOL to someone (trading-bot fee or a
    # non-Jito relay tip): keep the two token legs, report the SOL as an extra cost.
    if len(outs) == 2 and len(ins) == 1 and ins[0][0] != SOL and any(m == SOL for m, _ in outs):
        sol_out = next(d for m, d in outs if m == SOL)
        if -sol_out <= EXTRA_SOL_MAX:
            extra_sol = -sol_out
            outs = [(m, d) for m, d in outs if m != SOL]
    if len(outs) != 1 or len(ins) != 1:
        return Skip(sig, f"not a simple swap ({len(outs)} assets out, {len(ins)} in)")
    (m_in, d_in), (m_out, d_out) = outs[0], ins[0]
    return Swap(
        signature=sig,
        block_time=int(tx.get("blockTime") or 0),
        slot=int(tx.get("slot") or 0),
        mint_in=m_in, amount_in=-d_in,
        mint_out=m_out, amount_out=d_out,
        venues=detect_venues(tx),
        network_fee_sol=costs["fee_sol"],
        tip_sol=costs["tip_sol"],
        rent_sol=costs["rent_sol"],
        extra_sol=extra_sol,
        forwarded=costs["forwarded"],
        decimals={m_in: decimals.get(m_in, 0), m_out: decimals.get(m_out, 0)},
    )


def quote_side(mint_a: str, mint_b: str) -> str:
    """Which of the two mints is the 'money' side (USDC > USDT > SOL > other)."""
    for q in QUOTE_PRIORITY:
        if q in (mint_a, mint_b):
            return q
    return mint_a  # token-for-token: the asset sold is treated as the quote
