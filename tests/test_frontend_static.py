"""前端静态检查：防止"渲染用了变量但没请求"这类低级错误。"""
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"


def test_profile_request_exists_before_use():
    js = (WEB / "static" / "app.js").read_text(encoding="utf-8")
    assert "/profile" in js, "物品详情必须请求档案接口"
    assert "profileRaw]" in js or "profileRaw," in js, "profileRaw 必须来自请求结果"
    # 使用点必须在声明之后
    decl = js.find("profileRaw")
    use = js.find("const profile = profileRaw")
    assert decl != -1 and use != -1
    assert decl < use, "profileRaw 必须先声明后使用"


def test_all_pages_use_current_app_js_version():
    pages = [p for p in WEB.glob("*.html") if "$" not in p.name]
    stale = [p.name for p in pages if "app.js?v=" in p.read_text(encoding="utf-8")
             and "app.js?v=20261208-dedupe2" not in p.read_text(encoding="utf-8")]
    assert not stale, f"这些页面还在引用旧的 app.js 版本：{stale}"


def test_search_accepts_v8_string_ids():
    """v8 的 id 是 obj-xxx 字符串，搜索解析不能只接受数字 track_id。"""
    js = (WEB / "static" / "app.js").read_text(encoding="utf-8")
    start = js.find("function normalizeQueryCandidate")
    end = js.find("function itemsSearchEmpty", start)
    assert start > 0 and end > start
    body = js[start:end]
    assert "object_uid" in body, "应兼容 object_uid"
    assert 'startsWith("obj-")' in body, "应特殊处理 v8 字符串 id"


def test_bbox_overlay_present_in_detail_and_memory_frames():
    js = (WEB / "static" / "app.js").read_text(encoding="utf-8")
    css = (WEB / "static" / "items-wall.css").read_text(encoding="utf-8")
    assert "function bboxOverlay" in js
    assert "bbox-overlay" in css
    assert js.count("bboxOverlay(") >= 3, "详情与回忆帧都要画框"

def test_home_search_uses_qa_endpoint():
    """首页搜索框必须直接调用问答接口，而不是跳去关键词列表页。"""
    js = (WEB / "static" / "app.js").read_text(encoding="utf-8")
    assert "askHomeQuestion" in js
    assert 'api("/api/query"' in js
    # 不能再把问句丢给 /items?q= 当关键词搜
    assert 'location.href = `/items?q=${encodeURIComponent(q)}`' not in js


def test_index_has_answer_panel():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert 'id="home-answer"' in html
    assert "hero-answer" in html
