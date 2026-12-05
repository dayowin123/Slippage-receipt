"""Command line: python -m slippage.cli <wallet> [--max N] [--out file.json]"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os

from .coingecko import CoingeckoClient
from .config import load_settings
from .report import build_report
from .solana_rpc import SolanaRPC


async def _main(args) -> None:
    st = load_settings()
    cg = CoingeckoClient(st.coingecko_api_key, st.coingecko_plan)
    rpc = SolanaRPC(st.solana_rpc_url, cache_dir=os.path.join(st.cache_dir, "tx"))
    try:
        rep = await build_report(args.wallet, cg, rpc, max_swaps=args.max or st.max_swaps,
                                 scan_limit=st.scan_limit, cross_check=st.cross_check,
                                 progress=lambda m: print("..", m, flush=True))
    finally:
        await cg.close()
        await rpc.close()
    text = json.dumps(rep, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
        print("saved", args.out)
    s = rep["summary"]
    print(f"swaps {s['swaps_found']} priced {s['swaps_priced']} volume ${s['volume_usd']:.2f} "
          f"hidden cost ${s['hidden_cost_usd']:.2f} weighted {s['avg_slippage_pct_weighted']}")
    for t in rep["tips"]:
        print("-", t)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("wallet")
    p.add_argument("--max", type=int, default=0)
    p.add_argument("--out", default="")
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(_main(p.parse_args()))


if __name__ == "__main__":
    main()
