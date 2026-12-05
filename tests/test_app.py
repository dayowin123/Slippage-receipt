"""Web app smoke tests (no external calls)."""
from fastapi.testclient import TestClient

from slippage.app import app


def test_health_page_and_validation():
    with TestClient(app) as c:
        assert c.get("/healthz").json()["ok"] is True
        page = c.get("/")
        assert page.status_code == 200 and "SLIPPAGE RECEIPT" in page.text
        assert "Data by CoinGecko" in page.text and "https://www.coingecko.com" in page.text
        cfg = c.get("/api/config").json()
        assert cfg["demo_wallet"] and cfg["attribution"]["url"] == "https://www.coingecko.com"
        assert c.post("/api/report", params={"wallet": "not-a-wallet"}).status_code == 400
        assert c.get("/api/report/unknown").status_code == 404
