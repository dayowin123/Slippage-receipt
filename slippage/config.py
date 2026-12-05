"""Settings from environment variables (.env supported, existing env vars win)."""
from __future__ import annotations

import os
from dataclasses import dataclass


def _load_dotenv(path: str = ".env") -> None:
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


@dataclass
class Settings:
    coingecko_api_key: str = ""
    coingecko_plan: str = "demo"
    solana_rpc_url: str = "https://api.mainnet-beta.solana.com"
    max_swaps: int = 20
    scan_limit: int = 150
    demo_wallet: str = ""
    cache_dir: str = "/tmp/slippage-cache"
    keepalive_url: str = ""
    cross_check: bool = True


def load_settings(dotenv_path: str = ".env") -> Settings:
    _load_dotenv(dotenv_path)
    plan = os.getenv("COINGECKO_PLAN", "demo").strip().lower()
    return Settings(
        coingecko_api_key=os.getenv("COINGECKO_API_KEY", "").strip(),
        coingecko_plan=plan if plan in ("demo", "pro") else "demo",
        solana_rpc_url=os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com"),
        max_swaps=max(1, min(_int("MAX_SWAPS", 20), 50)),
        scan_limit=max(20, min(_int("SCAN_LIMIT", 150), 1000)),
        demo_wallet=os.getenv("DEMO_WALLET", "").strip(),
        cache_dir=os.getenv("CACHE_DIR", "/tmp/slippage-cache"),
        keepalive_url=os.getenv("KEEPALIVE_URL") or os.getenv("RENDER_EXTERNAL_URL", ""),
        cross_check=os.getenv("CROSS_CHECK", "1") not in ("0", "false", "no"),
    )
