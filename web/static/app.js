const PAGE = document.body.dataset.page || "observe";

const state = {
  status: null,
  currentCapture: null,
  autoRunning: false,
  warmupDone: false,
  busy: false,
  highlightedDetectionId: null,
  summaryPinned: false,
  summaryTimer: null,
  objects: [],
  objectsSignature: null,
  itemsHoverCapable: true,
  itemsMode: "orb",
  timelineSignature: null,
  timelineEntered: false,
  itemsSwitching: false,
  itemsSwitchTimer: 0,
  itemsEnteringTimer: 0,
  gridEntrancePending: false,
  gridAnimationTimer: 0,
  itemsOrb: null,
  searchBase: [],
  searchItems: [],
  searchCategory: "all",
  searchRange: "all",
  searchQuery: "",
  itemDetailTrackId: null,
  itemDetailReturnFocus: null,
  pendingLinks: [],
};

const $ = (id) => document.getElementById(id);

function escapeHtml(text) {
  return String(text ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function stripPeriods(text) {
  return String(text ?? "").replaceAll("\u3002", "");
}

function setText(id, text) {
  const el = $(id);
  if (el) el.textContent = stripPeriods(text);
}

function setPill(id, text, cls) {
  const el = $(id);
  if (!el) return;
  el.textContent = text;
  el.className = "pill " + (cls || "");
}

function toast(message, ok = false) {
  const el = $("toast");
  if (!el) return;
  el.textContent = stripPeriods(message);
  el.classList.toggle("ok", ok);
  el.classList.remove("hidden");
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.add("hidden"), 5200);
}

async function api(path, options = {}) {
  const resp = await fetch(path, options);
  let data = null;
  try {
    data = await resp.json();
  } catch (e) {
    data = { ok: false, error: `HTTP ${resp.status}` };
  }
  if (!resp.ok && data && data.ok === undefined) data.ok = false;
  return data;
}

function sourceLabel(kind) {
  return {
    esp32: "真机",
    replay: "回放",
    upload: "上传",
    android: "手机",
    webcam: "摄像头",
    unknown: "未知",
  }[kind] || "未知";
}

function sourceBadge(kind) {
  const key = ["esp32", "replay", "upload", "android", "webcam"].includes(kind) ? kind : "unknown";
  return `<span class="source-badge src-${key}">${sourceLabel(key)}</span>`;
}

function sourceName(kind) {
  return {
    esp32: "ESP32 真机",
    replay: "图片回放",
    upload: "上传图片",
    android: "Android 手机",
    webcam: "本机摄像头",
    unknown: "未知来源",
  }[kind] || "未知来源";
}

// ---------------- 数据来源横幅（防止把回放/模拟当真实设备） ----------------
function ensureProvenanceBanner() {
  let el = document.getElementById("provenance-banner");
  if (el) return el;
  el = document.createElement("div");
  el.id = "provenance-banner";
  el.className = "provenance-banner";
  el.setAttribute("role", "status");
  el.setAttribute("aria-live", "polite");
  const main = document.querySelector("main");
  if (main) main.prepend(el);
  else document.body.prepend(el);
  return el;
}

function renderProvenanceBanner(src, statusOk) {
  const el = ensureProvenanceBanner();
  if (!statusOk) {
    el.hidden = false;
    el.className = "provenance-banner is-bad";
    el.innerHTML = "<strong>本地服务不可用</strong>：页面数据可能过期，抓拍与查询暂不可用";
    return;
  }
  const type = src?.type || "unknown";
  const remaining = src?.replay_remaining;
  if (type === "esp32") {
    // 真实设备不额外显示绿色横幅；采集来源仍由页面徽标标注
    el.hidden = true;
    el.innerHTML = "";
    return;
  }
  el.hidden = false;
  if (type === "replay") {
    el.className = "provenance-banner is-simulated";
    el.innerHTML =
      `<strong>图片回放演示（DEMO_SIMULATED）</strong> · 当前数据来自回放帧，不是真实设备画面` +
      (remaining != null ? ` · 剩余 ${remaining} 张` : "") +
      '；真机验收请到 <a href="/workbench">端到端验收工作台</a>';
  } else if (type === "upload") {
    el.className = "provenance-banner is-other";
    el.innerHTML = "<strong>用户上传图片</strong> · 非实时采集画面";
  } else {
    el.className = "provenance-banner is-other";
    el.innerHTML = "<strong>未知采集来源</strong> · 请检查采集配置";
  }
}

function splitLocalTime(value) {
  const parts = captureDateParts(value);
  if (!parts) return null;
  return parts;
}

function localDateLabel(value) {
  const parts = splitLocalTime(value);
  if (!parts) return "时间未知";
  return `${parts.month}月${parts.day}日 ${pad2(parts.hour)}:${pad2(parts.minute)}`;
}

function localShortDate(value) {
  const parts = splitLocalTime(value);
  if (!parts) return "时间未知";
  return `${parts.month}月${parts.day}日`;
}

function isoUtcLocalLabel(value) {
  const date = new Date(String(value || ""));
  if (Number.isNaN(date.getTime())) return "时间未知";
  return `${date.getMonth() + 1}月${date.getDate()}日 ${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
}

function categoryFor(item) {
  if (!item) return "其他";
  if (item.class_zh) return item.class_zh;
  const known = state.status?.classes?.map((c) => c.zh).filter(Boolean) || [];
  return known.find((name) => String(item.label || "").includes(name)) || "其他";
}

function objectSearchHref(label) {
  return `/items?q=${encodeURIComponent(`${label}在哪？`)}`;
}

function objectImage(object) {
  return object?.evidence_crop_url || object?.crop_url || "";
}

function linkStatusLabel(status) {
  return {
    ambiguous: "关联待确认",
    new: "新轨迹",
    matched: "已关联",
  }[status] || "已关联";
}

function captureTime(cap) {
  if (!cap) return "—";
  if (!cap.time_synced) return "时间未同步";
  return cap.captured_at_local || cap.captured_at_utc || "时间未知";
}

function observeTimeLabel(cap) {
  if (!cap) return "正在读取…";
  if (!cap.time_synced) return "时间未同步";
  const parts = splitLocalTime(cap.captured_at_local || cap.captured_at_utc);
  if (!parts) return "时间未知";
  const now = new Date();
  const sameDay =
    now.getFullYear() === parts.year &&
    now.getMonth() + 1 === parts.month &&
    now.getDate() === parts.day;
  const clock = `${pad2(parts.hour)}:${pad2(parts.minute)}:${pad2(parts.second)}`;
  return sameDay ? `今天 ${clock}` : `${parts.month}月${parts.day}日 ${clock}`;
}

function renderObserveFeature(cap, detections) {
  const list = $("observe-detected-list");
  const count = $("observe-detected-count");
  const time = $("observe-time");
  const zone = $("observe-zone");
  const id = $("observe-capture-id");
  const source = $("observe-feature-source");

  if (!cap) {
    if (list) list.innerHTML = '<span class="muted small">还没有检测结果</span>';
    if (count) count.textContent = "—";
    if (time) time.textContent = "还没有抓拍记录";
    if (zone) zone.textContent = "点击“立即抓拍”开始记录";
    if (id) id.textContent = "—";
    if (source) {
      source.className = "source-badge src-unknown";
      source.textContent = "未知来源";
    }
    return;
  }

  if (time) time.textContent = observeTimeLabel(cap);
  if (zone) {
    const zones = [...new Set((detections || []).map((d) => d.region).filter(Boolean))];
    zone.textContent = zones.length ? `${zones.slice(0, 2).join(" / ")} · 最近一次观察` : "最近一次观察";
  }
  if (id) id.textContent = `#${cap.id}`;
  if (count) count.textContent = `${(detections || []).length} 个`;
  if (source) {
    const kind = ["esp32", "replay", "upload", "android", "webcam"].includes(cap.source_kind)
      ? cap.source_kind
      : "unknown";
    source.className = `source-badge src-${kind}`;
    source.textContent = sourceName(kind);
  }
  if (!list) return;
  if (!detections?.length) {
    list.innerHTML = '<span class="muted small">这一帧没有识别到词表内物品</span>';
    return;
  }
  list.innerHTML = detections
    .slice(0, 4)
    .map((detection) => {
      const label = escapeHtml(detection.class_zh || "物品");
      const thumb = detection.crop_url
        ? `<img src="${escapeHtml(detection.crop_url)}" alt="" loading="lazy" decoding="async" />`
        : '<span class="is-empty">无图</span>';
      return `<span class="observe-object">
        ${thumb}
        <span class="observe-object-copy">
          <strong>${label}</strong>
          <span>${escapeHtml(detection.region || "未分区")} · ${Math.round(Number(detection.confidence || 0) * 100)}%</span>
        </span>
      </span>`;
    })
    .join("");
}

function initNav() {
  document.querySelectorAll(".app-nav a[data-nav]").forEach((link) => {
    const active = link.dataset.nav === PAGE;
    link.classList.toggle("is-active", active);
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
}

// ---------------- 全局状态 ----------------
async function loadStatus() {
  try {
    const data = await api("/api/status");
    if (!data.ok) throw new Error(data.error || "状态读取失败");
    state.status = data;
    state.warmupDone = !!data.warmup_done;
    state.autoRunning = !!(data.service && data.service.running);

    const stats = data.pipeline?.stats || {};
    setPill("pill-db", `数据库 · ${stats.captures ?? 0} 帧 / ${stats.active_tracks ?? 0} 物品`, "ok");

    const det = data.pipeline?.detector || {};
    const emb = data.pipeline?.embedder || {};
    if (det.loaded && emb.loaded) {
      setPill("pill-model", "模型 · OWLv2 + DINOv2 就绪", "ok");
    } else if (data.warmup_done) {
      setPill("pill-model", "模型 · 加载失败", "bad");
    } else {
      setPill("pill-model", "模型 · 加载中…", "warn");
    }

    const src = data.source || {};
    if (src.type === "esp32") {
      setPill("pill-source", "采集源 · ESP32 真机", "");
      const el = $("pill-source");
      if (el) el.title = "真实设备采集";
    } else if (src.type === "replay") {
      setPill("pill-source", `采集源 · 图片回放（剩 ${src.replay_remaining ?? "?"} 张）`, "");
    } else {
      setPill("pill-source", `采集源 · ${src.type || "未知"}`, "");
    }
    renderProvenanceBanner(src, true);
    setText("source-pill", src.type === "esp32" ? "ESP32 真机" : sourceName(src.type));

    setPill("pill-auto", `自动采集 · ${state.autoRunning ? "运行中" : "停止"}`, state.autoRunning ? "ok" : "");

    const btn = $("capture-btn");
    if (btn) {
      if (!state.warmupDone) {
        btn.disabled = true;
        btn.textContent = "模型加载中…";
      } else if (!state.busy) {
        btn.disabled = false;
        btn.textContent = "立即抓拍";
      }
    }

    const autoBtn = $("auto-btn");
    if (autoBtn) autoBtn.textContent = state.autoRunning ? "停止自动采集" : "开始自动采集";

    if (data.pipeline?.model_errors?.length) {
      setText("capture-status", "模型错误：" + data.pipeline.model_errors.join(" | "));
    }
  } catch (err) {
    setPill("pill-db", "服务不可用", "bad");
    renderProvenanceBanner(null, false);
  }
}

// ---------------- 最近观察 ----------------
function clearOverlay() {
  const overlay = $("overlay");
  if (overlay) overlay.innerHTML = "";
}

function drawDetections(detections, highlightId = null) {
  const overlay = $("overlay");
  if (!overlay) return;
  overlay.innerHTML = "";
  (detections || []).forEach((d) => {
    const b = d.bbox_norm || [0, 0, 1, 1];
    const box = document.createElement("div");
    box.className = "bbox" + (d.link_status === "ambiguous" ? " ambiguous" : "");
    box.style.left = `${b[0] * 100}%`;
    box.style.top = `${b[1] * 100}%`;
    box.style.width = `${Math.max(1, (b[2] - b[0]) * 100)}%`;
    box.style.height = `${Math.max(1, (b[3] - b[1]) * 100)}%`;
    box.style.opacity = highlightId && d.detection_id !== highlightId ? "0.28" : "1";
    const tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = `${d.class_zh} ${Math.round((d.confidence || 0) * 100)}%`;
    box.appendChild(tag);
    overlay.appendChild(box);
  });
}

function renderDetectionList(detections, highlightId = null) {
  const list = $("detections-list");
  if (!list) return;
  list.innerHTML = "";
  if (!detections?.length) {
    list.innerHTML = '<p class="empty-note">这一帧没有识别到词表内物品</p>';
    return;
  }
  detections.forEach((d) => {
    const row = document.createElement("button");
    row.type = "button";
    row.className = "detection-row" + (highlightId === d.detection_id ? " is-selected" : "");
    row.innerHTML = `
      <span class="detection-row-main">
        <strong>${escapeHtml(d.class_zh || "物品")}</strong>
        <span class="confidence">${Math.round((d.confidence || 0) * 100)}%</span>
      </span>
      <span class="detection-row-sub">${escapeHtml(d.region || "未分区")} · ${escapeHtml(linkStatusLabel(d.link_status))}${
        d.link_score != null ? ` · 关联分 ${Number(d.link_score).toFixed(2)}` : ""
      }</span>`;
    row.onclick = () => {
      state.highlightedDetectionId = state.highlightedDetectionId === d.detection_id ? null : d.detection_id;
      renderDetectionList(detections, state.highlightedDetectionId);
      drawDetections(detections, state.highlightedDetectionId);
    };
    list.appendChild(row);
  });
}

const QUALITY_FLAG_LABEL = {
  overexposed: "过曝",
  underexposed: "欠曝",
  too_dark: "偏暗",
  too_bright: "过亮",
  blurry: "模糊",
  low_resolution: "分辨率不足",
  covered_or_black_frame: "遮挡/黑帧",
};

function qualityFlagLabels(quality) {
  return ((quality && quality.flags) || []).map((flag) => QUALITY_FLAG_LABEL[flag] || flag);
}

function summarizeCapture(cap, detections) {
  const labels = [...new Set((detections || []).map((d) => d.class_zh).filter(Boolean))];
  const flags = qualityFlagLabels(cap && cap.quality);
  if (cap && cap.status === "low_quality") {
    return "图像质量不可用，已跳过检测（画面可能被遮挡或过暗）；这不代表没有物品";
  }
  if (!labels.length) {
    return flags.length
      ? `这一帧没有识别到词表内物品（图像质量提示：${flags.join("、")}）`
      : "这一帧没有识别到词表内物品";
  }
  const base = `识别到 ${labels.length} 类物品：${labels.slice(0, 6).join("、")}${labels.length > 6 ? " 等" : ""}`;
  return flags.length ? `${base}（图像质量提示：${flags.join("、")}）` : base;
}

function setSummaryOpen(open) {
  const panel = $("summary-panel");
  const trigger = $("summary-trigger");
  const pin = $("summary-pin");
  if (!panel || !trigger) return;
  panel.classList.toggle("is-open", open);
  panel.setAttribute("aria-hidden", open ? "false" : "true");
  trigger.setAttribute("aria-expanded", open ? "true" : "false");
  trigger.setAttribute("aria-label", open ? "收起识别摘要" : "展开识别摘要");
  trigger.classList.toggle("is-pinned", state.summaryPinned && open);
  if (pin) pin.setAttribute("aria-pressed", state.summaryPinned ? "true" : "false");
}

function openSummary(pin = false) {
  clearTimeout(state.summaryTimer);
  state.summaryTimer = null;
  if (pin) state.summaryPinned = true;
  setSummaryOpen(true);
}

function closeSummary() {
  clearTimeout(state.summaryTimer);
  state.summaryTimer = null;
  state.summaryPinned = false;
  setSummaryOpen(false);
}

function scheduleSummaryClose() {
  if (state.summaryPinned) return;
  clearTimeout(state.summaryTimer);
  state.summaryTimer = setTimeout(() => {
    state.summaryTimer = null;
    setSummaryOpen(false);
  }, 520);
}

function bindSummaryOverlay() {
  const hotzone = $("summary-hotzone");
  const trigger = $("summary-trigger");
  const panel = $("summary-panel");
  const pin = $("summary-pin");
  if (!trigger || !panel) return;
  const hoverCapable = window.matchMedia("(hover: hover) and (pointer: fine)").matches;

  const enter = () => {
    if (!hoverCapable) return;
    clearTimeout(state.summaryTimer);
    state.summaryTimer = null;
    setSummaryOpen(true);
  };
  const leave = () => {
    if (!hoverCapable) return;
    scheduleSummaryClose();
  };

  [hotzone, trigger, panel].forEach((el) => {
    if (!el) return;
    el.addEventListener("mouseenter", enter);
    el.addEventListener("mouseleave", leave);
  });

  trigger.addEventListener("click", (event) => {
    event.stopPropagation();
    const open = panel.classList.contains("is-open");
    if (!open) openSummary(true);
    else if (!state.summaryPinned) openSummary(true);
    else closeSummary();
  });

  if (pin) {
    pin.addEventListener("click", (event) => {
      event.stopPropagation();
      state.summaryPinned = !state.summaryPinned;
      setSummaryOpen(true);
    });
  }

  document.addEventListener("pointerdown", (event) => {
    if (!panel.classList.contains("is-open")) return;
    const target = event.target;
    if (!(target instanceof Element)) return;
    if (target.closest("#summary-panel, #summary-trigger, #summary-hotzone")) return;
    closeSummary();
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && panel.classList.contains("is-open")) closeSummary();
  });

  trigger.addEventListener("focus", () => {
    if (hoverCapable) openSummary(false);
  });
}

function setStageCount(count) {
  setText("stage-detections", `${count} 检测`);
}

function showEmptyCapture() {
  state.currentCapture = null;
  state.highlightedDetectionId = null;
  const placeholder = $("viewport-placeholder");
  if (placeholder) placeholder.classList.remove("hidden");
  const viewport = $("viewport");
  if (viewport) viewport.style.aspectRatio = "4 / 3";
  const img = $("capture-img");
  if (img) {
    img.hidden = true;
    img.removeAttribute("src");
  }
  clearOverlay();
  setText("capture-time", "—");
  const qualityBadge = $("capture-quality");
  if (qualityBadge) {
    qualityBadge.hidden = true;
    qualityBadge.textContent = "";
    qualityBadge.classList.remove("is-bad", "is-warn");
  }
  setStageCount(0);
  setText("capture-summary", "还没有抓拍记录");
  const source = $("capture-source");
  if (source) {
    source.className = "source-badge src-unknown";
    source.textContent = "未知来源";
  }
  const list = $("detections-list");
  if (list) list.innerHTML = '<p class="empty-note">还没有检测结果</p>';
  renderObserveFeature(null, []);
  closeSummary();
}

async function showCapture(captureId) {
  const detail = await api(`/api/captures/${captureId}`);
  if (!detail.ok) {
    toast(detail.error || "读取抓拍详情失败");
    return false;
  }
  state.currentCapture = detail;
  const cap = detail.capture;
  const detections = detail.detections || [];
  state.highlightedDetectionId = null;

  const placeholder = $("viewport-placeholder");
  if (placeholder) placeholder.classList.add("hidden");
  const viewport = $("viewport");
  if (viewport) {
    const ratioWidth = Number(cap.width);
    const ratioHeight = Number(cap.height);
    viewport.style.aspectRatio =
      ratioWidth > 0 && ratioHeight > 0 ? `${ratioWidth} / ${ratioHeight}` : "4 / 3";
  }
  const img = $("capture-img");
  if (img) {
    const base = cap.image_url || `/api/captures/${cap.id}/image`;
    img.src = `${base}${base.includes("?") ? "&" : "?"}t=${Date.now()}`;
    img.alt = `抓拍 #${cap.id}`;
    img.hidden = false;
  }

  setText("capture-time", captureTime(cap));
  const qualityBadge = $("capture-quality");
  if (qualityBadge) {
    const flags = qualityFlagLabels(cap.quality);
    const skipped = cap.status === "low_quality";
    if (skipped || flags.length) {
      qualityBadge.hidden = false;
      qualityBadge.textContent = skipped
        ? "质量不可用 · 已跳过检测"
        : `质量提示：${flags.join("、")}`;
      qualityBadge.classList.toggle("is-bad", skipped);
      qualityBadge.classList.toggle("is-warn", !skipped);
    } else {
      qualityBadge.hidden = true;
      qualityBadge.textContent = "";
      qualityBadge.classList.remove("is-bad", "is-warn");
    }
  }
  setStageCount(detections.length);
  setText("capture-summary", summarizeCapture(cap, detections));

  const source = $("capture-source");
  if (source) {
    const key = ["esp32", "replay", "upload", "android", "webcam"].includes(cap.source_kind)
      ? cap.source_kind
      : "unknown";
    source.className = `source-badge src-${key}`;
    source.textContent = sourceLabel(key);
  }

  renderDetectionList(detections);
  drawDetections(detections);
  renderObserveFeature(cap, detections);
  return true;
}

async function loadLatestCapture() {
  let data;
  try {
    data = await api("/api/captures?limit=1");
  } catch (error) {
    data = { ok: false, error: String(error) };
  }
  if (!data || !data.ok) {
    const message = "读取最近抓拍失败：本地服务不可用，页面数据可能过期";
    state.currentCapture = null;
    const placeholder = $("viewport-placeholder");
    if (placeholder) {
      placeholder.classList.remove("hidden");
      const p = placeholder.querySelector("p");
      if (p) p.textContent = message;
    }
    setText("capture-status", message);
    setText("capture-summary", message);
    return;
  }
  const captures = data.captures || [];
  if (!captures.length) {
    showEmptyCapture();
    return;
  }
  await showCapture(captures[0].id);
}

async function doCapture() {
  if (state.busy) return;
  state.busy = true;
  const btn = $("capture-btn");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "抓拍与云端识别中…";
  }
  setText("capture-status", "正在抓拍…");
  try {
    const data = await api("/api/capture", { method: "POST" });
    if (!data.ok) {
      const msg = data.error || "未知错误";
      setText("capture-status", `抓拍失败：${msg}`);
      toast(`抓拍失败：${msg}`);
      return;
    }
    setText("capture-status", `本次识别到 ${(data.detections || []).length} 个物品` +
        (data.warnings?.length ? ` · ${data.warnings.join("；")}` : "")
    );
    await Promise.all([showCapture(data.capture_id), loadStatus()]);
    await loadObserveItems();
    setText("capture-status", "本地识别完成，正在调用云端 VLM…");
    try {
      const cloud = await api(`/api/captures/${data.capture_id}/cloud-analyze`, { method: "POST" });
      renderCloudVlm(cloud);
      setText("capture-status", cloud.ok
        ? `本地 + 云端完成：本地 ${(data.detections || []).length} 个，云端 ${cloud.detections_count || 0} 个候选`
        : `本地完成；云端未完成：${cloud.error || "未知错误"}`);
    } catch (cloudErr) {
      renderCloudVlm({ ok: false, error: String(cloudErr) });
      setText("capture-status", `本地完成；云端请求失败：${cloudErr}`);
    }
    toast("抓拍完成，已写入本地记忆", true);
  } catch (err) {
    toast(`抓拍失败：${err}`);
  } finally {
    state.busy = false;
    if (btn) {
      btn.disabled = false;
      btn.textContent = "立即抓拍";
    }
  }
}

function renderCloudVlm(cloud) {
  const panel = $("cloud-vlm-panel");
  const body = $("cloud-vlm-body");
  if (!panel || !body) return;
  panel.hidden = false;
  const meta = $("cloud-vlm-meta");
  if (meta) {
    meta.textContent = cloud.ok
      ? `${cloud.provider || "VLM"} · ${cloud.model_id || ""} · ${Math.round(cloud.latency_ms || 0)}ms`
      : "云端识别未完成";
  }
  if (!cloud.ok) {
    body.innerHTML = `<p class="cloud-error">${escapeHtml(cloud.error || "云端识别失败")}</p>`;
    return;
  }
  const items = cloud.detections || [];
  if (!items.length) {
    body.innerHTML = '<p class="empty-note">云端返回空列表（可能未识别到物品）</p>';
    return;
  }
  body.innerHTML = items.map((d) => `
    <article class="cloud-item">
      <strong>${escapeHtml(d.category || "未命名")}</strong>
      ${d.description ? `<p>${escapeHtml(d.description)}</p>` : ""}
      ${d.attributes ? `<span class="cloud-attrs">${escapeHtml(Object.entries(d.attributes).map(([k, v]) => `${k}:${v}`).join(" · "))}</span>` : ""}
    </article>`).join("");
}

async function refreshRecordStatus() {
  try {
    const data = await api("/api/record/status");
    const s = data.status || {};
    state.recording = !!s.running;
    const btn = $("record-btn");
    if (btn) btn.textContent = s.running ? "停止连续拍图" : "开始连续拍图";
    setText("record-status", s.running
      ? `运行中 · ${s.frames || 0} 帧 · 每 ${Number(s.interval_seconds || 0).toFixed(1)}s · 失败 ${s.failures || 0}`
      : `未运行 · 已记录 ${s.frames || 0} 帧`);
    const img = $("record-img");
    if (img && data.latest?.file) {
      img.hidden = false;
      img.src = `/api/record/latest/image?t=${Date.now()}`;
    }
  } catch (err) {
    setText("record-status", `录制状态不可用：${err.message || err}`);
  }
}

async function toggleRecord() {
  const running = !!state.recording;
  const data = await api(running ? "/api/record/stop" : "/api/record/start", { method: "POST" });
  if (!data.ok) { toast(data.error || "录制操作失败"); return; }
  await refreshRecordStatus();
  toast(running ? "连续拍图已停止" : "连续拍图已启动（只记录，不跑模型）", true);
}

async function analyzeRecordLatest() {
  try {
    setText("capture-status", "正在识别最新录制帧…");
    const data = await api("/api/record/analyze-latest", { method: "POST" });
    if (!data.ok) throw new Error(data.error || "识别失败");
    setText("capture-status", `最新录制帧：${(data.detections || []).length} 个物品`);
    await Promise.all([showCapture(data.capture_id), loadStatus()]);
    await loadObserveItems();
  } catch (err) {
    setText("capture-status", `识别最新帧失败：${err.message || err}`);
  }
}

async function toggleAuto() {
  const path = state.autoRunning ? "/api/service/stop" : "/api/service/start";
  const data = await api(path, { method: "POST" });
  if (!data.ok) {
    toast(data.error || "操作失败");
    return;
  }
  await loadStatus();
  toast(state.autoRunning ? "自动采集已启动" : "自动采集已停止", true);
}

// ---------------- 找找物品 ----------------
function normalizeSearchItem(r, fallbackLabel = "") {
  const label = r.label || r.class_zh || fallbackLabel || "物品";
  return {
    label,
    category: categoryFor({ ...r, label }),
    zone: r.zone || "未分区",
    time_local: r.time_local || null,
    time_synced: r.time_synced !== false,
    time_ago: r.time_ago || "",
    source_kind: r.source_kind || "unknown",
    confidence: Number(r.confidence || 0),
    capture_id: r.capture_id || null,
    track_id: r.track_id || null,
    crop_url: r.crop_url || r.evidence_crop_url || "",
    link_status: r.link_status || "matched",
    link_score: r.link_score,
    sightings: r.sightings,
    uncertainty: r.uncertainty || "",
  };
}

function searchTimestamp(item) {
  if (!item.time_local) return Number.NEGATIVE_INFINITY;
  const parts = splitLocalTime(item.time_local);
  if (!parts) return Number.NEGATIVE_INFINITY;
  return new Date(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second).getTime();
}

function searchRangeMatches(item) {
  if (state.searchRange === "all") return true;
  if (!item.time_synced) return false;
  const timestamp = searchTimestamp(item);
  if (!Number.isFinite(timestamp)) return false;
  const days = state.searchRange === "7" ? 7 : 30;
  return Date.now() - timestamp <= days * 86400000;
}

function renderFilterCategories() {
  const box = $("filter-categories");
  if (!box) return;
  const source = state.searchQuery ? state.searchItems : state.searchBase;
  const counts = new Map();
  source.forEach((object) => {
    const category = object.category || categoryFor(object);
    counts.set(category, (counts.get(category) || 0) + 1);
  });
  const categories = [...counts.entries()].sort((a, b) => b[1] - a[1]);
  const allActive = state.searchCategory === "all" ? " is-active" : "";
  box.innerHTML = `
    <button class="filter-btn${allActive}" type="button" data-filter-category="all">
      <span>全部</span><span class="filter-count">${source.length}</span>
    </button>
    ${categories
      .map(
        ([category, count]) => `<button class="filter-btn${
          state.searchCategory === category ? " is-active" : ""
        }" type="button" data-filter-category="${escapeHtml(category)}">
          <span>${escapeHtml(category)}</span><span class="filter-count">${count}</span>
        </button>`
      )
      .join("")}`;
}

