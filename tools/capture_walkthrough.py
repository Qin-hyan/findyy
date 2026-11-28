"""Walkthrough capture: drives the Findy UI like a user and saves screenshots.

Steps: home -> observe (click 立即观察) -> claim page -> open a pending item ->
items -> settings. No data is claimed/changed; it only navigates and screenshots
so the flow can be taught with real evidence.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

_OUT = Path(r"D:\Findyy\docs\evidence\m2_privacy\walkthrough")
_OUT.mkdir(parents=True, exist_ok=True)
_TEMP = Path(r"D:\Findyy\.tmp_store\pwtemp")
_TEMP.mkdir(parents=True, exist_ok=True)
os.environ["TEMP"] = str(_TEMP)
os.environ["TMP"] = str(_TEMP)

from playwright.sync_api import sync_playwright  # noqa: E402

BASE = "http://127.0.0.1:8765"
steps = []


def shot(page, name: str) -> str:
    path = _OUT / f"{name}.png"
    page.screenshot(path=str(path), full_page=False)
    steps.append({"step": name, "url": page.url, "file": str(path)})
    return str(path)


def main() -> int:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True, args=["--disable-gpu"])
        context = browser.new_context(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)

        page.goto(f"{BASE}/", wait_until="domcontentloaded")
        page.wait_for_timeout(3500)
        shot(page, "walk_1_home")

        page.goto(f"{BASE}/observe", wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        shot(page, "walk_2_observe_before")

        if page.locator("#capture-btn").count():
            page.click("#capture-btn")
            page.wait_for_timeout(26000)
            shot(page, "walk_3_observe_after")

        # follow the "确认新物品" shortcut if it appeared
        if page.locator("#capture-next").count() and page.locator("#capture-next").is_visible():
            page.click("#capture-next")
            page.wait_for_timeout(3000)
        else:
            page.goto(f"{BASE}/unknown", wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
        shot(page, "walk_4_claim_list")

        cards = page.locator(".unknown-card")
        if cards.count():
            cards.first.click()
            page.wait_for_timeout(1500)
            if page.locator("#unknown-name").count():
                page.fill("#unknown-name", "示例：白色鼠标")
            shot(page, "walk_5_claim_dialog")
            page.keyboard.press("Escape")
            page.wait_for_timeout(500)

        page.goto(f"{BASE}/items", wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        shot(page, "walk_6_items")

        page.goto(f"{BASE}/settings", wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        shot(page, "walk_7_settings")

        context.close()
        browser.close()

    report = {"steps": steps, "console_or_page_errors": errors[:20]}
    out = _OUT / "walkthrough.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"steps": [s["step"] for s in steps], "errors": errors[:5]}, ensure_ascii=False))
    print("saved:", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())