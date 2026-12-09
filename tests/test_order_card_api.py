"""秩序卡的 HTTP 接口与页面路由。"""
from __future__ import annotations

import io

from PIL import Image, ImageDraw


def _jpeg(color=(150, 80, 60)) -> bytes:
    image = Image.new("RGB", (320, 240), (120, 120, 124))
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 100, 100, 190), fill=color)
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _upload(client, color=(150, 80, 60), iso="2026-12-05T01:00:00Z"):
    return client.post(
        "/api/v2/captures/upload",
        files={"file": ("x.jpg", _jpeg(color), "image/jpeg")},
        data={
            "captured_at_utc": iso,
            "source_type": "upload",
            "authorize_cloud": "true",
            "process": "true",
        },
    )


def test_order_card_page_served(api_client):
    res = api_client.get("/order-cards")
    assert res.status_code == 200
    assert "秩序卡" in res.text


def test_order_card_endpoints_work(api_client, monkeypatch):
    app = api_client.app

    def fake_vision(*a, **k):
        return {
            "ok": True, "schema_valid": True, "provider": "fake", "model_id": "fake",
            "prompt_version": "v2", "latency_ms": 1,
            "background": {"description": "桌面", "color": "灰", "material": "木"},
            "detections": [{
                "observation_candidate_id": "d1", "category": "耳机盒",
                "description": "白色耳机盒", "appearance_features": {"color": "白色"},
                "bbox": [0.1, 0.2, 0.3, 0.4], "confidence": 0.9,
                "identification_status": "identified", "uncertainty_reason": "",
            }],
            "uncertainty": "low", "evidence_level": "direct_visual", "error": None,
        }

    app.state.v8.vision.vision_callable = fake_vision

    up = _upload(api_client)
    assert up.status_code == 200, up.text

    pending = api_client.get("/api/v2/pending").json()["items"]
    obs = pending[0]["observation_uid"]
    claim = api_client.post(f"/api/v2/observations/{obs}/claim", json={"name": "耳机盒"})
    assert claim.status_code == 200, claim.text

    created = api_client.post("/api/v2/order-cards", json={"name": "整理后"})
    assert created.status_code == 200, created.text
    card = created.json()["card"]
    assert card["item_count"] >= 1

    listed = api_client.get("/api/v2/order-cards").json()
    assert any(c["card_uid"] == card["card_uid"] for c in listed["cards"])

    diff = api_client.get(f"/api/v2/order-cards/{card['card_uid']}/diff")
    assert diff.status_code == 200, diff.text
    payload = diff.json()
    assert payload["orderly"] is True
    assert payload["ok_count"] >= 1
    assert "原位" in payload["summary"]


def test_order_card_diff_404_for_unknown_card(api_client):
    res = api_client.get("/api/v2/order-cards/card-nope/diff")
    assert res.status_code == 404


def test_profile_endpoint_via_api(api_client):
    """HTTP 层：/api/v2/objects/{uid}/profile 返回档案字段。"""
    def fake_vision(*a, **k):
        return {
            "ok": True, "schema_valid": True, "provider": "fake", "model_id": "fake",
            "prompt_version": "v2", "latency_ms": 1,
            "background": {"description": "桌面", "color": "灰", "material": "木"},
            "detections": [{
                "observation_candidate_id": "d1", "category": "耳机盒",
                "description": "白色耳机盒", "appearance_features": {"color": "白色"},
                "bbox": [0.1, 0.2, 0.3, 0.4], "confidence": 0.9,
                "identification_status": "identified", "uncertainty_reason": "",
            }],
            "uncertainty": "low", "evidence_level": "direct_visual", "error": None,
        }

    api_client.app.state.v8.vision.vision_callable = fake_vision
    up = api_client.post(
        "/api/v2/captures/upload",
        files={"file": ("x.jpg", _jpeg(), "image/jpeg")},
        data={"captured_at_utc": "2026-12-05T02:00:00Z", "source_type": "upload",
              "authorize_cloud": "true", "process": "true"},
    )
    assert up.status_code == 200, up.text
    pending = api_client.get("/api/v2/pending").json()["items"]
    obs = pending[0]["observation_uid"]
    claim = api_client.post(f"/api/v2/observations/{obs}/claim", json={"name": "耳机盒"})
    uid = claim.json()["object_uid"]

    res = api_client.get(f"/api/v2/objects/{uid}/profile")
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["name"] == "耳机盒"
    assert data["observation_count"] >= 1
    assert data["move_count"] >= 0
    assert len(data["recent_frames"]) >= 1
    assert data["recent_frames"][0]["capture_id"]
    assert "first_seen_region" in data