function updateFilterButtonState() {
  document.querySelectorAll("[data-filter-category]").forEach((button) => {
    button.classList.toggle("is-active", button.dataset.filterCategory === state.searchCategory);
  });
  document.querySelectorAll("[data-filter-range]").forEach((button) => {
    button.classList.toggle("is-active", button.dataset.filterRange === state.searchRange);
  });
}

function resultLink(item, label = "查看详情") {
  if (!item.capture_id) {
    return `<span class="result-link" aria-disabled="true">${label}</span>`;
  }
  return `<a class="result-link" href="/observe?capture=${encodeURIComponent(item.capture_id)}">${label} <span aria-hidden="true">›</span></a>`;
}

function buildSearchCard(item) {
  const label = escapeHtml(item.label);
  const category = escapeHtml(item.category || "物品");
  const image = item.crop_url
    ? `<img src="${escapeHtml(item.crop_url)}" alt="${label}" loading="lazy" decoding="async" data-fallback-class="thumb-empty" data-fallback-text="无图" />`
    : '<span class="thumb-empty">无图</span>';
  const timeLabel = item.time_synced === false ? "时间未同步" : localDateLabel(item.time_local);
  const relation =
    item.link_status === "ambiguous"
      ? "关联待确认"
      : item.link_status === "new"
        ? "新轨迹"
        : "已关联到我的物品";
  const evidence =
    item.sightings != null
      ? `识别到${category}，${relation} · 共 ${item.sightings} 次观测`
      : `识别到${category}，${relation}`;
  const media = item.capture_id
    ? `<a class="thumb" href="/observe?capture=${encodeURIComponent(item.capture_id)}" aria-label="查看${label}的观察详情">${image}</a>`
    : `<span class="thumb">${image}</span>`;
  return `<article class="result" data-category="${category}">
    ${media}
    <div class="result-copy">
      <div class="result-top">
        <span class="result-label">${category}</span>
        ${sourceBadge(item.source_kind)}
      </div>
      <h3>${timeLabel}</h3>
      <span class="result-meta-row">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M12 21s6-5.3 6-10a6 6 0 1 0-12 0c0 4.7 6 10 6 10Z"/><circle cx="12" cy="11" r="2"/></svg>
        ${escapeHtml(item.zone)}
      </span>
      <span class="result-evidence">${escapeHtml(evidence)}</span>
    </div>
    ${resultLink(item)}
  </article>`;
}

function renderSearchItems() {
  const results = $("results");
  if (!results) return;
  const browsing = Boolean(state.searchQuery);
  const filtered = state.searchCategory !== "all" || state.searchRange !== "all";
  if (!browsing && !filtered) {
    updateFilterButtonState();
    const label = $("result-count");
    if (label) label.textContent = "输入问题开始查找";
    results.innerHTML = `
      <div class="search-guidance">
        <p>输入问题开始查找，例如「我的钥匙在哪？」</p>
        <p class="muted">想浏览全部物品，请去 <a href="/items">我的物品</a>；只有输入问题或选择分类/时间筛选时，这里才显示匹配结果</p>
      </div>`;
    return;
  }
  const visible = state.searchItems.filter(
    (item) =>
      (state.searchCategory === "all" || item.category === state.searchCategory) &&
      searchRangeMatches(item)
  );
  updateFilterButtonState();
  const label = $("result-count");
  if (label) {
    label.textContent = state.searchQuery
      ? `找到 ${visible.length} 条相关结果`
      : `筛选出 ${visible.length} 件物品`;
  }
  if (!visible.length) {
    results.innerHTML =
      '<p class="search-empty">没有符合条件的记录</p>';
    return;
  }
  results.innerHTML = visible.map(buildSearchCard).join("");
}

async function loadSearchBase() {
  const results = $("results");
  if (results) results.innerHTML = '<p class="empty-note">正在读取本地物品库…</p>';
  try {
    const data = await api("/api/objects");
    if (!data.ok) throw new Error(data.error || "读取失败");
    state.searchBase = data.objects || [];
    state.searchItems = state.searchBase.map((object) => normalizeSearchItem(object));
    state.searchQuery = "";
    state.searchCategory = "all";
    state.searchRange = "all";
    const answer = $("answer");
    if (answer) {
      answer.classList.add("hidden");
      answer.textContent = "";
    }
    setText("query-intent", "");
    renderFilterCategories();
    renderSearchItems();
  } catch (error) {
    if (results) {
      results.innerHTML = '<p class="search-empty">读取本地物品库失败，请确认本地服务正常</p>';
    }
  }
}

async function runQuery(text) {
  const input = $("query-input");
  const q = ((text ?? input?.value) || "").trim();
  if (!q) return;
  if (input) input.value = q;
  const answer = $("answer");
  const results = $("results");
  if (answer) {
    answer.classList.remove("hidden", "notfound", "help");
    answer.textContent = "正在检索本地记忆…";
  }
  if (results) results.innerHTML = '<p class="empty-note">正在检索本地记忆…</p>';
  try {
    const data = await api("/api/query", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: q }),
    });
    if (!data.ok) throw new Error(data.error || data.detail || "查询失败");
    renderAnswer(data);
  } catch (err) {
    if (answer) answer.textContent = `查询失败：${err}`;
    if (results) results.innerHTML = '<p class="search-empty">查询失败，请确认本地服务正常</p>';
  }
}

function renderAnswer(data) {
  const answer = $("answer");
  if (!answer) return;
  answer.classList.remove("hidden", "notfound", "help");
  if (data.status === "not_found" || data.status === "empty") answer.classList.add("notfound");
  if (data.status === "help") answer.classList.add("help");
  answer.textContent = stripPeriods(data.answer || "（没有回答）");
  setText("query-intent", data.intent_zh ? `意图：${data.intent_zh}` : "");

  const oldNotes = document.getElementById("answer-notes");
  if (oldNotes) oldNotes.remove();
  if (data.notes?.length) {
    const nb = document.createElement("div");
    nb.id = "answer-notes";
    nb.className = "notes";
    data.notes.forEach((n) => {
      const p = document.createElement("div");
      p.className = "note";
      p.textContent = "⚠ " + stripPeriods(n);
      nb.appendChild(p);
    });
    answer.after(nb);
  }

  const items = [];
  (data.results || []).forEach((r) => {
    if (r.events) {
      r.events.forEach((event) => items.push(normalizeSearchItem(event, r.label || r.class_zh)));
      return;
    }
    if (r.items) {
      r.items.forEach((item) => items.push(normalizeSearchItem(item, r.label || r.class_zh)));
      return;
    }
    items.push(normalizeSearchItem(r));
  });
  state.searchItems = items;
  state.searchQuery = data.query || "";
  state.searchCategory = "all";
  state.searchRange = "all";
  renderFilterCategories();
  renderSearchItems();
}

// ---------------- 我的物品 ----------------
const ITEMS_AUTO_SPEED = 4.2;
const ITEMS_DRAG_SPEED = 0.28;
const ITEMS_PITCH_LIMIT = 74;
const ITEMS_GOLDEN_ANGLE = 2.399963229728653;

function objectLabel(o) {
  return o.label || o.class_zh || "物品";
}

function objectWhen(o) {
  if (o.time_synced === false) return "时间未同步";
  return o.time_ago || o.time_local || "—";
}

