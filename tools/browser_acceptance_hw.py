"""Browser acceptance for the Findy M2 hardware integration (real UI, real API).

Uses Playwright with the locally installed Microsoft Edge (no browser download).
It drives the *existing* Findy pages only:

  /settings : device link + ESP32 capabilities + camera + privacy region editor
              + test capture (camera -> ESP32 mask -> preview) + upload consent
  /observe  : "立即观察一次" -> real capture + VLM + observation status chips
  /unknown  : claim a pending observation (fixed rename semantics) -> object link
  /items?uid=... : object detail with last-seen evidence

Every step records screenshots + console errors + network failures and writes a
JSON report. It never asserts on mock data: values must come from the live API.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import os

# The DSH shell sandbox denies mkdtemp under %TEMP%; keep Playwright artefacts
# inside the workspace instead (also keeps evidence reproducible).
_PW_TEMP = Path(__file__).resolve().parents[1] / ".tmp_store" / "pwtemp"
_PW_TEMP.mkdir(parents=True, exist_ok=True)
os.environ["TEMP"] = str(_PW_TEMP)
os.environ["TMP"] = str(_PW_TEMP)

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8765"
OUT = Path("docs/evidence/m2_privacy")


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Recorder:
    def __init__(self, page, shot_dir: Path):
        self.page = page
        self.shot_dir = shot_dir
        self.console_errors: list[str] = []
        self.page_errors: list[str] = []
        self.failed_requests: list[str] = []
        page.on("console", self._on_console)
        page.on("pageerror", lambda exc: self.page_errors.append(str(exc)))
        page.on("requestfailed", lambda req: self.failed_requests.append(f"{req.method} {req.url}: {req.failure}"))

    def _on_console(self, msg):
        if msg.type == "error":
            self.console_errors.append(msg.text[:400])

    def shot(self, name: str) -> str:
        path = self.shot_dir / f"ui_{name}.png"
        self.page.screenshot(path=str(path), full_page=False)
        return str(path)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    report: dict = {"started_at_utc": now(), "checks": {}, "steps": [], "console_errors": [], "page_errors": [], "failed_requests": []}
    checks = report["checks"]

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True, args=["--disable-gpu"])
        context = browser.new_context(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
        page = context.new_page()
        rec = Recorder(page, OUT)

        # ---------------- settings ----------------
        page.goto(f"{BASE}/settings", wait_until="domcontentloaded")
        page.wait_for_timeout(4500)
        report["steps"].append({"step": "settings_loaded", "title": page.title()})
        checks["settings_page"] = page.url.endswith("/settings")
        card_text = page.inner_text("#device-card") if page.locator("#device-card").count() else ""
        checks["settings_device_card"] = bool(card_text)
        checks["settings_shows_com_port"] = "COM10" in card_text
        checks["settings_shows_firmware"] = "0.2.0-m2" in card_text
        checks["settings_has_privacy_editor"] = page.locator("#privacy-preview").count() == 1
        checks["settings_has_consent"] = page.locator("#upload-consent").count() == 1
        rec.shot("settings_device")
        report["settings_text_sample"] = card_text[:1200]

        # test capture through the device (camera -> ESP32 -> preview)
        if page.locator("#camera-test").count():
            page.click("#camera-test")
            page.wait_for_timeout(9000)
            result_text = page.inner_text("#camera-test-result") if page.locator("#camera-test-result").count() else ""
            checks["settings_test_capture_ran"] = bool(result_text.strip())
            checks["settings_test_capture_steps"] = all(
                token in result_text for token in ("相机", "设备", "校验")
            )
            preview_ok = page.evaluate(
                "() => { const el = document.querySelector('#privacy-preview');"
                " return !!(el && el.complete && el.naturalWidth > 0 && !el.hidden); }"
            )
            checks["settings_preview_rendered"] = bool(preview_ok)
            rec.shot("settings_test_capture")
            report["test_capture_text"] = result_text[:800]

        # ---------------- observe ----------------
        page.goto(f"{BASE}/observe", wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        checks["observe_has_button"] = page.locator("#capture-btn").count() == 1
        checks["observe_no_hardcoded_fake_device"] = "真实设备" not in page.inner_text("#observe-feature-source") if page.locator("#observe-feature-source").count() else True
        rec.shot("observe_before")
        if page.locator("#capture-btn").count():
            page.click("#capture-btn")
            page.wait_for_timeout(30000)
            status_text = page.inner_text("#capture-status") if page.locator("#capture-status").count() else ""
            report["observe_capture_status"] = status_text[:400]
            checks["observe_capture_triggered"] = bool(status_text.strip())
            checks["observe_capture_ok"] = ("个目标" in status_text) and ("失败" not in status_text)
            page.wait_for_timeout(3000)
            rec.shot("observe_after")
            body = page.inner_text("body")

        # ---------------- unknown: real claim ----------------
        page.goto(f"{BASE}/unknown", wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        cards = page.locator(".unknown-card")
        checks["unknown_has_cards"] = cards.count() > 0
        rec.shot("unknown_list")
        claimed_uid = None
        if cards.count():
            cards.first.click()
            page.wait_for_timeout(1200)
            # ensure rename checkbox is NOT enabled unless user wants rename
            rename_checked = page.is_checked("#unknown-rename") if page.locator("#unknown-rename").count() else False
            checks["unknown_rename_opt_in"] = rename_checked is False
            if page.locator("#unknown-name").count():
                page.fill("#unknown-name", f"UI验收物品 {int(time.time()) % 1000}")
            checks["unknown_why_removed"] = page.locator("#unknown-why").count() == 0
            checks["unknown_title_enlarged"] = page.evaluate(
                "() => { const el = document.querySelector('#unknown-detail-title');"
                " return !!el && parseFloat(getComputedStyle(el).fontSize) >= 24; }"
            )
            checks["unknown_zoom_available"] = page.locator("#unknown-zoom").count() == 1
            page.hover("#unknown-shot-image")
            page.mouse.wheel(0, -260)
            page.wait_for_timeout(450)
            checks["unknown_zoom_wheel_works"] = page.evaluate(
                "() => { const el = document.querySelector('#unknown-zoom');"
                " return !!el && /scale\\(/.test(el.style.transform || ''); }"
            )
            page.dblclick("#unknown-shot-image")
            page.wait_for_timeout(200)
            rec.shot("unknown_dialog")
            before = page.evaluate("async () => (await fetch('/api/v2/objects?limit=200', {cache:'no-store'})).json()")
            before_count = len((before or {}).get("objects") or [])
            if page.locator("#unknown-save").count():
                page.click("#unknown-save")
                page.wait_for_timeout(8000)
                after = page.evaluate("async () => (await fetch('/api/v2/objects?limit=200', {cache:'no-store'})).json()")
                after_count = len((after or {}).get("objects") or [])
                checks["unknown_claim_created_object"] = after_count > before_count
                objects = (after or {}).get("objects") or []
                if objects:
                    claimed_uid = objects[-1].get("object_uid")
                href = None
                if page.locator("#unknown-claim-link").count():
                    href = page.get_attribute("#unknown-claim-link", "href")
                    if href and "uid=" in href:
                        claimed_uid = href.split("uid=")[-1].split("&")[0]
                        checks["unknown_claim_link_has_uid"] = bool(claimed_uid)
            link = page.locator("#unknown-claim-link")
            checks["unknown_claim_link_present"] = link.count() > 0
            report["claimed_object_uid"] = claimed_uid
            # Post-claim "verify auto recognition" button must actually run a new
            # observation and report linked / pending honestly.
            if page.locator("#unknown-verify").count() and page.locator("#unknown-verify").is_visible():
                page.click("#unknown-verify")
                page.wait_for_timeout(40000)
                verify_text = page.inner_text("#unknown-verify-result") if page.locator("#unknown-verify-result").count() else ""
                checks["unknown_verify_runs"] = bool(verify_text.strip())
                checks["unknown_verify_reports_result"] = ("自动关联" in verify_text) or ("待确认" in verify_text)
                report["verify_result_text"] = verify_text[:400]
                # If Findy surfaced a candidate (no auto-link), confirming it must work.
                accept = page.locator("#unknown-verify-accept")
                if accept.count() and accept.is_visible():
                    accept.click()
                    page.wait_for_timeout(5000)
                    accept_text = page.inner_text("#unknown-verify-result") if page.locator("#unknown-verify-result").count() else ""
                    checks["unknown_candidate_confirm_works"] = ("已关联" in accept_text) or ("已按你的确认" in accept_text)
                    report["candidate_confirm_text"] = accept_text[:300]
            rec.shot("unknown_after_claim")

        # ---------------- items detail (last seen) ----------------
        target = f"{BASE}/items?uid={claimed_uid}" if claimed_uid else f"{BASE}/items"
        page.goto(target, wait_until="domcontentloaded")
        page.wait_for_timeout(3500)
        detail_text = page.inner_text("body")
        rec.shot("items_detail")
        checks["items_detail_loads"] = page.locator("#items-wall, #item-dialog, .drift-tile").count() > 0
        checks["items_shows_last_seen"] = any(token in detail_text for token in ("最后出现", "近期出现", "位置"))
        report["items_url"] = target

        # ---------------- home ----------------
        page.goto(f"{BASE}/", wait_until="domcontentloaded")
        page.wait_for_timeout(3500)
        home_text = page.inner_text("body")
        checks["home_loads"] = "首页" in home_text or "Findy" in home_text
        checks["home_device_hint_honest"] = any(token in home_text for token in ("ESP32", "设备未连接", "设备"))
        checks["home_has_nav_settings"] = page.locator('a[data-nav="settings"]').count() > 0
        rec.shot("home")

        # Product pages must stay clean: no verification claims / device-brand
        # claims / explanation sentences. (User rule from 2026-11-25.)
        forbidden = ("真机", "已验证", "主机侧校验", "设备端已遮蔽", "超分已生成",
                     "NOT VERIFIED", "ESP32-S3 串口", "fail-closed")
        pages_text = {}
        for path in ("/settings", "/observe", "/unknown", "/"):
            page.goto(f"{BASE}{path}", wait_until="domcontentloaded")
            page.wait_for_timeout(1800)
            pages_text[path] = page.inner_text("body")
        hits = {path: [word for word in forbidden if word in body] for path, body in pages_text.items()}
        checks["no_claim_or_explanation_text"] = not any(hits.values())
        report["forbidden_text_hits"] = {k: v for k, v in hits.items() if v}

        report["console_errors"] = rec.console_errors[:40]
        report["page_errors"] = rec.page_errors[:20]
        report["failed_requests"] = rec.failed_requests[:30]
        checks["no_console_errors"] = not rec.console_errors
        checks["no_page_errors"] = not rec.page_errors
        context.close()
        browser.close()

    report["finished_at_utc"] = now()
    hard_checks = [k for k in checks if k not in {"no_console_errors"}]
    passed = all(bool(checks[k]) for k in hard_checks)
    report["result"] = "PASS" if passed else "FAIL"
    out = OUT / f"ui_acceptance_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"result": report["result"], "checks": checks, "console_errors": report["console_errors"][:5]},
                     ensure_ascii=False, indent=2))
    print("evidence:", out)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())