def test_profile_404_for_unknown_object(api_client):
    res = api_client.get("/api/v2/objects/obj-nope/profile")
    assert res.status_code == 404

def test_service_worker_route(api_client):
    res = api_client.get("/sw.js")
    assert res.status_code == 200
    assert "Service-Worker-Allowed" in res.headers
    assert "findy-shell" in res.text
    assert "javascript" in res.headers.get("content-type", "")


def test_manifest_is_installable(api_client):
    res = api_client.get("/manifest.webmanifest")
    assert res.status_code == 200
    data = res.json()
    assert data["display"] == "standalone"
    assert data["start_url"] == "/"
    assert data["icons"], "PWA 安装需要图标"

def test_enroll_page_served(api_client):
    res = api_client.get("/enroll")
    assert res.status_code == 200
    assert "录入物品" in res.text


def test_enroll_start_requires_name(api_client):
    res = api_client.post("/api/v2/enroll/start", json={"name": "  "})
    assert res.status_code == 400


def test_enroll_start_returns_session(api_client):
    res = api_client.post("/api/v2/enroll/start", json={"name": "耳机盒"})
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["session_id"]
    assert data["name"] == "耳机盒"
    assert data["frame_count"] == 0


def test_enroll_unknown_session_404(api_client):
    res = api_client.post("/api/v2/enroll/capture", json={"session_id": "nope"})
    assert res.status_code == 404


def test_voice_page_served(api_client):
    res = api_client.get("/voice")
    assert res.status_code == 200
    assert "语音问答" in res.text


def test_voice_endpoints_available(api_client):
    res = api_client.get("/api/v2/voice/status")
    # 默认配置 voice.enabled=False，但服务对象存在，应返回 200 与状态
    assert res.status_code in (200, 503)
    if res.status_code == 200:
        data = res.json()
        assert data["ok"] in (True, False)
        assert "state" in data


def test_all_pages_share_complete_navigation():
    """所有带主导航的页面必须包含同一套 9 个入口，避免某个页面漏掉链接。"""
    from pathlib import Path

    web = Path(__file__).resolve().parents[1] / "web"
    expected = ["/", "/observe", "/items", "/order-cards", "/enroll", "/voice",
                "/unknown", "/logs", "/settings"]
    pages = [p for p in web.glob("*.html") if p.name not in {"mobile.html", "workbench.html", "setup.html"}]
    assert pages, "没有找到页面文件"
    for page in pages:
        html = page.read_text(encoding="utf-8")
        missing = [href for href in expected if f'href="{href}"' not in html]
        assert not missing, f"{page.name} 缺少导航入口：{missing}"


def test_objects_search_filters_by_name(api_client):
    """物品列表支持 q 模糊搜索（前端搜索框靠它，v8 名字在 display_name）。"""
    # 先确认列表能拿到
    res = api_client.get("/api/v2/objects?limit=500")
    assert res.status_code == 200
    total = res.json()["count"]

    res2 = api_client.get("/api/v2/objects?limit=500&q=一定不存在的名字xyz")
    assert res2.status_code == 200
    assert res2.json()["count"] == 0

    res3 = api_client.get("/api/v2/objects?limit=500&q=")
    assert res3.json()["count"] == total


def test_setup_page_served(api_client):
    res = api_client.get("/setup")
    assert res.status_code == 200
    assert "网络设置" in res.text


def test_net_status_endpoint(api_client):
    res = api_client.get("/api/v2/net/status")
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is True
    assert "nmcli" in data


def test_net_wifi_scan_reports_clear_error_without_nmcli(api_client):
    """测试机没有 NetworkManager 时应返回 503 + 明确原因，而不是崩。"""
    res = api_client.get("/api/v2/net/wifi")
    assert res.status_code in (200, 503)
    if res.status_code == 503:
        assert "NetworkManager" in res.json()["detail"]