function clampNumber(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function orbCopiesFor(n) {
  if (n <= 1) return 24;
  if (n === 2) return 12;
  if (n <= 5) return 6;
  if (n <= 8) return 5;
  if (n <= 12) return 4;
  if (n <= 20) return 3;
  if (n <= 30) return 2;
  return 1;
}

function orbPointFor(index, tileCount) {
  const y = 1 - (2 * (index + 0.5)) / tileCount;
  const ring = Math.sqrt(Math.max(0, 1 - y * y));
  const theta = index * ITEMS_GOLDEN_ANGLE;
  return {
    x: Math.cos(theta) * ring,
    y,
    z: Math.sin(theta) * ring,
  };
}

function createItemsOrb(stage) {
  const sphere = $("orb-sphere");
  const selection = $("orb-selection");
  const reducedQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
  const orb = {
    yaw: -16,
    pitch: -7,
    velYaw: 0,
    velPitch: 0,
    active: false,
    pageVisible: !document.hidden,
    hovering: null,
    selected: null,
    pressing: false,
    dragging: false,
    pointerId: null,
    pendingTile: null,
    startX: 0,
    startY: 0,
    lastX: 0,
    lastY: 0,
    lastAt: 0,
    suppressHoverUntil: 0,
    frameId: 0,
    lastFrameAt: 0,
  };
  let reducedMotion = reducedQuery.matches;
  let orbRadius = 0;

  function measureRadius() {
    if (!stage.clientWidth) return;
    const raw = getComputedStyle(stage).getPropertyValue("--orb-radius-ratio").trim();
    const ratio = Number.parseFloat(raw);
    orbRadius = stage.clientWidth * (Number.isFinite(ratio) && ratio > 0 ? ratio : 0.38);
  }

  function applyProjection() {
    if (!sphere) return;
    orb.yaw = ((orb.yaw % 360) + 360) % 360;
    if (!orbRadius) {
      measureRadius();
      if (!orbRadius) return;
    }
    const yaw = (orb.yaw * Math.PI) / 180;
    const pitch = (orb.pitch * Math.PI) / 180;
    const cosY = Math.cos(yaw);
    const sinY = Math.sin(yaw);
    const cosP = Math.cos(pitch);
    const sinP = Math.sin(pitch);
    for (const tile of sphere.children) {
      const point = tile._orbPoint;
      if (!point) continue;
      const x1 = point.x * cosY + point.z * sinY;
      const z1 = -point.x * sinY + point.z * cosY;
      const y2 = point.y * cosP - z1 * sinP;
      const z2 = point.y * sinP + z1 * cosP;
      const perspective = 1 + z2 * 0.06;
      const x = x1 * orbRadius * perspective;
      const y = -y2 * orbRadius * perspective;
      const scale = 0.78 + ((z2 + 1) / 2) * 0.3;
      const opacity = z2 >= 0 ? 1 : 0;
      const lifted = z2 > 0.02 && (tile === orb.hovering || tile === orb.selected);
      tile.style.transform = `translate3d(${x.toFixed(2)}px, ${y.toFixed(2)}px, 0) scale(${scale.toFixed(3)})`;
      tile.style.opacity = opacity.toFixed(3);
      tile.style.zIndex = lifted ? "260" : String(Math.round(100 + z2 * 100));
      tile.style.pointerEvents = z2 > 0.02 ? "auto" : "none";
      const isBack = z2 < 0;
      if (tile._isBack !== isBack) {
        tile.classList.toggle("is-back", isBack);
        tile._isBack = isBack;
      }
    }
    stage.dataset.yaw = orb.yaw.toFixed(3);
    stage.dataset.pitch = orb.pitch.toFixed(3);
  }

  function stopLoop() {
    if (orb.frameId) cancelAnimationFrame(orb.frameId);
    orb.frameId = 0;
  }

  function canIdle() {
    return (
      orb.active &&
      orb.pageVisible &&
      !orb.pressing &&
      !orb.dragging &&
      !orb.hovering &&
      !orb.selected
    );
  }

  function startLoop(resetClock = true) {
    if (orb.frameId || !canIdle()) return;
    if (resetClock || !orb.lastFrameAt) orb.lastFrameAt = performance.now();
    orb.frameId = requestAnimationFrame(step);
  }

  function step(timestamp) {
    orb.frameId = 0;
    if (!canIdle()) return;
    const dt = Math.min(64, Math.max(0, timestamp - (orb.lastFrameAt || timestamp)));
    orb.lastFrameAt = timestamp;
    const spinning = Math.abs(orb.velYaw) > 0.4 || Math.abs(orb.velPitch) > 0.4;
    if (spinning) {
      orb.yaw += (orb.velYaw * dt) / 1000;
      orb.pitch = clampNumber(orb.pitch + (orb.velPitch * dt) / 1000, -ITEMS_PITCH_LIMIT, ITEMS_PITCH_LIMIT);
      const decay = Math.exp((-3.1 * dt) / 1000);
      orb.velYaw = Math.abs(orb.velYaw) < 0.6 ? 0 : orb.velYaw * decay;
      orb.velPitch = Math.abs(orb.velPitch) < 0.6 ? 0 : orb.velPitch * decay;
      if (Math.abs(orb.pitch) >= ITEMS_PITCH_LIMIT) orb.velPitch = 0;
    } else {
      orb.velYaw = 0;
      orb.velPitch = 0;
      if (!reducedMotion) orb.yaw += (ITEMS_AUTO_SPEED * dt) / 1000;
    }
    applyProjection();
    if (!reducedMotion) startLoop(false);
  }

  function clearHover() {
    if (orb.hovering) orb.hovering.classList.remove("is-hovered");
    orb.hovering = null;
  }

  function setHovered(tile) {
    if (orb.hovering === tile) return;
    clearHover();
    if (!tile) {
      applyProjection();
      if (!orb.selected) startLoop(true);
      return;
    }
    orb.hovering = tile;
    tile.classList.add("is-hovered");
    orb.velYaw = 0;
    orb.velPitch = 0;
    stopLoop();
    applyProjection();
  }

  function clearSelection() {
    if (orb.selected) orb.selected.classList.remove("is-selected");
    orb.selected = null;
    if (selection) selection.textContent = "";
    applyProjection();
    if (orb.active) startLoop(true);
  }

  function selectTile(tile) {
    if (!tile || !stage.contains(tile)) {
      clearSelection();
      return;
    }
    if (orb.selected === tile) {
      clearSelection();
      return;
    }
    clearHover();
    if (orb.selected) orb.selected.classList.remove("is-selected");
    orb.selected = tile;
    tile.classList.add("is-selected");
    orb.velYaw = 0;
    orb.velPitch = 0;
    stopLoop();
    updateSelectionText(tile);
    applyProjection();
  }

  function updateSelectionText(tile) {
    if (!selection || !tile) return;
    const object = state.objects[Number(tile.dataset.objectIndex)];
    if (!object) {
      selection.textContent = "";
      return;
    }
    const sightings = object.sightings ?? 0;
    selection.textContent =
      `${objectLabel(object)} · ${object.zone || "未分区"} · ` +
      `最后出现 ${objectWhen(object)} · ${sightings} 次观测`;
  }

  function finishPointer(event, cancelled) {
    if (!orb.pressing) return;
    if (event && event.pointerId !== orb.pointerId) return;
    const tile = orb.pendingTile;
    const wasDragging = orb.dragging;
    if (wasDragging) {
      orb.suppressHoverUntil = performance.now() + 260;
      if (performance.now() - orb.lastAt > 140) {
        orb.velYaw = 0;
        orb.velPitch = 0;
      }
    }
    orb.pressing = false;
    orb.dragging = false;
    orb.pointerId = null;
    orb.pendingTile = null;
    stage.classList.remove("is-pressing", "is-dragging");
    if (stage.hasPointerCapture?.(event?.pointerId)) {
      try {
        stage.releasePointerCapture(event.pointerId);
      } catch (error) {
        // 指针已释放时无需处理
      }
    }
    if (cancelled) {
      orb.velYaw = 0;
      orb.velPitch = 0;
      clearHover();
      if (orb.active) startLoop(true);
      return;
    }
    if (wasDragging) {
      if (reducedMotion) {
        orb.velYaw = 0;
        orb.velPitch = 0;
      }
      if (orb.active) startLoop(true);
      return;
    }
    selectTile(tile);
  }

  function onPointerDown(event) {
    if (event.pointerType === "mouse" && event.button !== 0) return;
    if (orb.pressing || orb.pointerId !== null) return;
    orb.pressing = true;
    orb.dragging = false;
    orb.pointerId = event.pointerId;
    orb.pendingTile = event.target.closest(".orb-tile");
    orb.startX = event.clientX;
    orb.startY = event.clientY;
    orb.lastX = event.clientX;
    orb.lastY = event.clientY;
    orb.lastAt = performance.now();
    orb.velYaw = 0;
    orb.velPitch = 0;
    clearHover();
    stopLoop();
    stage.classList.add("is-pressing");
    try {
      stage.setPointerCapture(event.pointerId);
    } catch (error) {
      // 触屏浏览器可能不支持捕获，指针事件仍可继续
    }
    event.preventDefault();
  }

  function onPointerMove(event) {
    if (!orb.pressing || event.pointerId !== orb.pointerId) return;
    if (event.pointerType === "mouse" && event.buttons === 0) {
      finishPointer(event, true);
      return;
    }
    const dx = event.clientX - orb.lastX;
    const dy = event.clientY - orb.lastY;
    const total = Math.hypot(event.clientX - orb.startX, event.clientY - orb.startY);
    if (!orb.dragging && total >= 4) {
      orb.dragging = true;
      stage.classList.add("is-dragging");
      clearHover();
      clearSelection();
      stopLoop();
    }
    if (!orb.dragging) {
      orb.lastX = event.clientX;
      orb.lastY = event.clientY;
      orb.lastAt = performance.now();
      return;
    }
    event.preventDefault();
    const now = performance.now();
    const dt = Math.max(8, now - orb.lastAt);
    orb.yaw += dx * ITEMS_DRAG_SPEED;
    orb.pitch = clampNumber(orb.pitch + dy * ITEMS_DRAG_SPEED, -ITEMS_PITCH_LIMIT, ITEMS_PITCH_LIMIT);
    orb.velYaw = clampNumber(
      orb.velYaw * 0.6 + ((dx * ITEMS_DRAG_SPEED) / dt) * 1000 * 0.4,
      -520,
      520
    );
    orb.velPitch = clampNumber(
      orb.velPitch * 0.6 + ((dy * ITEMS_DRAG_SPEED) / dt) * 1000 * 0.4,
      -520,
      520
    );
    if (Math.abs(orb.pitch) >= ITEMS_PITCH_LIMIT) orb.velPitch = 0;
    orb.lastX = event.clientX;
    orb.lastY = event.clientY;
    orb.lastAt = now;
    applyProjection();
  }

  function onPointerOver(event) {
    if (event.pointerType === "touch") return;
    if (orb.pressing || orb.dragging || orb.selected) return;
    if (performance.now() < orb.suppressHoverUntil) return;
    const tile = event.target.closest(".orb-tile");
    if (tile && stage.contains(tile)) setHovered(tile);
  }

  function onPointerOut(event) {
    const tile = event.target.closest(".orb-tile");
    if (!tile || orb.hovering !== tile) return;
    if (event.relatedTarget && tile.contains(event.relatedTarget)) return;
    setHovered(null);
  }

  function onPointerLeave() {
    if (!orb.pressing && !orb.dragging) setHovered(null);
  }

  function onVisibilityChange() {
    orb.pageVisible = !document.hidden;
    if (!orb.pageVisible) {
      finishPointer(null, true);
      stopLoop();
      return;
    }
    if (orb.active) startLoop(true);
  }

  function onReducedMotionChange(event) {
    reducedMotion = event.matches;
    if (reducedMotion) {
      orb.velYaw = 0;
      orb.velPitch = 0;
      stopLoop();
    } else if (orb.active) {
      startLoop(true);
    }
  }

  function onKeyDown(event) {
    const step = event.shiftKey ? 28 : 12;
    let handled = true;
    if (event.key === "ArrowLeft") orb.yaw -= step;
    else if (event.key === "ArrowRight") orb.yaw += step;
    else if (event.key === "ArrowUp") orb.pitch = clampNumber(orb.pitch - step, -ITEMS_PITCH_LIMIT, ITEMS_PITCH_LIMIT);
    else if (event.key === "ArrowDown") orb.pitch = clampNumber(orb.pitch + step, -ITEMS_PITCH_LIMIT, ITEMS_PITCH_LIMIT);
    else handled = false;
    if (!handled) return;
    event.preventDefault();
    applyProjection();
  }

  stage.addEventListener("pointerdown", onPointerDown);
  stage.addEventListener("pointermove", onPointerMove);
  stage.addEventListener("pointerup", (event) => finishPointer(event, false));
  stage.addEventListener("pointercancel", (event) => finishPointer(event, true));
  stage.addEventListener("lostpointercapture", (event) => finishPointer(event, true));
  window.addEventListener("blur", () => finishPointer(null, true));
  stage.addEventListener("pointerover", onPointerOver);
  stage.addEventListener("pointerout", onPointerOut);
  stage.addEventListener("pointerleave", onPointerLeave);
  stage.addEventListener("keydown", onKeyDown);
  document.addEventListener("visibilitychange", onVisibilityChange);
  if (reducedQuery.addEventListener) reducedQuery.addEventListener("change", onReducedMotionChange);
  else if (reducedQuery.addListener) reducedQuery.addListener(onReducedMotionChange);
  measureRadius();
  if (typeof ResizeObserver !== "undefined") {
    const resizeObserver = new ResizeObserver(() => {
      measureRadius();
      applyProjection();
    });
    resizeObserver.observe(stage);
  } else {
    window.addEventListener("resize", () => {
      measureRadius();
      applyProjection();
    });
  }
  applyProjection();

  return {
    setActive(active) {
      orb.active = !!active;
      if (!orb.active) {
        stopLoop();
        clearHover();
        clearSelection();
        orb.pressing = false;
        orb.dragging = false;
        orb.pointerId = null;
        orb.pendingTile = null;
        stage.classList.remove("is-pressing", "is-dragging");
        return;
      }
      measureRadius();
      applyProjection();
      startLoop(true);
    },
    resetForRender() {
      stopLoop();
      clearHover();
      orb.selected = null;
      if (selection) selection.textContent = "";
    },
    refresh() {
      measureRadius();
      applyProjection();
      if (orb.active) startLoop(true);
    },
    refreshSelection() {
      if (orb.selected) updateSelectionText(orb.selected);
    },
  };
}

function renderOrb(objects) {
  const sphere = $("orb-sphere");
  const empty = $("orb-empty");
  if (!sphere) return;
  state.itemsOrb?.resetForRender();
  sphere.innerHTML = "";
  if (empty) {
    empty.hidden = !!objects.length;
    empty.textContent = "还没有记录到物品";
  }
  const stage = $("orb-stage");
  if (stage) {
    stage.setAttribute(
      "aria-label",
      objects.length
        ? `可拖动物品图片球，共 ${objects.length} 件`
        : "物品图片球，暂无物品"
    );
  }
  const n = objects.length;
  if (!n) {
    state.itemsOrb?.setActive(false);
    state.itemsOrb?.refresh();
    return;
  }

  const copies = orbCopiesFor(n);
  const tileCount = n > 64 ? n : Math.min(64, n * copies);
  for (let i = 0; i < tileCount; i += 1) {
    const objectIndex = i % n;
    const o = objects[objectIndex];
    const label = objectLabel(o);
    const tile = document.createElement("div");
    tile.className = "orb-tile" + (o.evidence_crop_url ? "" : " no-image");
    tile.dataset.objectIndex = String(objectIndex);
    tile.setAttribute("aria-hidden", "true");
    tile._orbPoint = orbPointFor(i, tileCount);
    const face = document.createElement("div");
    face.className = "orb-face";
    if (o.evidence_crop_url) {
      const img = document.createElement("img");
      img.src = o.evidence_crop_url;
      img.alt = "";
      img.decoding = "async";
      img.draggable = false;
      img.dataset.fallbackClass = "tile-no-image";
      img.dataset.fallbackText = "无图";
      face.appendChild(img);
    } else {
      face.textContent = label.slice(0, 1) || "物";
    }
    tile.appendChild(face);
    sphere.appendChild(tile);
  }
  state.itemsOrb?.setActive(state.itemsMode === "orb");
  state.itemsOrb?.refresh();
}

function renderObjectGrid(objects) {
  const grid = $("objects");
  if (!grid) return;
  grid.innerHTML = "";
  setText("grid-count", `（${objects.length}）`);
  if (!objects.length) {
    grid.innerHTML = '<p class="empty-note">还没有记录到物品</p>';
    return;
  }
  objects.forEach((o, index) => {
    const label = objectLabel(o);
    const when = objectWhen(o);
    const zone = o.zone || "未分区";
    const sightings = o.sightings ?? 0;
    const tile = document.createElement("button");
    tile.type = "button";
    tile.className = "object-tile";
    tile.dataset.objectIndex = String(index);
    if (o.track_id != null) tile.dataset.trackId = String(o.track_id);
    tile.setAttribute(
      "aria-label",
      `查看${label}详情，${zone}，最后出现 ${when}，${sightings} 次观测`
    );
    tile.innerHTML = `
      <span class="tile-media">
        ${
          o.evidence_crop_url || o.cover_url
            ? `<img alt="${escapeHtml(label)}" src="${escapeHtml(o.evidence_crop_url || o.cover_url)}" loading="lazy" decoding="async" data-fallback-class="tile-no-image" data-fallback-text="图片不可用" />`
            : '<span class="tile-no-image">暂无图片</span>'
        }
      </span>
      <span class="tile-info">
        <span class="tile-copy">
          <span class="tile-name">${escapeHtml(label)}</span>
          <span class="tile-time">${escapeHtml(when)} · ${sightings} 次观测</span>
          <span class="tile-source">${sourceBadge(o.source_kind)}</span>
        </span>
        <span class="tile-chevron" aria-hidden="true">›</span>
      </span>`;
    tile.addEventListener("click", () => {
      if (o.track_id != null) openItemDetail(o.track_id, tile);
    });
    grid.appendChild(tile);
  });
}

function animateGridRows() {
  const grid = $("objects");
  if (!grid) return;
  const cols = getComputedStyle(grid).gridTemplateColumns.split(" ").filter(Boolean).length || 1;
  const tiles = [...grid.querySelectorAll(".object-tile")];
  if (!tiles.length) return;
  state.gridEntrancePending = false;
  clearTimeout(state.gridAnimationTimer);
  tiles.forEach((tile, i) => {
    const row = Math.floor(i / cols);
    tile.style.setProperty("--tile-delay", `${row * 110 + (i % cols) * 16}ms`);
    tile.classList.remove("is-entering");
  });
  void grid.offsetWidth;
  tiles.forEach((tile) => tile.classList.add("is-entering"));
  const maxDelay = Math.floor((tiles.length - 1) / cols) * 110 + (cols - 1) * 16;
  state.gridAnimationTimer = window.setTimeout(() => {
    tiles.forEach((tile) => tile.classList.remove("is-entering"));
  }, maxDelay + 560);
}

function refreshObjectTimes(objects) {
  const grid = $("objects");
  if (grid) {
    grid.querySelectorAll(".object-tile").forEach((tile) => {
      const object = objects[Number(tile.dataset.objectIndex)];
      if (!object) return;
      const when = objectWhen(object);
      const sightings = object.sightings ?? 0;
      const time = tile.querySelector(".tile-time");
      if (time) time.textContent = `${when} · ${sightings} 次观测`;
      tile.setAttribute(
        "aria-label",
        `查看${objectLabel(object)}详情，${object.zone || "未分区"}，最后出现 ${when}，${sightings} 次观测`
      );
    });
  }
  state.itemsOrb?.refreshSelection();
}

function objectSignature(objects) {
  return objects
    .map((o) =>
      [
        o.track_id,
        objectLabel(o),
        o.zone,
        o.sightings,
        o.evidence_crop_url,
        o.source_kind,
        o.time_synced,
        o.time_local,
      ].join("|")
    )
    .join("~");
}

function closeItemDetail() {
  const dialog = $("item-dialog");
  if (!dialog || dialog.hidden) return;
  dialog.hidden = true;
  document.body.style.overflow = "";
  state.itemDetailTrackId = null;
  const target = state.itemDetailReturnFocus;
  state.itemDetailReturnFocus = null;
  if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
}

function renderItemMoves(moves) {
  if (!moves || !moves.length) {
    return '<li class="timeline-detail-empty">还没有确认的位置变化</li>';
  }
  return moves
    .map((event) => {
      const gap = event.gap_days != null ? ` · 距上次移动 ${Math.round(event.gap_days)} 天` : "";
      const longTerm = event.is_long_term ? '<span class="item-move-long">长期记忆</span>' : "";
      return `<li class="item-move">
        <span class="item-move-copy">
          <strong>${escapeHtml(event.from_region_name || "未知")} → ${escapeHtml(event.to_region_name || "未知")}</strong>
          <span>${escapeHtml(isoUtcLocalLabel(event.moved_at_utc))}${escapeHtml(gap)}</span>
        </span>${longTerm}
      </li>`;
    })
    .join("");
}

function renderItemLogs(logs) {
  if (!logs || !logs.length) {
    return '<p class="empty-note">还没有日志；你可以记录这件物品的来历、存放习惯或某次移动</p>';
  }
  return logs
    .map(
      (log) => `<article class="item-log" data-log-id="${log.id}">
        ${log.image_url ? `<img class="item-log-thumb" src="${escapeHtml(log.image_url)}" alt="日志图片" loading="lazy" />` : ""}
        <div class="item-log-copy">
          ${log.title ? `<strong>${escapeHtml(log.title)}</strong>` : ""}
          <p>${escapeHtml(log.body || "")}</p>
          <span class="item-log-time">${escapeHtml(isoUtcLocalLabel(log.created_at_utc))}${log.is_pinned ? " · 固定" : ""}</span>
        </div>
        <div class="item-log-actions">
          <button type="button" data-log-edit="${log.id}">编辑</button>
          <button type="button" data-log-delete="${log.id}">删除</button>
        </div>
      </article>`
    )
    .join("");
}

function bindItemProfileActions(trackId, track) {
  const edit = $("item-edit");
  if (edit && !edit.dataset.bound) {
    edit.dataset.bound = "1";
    edit.addEventListener("click", async () => {
      const currentName = track.label || track.class_zh || "物品";
      const name = window.prompt("修改物品名称", currentName);
      if (name == null) return;
      const description = window.prompt("修改描述/备注（可留空）", track.description || "");
      if (description == null) return;
      const resp = await api(`/api/objects/${trackId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name.trim(), description }),
      });
      if (!resp || !resp.ok) {
        toast(`保存失败：${resp?.detail || resp?.error || "未知错误"}`);
        return;
      }
      toast("物品档案已更新", true);
      await loadObjects();
      await openItemDetail(trackId, state.itemDetailReturnFocus);
    });
  }
  const archive = $("item-archive");
  if (archive && !archive.dataset.bound) {
    archive.dataset.bound = "1";
    archive.addEventListener("click", async () => {
      if (!window.confirm("归档这件物品？档案与日志会保留，可稍后恢复")) return;
      const resp = await api(`/api/objects/${trackId}`, { method: "DELETE" });
      if (!resp || !resp.ok) {
        toast("归档失败");
        return;
      }
      closeItemDetail();
      toast("物品已归档", true);
      await loadObjects();
    });
  }
}

function bindItemLogPanel(trackId) {
  const form = $("item-log-form");
  if (form && !form.dataset.bound) {
    form.dataset.bound = "1";
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const bodyEl = $("log-body");
      const body = (bodyEl?.value || "").trim();
      if (!body) {
        toast("日志内容不能为空");
        return;
      }
      const data = new FormData();
      data.append("body", body);
      const file = $("log-image")?.files?.[0];
      if (file) data.append("image", file);
      const resp = await fetch(`/api/objects/${trackId}/logs`, { method: "POST", body: data });
      if (!resp.ok) {
        toast("保存日志失败");
        return;
      }
      toast("日志已保存（默认私密）", true);
      await openItemDetail(trackId, state.itemDetailReturnFocus);
    });
  }
  const panel = $("item-logs");
  if (panel && !panel.dataset.bound) {
    panel.dataset.bound = "1";
    panel.addEventListener("click", async (event) => {
      const editBtn = event.target.closest("[data-log-edit]");
      const delBtn = event.target.closest("[data-log-delete]");
      if (editBtn) {
        const id = editBtn.dataset.logEdit;
        const card = editBtn.closest(".item-log");
        const current = card?.querySelector(".item-log-copy p")?.textContent || "";
        const next = window.prompt("编辑日志内容", current);
        if (next == null) return;
        const resp = await api(`/api/logs/${id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ body: next }),
        });
        if (!resp || !resp.ok) {
          toast("编辑失败");
          return;
        }
        await openItemDetail(trackId, state.itemDetailReturnFocus);
        return;
      }
      if (delBtn) {
        if (!window.confirm("删除这条日志？（图片若存在也会保留在软删除记录中）")) return;
        const id = delBtn.dataset.logDelete;
        const resp = await api(`/api/logs/${id}`, { method: "DELETE" });
        if (!resp || !resp.ok) {
          toast("删除失败");
          return;
        }
        await openItemDetail(trackId, state.itemDetailReturnFocus);
      }
    });
  }
}

