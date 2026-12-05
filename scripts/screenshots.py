"""Render the receipt page with headless Chromium and save screenshots to docs/screenshots/.

Usage (app running on BASE, default http://127.0.0.1:8765):
    pip install playwright && python -m playwright install chromium
    python scripts/screenshots.py
It uses the saved demo run (/?sample=1), so it makes no API calls.
"""
import asyncio
import os
import sys

from playwright.async_api import async_playwright

BASE = os.getenv("BASE", "http://127.0.0.1:8765")
OUT = os.path.join(os.path.dirname(__file__), "..", "docs", "screenshots")


async def main():
    os.makedirs(OUT, exist_ok=True)
    async with async_playwright() as p:
        b = await p.chromium.launch()
        page = await b.new_page(viewport={"width": 1200, "height": 900}, device_scale_factor=1)
        await page.goto(BASE + "/")
        await page.wait_for_timeout(500)
        await page.screenshot(path=f"{OUT}/1-home.png")
        await page.goto(BASE + "/?sample=1")
        await page.wait_for_selector("#result:not(.hidden)")
        await page.wait_for_timeout(500)
        await page.screenshot(path=f"{OUT}/2-receipt-top.png")
        rows = page.locator("tr.main")
        n = await rows.count()
        # open the detail of the first priced SOL/USDC row if present, else the first row
        target = 0
        for i in range(n):
            txt = await rows.nth(i).inner_text()
            if "USDC" in txt and "SOL" in txt:
                target = i
                break
        await rows.nth(target).click()
        await page.locator("#swaps").scroll_into_view_if_needed()
        await page.evaluate("window.scrollBy(0, -60)")
        await page.wait_for_timeout(300)
        await page.screenshot(path=f"{OUT}/3-swaps-detail.png")
        await page.locator("#tips").scroll_into_view_if_needed()
        await page.evaluate("window.scrollBy(0, -80)")
        await page.wait_for_timeout(300)
        await page.screenshot(path=f"{OUT}/4-tips-method.png")
        mobile = await b.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2)
        await mobile.goto(BASE + "/?sample=1")
        await mobile.wait_for_selector("#result:not(.hidden)")
        await mobile.wait_for_timeout(300)
        await mobile.screenshot(path=f"{OUT}/5-mobile.png")
        await b.close()
    print("saved to", os.path.abspath(OUT))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
