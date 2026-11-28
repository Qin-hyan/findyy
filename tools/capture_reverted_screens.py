import os
from pathlib import Path

OUT = Path(r"D:\Findyy\docs\evidence\ui-versions\20261127_reverted")
OUT.mkdir(parents=True, exist_ok=True)
TMP = Path(r"D:\Findyy\.tmp_store\pwtemp")
TMP.mkdir(parents=True, exist_ok=True)
os.environ["TEMP"] = str(TMP)
os.environ["TMP"] = str(TMP)

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8765"
pages = [("/", "home"), ("/observe", "observe"), ("/unknown", "unknown"), ("/items", "items"), ("/settings", "settings")]
errors, bad = [], []

with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="msedge", headless=True)
    page = browser.new_page(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("console", lambda msg: errors.append(msg.text[:160]) if msg.type == "error" else None)
    page.on("response", lambda r: bad.append((r.status, r.url)) if r.status >= 400 else None)
    for path, name in pages:
        page.goto(f"{BASE}{path}", wait_until="domcontentloaded")
        page.wait_for_timeout(3200)
        page.screenshot(path=str(OUT / f"desktop_{name}.png"), full_page=False)
    browser.close()

print("errors:", errors[:5])
print("http>=400:", bad[:5])
print("saved:", OUT)