async function openItemDetail(trackId, origin) {
  const dialog = $("item-dialog");
  const body = $("item-dialog-body");
  if (!dialog || !body) return;
  state.itemDetailTrackId = trackId;
  state.itemDetailReturnFocus = origin || document.activeElement;
  dialog.hidden = false;
  document.body.style.overflow = "hidden";
  body.innerHTML = '<p class="empty-note">正在读取物品详情…</p>';
  const close = dialog.querySelector(".item-dialog-close");
  close?.focus({ preventScroll: true });
  try {
    const detail = await api(`/api/tracks/${trackId}`);
    if (state.itemDetailTrackId !== trackId) return;
    if (!detail.ok) throw new Error(detail.error || "读取失败");
    const track = detail.track || {};
    const detections = detail.detections || [];
    const label = track.label || track.class_zh || "物品";
    const latest = detections[0] || {};
    const image = latest.crop_url || latest.image_url || track.cover_url || "";
    const sources = (track.source_kinds || []).map(sourceName).filter(Boolean);
    const events = (track.events || []).slice(0, 6);
    const identityEvents = events
      .map((event) => {
        const kind = EVENT_KIND_LABEL[event.kind] || event.kind;
        const method =
          event.detail && event.detail.method === "auto_corroborated"
            ? " · 强证据自动确认"
            : event.detail && event.detail.method === "user_confirm"
              ? " · 用户确认"
              : "";
        const showScore =
          event.kind !== "created" &&
          Number.isFinite(Number(event.score)) &&
          Number(event.score) > 0;
        const score = showScore ? ` · 相似度 ${Number(event.score).toFixed(2)}` : "";
        return `<li>
          <span class="item-event-kind">${escapeHtml(kind)}</span>
          <span class="item-event-copy">${escapeHtml(isoUtcLocalLabel(event.created_at_utc))}${escapeHtml(method + score)}</span>
        </li>`;
      })
      .join("");
    const history = detections
      .slice(0, 8)
      .map((detection) => {
        const thumb = detection.crop_url
          ? `<img src="${escapeHtml(detection.crop_url)}" alt="" loading="lazy" decoding="async" data-fallback-class="item-history-empty" data-fallback-text="无图" />`
          : '<span class="item-history-empty" aria-hidden="true"></span>';
        return `<li>
          ${thumb}
          <span class="item-history-copy">
            <strong>${escapeHtml(localDateLabel(detection.time_local))}</strong>
            <span>${escapeHtml(detection.zone || "未分区")} · ${sourceName(detection.source_kind)}</span>
          </span>
          <span class="item-history-score">${Math.round(Number(detection.confidence || 0) * 100)}%</span>
        </li>`;
      })
      .join("");
    body.innerHTML = `
      <div class="item-detail-media">
        ${image ? `<img src="${escapeHtml(image)}" alt="${escapeHtml(label)} 的真实裁剪图" data-fallback-class="thumb-empty" data-fallback-text="图片不可用" />` : '<span class="thumb-empty">暂无图片</span>'}
      </div>
      <div class="item-detail-copy">
        <h2 id="item-dialog-title">${escapeHtml(label)}</h2>
        <p class="item-detail-sub" id="item-dialog-sub">${escapeHtml(latest.zone || "未分区")} · ${escapeHtml(sources.join(" / ") || "来源未知")}</p>
        ${track.description ? `<p class="item-detail-desc">${escapeHtml(track.description)}</p>` : ""}
        <div class="item-detail-stats">
          <div class="item-stat"><strong>${track.sightings ?? detections.length}</strong><span>次观测</span></div>
          <div class="item-stat"><strong>${escapeHtml(localShortDate(latest.time_local))}</strong><span>最近出现</span></div>
          <div class="item-stat"><strong>${sources.length || 0}</strong><span>种来源</span></div>
        </div>
        <div class="item-detail-actions">
          <a class="primary-link" href="${escapeHtml(objectSearchHref(label))}">查找这个物品 <span aria-hidden="true">→</span></a>
          <a href="/observe">最近观察</a>
          <button type="button" class="item-profile-btn" id="item-edit">编辑档案</button>
          <button type="button" class="item-profile-btn item-profile-danger" id="item-archive">归档物品</button>
        </div>
        <p class="item-history-title">最近观测记录</p>
        <ul class="item-history">${history || '<li class="timeline-detail-empty">还没有观测记录</li>'}</ul>
        <p class="item-history-title">身份变更记录</p>
        <ul class="item-events">${identityEvents || '<li class="timeline-detail-empty">还没有身份变更记录</li>'}</ul>
        <p class="item-history-title">位置变化</p>
        <ul class="item-moves">${renderItemMoves(track.move_events)}</ul>
        <div class="item-logs-head">
          <p class="item-history-title">物品日志</p>
          <a href="/settings" class="muted small">存储设置</a>
        </div>
        <div class="item-logs" id="item-logs">${renderItemLogs(track.logs)}</div>
        <form class="item-log-form" id="item-log-form">
          <textarea id="log-body" maxlength="4000" rows="2" placeholder="给这件物品留一条日志（默认私密，可附图片）"></textarea>
          <div class="item-log-form-actions">
            <label class="item-log-file">附加图片
              <input id="log-image" type="file" accept="image/jpeg,image/png" />
            </label>
            <button type="submit" class="pending-btn is-primary">保存日志</button>
          </div>
        </form>
      </div>`;
    bindItemLogPanel(trackId);
    bindItemProfileActions(trackId, track);
    const title = $("item-dialog-title");
    if (title) title.setAttribute("tabindex", "-1");
  } catch (error) {
    if (state.itemDetailTrackId === trackId) {
      body.innerHTML = `<p class="empty-note">读取物品详情失败：${escapeHtml(stripPeriods(error.message || error))}</p>`;
    }
  }
}

function updateItemsModeButtons(mode) {
  document.querySelectorAll(".items-mode-btn").forEach((button) => {
    const active = button.dataset.itemsMode === mode;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-pressed", String(active));
  });
}

function applyItemsMode(mode) {
  const page = $("items-page");
  const orbView = $("orb-view");
  const gridView = $("grid-view");
  if (!page || !orbView || !gridView) return;
  state.itemsMode = mode;
  const isGrid = mode === "grid";
  page.classList.toggle("is-mode-grid", isGrid);
  orbView.setAttribute("aria-hidden", String(isGrid));
  orbView.inert = isGrid;
  gridView.removeAttribute("aria-hidden");
  gridView.inert = false;
  updateItemsModeButtons(mode);
  if (isGrid) {
    state.itemsOrb?.setActive(false);
    state.gridEntrancePending = true;
  } else {
    state.itemsOrb?.setActive(true);
  }
}

function setItemsMode(mode) {
  if (mode !== "orb" && mode !== "grid") return;
  const page = $("items-page");
  if (!page || state.itemsSwitching || state.itemsMode === mode) return;
  const currentView = state.itemsMode === "grid" ? $("grid-view") : $("orb-view");
  const nextView = mode === "grid" ? $("grid-view") : $("orb-view");
  if (!currentView || !nextView) return;
  const buttons = [...document.querySelectorAll(".items-mode-btn")];
  const focused = document.activeElement;
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  state.itemsSwitching = true;
  clearTimeout(state.itemsSwitchTimer);
  clearTimeout(state.itemsEnteringTimer);
  buttons.forEach((button) => {
    button.setAttribute("aria-disabled", "true");
  });
  const finish = () => {
    currentView.classList.remove("is-view-leaving");
    applyItemsMode(mode);
    nextView.classList.remove("is-view-entering");
    void nextView.offsetWidth;
    nextView.classList.add("is-view-entering");
    clearTimeout(state.itemsEnteringTimer);
    state.itemsEnteringTimer = window.setTimeout(() => {
      nextView.classList.remove("is-view-entering");
    }, 340);
    buttons.forEach((button) => {
      button.removeAttribute("aria-disabled");
    });
    state.itemsSwitching = false;
    if (focused && currentView.contains(focused)) {
      const activeButton = document.querySelector(`.items-mode-btn[data-items-mode="${mode}"]`);
      activeButton?.focus({ preventScroll: true });
    }
  };
  if (reducedMotion) {
    finish();
    return;
  }
  currentView.classList.add("is-view-leaving");
  state.itemsSwitchTimer = window.setTimeout(finish, 165);
}

async function loadDuplicateCandidates() {
  const panel = $("duplicate-panel");
  const list = $("duplicate-list");
  if (!panel || !list) return;
  const data = await api("/api/objects/duplicates?limit=10");
  const pairs = data && data.ok ? data.pairs || [] : [];
  if (!pairs.length) {
    panel.hidden = true;
    list.innerHTML = "";
    return;
  }
  panel.hidden = false;
  const levelText = { high: "高", medium: "中", low: "低" };
  list.innerHTML = pairs
    .map((pair) => {
      const a = pair.a || {};
      const b = pair.b || {};
      const side = (item) => `<div class="duplicate-side">
        ${item.crop_url ? `<img src="${escapeHtml(item.crop_url)}" alt="${escapeHtml(item.label || "")}" loading="lazy" />` : '<span class="tile-no-image">无图</span>'}
        <strong>${escapeHtml(item.label || "物品")}</strong>
        <span>${item.sightings || 0} 次观测</span>
      </div>`;
      return `<article class="duplicate-pair">
        ${side(a)}
        <div class="duplicate-mid">
          <span class="duplicate-score">相似度 ${Number(pair.score || 0).toFixed(2)} · ${levelText[pair.level] || "低"}</span>
          <span>颜色 ${Number(pair.color_similarity || 0).toFixed(2)} · 位置重叠 ${Number(pair.bbox_iou || 0).toFixed(2)}</span>
        </div>
        ${side(b)}
        <div class="duplicate-actions">
          <button type="button" data-merge-source="${a.track_id}" data-merge-target="${b.track_id}">把左边并入右边</button>
          <button type="button" data-merge-source="${b.track_id}" data-merge-target="${a.track_id}">把右边并入左边</button>
        </div>
      </article>`;
    })
    .join("");
  list.querySelectorAll("[data-merge-source]").forEach((button) => {
    button.addEventListener("click", async () => {
      const source = Number(button.dataset.mergeSource);
      const target = Number(button.dataset.mergeTarget);
      if (!window.confirm("确认是同一件物品？合并后来源档案会归档，观测会归到目标档案")) return;
      button.disabled = true;
      const resp = await api("/api/tracks/merge", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source_track_id: source, target_track_id: target }),
      });
      if (!resp || !resp.ok) {
        button.disabled = false;
        toast("合并失败");
        return;
      }
      toast("已合并为同一件物品", true);
      await Promise.all([loadObjects(), loadDuplicateCandidates()]);
    });
  });
}

