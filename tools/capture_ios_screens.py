"""Screenshot the iOS-style UI (desktop + mobile) and collect console errors."""

from __future__ import annotations

import json
import os
from pathlib import Path

OUT = Path(r"D:\Findyy\docs\evidence\ui-versions\20261126_ios")
OUT.mkdir(parents=True, exist_ok=True)
TMP = Path(r"D:\Findyy\.tmp_store\pwtemp")
TMP.mkdir(parents=True, exist_ok=True)
os.environ["TEMP"] = str(TMP)
os.environ["TMP"] = str(TMP)

from playwright.sync_api import sync_playwright  # noqa: E402

BASE = "http://127.0.0.1:8765"
PAGES = [("/", "home"), ("/observe", "observe"), ("/unknown", "unknown"), ("/items", "items"), ("/settings", "settings")]
report = {"screens": [], "errors": []}


def main() -> int:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True, args=["--disable-gpu"])
        desktop = browser.new_context(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
        mobile = browser.new_context(viewport={"width": 390, "height": 844}, locale="zh-CN", is_mobile=True, device_scale_factor=2)
        for context, label in ((desktop, "desktop"), (mobile, "mobile")):
            page = context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("console", lambda msg: errors.append(msg.text[:200]) if msg.type == "error" else None)
            for path, name in PAGES:
                if label == "mobile" and name not in ("home", "observe", "settings", "unknown"):
                    continue
                page.goto(f"{BASE}{path}", wait_until="domcontentloaded")
                page.wait_for_timeout(3200)
                file = OUT / f"{label}_{name}.png"
                page.screenshot(path=str(file), full_page=False)
                report["screens"].append({"label": label, "page": path, "file": str(file)})
            report["errors"].extend(errors)
            context.close()
        browser.close()
    (OUT / "screens.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"screens": len(report["screens"]), "errors": report["errors"][:6]}, ensure_ascii=False))
    print("saved:", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())