"""Findy 本地标注工具（FastAPI + 单文件内嵌 HTML，无前端构建）。

启动：
  .\\.venv314\\Scripts\\python.exe tools\\label_tool.py
  浏览器打开 http://127.0.0.1:8777

特性：
  * 只读本地原始图像，不上传任何外部服务；
  * 鼠标拖拽画框，读 config/objects.yaml 类别，填写 instance_id / identity_id / 遮挡 / 光照 / 距离；
  * 已有标注回显与修改；保存到 datasets/<id>/labels/<image_id>.json（label_version 递增）；
  * 服务端复用 dataset_manifest 的严格校验（bbox 越界、类别、ID 格式、sha 一致性等）。

默认参数面向 `real_esp32_m1`；可用 --manifest/--raw/--labels/--catalog 指向任意数据集。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

try:  # 同时支持脚本运行与包导入
    from . import dataset_manifest as dm
except ImportError:  # pragma: no cover - 脚本直接运行
    import dataset_manifest as dm  # type: ignore[no-redef]


class LabelPayload(BaseModel):
    instances: list[dict[str, Any]] = []
    conditions: dict[str, str] = {}
    notes: str = ""
    verified: bool = False
    annotator: str = "human"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_image_index(manifest_path: Path, raw_root: Path) -> list[dict[str, Any]]:
    """优先读 manifest；没有 manifest 时退化为直接扫描原始目录（便于全新数据冷启动）。"""
    if manifest_path.exists():
        records = dm.load_manifest_jsonl(manifest_path)
        return [
            {
                "image_id": record["image_id"],
                "rel_path": record["rel_path"],
                "sha256": record.get("sha256"),
                "width": int(record["width"]),
                "height": int(record["height"]),
                "captured_at": record.get("captured_at"),
                "split": record.get("split", "unknown"),
                "session_id": record.get("session_id"),
            }
            for record in records
        ]
    scanned = dm.scan_images(raw_root)
    return [
        {
            "image_id": image.image_id,
            "rel_path": image.rel_path,
            "sha256": image.sha256,
            "width": image.width,
            "height": image.height,
            "captured_at": image.captured_at,
            "split": "unknown",
            "session_id": "unknown",
        }
        for image in scanned
    ]


def create_app(
    manifest_path: Path,
    raw_root: Path,
    labels_dir: Path,
    catalog_path: Path,
) -> FastAPI:
    classes = dm.load_class_catalog(catalog_path)
    image_index = _load_image_index(manifest_path, raw_root)
    images_by_id = {image["image_id"]: image for image in image_index}
    if len(images_by_id) != len(image_index):
        raise dm.DatasetError("图像 index 存在重复 image_id")
    raw_resolved = raw_root.resolve()

    app = FastAPI(title="Findy 数据集标注工具", docs_url=None, redoc_url=None)

    def _label_path(image_id: str) -> Path:
        return labels_dir / f"{image_id}.json"

    def _labeled_set() -> set[str]:
        if not labels_dir.exists():
            return set()
        return {path.stem for path in labels_dir.glob("*.json")}

    def _require_image(image_id: str) -> dict[str, Any]:
        if image_id not in images_by_id:
            raise HTTPException(status_code=404, detail=f"未知 image_id: {image_id}")
        return images_by_id[image_id]

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return HTML_PAGE

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "images": len(image_index), "labels_dir": str(labels_dir)}

    @app.get("/api/classes")
    def list_classes() -> dict[str, Any]:
        return {
            "classes": [
                {"zh": zh, "en": info["en"]}
                for zh, info in sorted(classes.items())
                if not info["context_only"]
            ]
        }

    @app.get("/api/instances")
    def list_instances() -> dict[str, Any]:
        """已标注过的实例，用于跨帧复用同一 instance_id。"""
        found: dict[str, dict[str, Any]] = {}
        for path in sorted(labels_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            for inst in data.get("instances", []):
                iid = str(inst.get("instance_id") or "").strip()
                if not iid:
                    continue
                if iid not in found:
                    found[iid] = {
                        "instance_id": iid,
                        "identity_id": inst.get("identity_id"),
                        "class_zh": inst.get("class_zh"),
                        "custom_class": bool(inst.get("custom_class")),
                        "uses": 0,
                    }
                found[iid]["uses"] += 1
        return {"instances": sorted(found.values(), key=lambda x: (x["class_zh"] or "", x["instance_id"]))}

    @app.get("/api/images")
    def list_images(status: str = "all") -> dict[str, Any]:
        labeled = _labeled_set()
        items: list[dict[str, Any]] = []
        for image in image_index:
            is_labeled = image["image_id"] in labeled
            if status == "pending" and is_labeled:
                continue
            if status == "labeled" and not is_labeled:
                continue
            items.append(
                {
                    "image_id": image["image_id"],
                    "rel_path": image["rel_path"],
                    "width": image["width"],
                    "height": image["height"],
                    "captured_at": image["captured_at"],
                    "split": image["split"],
                    "labeled": is_labeled,
                }
            )
        return {
            "images": items,
            "counts": {
                "total": len(image_index),
                "labeled": len([i for i in image_index if i["image_id"] in labeled]),
                "pending": len([i for i in image_index if i["image_id"] not in labeled]),
            },
        }

    @app.get("/api/label/{image_id}")
    def get_label(image_id: str) -> dict[str, Any]:
        image = _require_image(image_id)
        path = _label_path(image_id)
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise HTTPException(status_code=500, detail=f"标注文件损坏: {exc}") from exc
        return {
            "schema_version": dm.SCHEMA_VERSION,
            "image_id": image_id,
            "image_sha256": image["sha256"],
            "width": image["width"],
            "height": image["height"],
            "captured_at": image["captured_at"],
            "label_version": 0,
            "annotator": "human",
            "verified": False,
            "conditions": {"lighting": "unknown", "occlusion": "unknown", "distance": "unknown"},
            "instances": [],
            "notes": "",
            "exists": False,
        }

    @app.post("/api/label/{image_id}")
    def save_label(image_id: str, payload: LabelPayload = Body(...)) -> dict[str, Any]:
        image = _require_image(image_id)
        path = _label_path(image_id)
        existing: dict[str, Any] | None = None
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                existing = None

        instances: list[dict[str, Any]] = []
        for raw in payload.instances:
            class_zh = str(raw.get("class_zh") or "").strip()
            custom_class = bool(raw.get("custom_class"))
            if class_zh not in classes:
                if not custom_class:
                    raise HTTPException(status_code=400, detail=f"未知类别: {class_zh!r}（自定义类别需勾选 custom_class）")
                class_en = str(raw.get("class_en") or class_zh).strip() or class_zh
            else:
                if classes[class_zh]["context_only"]:
                    raise HTTPException(status_code=400, detail=f"类别 {class_zh} 仅用于区域上下文，不能标注为物品")
                class_en = classes[class_zh]["en"]
            item = {
                "class_zh": class_zh,
                "class_en": class_en,
                "instance_id": raw.get("instance_id"),
                "identity_id": raw.get("identity_id"),
                "bbox_px": raw.get("bbox_px"),
                "occlusion": raw.get("occlusion", "unknown"),
                "truncated": bool(raw.get("truncated", False)),
                "score": raw.get("score"),
                "source": raw.get("source", "human"),
            }
            if custom_class:
                item["custom_class"] = True
            instances.append(item)

        label: dict[str, Any] = {
            "schema_version": dm.SCHEMA_VERSION,
            "image_id": image_id,
            "image_sha256": image["sha256"],
            "width": image["width"],
            "height": image["height"],
            "captured_at": image["captured_at"],
            "label_version": (int(existing["label_version"]) + 1) if existing else 1,
            "annotator": (payload.annotator or "human").strip(),
            "verified": bool(payload.verified),
            "conditions": dm.normalize_conditions(payload.conditions, f"labels/{image_id}.json"),
            "instances": instances,
            "notes": payload.notes.strip(),
        }
        try:
            dm.validate_label(
                label,
                {
                    "image_id": image["image_id"],
                    "sha256": image["sha256"],
                    "width": image["width"],
                    "height": image["height"],
                },
                classes,
                source=f"labels/{image_id}.json",
            )
        except dm.DatasetError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        labels_dir.mkdir(parents=True, exist_ok=True)
        dm.write_json(path, label)
        label["exists"] = True
        return label

    @app.get("/api/raw/{image_id}")
    def get_raw(image_id: str) -> FileResponse:
        image = _require_image(image_id)
        candidate = (raw_root / image["rel_path"]).resolve()
        if not candidate.is_relative_to(raw_resolved) or not candidate.is_file():
            raise HTTPException(status_code=404, detail="原始图像不存在或路径越界")
        media_type = "image/png" if candidate.suffix.lower() == ".png" else "image/jpeg"
        return FileResponse(candidate, media_type=media_type)

    return app


# ---------------------------------------------------------------------------
# 单文件前端（无构建、无外部依赖）
# ---------------------------------------------------------------------------

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Findy 本地标注工具</title>
<link rel="icon" href="data:,">
<style>
  :root { --bg:#101318; --panel:#181d25; --line:#2a3340; --text:#e6e9ee; --muted:#93a0b4; --accent:#4da3ff; --warn:#ffb454; }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--text); font:14px/1.5 system-ui, "Segoe UI", "Microsoft YaHei", sans-serif; display:flex; height:100vh; overflow:hidden; }
  aside { width:280px; border-right:1px solid var(--line); background:var(--panel); display:flex; flex-direction:column; }
  aside h1 { font-size:15px; margin:0; padding:14px 16px; border-bottom:1px solid var(--line); }
  aside .meta { padding:10px 16px; color:var(--muted); font-size:12px; border-bottom:1px solid var(--line); }
  aside .list { overflow:auto; flex:1; }
  .item { padding:9px 14px; border-bottom:1px solid #212832; cursor:pointer; font-size:12px; }
  .item:hover { background:#202733; }
  .item.active { background:#243247; border-left:3px solid var(--accent); }
  .item .id { color:var(--text); font-weight:600; word-break:break-all; }
  .item .sub { color:var(--muted); margin-top:2px; }
  .badge { display:inline-block; padding:0 6px; border-radius:8px; font-size:11px; border:1px solid var(--line); color:var(--muted); }
  .badge.done { color:#7ee2a8; border-color:#2f6b4a; }
  main { flex:1; display:flex; flex-direction:column; min-width:0; }
  header { padding:10px 16px; border-bottom:1px solid var(--line); display:flex; gap:10px; align-items:center; flex-wrap:wrap; }
  header .title { font-weight:600; }
  header .muted { color:var(--muted); font-size:12px; }
  .grow { flex:1; }
  button, select, input, textarea { background:#202733; color:var(--text); border:1px solid var(--line); border-radius:6px; padding:5px 9px; font:inherit; }
  button { cursor:pointer; }
  button.primary { background:#1f5fa8; border-color:#2d7bcf; }
  button:disabled { opacity:.45; cursor:not-allowed; }
  .workspace { flex:1; display:flex; min-height:0; }
  .stage { flex:1; overflow:auto; padding:14px; display:flex; align-items:flex-start; justify-content:center; }
  canvas { background:#000; border:1px solid var(--line); cursor:crosshair; max-width:100%; }
  .side { width:320px; border-left:1px solid var(--line); background:var(--panel); padding:12px; overflow:auto; }
  .side h2 { font-size:13px; margin:14px 0 8px; color:var(--muted); font-weight:600; }
  .row { display:flex; gap:8px; margin-bottom:8px; }
  .row > * { flex:1; min-width:0; }
  label.field { display:block; font-size:12px; color:var(--muted); margin-bottom:8px; }
  label.field input, label.field select, label.field textarea { width:100%; margin-top:3px; }
  #status { padding:8px 12px; font-size:12px; color:var(--muted); border-top:1px solid var(--line); min-height:34px; }
  .boxlist { max-height:190px; overflow:auto; border:1px solid var(--line); border-radius:6px; margin-bottom:8px; }
  .boxrow { padding:6px 8px; border-bottom:1px solid #212832; cursor:pointer; font-size:12px; display:flex; gap:6px; }
  .boxrow:last-child { border-bottom:none; }
  .boxrow.active { background:#243247; }
  .boxrow .cls { color:var(--accent); }
  .boxrow .ids { color:var(--muted); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .hint { color:var(--muted); font-size:11px; margin-top:4px; }
  .kbd { border:1px solid var(--line); border-radius:4px; padding:0 4px; font-size:11px; }
</style>
</head>
<body>
<aside>
  <h1>Findy 数据集标注</h1>
  <div class="meta" id="counts">加载中…</div>
  <div class="list" id="list"></div>
</aside>
<main>
  <header>
    <span class="title" id="current">未选择图像</span>
    <span class="muted" id="currentmeta"></span>
    <span class="grow"></span>
    <button id="prev">← 上一张</button>
    <button id="next">下一张 →</button>
    <button class="primary" id="save">保存 <span class="kbd">Ctrl+S</span></button>
  </header>
  <div class="workspace">
    <div class="stage"><canvas id="canvas" width="800" height="600"></canvas></div>
    <div class="side">
      <h2>当前标注框</h2>
      <div class="boxlist" id="boxlist"></div>
      <div class="row">
        <button id="delete">删除选中框</button>
        <button id="clear">清空全部</button>
      </div>
      <h2>框属性</h2>
      <label class="field">类别
        <select id="class"></select>
      </label>
      <label class="field">自定义类别（可选，词表里没有时用）
        <input id="customClass" placeholder="例如：显示器 / 纸质资料 / 线材" hidden>
      </label>
      <label class="field">从已有实例选择（跨帧复用）
        <select id="instancePick"><option value="">— 新建实例 —</option></select>
      </label>
      <label class="field">instance_id（实例，物理对象）
        <input id="instance" placeholder="keyboard_white_01">
      </label>
      <label class="field">identity_id（跨时段稳定身份）
        <input id="identity" placeholder="identity_keyboard_white_01">
      </label>
      <label class="field">遮挡
        <select id="occlusion">
          <option value="unknown">unknown</option>
          <option value="none">none</option>
          <option value="partial">partial</option>
          <option value="heavy">heavy</option>
        </select>
      </label>
      <div class="row">
        <button id="apply">应用属性到选中框</button>
      </div>
      <h2>图像条件</h2>
      <label class="field">光照
        <select id="lighting">
          <option value="unknown">unknown</option><option value="bright">bright</option>
          <option value="normal">normal</option><option value="dim">dim</option><option value="backlit">backlit</option>
        </select>
      </label>
      <label class="field">距离
        <select id="distance">
          <option value="unknown">unknown</option><option value="near">near</option>
          <option value="mid">mid</option><option value="far">far</option>
        </select>
      </label>
      <label class="field">整体遮挡
        <select id="imgocclusion">
          <option value="unknown">unknown</option><option value="none">none</option>
          <option value="partial">partial</option><option value="heavy">heavy</option>
        </select>
      </label>
      <label class="field">标注者
        <input id="annotator" value="human">
      </label>
      <label class="field" style="display:flex;gap:8px;align-items:center">
        <input type="checkbox" id="verified" style="flex:none;width:auto"> 已人工复核（verified）
      </label>
      <label class="field">备注
        <textarea id="notes" rows="3"></textarea>
      </label>
      <div class="hint">在左侧画布拖拽画框；点击框列表或画布中的框可选中。只有 verified 勾选后才算人工确认 ground truth。</div>
    </div>
  </div>
  <div id="status">就绪</div>
</main>
<script>
const $ = (id) => document.getElementById(id);
const state = {
  images: [], counts: {total:0,labeled:0,pending:0}, index: -1,
  classes: [], current: null, label: null, boxes: [], selected: -1,
  scale: 1, img: null, drag: null,
};
const canvas = $('canvas');
const ctx = canvas.getContext('2d');

function setStatus(msg, isError) {
  const el = $('status');
  el.textContent = msg;
  el.style.color = isError ? '#ff7b72' : '#93a0b4';
}
function slug(text) {
  return String(text).toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '') || 'class';
}
async function api(path, opts) {
  const res = await fetch(path, opts);
  if (!res.ok) {
    let detail = res.statusText;
    try { const body = await res.json(); detail = body.detail || detail; } catch (e) {}
    throw new Error(detail);
  }
  return res.json();
}
function idsFor(classZh, offset) {
  const cls = state.classes.find(c => c.zh === classZh) || {en: 'class'};
  const used = new Set(state.boxes.map(b => b.instance_id));
  let n = 0;
  while (true) {
    const suffix = String(n + 1 + (offset || 0)).padStart(2, '0');
    const candidate = slug(cls.en) + '_' + suffix;
    if (!used.has(candidate)) return {instance: candidate, identity: 'identity_' + candidate};
    n++;
  }
}
function classValue() {
  const v = $('class').value;
  return v === '__custom__' ? $('customClass').value.trim() : v;
}
function isCustomClass() { return $('class').value === '__custom__'; }
function currentForm() {
  return {
    class_zh: classValue(),
    custom_class: isCustomClass(),
    instance_id: $('instance').value.trim(),
    identity_id: $('identity').value.trim(),
    occlusion: $('occlusion').value,
  };
}
function syncFormFromBox(box) {
  if (!box) return;
  if (state.classes.some(c => c.zh === box.class_zh)) {
    $('class').value = box.class_zh;
    $('customClass').value = '';
    $('customClass').hidden = true;
  } else {
    $('class').value = '__custom__';
    $('customClass').value = box.class_zh || '';
    $('customClass').hidden = false;
  }
  $('instance').value = box.instance_id || '';
  $('identity').value = box.identity_id || '';
  $('occlusion').value = box.occlusion || 'unknown';
}
function syncFormFromLabel(label) {
  const cond = label.conditions || {};
  $('lighting').value = cond.lighting || 'unknown';
  $('distance').value = cond.distance || 'unknown';
  $('imgocclusion').value = cond.occlusion || 'unknown';
  $('annotator').value = label.annotator || 'human';
  $('verified').checked = !!label.verified;
  $('notes').value = label.notes || '';
}
function renderList() {
  const list = $('list');
  list.innerHTML = '';
  state.images.forEach((img, idx) => {
    const div = document.createElement('div');
    div.className = 'item' + (idx === state.index ? ' active' : '');
    div.innerHTML = '<div class="id">' + img.image_id + '</div>' +
      '<div class="sub">' + (img.captured_at || '') + ' · ' + (img.split || '') +
      ' <span class="badge ' + (img.labeled ? 'done' : '') + '">' + (img.labeled ? '已标注' : '待标注') + '</span></div>';
    div.onclick = () => loadIndex(idx);
    list.appendChild(div);
  });
  $('counts').textContent = '共 ' + state.counts.total + ' 张 · 已标注 ' + state.counts.labeled + ' · 待标注 ' + state.counts.pending;
}
function renderBoxList() {
  const list = $('boxlist');
  list.innerHTML = '';
  state.boxes.forEach((box, idx) => {
    const row = document.createElement('div');
    row.className = 'boxrow' + (idx === state.selected ? ' active' : '');
    row.innerHTML = '<span class="cls">' + box.class_zh + '</span><span class="ids">' +
      (box.instance_id || '') + ' / ' + (box.identity_id || '') + '</span>';
    row.onclick = () => { state.selected = idx; syncFormFromBox(box); renderBoxList(); draw(); };
    list.appendChild(row);
  });
}
function draw() {
  if (!state.img) return;
  const img = state.img;
  const maxW = Math.max(320, Math.min(1000, $('.stage') ? document.querySelector('.stage').clientWidth - 32 : 900));
  state.scale = Math.min(1, maxW / img.naturalWidth);
  canvas.width = Math.round(img.naturalWidth * state.scale);
  canvas.height = Math.round(img.naturalHeight * state.scale);
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
  state.boxes.forEach((box, idx) => {
    const [x1, y1, x2, y2] = box.bbox_px;
    const sx = state.scale;
    ctx.lineWidth = idx === state.selected ? 3 : 2;
    ctx.strokeStyle = idx === state.selected ? '#ffb454' : '#4da3ff';
    ctx.strokeRect(x1 * sx, y1 * sx, (x2 - x1) * sx, (y2 - y1) * sx);
    ctx.fillStyle = idx === state.selected ? 'rgba(255,180,84,.18)' : 'rgba(77,163,255,.12)';
    ctx.fillRect(x1 * sx, y1 * sx, (x2 - x1) * sx, (y2 - y1) * sx);
    ctx.font = '13px system-ui';
    const text = box.class_zh + ' · ' + (box.instance_id || '');
    const tw = ctx.measureText(text).width + 8;
    ctx.fillStyle = 'rgba(0,0,0,.72)';
    ctx.fillRect(x1 * sx, Math.max(0, y1 * sx - 20), tw, 18);
    ctx.fillStyle = '#fff';
    ctx.fillText(text, x1 * sx + 4, Math.max(12, y1 * sx - 6));
  });
}
function toImage(e) {
  const rect = canvas.getBoundingClientRect();
  return {
    x: Math.max(0, Math.min(state.img.naturalWidth, (e.clientX - rect.left) * (canvas.width / rect.width) / state.scale)),
    y: Math.max(0, Math.min(state.img.naturalHeight, (e.clientY - rect.top) * (canvas.height / rect.height) / state.scale)),
  };
}
function hitBox(p) {
  for (let i = state.boxes.length - 1; i >= 0; i--) {
    const [x1, y1, x2, y2] = state.boxes[i].bbox_px;
    if (p.x >= x1 && p.x <= x2 && p.y >= y1 && p.y <= y2) return i;
  }
  return -1;
}
async function loadIndex(idx) {
  if (idx < 0 || idx >= state.images.length) return;
  state.index = idx;
  state.selected = -1;
  const image = state.images[idx];
  $('current').textContent = image.image_id;
  $('currentmeta').textContent = (image.captured_at || '') + ' · ' + image.width + 'x' + image.height + ' · ' + image.split;
  setStatus('加载标注…');
  try {
    const label = await api('/api/label/' + encodeURIComponent(image.image_id));
    state.label = label;
    state.boxes = (label.instances || []).map(inst => ({
      class_zh: inst.class_zh,
      custom_class: !!inst.custom_class,
      bbox_px: inst.bbox_px,
      instance_id: inst.instance_id,
      identity_id: inst.identity_id,
      occlusion: inst.occlusion || 'unknown',
      truncated: !!inst.truncated,
      score: inst.score,
      source: inst.source || 'human',
    }));
    syncFormFromLabel(label);
    state.img = new Image();
    state.img.onload = () => { draw(); renderBoxList(); setStatus('就绪'); };
    state.img.onerror = () => setStatus('图像加载失败', true);
    state.img.src = '/api/raw/' + encodeURIComponent(image.image_id) + '?t=' + Date.now();
    renderList();
    renderBoxList();
  } catch (err) { setStatus('加载失败: ' + err.message, true); }
  renderList();
}
canvas.addEventListener('mousedown', (e) => {
  if (!state.img) return;
  const p = toImage(e);
  const hit = hitBox(p);
  if (hit >= 0 && !e.shiftKey) {
    state.selected = hit;
    syncFormFromBox(state.boxes[hit]);
    renderBoxList(); draw();
    return;
  }
  state.drag = { start: p, end: p };
});
canvas.addEventListener('mousemove', (e) => {
  if (!state.drag) return;
  state.drag.end = toImage(e);
  draw();
  const s = state.drag.start, t = state.drag.end;
  ctx.setLineDash([4, 4]);
  ctx.strokeStyle = '#fff';
  ctx.strokeRect(Math.min(s.x, t.x) * state.scale, Math.min(s.y, t.y) * state.scale,
    Math.abs(t.x - s.x) * state.scale, Math.abs(t.y - s.y) * state.scale);
  ctx.setLineDash([]);
});
canvas.addEventListener('mouseup', () => {
  if (!state.drag) return;
  const s = state.drag.start, t = state.drag.end;
  state.drag = null;
  const x1 = Math.min(s.x, t.x), y1 = Math.min(s.y, t.y), x2 = Math.max(s.x, t.x), y2 = Math.max(s.y, t.y);
  if (x2 - x1 < 3 || y2 - y1 < 3) { draw(); return; }
  const cls = classValue();
  if (!cls) { draw(); setStatus('请先选择类别或填写自定义类别', true); return; }
  const auto = idsFor(cls, 0);
  const box = {
    class_zh: cls,
    custom_class: isCustomClass(),
    bbox_px: [Math.round(x1 * 100) / 100, Math.round(y1 * 100) / 100,
              Math.round(x2 * 100) / 100, Math.round(y2 * 100) / 100],
    instance_id: auto.instance, identity_id: auto.identity,
    occlusion: $('occlusion').value, truncated: false, score: null, source: 'human',
  };
  state.boxes.push(box);
  state.selected = state.boxes.length - 1;
  syncFormFromBox(box);
  renderBoxList(); draw();
  setStatus('新增框，填写 instance/identity 后点"应用属性"或直接保存');
});
$('apply').onclick = () => {
  if (state.selected < 0 || !state.boxes[state.selected]) { setStatus('先选中一个框', true); return; }
  const f = currentForm();
  if (!f.class_zh) { setStatus('类别不能为空', true); return; }
  if (!f.instance_id || !f.identity_id) { setStatus('instance_id / identity_id 不能为空', true); return; }
  Object.assign(state.boxes[state.selected], f, {source: 'human'});
  renderBoxList(); draw(); setStatus('已应用属性');
};
$('delete').onclick = () => {
  if (state.selected < 0) return;
  state.boxes.splice(state.selected, 1);
  state.selected = Math.min(state.selected, state.boxes.length - 1);
  renderBoxList(); draw();
};
$('clear').onclick = () => {
  if (!confirm('清空当前图像全部标注框？')) return;
  state.boxes = []; state.selected = -1; renderBoxList(); draw();
};
async function save() {
  if (state.index < 0) return;
  const image = state.images[state.index];
  const form = currentForm();
  if (state.selected >= 0 && state.boxes[state.selected]) Object.assign(state.boxes[state.selected], form);
  const payload = {
    instances: state.boxes.map(b => ({
      class_zh: b.class_zh, custom_class: !!b.custom_class, bbox_px: b.bbox_px, instance_id: b.instance_id,
      identity_id: b.identity_id, occlusion: b.occlusion,
      truncated: !!b.truncated, score: b.score, source: b.source || 'human',
    })),
    conditions: { lighting: $('lighting').value, occlusion: $('imgocclusion').value, distance: $('distance').value },
    notes: $('notes').value,
    verified: $('verified').checked,
    annotator: $('annotator').value || 'human',
  };
  setStatus('保存中…');
  try {
    const saved = await api('/api/label/' + encodeURIComponent(image.image_id), {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload),
    });
    image.labeled = true;
    setStatus('已保存 label_version=' + saved.label_version + '（' + saved.instances.length + ' 个实例）');
    await refreshCounts();
    renderList();
  } catch (err) { setStatus('保存失败: ' + err.message, true); }
}
async function refreshCounts() {
  try {
    const data = await api('/api/images');
    state.counts = data.counts;
    const byId = new Map(state.images.map(i => [i.image_id, i]));
    data.images.forEach(i => { const old = byId.get(i.image_id); if (old) old.labeled = i.labeled; });
    $('counts').textContent = '共 ' + state.counts.total + ' 张 · 已标注 ' + state.counts.labeled + ' · 待标注 ' + state.counts.pending;
  } catch (err) {}
}
async function boot() {
  try {
    const [classes, images, instances] = await Promise.all([
      api('/api/classes'), api('/api/images'), api('/api/instances'),
    ]);
    state.classes = classes.classes;
    state.images = images.images;
    state.counts = images.counts;
    $('class').innerHTML = state.classes.map(c => '<option value="' + c.zh + '">' + c.zh + ' (' + c.en + ')</option>').join('')
      + '<option value="__custom__">＋ 自定义类别…</option>';
    const pick = $('instancePick');
    state.instances = instances.instances || [];
    pick.innerHTML = '<option value="">— 新建实例 —</option>' + state.instances.map(x =>
      '<option value="' + x.instance_id + '">' + (x.class_zh || '?') + ' · ' + x.instance_id +
      ' · ' + (x.identity_id || '') + '（已用 ' + x.uses + ' 次）</option>').join('');
    renderList();
    const pending = state.images.findIndex(i => !i.labeled);
    await loadIndex(pending >= 0 ? pending : 0);
  } catch (err) { setStatus('初始化失败: ' + err.message, true); }
}
$('save').onclick = save;
$('prev').onclick = () => loadIndex(state.index - 1);
$('next').onclick = () => loadIndex(state.index + 1);
$('class').onchange = () => {
  const custom = isCustomClass();
  $('customClass').hidden = !custom;
  if (custom) { $('customClass').focus(); return; }
  if (state.selected >= 0 && state.boxes[state.selected] && !$('instance').value) {
    const auto = idsFor(classValue(), 0);
    $('instance').value = auto.instance; $('identity').value = auto.identity;
  }
};
$('instancePick').onchange = () => {
  const iid = $('instancePick').value;
  if (!iid) return;
  const found = state.instances.find(x => x.instance_id === iid);
  if (!found) return;
  if (state.classes.some(c => c.zh === found.class_zh)) {
    $('class').value = found.class_zh;
    $('customClass').hidden = true;
    $('customClass').value = '';
  } else {
    $('class').value = '__custom__';
    $('customClass').hidden = false;
    $('customClass').value = found.class_zh || '';
  }
  $('instance').value = found.instance_id;
  $('identity').value = found.identity_id || ('identity_' + found.instance_id);
  setStatus('已选已有实例：' + found.instance_id + '（跨帧复用）');
};
document.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') { e.preventDefault(); save(); }
});
window.addEventListener('resize', () => { if (state.img) draw(); });
boot();
</script>
</body>
</html>
"""


def build_arg_parser() -> argparse.ArgumentParser:
    repo_root = Path(__file__).resolve().parent.parent
    dataset_dir = repo_root / "datasets" / "real_esp32_m1"
    parser = argparse.ArgumentParser(description="Findy 本地标注工具（127.0.0.1，不上传外部）")
    parser.add_argument("--manifest", type=Path, default=dataset_dir / "manifest.jsonl")
    parser.add_argument("--raw", type=Path, default=repo_root / "data" / "datasets" / "real_esp32_m1" / "raw")
    parser.add_argument("--labels", type=Path, default=dataset_dir / "labels")
    parser.add_argument("--catalog", type=Path, default=repo_root / "config" / "objects.yaml")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8777)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        app = create_app(args.manifest, args.raw, args.labels, args.catalog)
    except dm.DatasetError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    try:
        import uvicorn
    except ImportError:
        print("ERROR: 需要 uvicorn 才能启动标注服务（pip install uvicorn）", file=sys.stderr)
        return 2
    print(f"[label-tool] http://{args.host}:{args.port}  (Ctrl+C 停止；只读本地图像，不上传外部服务)")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