function initObjectCreate() {
  const form = $("object-create-form");
  if (!form || form.dataset.bound) return;
  form.dataset.bound = "1";
  (async () => {
    const status = await api("/api/status");
    const select = $("object-class");
    if (select && status && status.classes) {
      select.innerHTML =
        '<option value="">选择类别</option>' +
        status.classes
          .filter((c) => !c.context_only)
          .map((c) => `<option value="${escapeHtml(c.zh)}">${escapeHtml(c.zh)}</option>`)
          .join("");
    }
  })();
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const name = ($("object-name")?.value || "").trim();
    const classZh = $("object-class")?.value || "";
    if (!name || !classZh) {
      toast("请填写物品名称并选择类别");
      return;
    }
    const image = $("object-image")?.files?.[0];
    if (!image) {
      toast("请上传一张物品照片");
      return;
    }
    const data = new FormData();
    data.append("name", name);
    data.append("class_zh", classZh);
    data.append("description", ($("object-description")?.value || "").trim());
    data.append("image", image);
    const resp = await fetch("/api/objects", { method: "POST", body: data });
    if (!resp.ok) {
      let detail = "保存失败";
      try {
        const body = await resp.json();
        detail = body.detail || detail;
      } catch (error) {
        /* keep generic message */
      }
      toast(detail);
      return;
    }
    toast("物品档案已保存", true);
    form.reset();
    await loadObjects();
    await loadDuplicateCandidates();
  });
}


// ---------------- 我的物品：Drifting 3D Image Wall ----------------
let driftWallState = null;
let itemsWallObjects = [];
let itemsWallQuery = "";
let itemsWallContextObject = null;
let itemsWallContextCard = null;
let itemsWallSuppressClickUntil = 0;
let itemsWallSearchHideTimer = 0;
let itemsWallRenameObject = null;
let itemsSearchResults = [];
let itemsSearchTimer = 0;
let itemsSearchBusy = false;
let itemsResultsMotion = null;
let lastSeenResult = null;
let driftResizeTimer = 0;

function itemsWallLabel(object) {
  return object?.label || object?.class_zh || "物品";
}

function itemsWallImage(object) {
  return object?.evidence_crop_url || object?.cover_url || "";
}

function itemsWallMatches(object) {
  const q = itemsWallQuery.trim().toLowerCase();
  if (!q) return true;
  return [objectLabel(object), object?.class_zh, object?.zone, object?.description]
    .filter(Boolean)
    .some((value) => String(value).toLowerCase().includes(q));
}

function driftColumnCount(width) {
  if (width >= 1180) return 4;
  if (width >= 760) return 3;
  return 2;
}

function driftStop() {
  if (driftWallState?.raf) cancelAnimationFrame(driftWallState.raf);
  if (driftWallState) {
    driftWallState.raf = 0;
    driftWallState.running = false;
  }
}

function driftSchedule() {
  const state = driftWallState;
  if (!state || state.reduced || state.raf || !state.running) return;
  state.raf = requestAnimationFrame(driftTick);
}

function driftApplyPlane() {
  const state = driftWallState;
  if (!state?.plane) return;
  const { plane, metrics } = state;
  const tilt = metrics.tilt + (state.reduced ? 0 : state.damped.y);
  const turn = metrics.turn + (state.reduced ? 0 : state.damped.x);
  plane.style.transform =
    `translate(-50%, -50%) scale(${metrics.scale}) ` +
    `rotateX(${tilt.toFixed(3)}deg) rotateY(${turn.toFixed(3)}deg) ` +
    `rotateZ(${metrics.roll}deg) translateZ(-${metrics.depth}px)`;
}

function driftTick(timestamp) {
  const state = driftWallState;
  if (!state) return;
  state.raf = 0;
  if (!state.running) return;
  if (!state.lastTimestamp) state.lastTimestamp = timestamp;
  const dt = Math.min(.05, Math.max(0, (timestamp - state.lastTimestamp) / 1000));
  state.lastTimestamp = timestamp;
  const maxTilt = state.metrics.parallax * 8;
  const targetX = state.reduced ? 0 : state.pointer.x * maxTilt;
  const targetY = state.reduced ? 0 : -state.pointer.y * maxTilt;
  const damp = 1 - Math.exp(-dt / .12);
  state.damped.x += (targetX - state.damped.x) * damp;
  state.damped.y += (targetY - state.damped.y) * damp;
  driftApplyPlane();

  if (!state.reduced) {
    state.columns.forEach((column, index) => {
      const meta = state.meta[index];
      if (!meta) return;
      const paused = state.hoveredCol === index;
      const target = paused ? 0 : state.baseVelocities[index];
      const ease = 1 - Math.exp(-dt / (target === 0 ? .07 : .28));
      state.velocities[index] += (target - state.velocities[index]) * ease;
      if (paused) state.velocities[index] = 0;
      let next = state.offsets[index] + state.velocities[index] * dt;
      next = ((next % meta.copyHeight) + meta.copyHeight) % meta.copyHeight;
      state.offsets[index] = next;
      column.track.style.transform = `translate3d(0, ${(-next).toFixed(2)}px, 0)`;
    });
  }
  if (!state.reduced && state.visible) driftSchedule();
}

function driftBuild(objects) {
  const stage = $("drift-stage");
  const wall = $("drift-wall");
  const plane = $("drift-plane");
  const host = $("objects");
  const empty = $("items-wall-empty");
  if (!stage || !wall || !plane || !host) return;
  driftStop();
  host.innerHTML = "";
  const list = Array.isArray(objects) ? objects : [];
  if (!list.length) {
    if (empty) {
      empty.hidden = false;
      empty.textContent = itemsWallQuery.trim() ? "没有匹配的物品" : "还没有记录到物品";
    }
    if (plane) plane.style.opacity = "0";
    return;
  }
  if (empty) empty.hidden = true;
  plane.style.opacity = "1";

  const width = stage.clientWidth || window.innerWidth;
  const height = stage.clientHeight || window.innerHeight;
  const requestedCols = driftColumnCount(width);
  const columnsCount = Math.max(1, Math.min(requestedCols, list.length));
  const gap = Math.max(12, Math.round(width * .012));
  const tileWidth = Math.max(160, Math.min(380, Math.round((width / columnsCount) * 1.42)));
  const tileHeight = Math.round(tileWidth * .66);
  const unit = tileHeight + gap;
  const buckets = Array.from({ length: columnsCount }, () => []);
  list.forEach((item, index) => buckets[index % columnsCount].push(item));
  const maxItems = Math.max(...buckets.map((bucket) => bucket.length), 1);
  const copyHeight = Math.max(unit, maxItems * unit);
  const copies = Math.max(3, Math.ceil((height * 1.7) / copyHeight) + 1);

  plane.style.setProperty("--drift-tile-w", `${tileWidth}px`);
  plane.style.setProperty("--drift-tile-h", `${tileHeight}px`);
  plane.style.setProperty("--drift-gap", `${gap}px`);
  plane.style.setProperty("--drift-radius", "15px");
  host.style.setProperty("--drift-tile-w", `${tileWidth}px`);
  host.style.setProperty("--drift-tile-h", `${tileHeight}px`);
  host.style.setProperty("--drift-gap", `${gap}px`);

  const state = {
    stage, wall, plane, host, metrics: null,
    columns: [], meta: [], offsets: [], velocities: [], baseVelocities: [],
    hoveredCol: -1, activeTile: null,
    pointer: { x: 0, y: 0 }, damped: { x: 0, y: 0 },
    reduced: window.matchMedia("(prefers-reduced-motion: reduce)").matches,
    visible: !document.hidden, running: true, raf: 0, lastTimestamp: 0,
    tileWidth, tileHeight, gap,
  };
  state.metrics = {
    tilt: 27, turn: -28, roll: 8, depth: 0,
    perspective: 2400, parallax: 1.5, speed: 42, variance: .55, scale: 1.18,
  };
  driftWallState = state;
  wall.style.perspective = `${state.metrics.perspective}px`;
  host.style.gap = `${gap}px`;

  const fragment = document.createDocumentFragment();
  buckets.forEach((bucket, colIndex) => {
    const colEl = document.createElement("div");
    colEl.className = "drift-col";
    colEl.dataset.col = String(colIndex);
    const track = document.createElement("div");
    track.className = "drift-track";
    for (let copyIndex = 0; copyIndex < copies; copyIndex += 1) {
      bucket.forEach((object) => {
        const tile = buildDriftTile(object, colIndex, colEl);
        track.appendChild(tile);
      });
    }
    colEl.appendChild(track);
    fragment.appendChild(colEl);
    const copyColumnHeight = Math.max(unit, bucket.length * unit);
    state.columns.push({ el: colEl, track });
    state.meta.push({ copyHeight: copyColumnHeight, copies });
    state.offsets.push(copyColumnHeight * (((colIndex * .37) + .12) % 1));
    state.velocities.push(0);
    const factor = 1 + state.metrics.variance * ((((colIndex * .6180339887 + .35) % 1) * 2) - 1);
    const direction = 1;
    state.baseVelocities.push(state.metrics.speed * factor * direction);
    track.style.transform = `translate3d(0, ${(-state.offsets[colIndex]).toFixed(2)}px, 0)`;
  });
  host.appendChild(fragment);
  driftApplyPlane();
  if (!state.reduced) driftSchedule();
}

function buildDriftTile(object, colIndex, colEl) {
  const tile = document.createElement("button");
  tile.type = "button";
  tile.className = "drift-tile";
  tile.dataset.col = String(colIndex);
  tile.dataset.trackId = object.track_id == null ? "" : String(object.track_id);
  const label = itemsWallLabel(object);
  tile.setAttribute("aria-label", `${label}，移动查看，右键编辑名称`);
  const inner = document.createElement("span");
  inner.className = "drift-tile-inner";
  const image = itemsWallImage(object);
  if (image) {
    const img = document.createElement("img");
    img.src = image;
    img.alt = label;
    img.loading = "eager";
    img.decoding = "async";
    img.draggable = false;
    img.addEventListener("error", () => {
      img.remove();
      const placeholder = document.createElement("span");
      placeholder.className = "drift-tile-empty";
      placeholder.textContent = "图片不可用";
      inner.appendChild(placeholder);
    });
    inner.appendChild(img);
  } else {
    const placeholder = document.createElement("span");
    placeholder.className = "drift-tile-empty";
    placeholder.textContent = "暂无图片";
    inner.appendChild(placeholder);
  }
  const name = document.createElement("span");
  name.className = "drift-tile-name";
  name.textContent = label;
  inner.appendChild(name);
  tile.appendChild(inner);

  inner.addEventListener("pointerenter", () => {
    if (!window.matchMedia("(hover: hover) and (pointer: fine)").matches) return;
    driftActivate(tile, colIndex);
  });
  inner.addEventListener("pointerleave", (event) => {
    if (event.relatedTarget && colEl.contains(event.relatedTarget)) return;
    driftRelease(tile, colIndex);
  });
  tile.addEventListener("focus", () => driftActivate(tile, colIndex));
  tile.addEventListener("blur", (event) => {
    if (event.relatedTarget && colEl.contains(event.relatedTarget)) return;
    driftRelease(tile, colIndex);
  });
  tile.addEventListener("click", () => {
    if (Date.now() < itemsWallSuppressClickUntil) return;
    if (object.track_id != null) openItemDetail(object.track_id, tile);
  });
  tile.addEventListener("contextmenu", (event) => {
    event.preventDefault();
    driftActivate(tile, colIndex);
    itemsWallShowContext(tile, object, event.clientX, event.clientY);
  });
  tile.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      if (object.track_id != null) openItemDetail(object.track_id, tile);
    }
    if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) {
      event.preventDefault();
      const rect = tile.getBoundingClientRect();
      itemsWallShowContext(tile, object, rect.left + rect.width / 2, rect.top + 28);
    }
  });

  let pressTimer = 0;
  let pressX = 0;
  let pressY = 0;
  tile.addEventListener("pointerdown", (event) => {
    if (event.pointerType !== "touch" && event.pointerType !== "pen") return;
    pressX = event.clientX;
    pressY = event.clientY;
    window.clearTimeout(pressTimer);
    pressTimer = window.setTimeout(() => {
      itemsWallSuppressClickUntil = Date.now() + 900;
      driftActivate(tile, colIndex);
      tile.classList.add("is-longpress");
      itemsWallShowContext(tile, object, pressX, pressY);
    }, 560);
  });
  tile.addEventListener("pointermove", (event) => {
    if (!pressTimer) return;
    if (Math.abs(event.clientX - pressX) > 10 || Math.abs(event.clientY - pressY) > 10) {
      window.clearTimeout(pressTimer);
      pressTimer = 0;
    }
  });
  const cancelPress = () => {
    window.clearTimeout(pressTimer);
    pressTimer = 0;
    tile.classList.remove("is-longpress");
  };
  tile.addEventListener("pointerup", cancelPress);
  tile.addEventListener("pointercancel", cancelPress);
  tile.addEventListener("pointerleave", cancelPress);
  return tile;
}

function driftActivate(tile, colIndex) {
  const state = driftWallState;
  if (!state) return;
  if (state.activeTile && state.activeTile !== tile) state.activeTile.classList.remove("is-active");
  state.activeTile = tile;
  state.hoveredCol = colIndex;
  state.velocities[colIndex] = 0;
  tile.classList.add("is-active");
}

function driftRelease(tile, colIndex) {
  const state = driftWallState;
  if (!state) return;
  if (tile && state.activeTile && state.activeTile !== tile) return;
  if (state.activeTile) state.activeTile.classList.remove("is-active");
  state.activeTile = null;
  if (state.hoveredCol === colIndex) state.hoveredCol = -1;
}

function itemsWallCloseContext() {
  const menu = $("items-context-menu");
  if (menu) menu.hidden = true;
  itemsWallContextObject = null;
  itemsWallContextCard = null;
}

function itemsWallShowContext(tile, object, clientX, clientY) {
  const menu = $("items-context-menu");
  if (!menu) return;
  itemsWallContextObject = object;
  itemsWallContextCard = tile;
  menu.hidden = false;
  const width = 188;
  const height = 58;
  const left = Math.max(8, Math.min(clientX, window.innerWidth - width - 8));
  const top = Math.max(8, Math.min(clientY, window.innerHeight - height - 8));
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
  $("items-context-edit")?.focus({ preventScroll: true });
}

function itemsWallApplyFilter() {
  const list = itemsWallObjects.filter(itemsWallMatches);
  driftBuild(list);
  const clear = $("items-search-clear");
  if (clear) clear.hidden = !itemsWallQuery.trim();
}

function itemsWallOpenSearch() {
  $("items-search")?.classList.add("is-visible");
  $("items-search-input")?.focus({ preventScroll: true });
}

function itemsWallScheduleSearchHide() {
  const bar = $("items-search");
  if (!bar) return;
  window.clearTimeout(itemsWallSearchHideTimer);
  if (!$("items-results")?.hidden) return;
  if (bar.contains(document.activeElement) || $("items-search-input")?.value) return;
  itemsWallSearchHideTimer = window.setTimeout(() => {
    if (
      !bar.contains(document.activeElement)
      && !$("items-search-input")?.value
      && $("items-results")?.hidden
    ) {
      bar.classList.remove("is-visible");
    }
  }, 700);
}

function itemsWallCloseRename() {
  const dialog = $("items-rename");
  if (!dialog) return;
  dialog.hidden = true;
  itemsWallRenameObject = null;
}

function itemsWallOpenRename(object) {
  const dialog = $("items-rename");
  const input = $("items-rename-input");
  if (!dialog || !input || !object) return;
  itemsWallRenameObject = object;
  input.value = itemsWallLabel(object);
  dialog.hidden = false;
  requestAnimationFrame(() => {
    input.focus({ preventScroll: true });
    input.select();
  });
}

async function itemsWallSaveRename() {
  const object = itemsWallRenameObject;
  const input = $("items-rename-input");
  if (!object || object.track_id == null || !input) return;
  const name = input.value.trim();
  if (!name) {
    toast("物品名称不能为空");
    input.focus();
    return;
  }
  const button = document.querySelector(".items-rename-save");
  if (button) button.disabled = true;
  try {
    const data = await api(`/api/objects/${encodeURIComponent(object.track_id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    if (!data.ok) throw new Error(data.error || "保存失败");
    object.label = data.object?.label || name;
    state.objects = state.objects.map((item) => (item.track_id === object.track_id ? object : item));
    itemsWallObjects = itemsWallObjects.map((item) => (item.track_id === object.track_id ? object : item));
    state.objectsSignature = objectSignature(state.objects);
    itemsWallApplyFilter();
    itemsWallCloseRename();
    toast("物品名称已保存", true);
  } catch (error) {
    toast(`保存失败：${error.message || error}`);
  } finally {
    if (button) button.disabled = false;
  }
}


function normalizeQueryCandidate(result) {
  if (!result) return null;
  let base = result;
  if (Array.isArray(result.events) && result.events.length) {
    base = { ...result.events[0], track_id: result.track_id, label: result.label || result.events[0].label };
  }
  const trackId = Number.parseInt(base.track_id, 10);
  if (!Number.isFinite(trackId)) return null;
  return {
    ...base,
    track_id: trackId,
    label: base.label || result.label || base.class_zh || "物品",
    crop_url: base.evidence_crop_url || base.crop_url || "",
    image_url: base.evidence_image_url || base.image_url || "",
    bbox_norm: Array.isArray(base.bbox_norm) ? base.bbox_norm : null,
    capture_id: Number.parseInt(base.capture_id, 10) || null,
    detection_id: Number.parseInt(base.detection_id, 10) || null,
  };
}

function itemsSearchEmpty(message) {
  const empty = $("items-results-empty");
  if (empty) {
    empty.hidden = !message;
    empty.textContent = message || "";
  }
}

function renderItemsResults(results) {
  const grid = $("items-results-grid");
  if (!grid) return;
  stopItemsResultsMotion();
  grid.innerHTML = "";
  itemsSearchResults = results;
  if (!results.length) {
    itemsSearchEmpty("没有找到匹配的物品");
    return;
  }
  itemsSearchEmpty("");
  const fragment = document.createDocumentFragment();
  results.forEach((result, index) => {
    const card = document.createElement("article");
    card.className = "result-card";
    card.tabIndex = 0;
    card.setAttribute("role", "button");
    card.setAttribute("aria-label", `${result.label || "物品"}，查看最后出现位置`);
    card.dataset.trackId = String(result.track_id);
    card.dataset.depth = (0.55 + ((result.track_id * 29 + index * 17) % 100) / 100 * 1.1).toFixed(2);
    card.style.setProperty("--result-delay", `${Math.min(0.6, index * 0.055).toFixed(3)}s`);
    const inner = document.createElement("div");
    inner.className = "result-card-inner";
    const image = result.crop_url || result.image_url;
    if (image) {
      const img = document.createElement("img");
      img.src = image;
      img.alt = result.label || "候选物品";
      img.loading = "lazy";
      img.decoding = "async";
      img.draggable = false;
      inner.appendChild(img);
    } else {
      const placeholder = document.createElement("span");
      placeholder.className = "result-card-placeholder";
      placeholder.textContent = "图片不可用";
      inner.appendChild(placeholder);
    }
    const name = document.createElement("span");
    name.className = "result-card-name";
    name.textContent = result.label || "物品";
    inner.appendChild(name);
    card.appendChild(inner);
    card.addEventListener("click", () => openLastSeen(result));
    card.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        openLastSeen(result);
      }
    });
    fragment.appendChild(card);
  });
  grid.appendChild(fragment);
  startItemsResultsMotion();
}

function startItemsResultsMotion() {
  stopItemsResultsMotion();
  const layer = $("items-results");
  if (!layer || layer.hidden) return;
  const cards = [...layer.querySelectorAll(".result-card")];
  if (!cards.length) return;
  const state = {
    cards,
    pointer: { x: 0, y: 0 },
    current: { x: 0, y: 0 },
    raf: 0,
    reduced: window.matchMedia("(prefers-reduced-motion: reduce)").matches,
    visible: !document.hidden,
  };
  itemsResultsMotion = state;
  const onMove = (event) => {
    if (state.reduced) return;
    state.pointer.x = (event.clientX / Math.max(1, window.innerWidth)) * 2 - 1;
    state.pointer.y = (event.clientY / Math.max(1, window.innerHeight)) * 2 - 1;
  };
  const onLeave = () => {
    state.pointer.x = 0;
    state.pointer.y = 0;
  };
  layer.addEventListener("pointermove", onMove);
  layer.addEventListener("pointerleave", onLeave);
  state.cleanup = () => {
    layer.removeEventListener("pointermove", onMove);
    layer.removeEventListener("pointerleave", onLeave);
  };
  if (state.reduced) {
    cards.forEach((card) => { card.style.transform = "none"; });
    return;
  }
  const tick = () => {
    state.raf = 0;
    if (!state.visible || layer.hidden) return;
    state.current.x += (state.pointer.x - state.current.x) * 0.07;
    state.current.y += (state.pointer.y - state.current.y) * 0.07;
    cards.forEach((card) => {
      const depth = Number.parseFloat(card.dataset.depth) || 1;
      const tx = state.current.x * 42 * depth;
      const ty = state.current.y * 30 * depth;
      card.style.transform = `translate3d(${tx.toFixed(2)}px, ${ty.toFixed(2)}px, 0)`;
    });
    state.raf = requestAnimationFrame(tick);
  };
  state.raf = requestAnimationFrame(tick);
}

function stopItemsResultsMotion() {
  const state = itemsResultsMotion;
  if (!state) return;
  if (state.raf) cancelAnimationFrame(state.raf);
  state.cleanup?.();
  itemsResultsMotion = null;
}

async function runItemsSearch(text) {
  const q = String(text || "").trim();
  if (!q) {
    closeItemsSearch();
    return;
  }
  if (itemsSearchBusy) return;
  itemsSearchBusy = true;
  itemsWallQuery = q;
  const layer = $("items-results");
  const grid = $("items-results-grid");
  $("items-search")?.classList.add("is-visible");
  if (layer) layer.hidden = false;
  const clearButton = $("items-search-clear");
  if (clearButton) clearButton.hidden = false;
  itemsSearchEmpty("");
  if (grid) grid.innerHTML = '<p class="items-results-empty">正在检索本地记忆…</p>';
  driftStop();
  try {
    const data = await api("/api/query", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: q }),
    });
    const raw = data.ok && Array.isArray(data.results) ? data.results : [];
    const results = [];
    const seen = new Set();
    raw.forEach((row) => {
      const candidate = normalizeQueryCandidate(row);
      if (!candidate || seen.has(candidate.track_id)) return;
      seen.add(candidate.track_id);
      results.push(candidate);
    });
    renderItemsResults(results);
  } catch (error) {
    renderItemsResults([]);
    itemsSearchEmpty("检索失败，请确认本地服务正常");
    toast(`检索失败：${error.message || error}`);
  } finally {
    itemsSearchBusy = false;
  }
}

function closeItemsSearch() {
  window.clearTimeout(itemsSearchTimer);
  const layer = $("items-results");
  if (layer) layer.hidden = true;
  stopItemsResultsMotion();
  itemsSearchResults = [];
  itemsSearchEmpty("");
  const input = $("items-search-input");
  if (input) input.value = "";
  const clearButton = $("items-search-clear");
  if (clearButton) clearButton.hidden = true;
  itemsWallQuery = "";
  if (itemsWallObjects.length) itemsWallApplyFilter();
}

function openLastSeen(result) {
  const dialog = $("last-seen");
  if (!dialog || !result) return;
  lastSeenResult = result;
  const time = $("last-seen-time");
  const timeValue = result.time_local || result.time_utc || "时间不可用";
  if (time) time.textContent = timeValue;
  const image = $("last-seen-image");
  const unavailable = $("last-seen-image-unavailable");
  const box = $("last-seen-bbox");
  const note = $("last-seen-bbox-note");
  const fullUrl = result.image_url || (result.capture_id ? `/api/captures/${result.capture_id}/image` : "");
  stopItemsResultsMotion();
  if (box) box.hidden = true;
  if (note) note.hidden = true;
  if (image) {
    image.hidden = true;
    image.removeAttribute("src");
    if (fullUrl) {
      image.onload = () => {
        image.hidden = false;
        if (unavailable) unavailable.hidden = true;
        const bbox = Array.isArray(result.bbox_norm) && result.bbox_norm.length === 4
          ? result.bbox_norm.map((value) => Math.max(0, Math.min(1, Number(value))))
          : null;
        if (bbox && box) {
          box.style.left = `${bbox[0] * 100}%`;
          box.style.top = `${bbox[1] * 100}%`;
          box.style.width = `${(bbox[2] - bbox[0]) * 100}%`;
          box.style.height = `${(bbox[3] - bbox[1]) * 100}%`;
          box.hidden = false;
          if (note) note.hidden = true;
        } else if (note) {
          note.hidden = false;
        }
      };
      image.onerror = () => {
        image.hidden = true;
        if (unavailable) unavailable.hidden = false;
        if (note) note.hidden = true;
      };
      image.src = fullUrl;
    } else if (unavailable) {
      unavailable.hidden = false;
    }
  }
  dialog.hidden = false;
}

function closeLastSeen() {
  const dialog = $("last-seen");
  if (dialog) dialog.hidden = true;
  lastSeenResult = null;
  if (!$("items-results")?.hidden) startItemsResultsMotion();
}

function initItemsTheme() {
  const root = document.documentElement;
  const button = $("items-theme-toggle");
  const moon = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M20 14.2A8.2 8.2 0 0 1 9.8 4a8.4 8.4 0 1 0 10.2 10.2Z"/></svg>';
  const sun = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><circle cx="12" cy="12" r="3.6"/><path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6 7 7M17 17l1.4 1.4M18.4 5.6 17 7M7 17l-1.4 1.4"/></svg>';
  const apply = (theme) => {
    const dark = theme === "dark";
    root.dataset.itemsTheme = dark ? "dark" : "light";
    if (button) {
      button.innerHTML = dark ? sun : moon;
      button.setAttribute("aria-label", dark ? "切换到日间版" : "切换到黑夜版");
      button.title = dark ? "日间版" : "黑夜版";
    }
  };
  apply(root.dataset.itemsTheme === "dark" ? "dark" : "light");
  button?.addEventListener("click", () => {
    const next = root.dataset.itemsTheme === "dark" ? "light" : "dark";
    apply(next);
    try { localStorage.setItem("findy-items-theme", next); } catch (error) { /* ignore */ }
  });
}

function initItems() {
  initItemsTheme();
  const dialog = $("item-dialog");
  dialog?.querySelectorAll("[data-item-close]").forEach((element) => {
    element.addEventListener("click", closeItemDetail);
  });
  const rename = $("items-rename");
  rename?.querySelectorAll("[data-rename-close]").forEach((element) => {
    element.addEventListener("click", itemsWallCloseRename);
  });
  $("items-rename-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    itemsWallSaveRename();
  });
  $("items-context-edit")?.addEventListener("click", () => {
    const object = itemsWallContextObject;
    itemsWallCloseContext();
    if (object) itemsWallOpenRename(object);
  });
  $("items-search-btn")?.addEventListener("click", () => {
    const value = $("items-search-input")?.value || "";
    itemsWallOpenSearch();
    if (value.trim()) runItemsSearch(value);
  });
  $("items-search-input")?.addEventListener("input", (event) => {
    const value = event.target.value;
    itemsWallQuery = value;
    window.clearTimeout(itemsSearchTimer);
    if (!value.trim()) {
      closeItemsSearch();
      return;
    }
    itemsSearchTimer = window.setTimeout(() => runItemsSearch(value), 380);
  });
  $("items-search-input")?.addEventListener("focus", () => {
    $("items-search")?.classList.add("is-visible");
  });
  $("items-search-input")?.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      window.clearTimeout(itemsSearchTimer);
      runItemsSearch(event.target.value);
    }
  });
  $("items-search-clear")?.addEventListener("click", () => {
    closeItemsSearch();
    itemsWallOpenSearch();
  });
  $("last-seen")?.querySelectorAll("[data-last-seen-close]").forEach((element) => {
    element.addEventListener("click", closeLastSeen);
  });

  const stage = $("drift-stage");
  stage?.addEventListener("pointermove", (event) => {
    const state = driftWallState;
    if (!state || state.reduced) return;
    const rect = stage.getBoundingClientRect();
    state.pointer.x = Math.max(-1, Math.min(1, ((event.clientX - rect.left) / Math.max(1, rect.width)) * 2 - 1));
    state.pointer.y = Math.max(-1, Math.min(1, ((event.clientY - rect.top) / Math.max(1, rect.height)) * 2 - 1));
  });
  stage?.addEventListener("pointerleave", () => {
    const state = driftWallState;
    if (!state) return;
    state.pointer.x = 0;
    state.pointer.y = 0;
    if (state.activeTile) {
      state.activeTile.classList.remove("is-active");
      state.activeTile = null;
    }
    state.hoveredCol = -1;
  });

  document.addEventListener("pointermove", (event) => {
    if (event.pointerType === "touch") return;
    const bar = $("items-search");
    if (!bar) return;
    if (event.clientY >= window.innerHeight * .55 || bar.contains(event.target)) {
      bar.classList.add("is-visible");
      window.clearTimeout(itemsWallSearchHideTimer);
    } else {
      itemsWallScheduleSearchHide();
    }
  });
  document.addEventListener("pointerdown", (event) => {
    const menu = $("items-context-menu");
    if (menu && !menu.hidden && !menu.contains(event.target)) itemsWallCloseContext();
  });
  window.addEventListener("resize", () => {
    window.clearTimeout(driftResizeTimer);
    driftResizeTimer = window.setTimeout(() => {
      if (itemsWallObjects.length) itemsWallApplyFilter();
    }, 180);
  });
  document.addEventListener("visibilitychange", () => {
    const state = driftWallState;
    if (!state) return;
    state.visible = !document.hidden;
    if (document.hidden) {
      driftStop();
    } else {
      state.running = true;
      state.lastTimestamp = 0;
      if (!state.reduced) driftSchedule();
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!$("last-seen")?.hidden) {
      closeLastSeen();
      return;
    }
    if (!$("items-rename")?.hidden) {
      itemsWallCloseRename();
      return;
    }
    if (!$("items-context-menu")?.hidden) {
      itemsWallCloseContext();
      return;
    }
    closeItemDetail();
  });
}

async function loadObjects() {
  let data;
  try {
    data = await api("/api/objects");
  } catch (error) {
    data = { ok: false };
  }
  const wall = $("objects");
  if (!data.ok) {
    if (wall) wall.innerHTML = '<p class="items-wall-empty">读取物品库失败，请确认本地服务正常</p>';
    return;
  }
  const objects = data.objects || [];
  state.objects = objects;
  const signature = objectSignature(objects);
  if (signature === state.objectsSignature && wall?.querySelector(".drift-tile")) {
    return;
  }
  state.objectsSignature = signature;
  itemsWallObjects = objects;
  itemsWallApplyFilter();
}

// ---------------- 首页 ----------------
function initHeroCarousel() {
  const hero = $("home-hero");
  if (!hero || hero.dataset.carouselBound) return;
  const slides = [...hero.querySelectorAll("[data-hero-slide]")];
  const dots = [...hero.querySelectorAll("[data-hero-dot]")];
  if (slides.length < 2 || dots.length < 2) return;
  hero.dataset.carouselBound = "1";
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  let index = 0;
  let timer = 0;

  const show = (next) => {
    index = (next + slides.length) % slides.length;
    slides.forEach((slide, slideIndex) => {
      slide.classList.toggle("is-active", slideIndex === index);
    });
    dots.forEach((dot, dotIndex) => {
      const active = dotIndex === index;
      dot.classList.toggle("is-active", active);
      dot.setAttribute("aria-pressed", String(active));
    });
  };

  const stop = () => {
    if (timer) window.clearInterval(timer);
    timer = 0;
  };

  const start = () => {
    stop();
    if (reduced.matches) return;
    timer = window.setInterval(() => show(index + 1), 6000);
  };

  dots.forEach((dot, dotIndex) => {
    dot.addEventListener("click", () => {
      show(dotIndex);
      start();
    });
  });
  hero.addEventListener("mouseenter", stop);
  hero.addEventListener("mouseleave", start);
  hero.addEventListener("focusin", stop);
  hero.addEventListener("focusout", (event) => {
    if (!hero.contains(event.relatedTarget)) start();
  });
  show(0);
  start();
}

// ---------------- 首页 · 今天 ----------------
const EVENT_KIND_LABEL = {
  created: "新建物品",
  matched: "关联到已有物品",
  pending: "灰区挂起待确认",
  link_confirmed: "确认关联",
  link_rejected: "拒绝关联并新建",
  merged: "合并物品",
  edited: "修改档案",
  archived: "归档物品",
  restored: "恢复物品",
};

function renderTodayStats(summary) {
  const box = $("home-today-stats");
  if (!box) return;
  const stats = [
    ["今日入库", summary.captures || 0, "帧抓拍"],
    ["见过物品", summary.items_seen || 0, "件"],
    ["新物品", summary.new_items || 0, "件"],
    ["待确认", summary.pending_links || 0, "次关联"],
  ];
  box.innerHTML = stats
    .map(
      ([label, value, unit]) => `
      <div class="home-today-stat">
        <span class="home-today-stat-label">${label}</span>
        <strong>${value}</strong>
        <span class="home-today-stat-unit">${unit}</span>
      </div>`
    )
    .join("");
}

function renderTodayItems(summary) {
  const box = $("home-today-items");
  if (!box) return;
  const items = summary.latest_items || [];
  if (!items.length) {
    box.innerHTML = '<p class="empty-note">今天还没有处理过带物品的抓拍</p>';
    return;
  }
  box.innerHTML = items
    .map(
      (item) => `
      <a class="home-today-item" href="/items">
        <img alt="${escapeHtml(item.label || "物品")}" loading="lazy" decoding="async"
             src="${escapeHtml(item.crop_url)}" data-fallback-class="today-thumb-broken" data-fallback-text="无图" />
        <span class="home-today-item-copy">
          <strong>${escapeHtml(item.label || "物品")}</strong>
          <span>${escapeHtml(item.time_local || "时间未知")} · ${sourceBadge(item.source_kind)}</span>
        </span>
      </a>`
    )
    .join("");
}

function renderTodayEvents(summary) {
  const box = $("home-today-events");
  if (!box) return;
  const events = summary.recent_events || [];
  if (!events.length) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  box.hidden = false;
  box.innerHTML = events
    .map(
      (event) => `
      <li class="home-today-event">
        <span class="home-today-event-kind">${escapeHtml(EVENT_KIND_LABEL[event.kind] || event.kind)}</span>
        <span>${escapeHtml(event.label || event.class_zh || "物品")}</span>
      </li>`
    )
    .join("");
}

async function loadTodaySummary() {
  const note = $("home-today-note");
  const dateEl = $("home-today-date");
  let data;
  try {
    data = await api("/api/summary/today");
  } catch (error) {
    data = { ok: false };
  }
  if (!data || !data.ok) {
    if (note) note.textContent = "读取今天的记录失败：本地服务不可用";
    return;
  }
  if (dateEl) dateEl.textContent = `（${data.date_local}）`;
  if (note) note.textContent = data.note || "按入库时间统计今天处理过的观察";
  renderTodayStats(data);
  renderTodayItems(data);
  renderTodayEvents(data);
}

async function loadLongTermMemory() {
  const box = $("home-memory-list");
  if (!box) return;
  let data;
  try {
    data = await api("/api/memory/events/long-term?limit=5");
  } catch (error) {
    data = { ok: false };
  }
  if (!data || !data.ok) {
    box.innerHTML = '<p class="empty-note">读取长期记忆失败：本地服务不可用</p>';
    return;
  }
  const events = data.events || [];
  if (!events.length) {
    box.innerHTML =
      '<p class="empty-note">还没有长期记忆：同一件物品两次确认移动的间隔超过阈值后，会出现在这里</p>';
    return;
  }
  box.innerHTML = events
    .map((event) => {
      const gap = Math.round(Number(event.gap_days || 0));
      const current = localDateLabel(event.moved_at_utc);
      const previous = event.gap_days
        ? localDateLabel(new Date(new Date(event.moved_at_utc).getTime() - event.gap_days * 86400000).toISOString())
        : "上次移动时间未知";
      const image = event.crop_url || event.image_url || "";
      const media = image
        ? `<img class="home-memory-thumb" src="${escapeHtml(image)}" alt="${escapeHtml(event.object_label || "物品")} 的观察证据" loading="lazy" data-fallback-class="home-memory-thumb-broken" data-fallback-text="无图" />`
        : '<span class="home-memory-thumb-broken">无图</span>';
      const preview = (event.preview_logs || [])[0];
      const logHtml = preview
        ? `<p class="home-memory-log">旧日志：${escapeHtml(preview.body || "")}${preview.link_kind === "time_window_near_previous_move" ? "（仅时间接近，未确认关联）" : ""}</p>`
        : "";
      return `
        <article class="home-memory-card" data-memory-event-id="${event.id}">
          ${media}
          <div class="home-memory-copy">
            <h3>时隔 ${gap} 天，${escapeHtml(event.object_label || "这件物品")}再次移动了</h3>
            <p class="home-memory-dates">上次移动：${escapeHtml(previous)} · 本次移动：${escapeHtml(current)}</p>
            <p class="home-memory-location">当前位置：${escapeHtml(event.to_region_name || "未知")}</p>
            ${logHtml}
            <div class="home-memory-actions">
              <a class="primary-link" href="/items?track=${event.object_id}">查看物品档案 →</a>
              <button type="button" class="memory-dismiss" data-memory-dismiss="${event.id}">不再提醒</button>
            </div>
          </div>
        </article>`;
    })
    .join("");
  box.querySelectorAll("[data-memory-dismiss]").forEach((button) => {
    button.addEventListener("click", async () => {
      const id = button.dataset.memoryDismiss;
      button.disabled = true;
      const resp = await api(`/api/memory/events/${id}/dismiss`, { method: "POST" });
      if (!resp || !resp.ok) {
        button.disabled = false;
        toast("关闭提醒失败");
        return;
      }
      await loadLongTermMemory();
    });
  });
}

async function loadHome() {
  const form = $("home-search-form");
  const input = $("home-search-input");
  if (form && !form.dataset.bound) {
    form.dataset.bound = "1";
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const q = (input?.value || "").trim();
      if (q) location.href = `/items?q=${encodeURIComponent(q)}`;
      else input?.focus();
    });
  }
  initHeroCarousel();
  await Promise.all([loadTodaySummary(), loadLongTermMemory()]);
}

// ---------------- 最近观察 · 按物品归类的移动记录 ----------------
function movementTime(value, timeSynced = true) {
  if (!timeSynced) return "时间未同步";
  const raw = String(value || "");
  if (/Z$|[+-]\d{2}:\d{2}$/.test(raw)) {
    const date = new Date(raw);
    if (!Number.isNaN(date.getTime())) {
      return `${date.getMonth() + 1}月${date.getDate()}日 ${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
    }
  }
  const parts = captureDateParts(raw);
  if (!parts) return "时间未知";
  return `${parts.month}月${parts.day}日 ${pad2(parts.hour)}:${pad2(parts.minute)}`;
}

function movementBadge(label, tone = "") {
  return `<span class="movement-badge${tone ? ` ${tone}` : ""}">${escapeHtml(label)}</span>`;
}

function movementEvidence(observation, label) {
  if (!observation) {
    return `<div class="movement-evidence"><span class="movement-evidence-empty">暂无截图</span></div>`;
  }
  const box = Array.isArray(observation.bbox_norm) ? observation.bbox_norm : null;
  let overlay = "";
  if (box && box.length >= 4) {
    const x1 = Math.max(0, Math.min(1, Number(box[0]) || 0));
    const y1 = Math.max(0, Math.min(1, Number(box[1]) || 0));
    const x2 = Math.max(0, Math.min(1, Number(box[2]) || 0));
    const y2 = Math.max(0, Math.min(1, Number(box[3]) || 0));
    overlay = `<span class="movement-box" style="left:${(x1 * 100).toFixed(2)}%;top:${(y1 * 100).toFixed(2)}%;width:${(Math.max(0.01, x2 - x1) * 100).toFixed(2)}%;height:${(Math.max(0.01, y2 - y1) * 100).toFixed(2)}%"></span>`;
  }
  const src = observation.image_url
    ? `<img src="${escapeHtml(observation.image_url)}" alt="${escapeHtml(label)}的原始观察截图" loading="lazy" decoding="async" data-fallback-class="movement-evidence-empty" data-fallback-text="截图不可用" />`
    : '<span class="movement-evidence-empty">暂无截图</span>';
  return `<div class="movement-evidence">${src}${overlay}</div>`;
}

function movementRoute(move) {
  const from = move.from_region_name || "未知位置";
  const to = move.to_region_name || "未知位置";
  return `${escapeHtml(from)}<span class="arrow" aria-hidden="true">→</span>${escapeHtml(to)}`;
}

function renderMoveList(card, moves, expanded) {
  const list = card.querySelector(".movement-list");
  if (!list) return;
  if (!moves.length) {
    list.innerHTML = '<li class="movement-empty">还没有确认的位置变化</li>';
    return;
  }
  list.innerHTML = moves
    .map(
      (move) => `<li class="movement-item">
        <span class="movement-item-time">${escapeHtml(movementTime(move.moved_at_utc, true))}</span>
        <span class="movement-item-route">${movementRoute(move)}</span>
        <span class="movement-item-confidence">${move.confidence != null ? `${Math.round(Number(move.confidence) * 100)}%` : "已确认身份"}</span>
      </li>`
    )
    .join("");
  const button = card.querySelector(".movement-expand");
  if (button) {
    button.textContent = expanded ? "收起移动历史" : "展开全部历史";
  }
}

function renderObserveItems(data) {
  const box = $("observe-items");
  if (!box) return;
  const items = data.items || [];
  const summary = $("movement-summary");
  const pendingPill = $("movement-pending-pill");
  if (summary) {
    summary.textContent = items.length
      ? `共 ${items.length} 件物品 · 按物品归类，同一位置重复观察不会生成移动记录`
      : "按物品归类 · 同一位置重复观察不会生成移动记录";
  }
  if (pendingPill) {
    const pending = Number(data.pending_identity_count || 0);
    pendingPill.hidden = !pending;
    pendingPill.textContent = pending ? `${pending} 条身份待确认` : "";
  }
  if (!items.length) {
    box.innerHTML = '<p class="empty-note">还没有可归到物品身份的观察记录，完成一次抓拍后这里会按物品展示</p>';
    return;
  }
  box.innerHTML = items
    .map((item) => {
      const first = item.first_observation;
      const last = item.last_observation;
      const inactive = item.lifecycle_status === "INACTIVE";
      const hero = inactive ? last || first : first || last;
      const heroLabel = inactive ? "最后一次出现" : "首次观察";
      const statusTone = inactive
        ? "is-inactive"
        : item.movement_status === "MOVING"
          ? "is-moving"
          : item.movement_status === "MOVED_STABLE"
            ? "is-moved"
            : "";
      const lifecycleText = inactive
        ? "已失效"
        : item.movement_status === "MOVING"
          ? "位置确认中"
          : item.movement_status === "MOVED_STABLE"
            ? "位置稳定"
            : "正常观察";
      const firstText = first
        ? `${movementTime(first.captured_at_utc, first.time_synced)} · ${first.region || "未分区"}`
        : "暂无首见记录";
      const lastText = last
        ? `${movementTime(last.captured_at_utc, last.time_synced)} · ${last.region || "未分区"}`
        : "暂无最后观察";
      const lastMoveText = item.last_move
        ? `${movementTime(item.last_move.moved_at_utc, true)} · ${item.last_move.to_region_name || "未知位置"}`
        : "从未移动";
      const inactiveNote = inactive
        ? `<p class="movement-inactive-note">该物品已超过失效阈值，且期间存在足够的有效观察机会 · 最后一次出现：${escapeHtml(lastText)} · 历史记录与首见证据均保留</p>`
        : "";
      const moveList =
        item.move_count > 0
          ? `<div class="movement-timeline-title"><span>移动历史（默认最近 3 条）</span><span>共 ${item.move_count} 次</span></div>
             <ul class="movement-list"></ul>
             ${item.moves_truncated ? '<button class="movement-expand" type="button" data-expand-object="' + item.object_id + '">展开全部历史</button>' : ""}`
          : '<p class="movement-empty">从未发生位置变化，只展示首次观察与当前最后观察</p>';
      return `<article class="movement-card" data-object-id="${item.object_id}">
        <div class="movement-card-head">
          <div class="movement-identity">
            ${hero?.crop_url ? `<img class="movement-avatar" src="${escapeHtml(hero.crop_url)}" alt="" loading="lazy" decoding="async" data-fallback-class="movement-avatar is-empty" data-fallback-text="物" />` : '<span class="movement-avatar is-empty" aria-hidden="true">物</span>'}
            <div>
              <h3 class="movement-title">${escapeHtml(item.label || item.class_zh || "物品")}</h3>
              <p class="movement-sub">Object ID ${escapeHtml(item.object_uid || `#${item.object_id}`)} · 共 ${item.sightings} 次有效观察</p>
            </div>
          </div>
          <div class="movement-badges">
            ${movementBadge(lifecycleText, statusTone)}
            ${movementBadge(`移动 ${item.move_count} 次`)}
          </div>
        </div>
        ${inactiveNote}
        <div class="movement-summary-grid">
          ${movementEvidence(hero, heroLabel)}
          <div class="movement-meta">
            <div class="movement-meta-row">
              <span class="movement-meta-label">首次观察（永久保留）</span>
              <span class="movement-meta-value">${escapeHtml(firstText)}</span>
            </div>
            <div class="movement-meta-row">
              <span class="movement-meta-label">最后观察位置</span>
              <span class="movement-meta-value">${escapeHtml(lastText)}</span>
            </div>
            <div class="movement-meta-row">
              <span class="movement-meta-label">最后移动</span>
              <span class="movement-meta-value">${escapeHtml(lastMoveText)}</span>
            </div>
            <div class="movement-stats">
              <span class="movement-stat">移动 <strong>${item.move_count}</strong> 次</span>
              <span class="movement-stat">首见 <strong>${escapeHtml(first ? movementTime(first.captured_at_utc, first.time_synced) : "—")}</strong></span>
            </div>
          </div>
        </div>
        ${moveList}
      </article>`;
    })
    .join("");

  box.querySelectorAll(".movement-card").forEach((card) => {
    const item = items.find((row) => String(row.object_id) === card.dataset.objectId);
    if (item && item.move_count) {
      card.dataset.moves = JSON.stringify(item.moves || []);
      renderMoveList(card, item.moves || [], false);
    }
  });
}

async function loadObserveItems() {
  const box = $("observe-items");
  if (!box) return;
  try {
    const data = await api("/api/observe/items?limit=100&move_limit=3");
    if (!data.ok) throw new Error(data.error || "读取失败");
    renderObserveItems(data);
  } catch (error) {
    box.innerHTML = '<p class="empty-note">读取物品移动记录失败，请确认本地服务正常</p>';
  }
}

async function expandMovementHistory(button) {
  const card = button.closest(".movement-card");
  const objectId = button.dataset.expandObject;
  if (!card || !objectId) return;
  const expanded = card.classList.toggle("is-expanded");
  if (!expanded) {
    renderMoveList(card, JSON.parse(card.dataset.moves || "[]"), false);
    button.textContent = "展开全部历史";
    return;
  }
  button.disabled = true;
  button.textContent = "正在读取…";
  try {
    const data = await api(`/api/objects/${encodeURIComponent(objectId)}/movements?move_limit=200`);
    if (!data.ok) throw new Error(data.error || "读取失败");
    renderMoveList(card, data.moves || [], true);
  } catch (error) {
    button.textContent = "读取失败，重试";
  } finally {
    button.disabled = false;
  }
}

function initMovementBoard() {
  $("observe-items")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-expand-object]");
    if (button) expandMovementHistory(button);
  });
}
function pad2(value) {
  return String(value).padStart(2, "0");
}

function captureDateParts(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?/.exec(
    String(value || "")
  );
  if (!match) return null;
  return {
    year: Number(match[1]),
    month: Number(match[2]),
    day: Number(match[3]),
    hour: Number(match[4] || 0),
    minute: Number(match[5] || 0),
    second: Number(match[6] || 0),
  };
}

function captureTimestamp(capture) {
  if (!capture || capture.time_synced === false) return Number.NEGATIVE_INFINITY;
  const parts = captureDateParts(capture.captured_at_local || capture.captured_at_utc);
  if (!parts) return Number.NEGATIVE_INFINITY;
  return new Date(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second).getTime();
}

function timelineDayKey(capture) {
  if (!capture || capture.time_synced === false) return "unsynced";
  const parts = captureDateParts(capture.captured_at_local || capture.captured_at_utc);
  if (!parts) return "unsynced";
  return `${parts.year}-${pad2(parts.month)}-${pad2(parts.day)}`;
}

function timelineDayMeta(key) {
  if (key === "unsynced") return { main: "时间未同步", sub: "设备时间不可用" };
  const parts = captureDateParts(key);
  if (!parts) return { main: "时间未知", sub: "日期不可用" };
  const date = new Date(parts.year, parts.month - 1, parts.day);
  const weekday = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"][date.getDay()];
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const diff = Math.round((today.getTime() - date.getTime()) / 86400000);
  if (diff === 0) return { main: "今天", sub: `${parts.month}月${parts.day}日 · ${weekday}` };
  if (diff === 1) return { main: "昨天", sub: `${parts.month}月${parts.day}日 · ${weekday}` };
  return { main: `${parts.month}月${parts.day}日`, sub: `${parts.year} · ${weekday}` };
}

function timelineClock(capture) {
  if (!capture || capture.time_synced === false) {
    return { text: "时间未同步", iso: "", unsynced: true };
  }
  const parts = captureDateParts(capture.captured_at_local || capture.captured_at_utc);
  if (!parts) return { text: "时间未知", iso: "", unsynced: true };
  return {
    text: `${pad2(parts.hour)}:${pad2(parts.minute)}:${pad2(parts.second)}`,
    iso: capture.captured_at_utc || capture.captured_at_local || "",
    unsynced: false,
  };
}

function timelineSourceBadge(kind) {
  const key = ["esp32", "replay", "upload", "android", "webcam"].includes(kind) ? kind : "unknown";
  const text = {
    esp32: "来自 · ESP32",
    replay: "来自 · 图片回放",
    upload: "来自 · 上传图片",
    webcam: "来自 · 摄像头",
    unknown: "来源未知",
  }[key];
  const title = key === "esp32" ? "真实设备采集" : `采集来源：${text}`;
  return `<span class="source-badge src-${key}" title="${title}">${text}</span>`;
}

function timelineEvidenceBoxes(detections) {
  return (detections || [])
    .map((detection) => {
      const box = detection.bbox_norm;
      if (!Array.isArray(box) || box.length < 4) return "";
      const x1 = Math.max(0, Math.min(1, Number(box[0]) || 0));
      const y1 = Math.max(0, Math.min(1, Number(box[1]) || 0));
      const x2 = Math.max(0, Math.min(1, Number(box[2]) || 0));
      const y2 = Math.max(0, Math.min(1, Number(box[3]) || 0));
      const width = Math.max(0.01, x2 - x1);
      const height = Math.max(0.01, y2 - y1);
      const ambiguous = detection.link_status === "ambiguous" ? " is-ambiguous" : "";
      const label = `${detection.class_zh || "物品"} ${Math.round((Number(detection.confidence) || 0) * 100)}%`;
      return `<span class="timeline-evidence-box${ambiguous}" style="left:${(x1 * 100).toFixed(2)}%;top:${(y1 * 100).toFixed(2)}%;width:${(width * 100).toFixed(2)}%;height:${(height * 100).toFixed(2)}%" title="${escapeHtml(label)}"></span>`;
    })
    .join("");
}

function timelineDetectionList(detections) {
  if (!detections?.length) {
    return '<p class="timeline-detail-empty">这一帧没有识别到词表内物品</p>';
  }
  return `<ul class="timeline-detections">${detections
    .map((detection) => {
      const label = escapeHtml(detection.class_zh || "物品");
      const meta = [
        detection.region || "未分区",
        linkStatusLabel(detection.link_status),
        detection.link_score != null ? `关联分 ${Number(detection.link_score).toFixed(2)}` : "",
      ]
        .filter(Boolean)
        .join(" · ");
      const thumb = detection.crop_url
        ? `<img class="timeline-detection-thumb" src="${escapeHtml(detection.crop_url)}" alt="" loading="lazy" decoding="async" data-fallback-class="timeline-detection-thumb is-empty" data-fallback-text="无图" />`
        : '<span class="timeline-detection-thumb is-empty" aria-hidden="true"></span>';
      return `<li class="timeline-detection">
        ${thumb}
        <span class="timeline-detection-copy">
          <strong>${label}</strong>
          <span>${escapeHtml(meta)}</span>
        </span>
        <span class="timeline-detection-score">${Math.round((Number(detection.confidence) || 0) * 100)}%</span>
      </li>`;
    })
    .join("")}</ul>`;
}

function buildTimelineDetail(capture, detail) {
  const detections = detail?.detections || [];
  const media = detail?.capture || {};
  const width = Number(media.width || capture.width || 0);
  const height = Number(media.height || capture.height || 0);
  const imageUrl = capture.image_url || media.image_url || capture.thumbnail_url || "";
  const count = capture.detections_count ?? detections.length;
  const boxes = imageUrl ? timelineEvidenceBoxes(detections) : "";
  const note = `抓拍 #${capture.id} · ${width && height ? `${width} × ${height}` : "本地图像"}`;
  const image = imageUrl
    ? `<img class="timeline-evidence-img" data-src="${escapeHtml(imageUrl)}" alt="抓拍 #${capture.id} 的完整画面" loading="lazy" decoding="async" data-fallback-class="timeline-evidence-empty" data-fallback-text="图像不可用" />`
    : '<span class="timeline-evidence-empty">图像不可用</span>';
  return `<div class="timeline-detail-inner">
    <div class="timeline-evidence">
      <div class="timeline-evidence-frame">
        ${image}
        <div class="timeline-evidence-boxes" aria-hidden="true">${boxes}</div>
      </div>
      <div class="timeline-evidence-caption">
        <span>抓拍证据</span>
        <span>${width && height ? `${width} × ${height}` : "本地图像"}</span>
      </div>
    </div>
    <div class="timeline-detail-body">
      <div class="timeline-detail-head">
        <strong>识别证据</strong>
        <span>${count} 个物品</span>
      </div>
      ${timelineDetectionList(detections)}
      <div class="timeline-detail-actions">
        <span class="timeline-detail-note">${escapeHtml(note)}</span>
        <a class="timeline-detail-link" href="/observe?capture=${encodeURIComponent(capture.id)}">打开完整观察 →</a>
      </div>
    </div>
  </div>`;
}

function buildTimelineEvent(capture, detail, isLatest, delay, enter) {
  const detections = detail?.detections || [];
  const labels = [...new Set(detections.map((detection) => detection.class_zh).filter(Boolean))];
  const zones = [...new Set(detections.map((detection) => detection.region).filter(Boolean))];
  const count = capture.detections_count ?? detections.length;
  const clock = timelineClock(capture);
  const objects = labels.length
    ? `${labels
        .slice(0, 3)
        .map((label) => `<span class="timeline-object">${escapeHtml(label)}</span>`)
        .join("")}${
        labels.length > 3 ? `<span class="timeline-object is-more">+${labels.length - 3}</span>` : ""
      }`
    : '<span class="timeline-object is-empty">无识别结果</span>';
  const summary = labels.length
    ? `${zones.length ? `${zones.slice(0, 2).join(" / ")} · ` : ""}${count} 个识别结果`
    : "这一帧没有识别到词表内物品";
  const thumb = capture.thumbnail_url
    ? `<img class="timeline-thumb" src="${escapeHtml(capture.thumbnail_url)}" alt="抓拍 #${capture.id} 缩略图" loading="lazy" decoding="async" data-fallback-class="timeline-thumb-empty" data-fallback-text="无图" />`
    : '<span class="timeline-thumb-empty">无图</span>';
  const event = document.createElement("li");
  event.className = `timeline-event${isLatest ? " is-latest" : ""}${enter ? " is-entering" : ""}`;
  if (enter) event.style.setProperty("--enter-delay", `${delay}ms`);
  event.innerHTML = `
    <span class="timeline-node" aria-hidden="true"></span>
    <div class="timeline-entry">
      <button class="timeline-event-card" type="button" aria-expanded="false" aria-controls="timeline-detail-${capture.id}">
        <span class="timeline-thumb-wrap">
          ${thumb}
          ${isLatest ? '<span class="timeline-latest-mark">最新</span>' : ""}
        </span>
        <span class="timeline-event-body">
          <span class="timeline-event-top">
            <time class="timeline-clock${clock.unsynced ? " is-unsynced" : ""}"${
              clock.iso ? ` datetime="${escapeHtml(clock.iso)}"` : ""
            }>${escapeHtml(clock.text)}</time>
            ${timelineSourceBadge(capture.source_kind)}
            <span class="timeline-capture-id">#${capture.id}</span>
          </span>
          <span class="timeline-objects">${objects}</span>
          <span class="timeline-event-summary">${escapeHtml(summary)}</span>
        </span>
        <span class="timeline-chevron" aria-hidden="true">⌄</span>
      </button>
      <div class="timeline-detail" id="timeline-detail-${capture.id}" role="region" aria-label="抓拍 #${capture.id} 识别证据" hidden>
        ${buildTimelineDetail(capture, detail)}
      </div>
    </div>`;
  event.querySelector(".timeline-event-card")?.addEventListener("click", (clickEvent) => {
    toggleTimelineEvent(clickEvent.currentTarget);
  });
  return event;
}

function closeTimelineEvent(event) {
  const button = event?.querySelector(".timeline-event-card");
  const detail = event?.querySelector(".timeline-detail");
  if (!button || !detail) return;
  button.setAttribute("aria-expanded", "false");
  event.classList.remove("is-open");
  detail.hidden = true;
}

function toggleTimelineEvent(button) {
  const event = button?.closest(".timeline-event");
  const detail = event?.querySelector(".timeline-detail");
  if (!event || !detail) return;
  const opening = button.getAttribute("aria-expanded") !== "true";
  if (opening) {
    document.querySelectorAll("#timeline .timeline-event.is-open").forEach((other) => {
      if (other !== event) closeTimelineEvent(other);
    });
  }
  button.setAttribute("aria-expanded", String(opening));
  event.classList.toggle("is-open", opening);
  detail.hidden = !opening;
  if (opening) {
    detail.querySelectorAll("img[data-src]").forEach((image) => {
      if (!image.getAttribute("src")) image.setAttribute("src", image.dataset.src);
    });
  }
}

function renderTimeline(captures, details) {
  const box = $("timeline");
  if (!box) return;
  const detailById = new Map();
  captures.forEach((capture, index) => detailById.set(capture.id, details[index] || null));
  const ordered = [...captures].sort((a, b) => captureTimestamp(b) - captureTimestamp(a));
  const groups = new Map();
  ordered.forEach((capture) => {
    const key = timelineDayKey(capture);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(capture);
  });
  const enter = !state.timelineEntered;
  const fragment = document.createDocumentFragment();
  let order = 0;
  groups.forEach((items, key) => {
    const meta = timelineDayMeta(key);
    const section = document.createElement("section");
    section.className = "timeline-day";
    const head = document.createElement("h2");
    head.className = `timeline-day-head${enter ? " is-entering" : ""}`;
    if (enter) head.style.setProperty("--enter-delay", `${100 + order * 55}ms`);
    head.innerHTML = `<span class="timeline-day-main">${escapeHtml(meta.main)}</span>
      <span class="timeline-day-sub">${escapeHtml(meta.sub)}</span>
      <span class="timeline-day-count">${items.length} 次观察</span>`;
    const list = document.createElement("ol");
    list.className = "timeline-events";
    items.forEach((capture) => {
      const isLatest = order === 0;
      list.appendChild(buildTimelineEvent(capture, detailById.get(capture.id), isLatest, 140 + order * 55, enter));
      order += 1;
    });
    section.append(head, list);
    fragment.appendChild(section);
  });
  box.replaceChildren(fragment);
  box.querySelectorAll(".timeline-day-head.is-entering, .timeline-event.is-entering").forEach((element) => {
    element.addEventListener("animationend", () => element.classList.remove("is-entering"), {
      once: true,
    });
  });
  state.timelineEntered = true;
  const end = $("timeline-end");
  if (end) end.hidden = false;
}

function renderTimelineEmpty(message, detail) {
  const box = $("timeline");
  if (!box) return;
  const end = $("timeline-end");
  if (end) end.hidden = true;
  box.innerHTML = `<div class="timeline-empty">
    <span class="timeline-empty-mark" aria-hidden="true"></span>
    <div><p>${escapeHtml(message)}</p><span>${escapeHtml(detail)}</span></div>
  </div>`;
}

async function loadTimeline() {
  const data = await api("/api/captures?limit=12");
  const box = $("timeline");
  if (!box) return;
  if (!data.ok) {
    state.timelineSignature = null;
    renderTimelineEmpty("读取历史抓拍失败", "请确认本地服务正常后稍后重试");
    return;
  }
  const captures = data.captures || [];
  setText("timeline-count", `${captures.length} 帧`);
  if (!captures.length) {
    state.timelineSignature = "";
    renderTimelineEmpty("还没有抓拍记录", "先去最近观察抓拍一张");
    return;
  }

  const signature = captures
    .map((capture) => `${capture.id}:${capture.detections_count ?? 0}:${capture.thumbnail_url || ""}`)
    .join("|");
  if (signature === state.timelineSignature) return;

  const details = await Promise.all(
    captures.map(async (capture) => {
      try {
        const detail = await api(`/api/captures/${capture.id}`);
        return detail.ok ? detail : null;
      } catch (error) {
        return null;
      }
    })
  );
  state.timelineSignature = signature;
  renderTimeline(captures, details);
  const end = $("timeline-end");
  if (end) end.textContent = captures.length < 12 ? "已加载全部记录" : "显示最近 12 条观察";
}

// ---------------- 页面初始化 ----------------
async function loadLongObserve() {
  const box = $("long-observe");
  if (!box) return;
  try {
    const data = await api("/api/long-observe");
    if (!data.ok) throw new Error("状态不可用");
    const phase = data.phase === "5s" ? "5 秒阶段" : "2 秒阶段";
    setText("long-phase", `${phase} · 第 ${data.frames || 0} 帧`);
    const when = data.latest_frame_at ? new Date(data.latest_frame_at) : null;
    setText("long-latest-time", when ? when.toLocaleString("zh-CN", { hour12: false }) : "—");
    setText("long-frames", Number(data.frames || 0).toLocaleString("zh-CN"));
    setText("long-errors", String(data.errors || 0));
    setText("long-storage", `${Number(data.megabytes || 0).toFixed(1)} MB`);
    const pct = Math.round(Number(data.progress || 0) * 100);
    setText("long-progress", `${pct}% · ${Number(data.elapsed_hours || 0).toFixed(1)}h`);
    const bar = $("long-progress-bar");
    if (bar) bar.style.width = `${pct}%`;
    const cloud = data.cloud?.[data.phase] || {};
    setText("long-cloud-calls", `${cloud.calls || 0} 次`);
    setText("long-cloud-cost", `¥${Number(cloud.cost_cny || 0).toFixed(3)}`);
    const image = $("long-latest-image");
    const noImage = $("long-no-image");
    if (image && data.latest_image_url) {
      image.src = data.latest_image_url;
      image.hidden = false;
      if (noImage) noImage.hidden = true;
    } else {
      if (image) image.hidden = true;
      if (noImage) noImage.hidden = false;
    }
  } catch (error) {
    setText("long-phase", "读取失败");
  }
}

function initObserve() {
  const captureBtn = $("capture-btn");
  if (captureBtn) captureBtn.onclick = doCapture;
  const autoBtn = $("auto-btn");
  if (autoBtn) autoBtn.onclick = toggleAuto;
  const detailBtn = $("observe-detail-btn");
  if (detailBtn) {
    detailBtn.addEventListener("click", () => {
      const summarize = $("summary-trigger");
      openSummary(true);
      summarize?.focus({ preventScroll: true });
    });
  }
  bindSummaryOverlay();
  initMovementBoard();
}

function initSearch() {
  const form = $("query-form");
  if (form) {
    form.onsubmit = (e) => {
      e.preventDefault();
      runQuery();
    };
  }
  $("filter-categories")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-filter-category]");
    if (!button) return;
    state.searchCategory = button.dataset.filterCategory || "all";
    renderSearchItems();
  });
  $("filter-ranges")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-filter-range]");
    if (!button || button.disabled) return;
    state.searchRange = button.dataset.filterRange || "all";
    renderSearchItems();
  });
}

function restartSearchEntrance() {
  document.querySelectorAll(".search-page .search-reveal, .search-page .wm-enter").forEach((el) => {
    el.style.animation = "none";
    void el.offsetWidth;
    el.style.animation = "";
  });
}

function restartWarmEntrance() {
  document.querySelectorAll(".app-main .wm-enter").forEach((el) => {
    el.style.animation = "none";
    void el.offsetWidth;
    el.style.animation = "";
  });
}

function restartTimelineEntrance() {
  const nodes = document.querySelectorAll("#timeline .timeline-day-head, #timeline .timeline-event");
  nodes.forEach((el) => {
    el.style.animation = "none";
  });
  void document.body.offsetWidth;
  nodes.forEach((el) => {
    el.style.animation = "";
  });
}

window.addEventListener("pageshow", (event) => {
  if (!event.persisted) return;
  if (PAGE === "search") {
    restartSearchEntrance();
    return;
  }
  restartWarmEntrance();
  if (PAGE === "timeline") restartTimelineEntrance();
  if (PAGE === "items") animateGridRows();
});

// ---------------- 存储与记忆设置 ----------------
function formatBytes(value) {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = Math.max(0, Number(value) || 0);
  for (const unit of units) {
    if (size < 1024 || unit === units[units.length - 1]) {
      return unit === "B" ? `${Math.round(size)} B` : `${size.toFixed(1)} ${unit}`;
    }
    size /= 1024;
  }
  return `${size.toFixed(1)} GB`;
}

async function loadStorageSettings() {
  const usage = $("storage-usage");
  let data;
  try {
    data = await api("/api/memory/storage");
  } catch (error) {
    data = { ok: false };
  }
  if (!data || !data.ok) {
    if (usage) usage.textContent = "读取存储设置失败：本地服务不可用";
    return;
  }
  const storage = data.storage || {};
  const percent = Math.max(0, Math.min(1, Number(storage.percent_used) || 0));
  setText("storage-used", formatBytes(storage.used_storage_bytes));
  setText("storage-max", formatBytes(storage.max_storage_bytes));
  setText("storage-left", formatBytes(storage.remaining_storage_bytes));
  setText("storage-samples", String(storage.sample_count ?? "—"));
  if (usage) {
    usage.textContent = storage.over_quota
      ? `已超出额度：当前保留的样本仍可查看，但新的位置学习样本会更快淘汰旧样本`
      : `位置学习正在使用 ${formatBytes(storage.used_storage_bytes)} / ${formatBytes(storage.max_storage_bytes)}（${Math.round(percent * 100)}%）`;
  }
  const fill = $("storage-bar-fill");
  if (fill) fill.style.width = `${Math.min(100, percent * 100)}%`;
  const warning = $("storage-warning");
  if (warning) {
    warning.hidden = !storage.warning;
    warning.textContent = storage.over_quota ? "已超出额度" : "接近上限";
  }
  const input = $("storage-mb");
  if (input) input.value = String(Math.round((storage.max_storage_bytes || 0) / (1024 * 1024)));
  const note = $("storage-note");
  if (note && storage.warning) {
    note.textContent =
      "已接近或超过位置学习额度：系统会按 FIFO 淘汰最早的位置学习样本；物品档案、用户日志、日志图片和最后一次确认证据不会被清理";
  }
}

function initSettings() {
  const form = $("storage-form");
  if (form && !form.dataset.bound) {
    form.dataset.bound = "1";
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const mb = Number.parseInt($("storage-mb")?.value || "", 10);
      if (!Number.isFinite(mb) || mb < 1) {
        toast("额度至少 1 MB");
        return;
      }
      const resp = await api("/api/memory/storage", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ max_storage_bytes: mb * 1024 * 1024 }),
      });
      if (!resp || !resp.ok) {
        toast(`保存失败：${resp?.detail || resp?.error || "未知错误"}`);
        return;
      }
      toast(`额度已设置为 ${mb} MB`, true);
      await loadStorageSettings();
    });
  }
  const reset = $("storage-reset");
  if (reset && !reset.dataset.bound) {
    reset.dataset.bound = "1";
    reset.addEventListener("click", async () => {
      const current = await api("/api/memory/storage");
      const defaultBytes = current?.storage?.default_storage_bytes;
      if (!defaultBytes) {
        toast("读取默认额度失败");
        return;
      }
      const resp = await api("/api/memory/storage", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ max_storage_bytes: defaultBytes }),
      });
      if (!resp || !resp.ok) {
        toast("恢复默认额度失败");
        return;
      }
      toast("已恢复默认额度", true);
      await loadStorageSettings();
    });
  }
  const backupButton = $("backup-now");
  if (backupButton && !backupButton.dataset.bound) {
    backupButton.dataset.bound = "1";
    backupButton.addEventListener("click", async () => {
      backupButton.disabled = true;
      const resp = await api("/api/backup", { method: "POST" });
      backupButton.disabled = false;
      if (!resp || !resp.ok) {
        toast(`备份失败：${resp?.detail || resp?.error || "未知错误"}`);
        return;
      }
      toast("本地备份已创建", true);
      await loadStorageSettings();
      await loadBackupStatus();
    });
  }
}

async function loadBackupStatus() {
  const status = $("backup-status");
  if (!status) return;
  const data = await api("/api/backup/list");
  if (!data || !data.ok) {
    status.textContent = "读取备份列表失败";
    return;
  }
  const backups = data.backups || [];
  if (!backups.length) {
    status.textContent = "还没有备份";
    return;
  }
  const latest = backups[0];
  status.textContent = `最近备份：${localDateLabel(latest.created_at_utc)} · 共 ${backups.length} 份`;
}

async function loadPageData() {
  if (PAGE === "home") {
    await loadHome();
    return;
  }
  if (PAGE === "observe") {
    const params = new URLSearchParams(location.search);
    const requested = Number.parseInt(params.get("capture") || "", 10);
    if (Number.isFinite(requested) && requested > 0) {
      const ok = await showCapture(requested);
      if (!ok) await loadLatestCapture();
    } else {
      await loadLatestCapture();
    }
    await loadObserveItems();
    return;
  }
  if (PAGE === "search") {
    await loadSearchBase();
    const params = new URLSearchParams(location.search);
    const q = params.get("q");
    const input = $("query-input");
    if (q && input) input.value = q;
    if (q && params.get("autorun") === "1") {
      await runQuery(q);
      history.replaceState(null, "", `/search?q=${encodeURIComponent(q)}`);
    }
    return;
  }
  if (PAGE === "items") {
    await loadObjects();
    const params = new URLSearchParams(location.search);
    const initialQuery = (params.get("q") || "").trim();
    if (initialQuery) {
      const searchInput = $("items-search-input");
      if (searchInput) searchInput.value = initialQuery;
      runItemsSearch(initialQuery);
    }
    const trackId = Number.parseInt(params.get("track") || "", 10);
    if (Number.isFinite(trackId) && trackId > 0) {
      await openItemDetail(trackId, document.body);
    }
    return;
  }
  if (PAGE === "settings") {
    await loadStorageSettings();
    await loadBackupStatus();
    return;
  }
  if (PAGE === "timeline") {
    await loadTimeline();
  }
}

async function initPage() {
  document.addEventListener(
    "error",
    (event) => {
      if (!(event.target instanceof HTMLImageElement)) return;
      const image = event.target;
      const fallbackClass = image.dataset.fallbackClass;
      if (fallbackClass) {
        const fallback = document.createElement("span");
        fallback.className = fallbackClass;
        fallback.textContent = image.dataset.fallbackText || "无图";
        image.replaceWith(fallback);
      } else {
        image.classList.add("is-broken");
      }
    },
    true
  );
  initNav();
  if (PAGE === "observe") initObserve();
  if (PAGE === "search") initSearch();
  if (PAGE === "items") initItems();
  if (PAGE === "settings") initSettings();
  await loadStatus();
  await loadPageData();

  setInterval(async () => {
    await loadStatus();
    if (PAGE === "home") await loadTodaySummary();
    if (PAGE === "home") await loadLongTermMemory();
    if (PAGE === "items") await loadObjects();
    if (!state.autoRunning) return;
    if (PAGE === "observe") {
      await loadLatestCapture();
      await loadObserveItems();
    }
    if (PAGE === "timeline") await loadTimeline();
  }, 6000);
}

document.addEventListener("DOMContentLoaded", initPage);
