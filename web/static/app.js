const PAGE = document.body.dataset.page || "observe";

const state = {
  status: null,
  currentCapture: null,
  autoRunning: false,
  warmupDone: false,
  busy: false,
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
    esp32: "设备",
    esp32_serial: "设备",
    replay: "回放",
    upload: "上传",
    android: "手机",
    webcam: "摄像头",
    unknown: "未知",
  }[kind] || "未知";
}

function sourceBadge(kind) {
  const key = kind === "esp32_serial"
    ? "esp32"
    : ["esp32", "replay", "upload", "android", "webcam"].includes(kind) ? kind : "unknown";
  return `<span class="source-badge src-${key}">${sourceLabel(kind)}</span>`;
}

function sourceName(kind) {
  return {
    esp32: "设备",
    esp32_serial: "USB 相机",
    replay: "图片回放",
    upload: "上传图片",
    android: "Android 手机",
    webcam: "本机摄像头",
    unknown: "未知来源",
  }[kind] || "未知来源";
}

function isRealDeviceSource(kind) {
  return kind === "esp32" || kind === "esp32_serial";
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
  if (isRealDeviceSource(type)) {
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
      '';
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

// 采集源徽标：真实来源只由后端状态推导，接口不可用/未知时如实显示“未知/未验证”
function observeSourceInfo() {
  const capKind = state.currentCapture?.capture?.source_kind;
  const type = capKind || state.status?.source?.type || "unknown";
  const device = deviceState?.status?.device || state.observeDevice;
  if (isRealDeviceSource(type)) {
    const online = !!device?.online;
    return { text: online ? "在线" : "未连接", cls: online ? "src-esp32" : "src-unknown" };
  }
  if (type === "replay") return { text: "回放", cls: "src-replay" };
  if (type === "upload") return { text: "上传", cls: "src-upload" };
  if (type === "webcam") return { text: "相机", cls: "src-unknown" };
  if (type === "android") return { text: "手机", cls: "src-android" };
  return { text: "未知", cls: "src-unknown" };
}

function renderObserveSourceBadge() {
  const source = $("observe-feature-source");
  if (!source) return;
  const info = observeSourceInfo();
  source.className = `source-badge ${info.cls}`;
  source.textContent = info.text;
}

function detectionChips(cap, detection) {
  const chips = [];
  const privacy = cap?.privacy_status;
  let methods = [];
  if (cap?.privacy && Array.isArray(cap.privacy.methods)) {
    methods = cap.privacy.methods;
  } else if (typeof cap?.privacy_json === "string") {
    try {
      const parsed = JSON.parse(cap.privacy_json);
      methods = Array.isArray(parsed?.methods) ? parsed.methods : [];
    } catch (error) {
      methods = [];
    }
  }
  const deviceMasked = methods.some((m) => /device/i.test(String(m)))
    || !!cap?.privacy?.device_masked
    || !!detection?.privacy_device_masked;
  const recognition = detection?.recognition_status;
  if (recognition === "recognized") chips.push(["已识别", "is-ok"]);
  else if (recognition === "unknown" || recognition === "uncertain") {
    chips.push(["不确定", "is-warn"]);
  } else if (recognition) chips.push([`识别 ${recognition}`, ""]);
  else chips.push(["识别未返回", ""]);
  const identity = detection?.identity_status;
  let identityChip = null;
  if (identity === "confirmed") identityChip = ["已关联物品", "is-ok"];
  else if (identity === "candidate") identityChip = ["待确认", "is-warn"];
  else if (identity === "unresolved" || identity === "rejected") identityChip = ["未确认", ""];
  else if (detection?.link_status) identityChip = [linkStatusLabel(detection.link_status), detection.link_status === "matched" ? "is-ok" : "is-warn"];
  if (identityChip) chips.push(identityChip);
  const confidence = Number(detection?.confidence);
  if (Number.isFinite(confidence) && confidence > 0) {
    chips.push([`置信度 ${Math.round(confidence * 100)}%`, confidence < 0.7 ? "is-warn" : ""]);
  }
  return chips
    .map(([text, cls]) => `<span class="observe-chip${cls ? ` ${cls}` : ""}">${escapeHtml(text)}</span>`)
    .join("");
}

function renderObserveFeature(cap, detections) {
  const list = $("observe-detected-list");
  const count = $("observe-detected-count");
  const time = $("observe-time");
  const zone = $("observe-zone");
  const id = $("observe-capture-id");

  if (!cap) {
    if (list) list.innerHTML = '<span class="muted small">还没有检测结果</span>';
    if (count) count.textContent = "—";
    if (time) time.textContent = "还没有抓拍记录";
    if (zone) zone.textContent = "点击“立即观察一次”开始记录";
    if (id) id.textContent = "—";
    renderObserveSourceBadge();
    return;
  }

  if (time) time.textContent = observeTimeLabel(cap);
  if (zone) {
    const zones = [...new Set((detections || []).map((d) => d.region).filter(Boolean))];
    zone.textContent = zones.length ? zones.slice(0, 2).join(" / ") : "";
  }
  if (id) id.textContent = `#${cap.id}`;
  if (count) count.textContent = `${(detections || []).length} 个`;
  renderObserveSourceBadge();
  const privacy = $("stage-privacy");
  if (privacy) privacy.hidden = true;
  const superres = $("stage-superres");
  if (superres) superres.hidden = true;
  if (!list) return;
  if (!detections?.length) {
    list.innerHTML = '<span class="muted small">这一帧没有识别到词表内物品</span>';
    return;
  }
  list.innerHTML = detections
    .map((detection) => {
      const label = escapeHtml(detection.class_zh || detection.category || "物品");
      const thumb = detection.crop_url || detection.observation_uid
        ? `<img src="${escapeHtml(detection.crop_url || `/api/v2/observations/${encodeURIComponent(detection.observation_uid)}/crop`)}" alt="" loading="lazy" decoding="async" />`
        : '<span class="is-empty">无图</span>';
      const chips = detectionChips(cap, detection);
      return `<span class="observe-object">
        ${thumb}
        <span class="observe-object-copy">
          <strong>${label}</strong>
          <span>${escapeHtml(detection.region || detection.region_name || "未分区")}</span>
          <span class="observe-object-chips">${chips}</span>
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
    const liveService = data.v8?.capture || data.service || {};
    state.autoRunning = !!liveService.running;

    const stats = data.pipeline?.stats || {};
    const v8 = data.v8 || {};
    const activeObjects = v8.objects ?? stats.active_tracks ?? 0;
    const pendingCount = v8.pending ?? data.identity?.pending_links ?? 0;
    setPill("pill-db", `数据库 · ${stats.captures ?? 0} 帧 / ${activeObjects} 物品`, "ok");

    const det = data.pipeline?.detector || {};
    const emb = data.pipeline?.embedder || {};
    const vision = data.vision || {};
    if (vision.primary === "vlm") {
      setPill(
        "pill-model",
        vision.auto_vlm_enabled ? "模型 · VLM 主识别" : "模型 · VLM 主链路（自动调用未启用）",
        vision.auto_vlm_enabled ? "ok" : "warn"
      );
    } else if (det.loaded && emb.loaded) {
      setPill("pill-model", "模型 · OWLv2 + DINOv2 就绪", "ok");
    } else if (data.warmup_done) {
      setPill("pill-model", "模型 · 可选本地模型未加载", "warn");
    } else {
      setPill("pill-model", "模型 · 加载中…", "warn");
    }

    const src = data.source || {};
    if (isRealDeviceSource(src.type)) {
      setPill("pill-source", "", "");
    } else if (src.type === "replay") {
      setPill("pill-source", `采集源 · 图片回放（剩 ${src.replay_remaining ?? "?"} 张）`, "");
    } else {
      setPill("pill-source", `采集源 · ${src.type || "未知"}`, "");
    }
    renderProvenanceBanner(src, true);
    setText("source-pill", isRealDeviceSource(src.type)
      ? (state.observeDevice?.online ? "在线" : "未连接")
      : sourceName(src.type));

    setPill("pill-auto", `自动采集 · ${state.autoRunning ? "运行中" : "停止"}`, state.autoRunning ? "ok" : "");

    const btn = $("capture-btn");
    if (btn) {
      if (PAGE === "observe") {
        btn.disabled = state.busy;
        btn.textContent = state.busy ? "观察中…" : "立即观察一次";
      } else if (!state.warmupDone) {
        btn.disabled = true;
        btn.textContent = "模型加载中…";
      } else if (!state.busy) {
        btn.disabled = false;
        btn.textContent = "立即抓拍";
      }
    }

    const autoBtn = $("auto-btn");
    if (autoBtn) autoBtn.textContent = state.autoRunning ? "停止自动采集" : "开始自动采集";
    renderAutoStatus(liveService, {
      ...data.vision,
      auto_vlm_enabled: data.v8?.upload_authorized ?? data.vision?.auto_vlm_enabled,
    });
    renderHomeSystem(data);
    renderSettingsStatus(data);
    if (PAGE === "observe") renderObserveSourceBadge();

    if (data.pipeline?.model_errors?.length) {
      setText("capture-status", "模型错误：" + data.pipeline.model_errors.join(" | "));
    }
  } catch (err) {
    setPill("pill-db", "服务不可用", "bad");
    renderProvenanceBanner(null, false);
  }
}

function formatAutoTime(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleTimeString("zh-CN", { hour12: false });
}

function renderAutoStatus(service, vision) {
  if (!service) return;
  const state = String(service.state || "STOPPED");
  const running = !!service.running;
  const paused = !!service.paused || state === "PAUSED";
  const statusEl = $("observe-auto-state");
  if (statusEl) {
    const text = paused ? "已暂停" : running ? "运行中" : "未运行";
    statusEl.textContent = text;
    statusEl.className = `observe-auto-state${running ? " is-running" : ""}${paused ? " is-paused" : ""}`;
  }
  const badge = $("auto-state-badge");
  if (badge) {
    badge.textContent = state;
    badge.className = `auto-state-badge${running ? " is-running" : ""}${state === "ERROR" ? " is-error" : ""}`;
  }
  setText("auto-state-title", {
    STARTING: "正在启动自动采集",
    RUNNING: "自动采集运行中",
    DEGRADED: "运行中",
    STOPPING: "正在停止自动采集",
    ERROR: "自动采集连续失败",
    STOPPED: "自动采集未运行",
  }[state] || `自动采集 ${state}`);
  setText(
    "auto-task-id",
    service.task_id
      ? `${service.task_id} · 每 ${Number(service.interval_seconds || 5).toFixed(1)} 秒采集`
      : "点击“开始自动采集”后每 5 秒采集一帧"
  );
  setText("auto-cycles", String(service.cycles ?? 0));
  setText("auto-successes", String(service.successes ?? 0));
  setText("auto-failures", String(service.failures ?? 0));
  setText("auto-queue", String(service.queue_depth ?? service.queue?.queue_depth ?? 0));
  setText("auto-last-success", formatAutoTime(service.last_success_at_utc));
  const error = $("auto-error");
  if (error) {
    const msg = service.last_error || service.degraded_reason || "";
    error.hidden = !msg;
    error.textContent = msg ? `最近错误：${msg}` : "";
  }
  const privacy = vision?.privacy || {};
  const superres = vision?.superres || {};
  setText("auto-privacy-chip", privacy.enabled ? "隐私门 · 本地遮蔽" : "隐私门 · 已禁用");
  setText("auto-superres-chip", superres.enabled ? "超分 · 质量触发" : "超分 · 已禁用");
  setText("auto-vlm-chip", vision?.auto_vlm_enabled ? "VLM · 自动识别" : "VLM · 待启用自动调用");
  const processing = vision?.processing || {};
  setText(
    "auto-processing-chip",
    `处理队列 · ${processing.queue_depth ?? 0} 等待 / ${processing.by_status?.done ?? 0} 完成`
  );
  const toggle = $("auto-vlm-toggle");
  if (toggle) {
    toggle.textContent = vision?.auto_vlm_enabled ? "自动 VLM：已开启" : "自动 VLM：已关闭";
    toggle.classList.toggle("is-on", !!vision?.auto_vlm_enabled);
  }
}

async function toggleAutoVlm() {
  const current = !!(state.status?.v8?.upload_authorized ?? state.status?.vision?.auto_vlm_enabled);
  const next = !current;
  if (next && !confirm("开启自动 VLM 会对变化场景调用云端模型并产生费用，确认开启？")) return;
  try {
    const data = await api("/api/v2/vision/authorize", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: next }),
    });
    if (!data.ok) throw new Error(data.error || data.detail || "切换失败");
    await loadStatus();
    toast(next ? "已授权整图上传云端 VLM" : "已关闭云端 VLM 上传授权", true);
  } catch (error) {
    toast(`切换自动 VLM 失败：${error.message || error}`);
  }
}

function relativeFromNow(iso) {
  const time = new Date(String(iso || "")).getTime();
  if (!Number.isFinite(time)) return "";
  const seconds = Math.max(0, Math.round((Date.now() - time) / 1000));
  if (seconds < 10) return "刚刚";
  if (seconds < 60) return `${seconds} 秒前`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} 分钟前`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)} 小时前`;
  return `${Math.round(seconds / 86400)} 天前`;
}

function shortUid(uid) {
  const text = String(uid || "");
  if (!text) return "未知物品";
  if (/^obj-legacy-/.test(text)) return `旧物品 ${text.replace("obj-legacy-", "#")}`;
  return `物品 ${text.replace(/^obj-/, "").slice(0, 8)}`;
}

function renderHomeSystem(data) {
  if (PAGE !== "home" || !$("home-system")) return;
  const service = data.v8?.capture || data.service || {};
  const observe = data.observe || {};
  const source = data.source || {};
  const stats = data.pipeline?.stats || {};
  const v8 = data.v8 || {};
  const activeObjects = v8.objects ?? stats.active_tracks ?? 0;
  const pendingCount = v8.pending ?? data.identity?.pending_links ?? 0;
  const device = state.homeDevice;
  if (device) {
    setText("home-camera-state", device.online
      ? "在线"
      : device.supported === false ? "未支持" : "离线");
  } else {
    const cameraOnline = source.type === "replay"
      ? null
      : Boolean(observe.device_online || service.running);
    setText("home-camera-state", source.type === "replay"
      ? "回放"
      : cameraOnline ? "在线" : "未连接");
  }
  setText("home-pending-count", `${formatCount(pendingCount)} 条`);
  const badge = $("home-system-badge");
  if (badge) badge.hidden = true;
  setText("home-system-note", "");
  setText("home-memory-state", activeObjects
    ? `已建立 ${activeObjects} 件物品记忆 · 待确认 ${pendingCount} 条`
    : "正在建立第一件物品记忆");
}

// 首页只显示设备/最近观察/待确认；识别服务与智能观察的技术细节移到设置页
function renderSettingsStatus(data) {
  if (PAGE !== "settings") return;
  const el = $("settings-vision-detail");
  if (!el) return;
  const vision = data.vision || {};
  const service = data.v8?.capture || data.service || {};
  const running = !!service.running;
  const paused = !!service.paused || service.state === "PAUSED";
  const visionText = !data.warmup_done
    ? "初始化中"
    : (data.pipeline?.model_errors || []).length
      ? "模型异常"
      : vision.primary === "vlm"
        ? ((data.v8?.upload_authorized ?? vision.auto_vlm_enabled) ? "VLM 主识别（云端已授权）" : "VLM 主识别（云端未授权）")
        : "本地模型";
  const observeText = paused
    ? "已暂停"
    : running ? (service.state === "DEGRADED" ? "自动运行中（部分异常）" : "自动运行中")
      : service.state === "ERROR" ? "异常" : "未运行";
  el.textContent = `识别服务：${visionText} · 智能观察：${observeText}`;
}

// 首页设备提示：只显示后端真实状态；接口不可用时明确说“未验证”
async function loadHomeDeviceHint() {
  const hint = $("home-device-hint");
  if (!hint) return;
  let data;
  try {
    data = await api("/api/v2/device/status?probe=false");
  } catch (error) {
    data = null;
  }
  if (!data || !data.ok) {
    state.homeDevice = null;
    hint.innerHTML = '未连接 · <a href="/settings">设置</a>';
    if (state.status) renderHomeSystem(state.status);
    return;
  }
  const device = data.device || {};
  state.homeDevice = device;
  let text;
  if (device.supported === false) {
    text = "不可用";
  } else if (device.online) {
    const parts = ["已连接"];
    if (device.port) parts.push(String(device.port));
    if (device.last_contact_at_utc) parts.push(relativeFromNow(device.last_contact_at_utc));
    text = parts.join(" · ");
  } else {
    text = "未连接";
  }
  hint.innerHTML = `${escapeHtml(text)} · <a href="/settings">设置</a>`;
  if (state.status) renderHomeSystem(state.status);
}

// ---------------- 最近观察 ----------------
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

function setStageCount(count) {
  setText("stage-detections", `${count} 检测`);
}

function showEmptyCapture() {
  state.currentCapture = null;
  const placeholder = $("viewport-placeholder");
  if (placeholder) placeholder.classList.remove("hidden");
  const viewport = $("viewport");
  if (viewport) viewport.style.aspectRatio = "4 / 3";
  const img = $("capture-img");
  if (img) {
    img.hidden = true;
    img.removeAttribute("src");
  }
  setText("capture-time", "—");
  const qualityBadge = $("capture-quality");
  if (qualityBadge) {
    qualityBadge.hidden = true;
    qualityBadge.textContent = "";
    qualityBadge.classList.remove("is-bad", "is-warn");
  }
  setStageCount(0);
  const source = $("capture-source");
  if (source) source.hidden = true;
  renderObserveFeature(null, []);
}

async function showCapture(captureId) {
  const detail = await api(`/api/v2/captures/${captureId}`);
  if (!detail.ok) {
    toast(detail.error || "读取抓拍详情失败");
    return false;
  }
  state.currentCapture = detail;
  const cap = detail.capture;
  const detections = detail.detections || [];
  const observations = detail.observations || [];
  const observationsByUid = new Map(observations.map((row) => [row.observation_uid, row]));
  const enrichedDetections = detections.map((row) => {
    const observation = observationsByUid.get(row.observation_uid) || {};
    return { ...observation, ...row, observation_uid: row.observation_uid };
  });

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
    const base = cap.enhanced_image_url || cap.image_url || `/api/captures/${cap.id}/image`;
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

  const source = $("capture-source");
  if (source) source.hidden = true;
  if (source) {
    const key = cap.source_kind === "esp32_serial"
      ? "esp32"
      : ["esp32", "replay", "upload", "android", "webcam"].includes(cap.source_kind)
        ? cap.source_kind
        : "unknown";
    source.className = `source-badge src-${key}`;
    source.textContent = sourceLabel(cap.source_kind);
  }

  renderObserveFeature(cap, enrichedDetections);
  const lastLink = $("last-recognized-link");
  if (lastLink) {
    const last = detail.last_recognized;
    if (last && Number(last.id) !== Number(cap.id)) {
      lastLink.hidden = false;
      lastLink.textContent = `最近识别帧 #${last.id} · ${last.detections_count} 个物品 →`;
      lastLink.onclick = (event) => {
        event.preventDefault();
        showCapture(Number(last.id));
      };
    } else {
      lastLink.hidden = true;
      lastLink.onclick = null;
    }
  }
  return true;
}

async function loadLatestCapture() {
  let data;
  try {
    data = await api("/api/v2/captures?limit=1");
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
  setText("capture-status", "正在抓拍并调用 VLM…");
  try {
    const data = await api("/api/v2/captures?authorize_cloud=true&process=true", { method: "POST" });
    if (!data.ok) {
      const msg = data.error || data.detail || "未知错误";
      setText("capture-status", `抓拍失败：${msg}`);
      toast(`抓拍失败：${msg}`);
      return;
    }
    const vision = data.vision || {};
    const observations = vision.observations || [];
    setText("capture-status", `${observations.length} 个目标`);
    await Promise.all([showCapture(data.capture.id), loadStatus()]);
    await loadObserveItems();
    renderCloudVlm({
      ok: !!vision.ok,
      provider: vision.provider || vision.result?.provider,
      model_id: vision.model_id || vision.result?.model_id,
      latency_ms: vision.total_ms || vision.result?.latency_ms,
      detections: observations.map((o) => ({
        category: o.category,
        description: o.description,
        attributes: o.appearance?.vlm || {},
      })),
      error: vision.error,
    });
    if (!vision.ok) {
      setText("capture-status", `识别未完成：${vision.error || "未知错误"}`);
    }
    toast(vision.ok ? "抓拍完成" : "识别未完成", true);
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

async function doManualObservation() {
  if (state.busy) return;
  state.busy = true;
  const btn = $("capture-btn");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "观察中…";
  }
  const timers = [];
  setText("capture-status", "观察中…");
  try {
    const authorized = !!(
      (deviceState && deviceState.privacy && deviceState.privacy.upload_authorized) ??
        state.status?.v8?.upload_authorized ??
        state.status?.vision?.auto_vlm_enabled
    );
    const data = await api(
      `/api/v2/captures?authorize_cloud=${authorized ? "true" : "false"}&process=true`,
      { method: "POST" }
    );
    if (!data || !data.ok) {
      const message = data?.detail || data?.error || "采集接口失败";
      setText("capture-status", `观察失败：${message}`);
      toast(`观察失败：${message}`);
      return;
    }
    if (!data.capture?.id) {
      setText("capture-status", "观察失败：后端没有返回抓拍记录");
      toast("观察失败：后端没有返回抓拍记录");
      return;
    }
    state.currentCapture = null;
    const vision = data.vision || {};
    const observations = vision.observations || data.observations || [];
    let message = `${observations.length} 个目标`;
    if (vision && vision.ok === false) {
      message = `识别未完成：${vision.error || "未知原因"}`;
    }
    setText("capture-status", message);
    const nextLink = $("capture-next");
    if (nextLink) {
      const pending = Number(state.status?.v8?.pending ?? state.status?.v8?.pending_count ?? 0);
      if (observations.length) {
        nextLink.textContent = `确认新物品 (${observations.length})`;
        nextLink.hidden = false;
      } else if (pending > 0) {
        nextLink.textContent = `确认新物品 (${pending})`;
        nextLink.hidden = false;
      } else {
        nextLink.hidden = true;
      }
    }
    await Promise.all([showCapture(data.capture.id), loadStatus()]);
    await loadObserveItems();
    if (vision && (vision.ok || vision.error)) {
      renderCloudVlm({
        ok: !!vision.ok,
        provider: vision.provider || vision.result?.provider,
        model_id: vision.model_id || vision.result?.model_id,
        latency_ms: vision.total_ms || vision.result?.latency_ms,
        detections: observations.map((row) => ({
          category: row.category,
          description: row.description,
          attributes: row.appearance?.vlm || {},
        })),
        error: vision.error,
      });
    }
    toast(vision && vision.ok === false ? "观察已保存，但云端识别未完成" : "观察完成，新目标进入待确认池", true);
  } catch (error) {
    setText("capture-status", `观察失败：${error.message || error}`);
    toast(`观察失败：${error.message || error}`);
  } finally {
    timers.forEach((timer) => window.clearTimeout(timer));
    state.busy = false;
    if (btn) {
      btn.disabled = false;
      btn.textContent = "立即观察一次";
    }
  }
}

function renderCloudVlm(cloud) {
  const panel = $("cloud-vlm-panel");
  const body = $("cloud-vlm-body");
  if (!panel || !body) return;
  panel.hidden = false;
  const meta = null;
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
    // 统一使用物品墙的重命名对话框，去掉详情页二次弹窗改名（避免双入口）
    edit.addEventListener("click", () => {
      itemsWallOpenRename({ track_id: trackId, label: track.label || track.class_zh || "物品" });
    });
  }
  const merge = $("item-merge");
  if (merge && !merge.dataset.bound) {
    merge.dataset.bound = "1";
    merge.addEventListener("click", () => {
      mergeItemIntoOther(trackId, track.label || track.class_zh || "物品");
    });
  }
  const archive = $("item-archive");
  if (archive && !archive.dataset.bound) {
    archive.dataset.bound = "1";
    archive.addEventListener("click", async () => {
      if (!window.confirm("归档这件物品？档案与日志会保留，可稍后恢复")) return;
      const resp = await api(`/api/v2/objects/${trackId}/archive`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ archive: true }),
      });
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

function buildLastSeenBlock(lastSeen, label) {
  if (!lastSeen) {
    return '<div class="item-last-seen"><p class="item-history-title">最后出现</p><p class="item-last-seen-note">最后出现证据读取失败；不会用其他画面代替</p></div>';
  }
  const evidence = lastSeen.last_seen_evidence || {};
  const observation = lastSeen.last_observation || {};
  const time = lastSeen.last_seen_at_utc || observation.observed_at_utc;
  const region = lastSeen.last_seen_region || observation.region_name || "";
  const positionUnknown = !!lastSeen.position_unknown || !region;
  const bbox = String(evidence.bbox_norm || observation.bbox_norm || "")
    .split(",")
    .map((value) => Number(value));
  const hasBox = bbox.length === 4 && bbox.every((value) => Number.isFinite(value));
  const captureId = evidence.capture_id || observation.capture_id;
  const observationUid = evidence.observation_uid || observation.observation_uid;
  const imageUrl = captureId
    ? `/api/v2/captures/${encodeURIComponent(captureId)}/image`
    : observationUid ? `/api/v2/observations/${encodeURIComponent(observationUid)}/crop` : "";
  const boxHtml = hasBox
    ? `<span class="item-last-seen-bbox" style="left:${pct(bbox[0])};top:${pct(bbox[1])};width:${pct(Math.max(0.01, bbox[2] - bbox[0]))};height:${pct(Math.max(0.01, bbox[3] - bbox[1]))}"></span>`
    : "";
  const media = imageUrl
    ? `<div class="item-last-seen-media"><img src="${escapeHtml(imageUrl)}" alt="${escapeHtml(label)}最后出现时的观察截图" loading="lazy" decoding="async" data-fallback-class="item-last-seen-unavailable" data-fallback-text="证据图片不可用" />${boxHtml}</div>`
    : '<p class="item-last-seen-unavailable">最后出现证据图片不可用</p>';
  return `<div class="item-last-seen">
    <p class="item-history-title">最后出现</p>
    ${positionUnknown ? '<p class="item-last-seen-note">位置未知：没有可核对的区域信息，Findy 不会推测位置</p>' : ""}
    <div class="item-last-seen-grid">
      <div class="item-last-seen-facts">
        <span>最后出现时间</span><strong>${escapeHtml(time ? isoUtcLocalLabel(time) : "时间不可用")}</strong>
        <span>最后出现位置</span><strong>${escapeHtml(region || "未知")}</strong>
        <span>证据来源</span><strong>${captureId ? "该帧原始观察截图" : observationUid ? "该观察裁剪图" : "无"}</strong>
      </div>
      ${media}
    </div>
    ${imageUrl ? (hasBox ? "" : '<p class="item-last-seen-note">位置框选数据不可用</p>') : ""}
  </div>`;
}

function bboxOverlay(bbox) {
  // bbox = [x1,y1,x2,y2]（0-1 归一化）返回一个绝对定位的高亮框，
  // 用超大 box-shadow 把框外区域压暗，让物品一眼可见
  if (!Array.isArray(bbox) || bbox.length !== 4) return "";
  const [x1, y1, x2, y2] = bbox.map(Number);
  if (![x1, y1, x2, y2].every((v) => Number.isFinite(v))) return "";
  if (x2 <= x1 || y2 <= y1) return "";
  const pct = (v) => Math.max(0, Math.min(100, v * 100));
  const left = pct(x1);
  const top = pct(y1);
  const width = pct(x2 - x1);
  const height = pct(y2 - y1);
  if (width < 0.6 || height < 0.6) return "";
  return `<span class="bbox-overlay" style="left:${left.toFixed(2)}%;top:${top.toFixed(
    2
  )}%;width:${width.toFixed(2)}%;height:${height.toFixed(2)}%"></span>`;
}

function buildProfileBlock(profile, label) {
  // 物品档案：第一次出现在哪 / 一共移动几次 / 最近三次回忆帧
  if (!profile) {
    return "";
  }
  const firstTime = profile.first_seen_at_utc;
  const firstRegion = profile.first_seen_region || "位置未知";
  const moveCount = Number(profile.move_count || 0);
  const obsCount = Number(profile.observation_count || 0);
  const frames = Array.isArray(profile.recent_frames) ? profile.recent_frames : [];
  const frameHtml = frames.length
    ? frames
        .map((frame, index) => {
          const url = frame.capture_id
            ? `/api/v2/captures/${encodeURIComponent(frame.capture_id)}/image`
            : frame.observation_uid
              ? `/api/v2/observations/${encodeURIComponent(frame.observation_uid)}/crop`
              : "";
          const when = frame.observed_at_utc ? isoUtcLocalLabel(frame.observed_at_utc) : "时间不可用";
          const where = frame.region_name || "位置未知";
          return `<figure class="memory-frame">
            ${url
              ? `<img src="${escapeHtml(url)}" alt="${escapeHtml(label)}第 ${index + 1} 张回忆帧" loading="lazy" decoding="async" data-fallback-class="memory-frame-missing" data-fallback-text="证据不可用" />`
              : '<span class="memory-frame-missing">无图</span>'}
            ${bboxOverlay(String(frame.bbox_norm || "").split(",").map(Number))}
            <figcaption><span>${escapeHtml(when)}</span><span>${escapeHtml(where)}</span></figcaption>
          </figure>`;
        })
        .join("")
    : '<p class="item-last-seen-note">还没有回忆帧</p>';

  return `<div class="item-last-seen item-profile-card">
    <p class="item-history-title">物品档案</p>
    <div class="item-last-seen-facts">
      <span>第一次出现在</span><strong>${escapeHtml(firstRegion)}</strong>
      <span>首次记录时间</span><strong>${escapeHtml(firstTime ? isoUtcLocalLabel(firstTime) : "时间不可用")}</strong>
      <span>一共移动</span><strong>${moveCount} 次</strong>
      <span>累计记录</span><strong>${obsCount} 次</strong>
    </div>
    <p class="item-history-title" style="margin-top:12px">最近三次回忆帧</p>
    <div class="memory-frames">${frameHtml}</div>
  </div>`;
}

async function mergeItemIntoOther(trackId, label) {
  if (!trackId) return;
  try {
    const data = await api(`/api/v2/objects/${encodeURIComponent(trackId)}/similar?limit=10`);
    const items = (data.items || []).filter((it) => it.score >= 0.35);
    if (!items.length) {
      window.alert("没有找到相似的物品，可以先用「合并重复物品」批量检查");
      return;
    }
    const lines = items
      .map(
        (it, i) =>
          `${i + 1}. ${it.display_name}（观察 ${it.observation_count ?? 0} 次，相似度 ${(it.score * 100).toFixed(0)}%）`
      )
      .join("\n");
    const answer = window.prompt(
      `要把「${label}」合并到哪一件？输入序号（合并后保留对方，本件记录并入）：\n\n${lines}`
    );
    if (!answer) return;
    const target = items[Number.parseInt(answer, 10) - 1];
    if (!target) {
      window.alert("序号无效");
      return;
    }
    if (!window.confirm(`确认把「${label}」合并进「${target.display_name}」？（合并会记录在日志里）`)) return;
    const result = await api(
      `/api/v2/objects/${encodeURIComponent(trackId)}/merge-into/${encodeURIComponent(target.object_uid)}`,
      { method: "POST" }
    );
    if (!result.ok) throw new Error(result.error || "合并失败");
    window.alert(`已合并到「${target.display_name}」`);
    location.reload();
  } catch (error) {
    window.alert("合并失败：" + (error.message || error));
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
    const [detail, lastSeenRaw, profileRaw] = await Promise.all([
      api(`/api/v2/objects/${encodeURIComponent(trackId)}`),
      api(`/api/v2/objects/${encodeURIComponent(trackId)}/last-seen`).catch(() => ({ ok: false })),
      api(`/api/v2/objects/${encodeURIComponent(trackId)}/profile`).catch(() => ({ ok: false })),
    ]);
    if (state.itemDetailTrackId !== trackId) return;
    if (!detail.ok) throw new Error(detail.error || "读取失败");
    const object = detail.object || {};
    const observations = detail.observations || [];
    const lastSeen = lastSeenRaw && lastSeenRaw.ok ? lastSeenRaw : null;
    const profile = profileRaw && profileRaw.ok ? profileRaw : null;
    const detections = observations.map((o) => ({
      detection_id: o.observation_uid,
      track_id: o.object_uid,
      capture_id: o.capture_id,
      time_local: o.observed_at_utc,
      time_utc: o.observed_at_utc,
      time_synced: !!o.observed_at_utc,
      zone: o.region_name,
      confidence: o.confidence,
      source_kind: o.source_kind,
      crop_url: `/api/v2/observations/${o.observation_uid}/crop`,
      image_url: `/api/v2/captures/${o.capture_id}/image`,
      bbox_norm: String(o.bbox_norm || "").split(",").map(Number),
    }));
    const track = {
      id: object.object_uid,
      label: object.display_name,
      class_zh: object.category,
      description: object.description,
      sightings: object.observation_count || observations.length,
      source_kinds: [...new Set(observations.map((o) => o.source_kind).filter(Boolean))],
      events: (detail.events || []).map((e) => ({
        kind: e.event_type,
        detail: e.payload || {},
        score: e.payload?.score,
        created_at_utc: e.created_at_utc,
      })),
      move_events: (detail.memory?.moves || detail.moves || []).map((m) => ({
        moved_at_utc: m.moved_at_utc,
        from_region_name: m.from_region_name,
        to_region_name: m.to_region_name,
        confidence: m.confidence,
        image_url: m.to_observation_uid ? null : null,
      })),
      logs: [],
      cover_url: detections[0]?.crop_url || "",
    };
    const label = track.label || track.class_zh || "物品";
    const latest = detections[0] || {};
    // 详情大图用整帧（能看见物品在桌面的位置），再叠加检测框；
    // 裁剪图仍用于历史列表的小缩略图
    const image = latest.image_url || latest.crop_url || track.cover_url || "";
    const detailBox = bboxOverlay(latest.bbox_norm);
    const sources = (track.source_kinds || []).map(sourceName).filter(Boolean);
    const events = (track.events || []).slice(0, 6);
    const identityEvents = events
      .map((event) => {
        const kind = EVENT_KIND_LABEL[event.kind] || "身份变更";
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
            <strong>${escapeHtml(detection.zone || "未分区")}</strong>
            <span>${escapeHtml(localDateLabel(detection.time_local))} · ${sourceName(detection.source_kind)}</span>
          </span>
          <span class="item-history-score">${Math.round(Number(detection.confidence || 0) * 100)}%</span>
        </li>`;
      })
      .join("");
    const hasEvidence = detections.length > 0;
    const confirmed = object.user_confirmed === true || Number(object.user_confirmed) === 1;
    const confirmBadge = !hasEvidence
      ? '<span class="badge dim" title="没有可核对的观察证据，不宣称身份已确认">未确认</span>'
      : confirmed
        ? '<span class="badge">已确认身份</span>'
        : '<span class="badge warn">身份待确认</span>';
    const lastSeenBlock = buildLastSeenBlock(lastSeen, label);
    const profileBlock = buildProfileBlock(profile, label);
    body.innerHTML = `
      <div class="item-detail-media">
        ${image ? `<img src="${escapeHtml(image)}" alt="${escapeHtml(label)} 的真实裁剪图" data-fallback-class="thumb-empty" data-fallback-text="图片不可用" />` : '<span class="thumb-empty">暂无图片</span>'}
        ${detailBox}
      </div>
      <div class="item-detail-copy">
        <h2 id="item-dialog-title">${escapeHtml(label)}</h2>
        <p class="item-detail-badges" id="item-dialog-badges">${confirmBadge}</p>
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
          <button type="button" class="item-profile-btn" id="item-edit">重命名</button>
          <button type="button" class="item-profile-btn" id="item-merge">合并到…</button>
          <button type="button" class="item-profile-btn item-profile-danger" id="item-archive">归档物品</button>
        </div>
        ${lastSeenBlock}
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
    // v8 身份详情暂不把旧 tracks.user_logs 作为对象日志，避免前端写入错误 ID
    const logForm = $("item-log-form");
    if (logForm) logForm.hidden = true;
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
  // v8 物品用 display_name/category，旧接口用 label/class_zh，两者都要兼容
  return object?.label || object?.display_name || object?.class_zh || object?.category || "物品";
}

function itemsWallImage(object) {
  return object?.evidence_crop_url || object?.cover_url || object?.cover_path || "";
}

function itemsWallMatches(object) {
  const q = itemsWallQuery.trim().toLowerCase();
  if (!q) return true;
  return [
    objectLabel(object),
    object?.label,
    object?.display_name,
    object?.class_zh,
    object?.category,
    object?.zone,
    object?.description,
  ]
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
  const confirmed = object.user_confirmed === true || Number(object.user_confirmed) === 1;
  const confirmBadge = document.createElement("span");
  confirmBadge.className = `drift-tile-badge${confirmed ? "" : " is-pending"}`;
  confirmBadge.textContent = confirmed ? "已确认" : "待确认";
  confirmBadge.title = confirmed ? "用户已确认该物品身份" : "身份尚未由用户确认";
  tile.appendChild(confirmBadge);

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
    const data = await api(`/api/v2/objects/${encodeURIComponent(object.track_id)}`, {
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
    if (!$("item-dialog")?.hidden && String(state.itemDetailTrackId) === String(object.track_id)) {
      await openItemDetail(object.track_id, state.itemDetailReturnFocus);
    }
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
  // v8 的 id 是字符串（obj-xxxx），旧链路是数字 track_id；
  // 之前只接受数字，导致 v8 物品搜索结果全被过滤成空列表
  const rawId = base.track_id ?? base.object_uid ?? base.object_id;
  if (rawId === undefined || rawId === null || String(rawId).trim() === "") return null;
  const parsed = Number.parseInt(rawId, 10);
  const trackId = Number.isFinite(parsed) && !String(rawId).startsWith("obj-") ? parsed : String(rawId);
  return {
    ...base,
    track_id: trackId,
    label: base.label || result.label || base.display_name || base.class_zh || "物品",
    crop_url: base.evidence_crop_url || base.crop_url || "",
    image_url: base.evidence_image_url || base.image_url || "",
    bbox_norm: Array.isArray(base.bbox_norm) ? base.bbox_norm : null,
    capture_id: Number.parseInt(base.capture_id, 10) || null,
    detection_id: base.detection_id ?? null,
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
    const data = await api(`/api/v2/search?q=${encodeURIComponent(q)}&limit=100`);
    const raw = data.ok && Array.isArray(data.objects) ? data.objects : [];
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
    data = await api("/api/v2/objects?limit=1000");
  } catch (error) {
    data = { ok: false };
  }
  const wall = $("objects");
  if (!data.ok) {
    if (wall) wall.innerHTML = '<p class="items-wall-empty">读取物品库失败，请确认本地服务正常</p>';
    return;
  }
  const objects = (data.objects || []).map((o) => {
    const last = o.last_observation || {};
    return {
      track_id: o.object_uid,
      object_id: o.object_id,
      object_uid: o.object_uid,
      label: o.display_name,
      name: o.display_name,
      class_zh: o.category,
      description: o.description,
      zone: last.region_name || "未知",
      time_local: last.observed_at_utc || null,
      time_synced: !!last.observed_at_utc,
      sightings: o.observation_count || 0,
      observation_count: o.observation_count || 0,
      crop_url: last.observation_uid ? `/api/v2/observations/${last.observation_uid}/crop` : null,
      cover_url: last.observation_uid ? `/api/v2/observations/${last.observation_uid}/crop` : null,
      evidence_crop_url: last.observation_uid ? `/api/v2/observations/${last.observation_uid}/crop` : null,
      image_url: last.capture_id ? `/api/v2/captures/${last.capture_id}/image` : null,
      capture_id: last.capture_id,
      detection_id: last.observation_uid,
      bbox_norm: last.bbox_norm
        ? String(last.bbox_norm).split(",").map((v) => Number(v))
        : null,
      user_confirmed: o.user_confirmed,
      lifecycle_status: o.status === "ACTIVE" ? "ACTIVE" : "INACTIVE",
      movement_status: "UNKNOWN",
    };
  });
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
  object_created: "新建物品",
  object_edited: "修改物品",
  object_archived: "归档物品",
  object_restored: "恢复物品",
  object_merged: "合并物品",
  object_split: "拆分物品",
  observation_claimed_existing: "关联到已有物品",
  observation_claimed_new: "新建物品",
  observation_reassigned: "重新归属观察",
  observation_rejected: "拒绝观察",
  legacy_claim_imported: "导入旧认领记录",
  candidate_accepted: "接受身份候选",
  candidate_rejected: "拒绝身份候选",
  identity_candidate_accepted: "接受身份候选",
  identity_candidate_rejected: "拒绝身份候选",
  observation_auto_linked: "自动关联观察",
  objects_merged: "合并物品",
  claim_undone: "撤销认领",
  history_backfill_completed: "历史回溯完成",
  history_backfill_linked: "历史回溯关联",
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
  const items = Array.isArray(summary.latest_items) ? summary.latest_items : [];
  if (!items.length) {
    box.innerHTML = '<p class="empty-note">今天还没有归属到物品的观察</p>';
    return;
  }
  box.innerHTML = items
    .map((item) => {
      const label = item.label || item.class_zh || shortUid(item.object_uid || item.track_id);
      const time = item.time_local ? isoUtcLocalLabel(item.time_local) : "时间未知";
      const href = item.object_uid || item.track_id
        ? `/items?uid=${encodeURIComponent(item.object_uid || item.track_id)}`
        : "/items";
      const thumb = item.crop_url
        ? `<img alt="${escapeHtml(label)}" loading="lazy" decoding="async" src="${escapeHtml(item.crop_url)}" data-fallback-class="today-thumb-broken" data-fallback-text="无图" />`
        : '<span class="today-thumb-broken">无图</span>';
      return `
      <a class="home-today-item" href="${escapeHtml(href)}">
        ${thumb}
        <span class="home-today-item-copy">
          <strong>${escapeHtml(label)}</strong>
          <span>${escapeHtml(time)} · ${sourceBadge(item.source_kind)}</span>
        </span>
      </a>`;
    })
    .join("");
}

function homeObjectLabel(uid, fallback) {
  if (!uid) return fallback || "物品";
  const known = state.homeObjectNames?.[uid];
  if (known) return known;
  return fallback && fallback !== uid ? fallback : shortUid(uid);
}

function renderTodayEvents(summary) {
  const box = $("home-today-events");
  if (!box) return;
  const events = Array.isArray(summary.recent_events) ? summary.recent_events : [];
  if (!events.length) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  box.hidden = false;
  box.innerHTML = events
    .map((event) => {
      const kind = EVENT_KIND_LABEL[event.kind] || "身份变更";
      const label = homeObjectLabel(event.track_id || event.object_uid, event.label);
      const when = event.created_at_utc ? ` · ${isoUtcLocalLabel(event.created_at_utc)}` : "";
      return `
      <li class="home-today-event">
        <span class="home-today-event-kind">${escapeHtml(kind)}</span>
        <span>${escapeHtml(label)}${escapeHtml(when)}</span>
      </li>`;
    })
    .join("");
}

// 首页“最近观察”：时间本地化 + 缩略图，全部来自 summary/today，缺失时如实显示
function renderHomeLatestObservation(summary) {
  const value = $("home-last-observation");
  const thumb = $("home-last-thumb");
  if (!value) return;
  const items = Array.isArray(summary.latest_items) ? summary.latest_items : [];
  const latest = items[0];
  if (!latest) {
    value.textContent = (summary.captures || 0) > 0 ? `今天 ${summary.captures} 帧，暂无归属物品` : "今天还没有观察";
    if (thumb) { thumb.hidden = true; thumb.removeAttribute("src"); }
    return;
  }
  value.textContent = latest.time_local ? isoUtcLocalLabel(latest.time_local) : "时间未知";
  if (thumb) {
    if (latest.crop_url) {
      thumb.src = latest.crop_url;
      thumb.alt = `${latest.label || "物品"}的最近观察缩略图`;
      thumb.hidden = false;
    } else {
      thumb.hidden = true;
      thumb.removeAttribute("src");
    }
  }
}

async function loadTodaySummary() {
  const note = $("home-today-note");
  const dateEl = $("home-today-date");
  let data;
  try {
    const [summary, objects] = await Promise.all([
      api("/api/v2/summary/today"),
      api("/api/v2/objects?limit=200").catch(() => ({ ok: false })),
    ]);
    data = summary;
    if (objects && objects.ok) {
      const names = {};
      (objects.objects || []).forEach((object) => {
        if (object.object_uid) names[object.object_uid] = object.display_name || object.category || "";
      });
      state.homeObjectNames = names;
    }
  } catch (error) {
    data = { ok: false };
  }
  if (!data || !data.ok) {
    if (note) note.textContent = "读取今天的记录失败：本地服务不可用";
    return;
  }
  if (dateEl) dateEl.textContent = data.date_local ? `（${data.date_local}）` : "";
  if (note) note.textContent = data.note || "按入库时间统计今天处理过的观察";
  renderTodayStats(data);
  renderTodayItems(data);
  renderTodayEvents(data);
  renderHomeLatestObservation(data);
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
              <a class="primary-link" href="/items?uid=${encodeURIComponent(event.object_id)}">查看物品档案 →</a>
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

async function askHomeQuestion(question) {
  const box = $("home-answer");
  if (!box) return;
  box.hidden = false;
  box.innerHTML = '<p class="ha-empty">正在找…</p>';
  try {
    const data = await api("/api/query", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: question }),
    });
    const top = (data.results || [])[0] || null;
    if (!top) {
      box.innerHTML = `<p class="ha-text">${escapeHtml(data.answer || "没有找到记录")}</p>`;
      return;
    }
    const evidence = top.evidence_image_url
      ? `<div class="ha-media"><img src="${escapeHtml(top.evidence_image_url)}" alt="证据图" loading="lazy" />${bboxOverlay(top.bbox_norm)}</div>`
      : "";
    const ambiguous = data.status === "ambiguous" ? '<span class="ha-badge">有多个可能</span>' : "";
    box.innerHTML = `
      <p class="ha-text">${escapeHtml(data.answer || "")}${ambiguous}</p>
      ${evidence}
      <div class="ha-actions">
        <a href="/items?q=${encodeURIComponent(top.label || question)}">查看这个物品</a>
        <button type="button" data-ha-again>再问一次</button>
      </div>`;
    box.querySelector("[data-ha-again]")?.addEventListener("click", () => askHomeQuestion(question));
  } catch (error) {
    box.innerHTML = `<p class="ha-text">查询失败：${escapeHtml(error.message || String(error))}</p>`;
  }
}

async function loadHome() {
  const form = $("home-search-form");
  const input = $("home-search-input");
  if (form && !form.dataset.bound) {
    form.dataset.bound = "1";
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const q = (input?.value || "").trim();
      if (q) askHomeQuestion(q);
      else input?.focus();
    });
  }
  initHeroCarousel();
  await Promise.all([loadTodaySummary(), loadLongTermMemory(), loadHomeDeviceHint()]);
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
  // 接口里 bbox_norm 可能是字符串 "a,b,c,d"（observe-items），也可能是数组（详情接口）
  const rawBox = observation.bbox_norm;
  const box = Array.isArray(rawBox)
    ? rawBox
    : typeof rawBox === "string" && rawBox.trim()
      ? rawBox.split(",").map(Number)
      : null;
  let overlay = "";
  if (box && box.length >= 4 && box.every((v) => Number.isFinite(Number(v)))) {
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
      ? `${items.length} 件物品`
      : "";
  }
  if (pendingPill) {
    const pending = Number(data.pending_identity_count || 0);
    pendingPill.hidden = !pending;
    pendingPill.textContent = pending ? `待确认 ${formatCount(pending)}` : "";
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
    let data = await api("/api/v2/observe-items?limit=100");
    if (!data.ok) {
      // 兼容仍处于 v7 的旧实例；v8 前端优先读取 v2
      data = await api("/api/observe/items?limit=100&move_limit=3");
    }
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
    const data = await api(`/api/v2/objects/${encodeURIComponent(objectId)}/timeline?limit=1000`);
    if (!data.ok) throw new Error(data.error || "读取失败");
    renderMoveList(card, data.moves || [], true);
  } catch (error) {
    button.textContent = "读取失败，重试";
  } finally {
    button.disabled = false;
  }
}

async function dedupeDuplicateObjects() {
  const button = $("movement-dedupe");
  if (!button) return;
  button.disabled = true;
  button.textContent = "正在检查…";
  try {
    const preview = await api("/api/v2/objects/duplicates?min_score=0.68&limit=50");
    const pairs = preview.pairs || [];
    if (!pairs.length) {
      window.alert("没有发现明显的重复物品（阈值 0.68）");
      return;
    }
    const lines = pairs
      .slice(0, 8)
      .map((p) => `· ${p.source_name} ↔ ${p.target_name}（相似度 ${(Number(p.score) * 100).toFixed(0)}%）`)
      .join("\n");
    if (!window.confirm(`发现 ${pairs.length} 组疑似同一件物品：\n${lines}\n\n要合并吗？（保留观察更多的那件）`)) return;
    button.textContent = "正在合并…";
    const result = await api("/api/v2/objects/dedupe?min_score=0.68&dry_run=false&limit=50", {
      method: "POST",
    });
    window.alert(`已合并 ${result.merged || 0} 组，剩余物品 ${result.objects_left ?? "?"} 件`);
    location.reload();
  } catch (error) {
    window.alert("合并失败：" + (error.message || error));
  } finally {
    button.disabled = false;
    button.textContent = "合并重复物品";
  }
}

function initMovementBoard() {
  $("movement-dedupe")?.addEventListener("click", dedupeDuplicateObjects);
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
  const key = kind === "esp32_serial"
    ? "esp32"
    : ["esp32", "replay", "upload", "android", "webcam"].includes(kind) ? kind : "unknown";
  const text = {
    esp32: "来自 · 设备",
    replay: "来自 · 图片回放",
    upload: "来自 · 上传图片",
    webcam: "来自 · 摄像头",
    unknown: "来源未知",
  }[key];
  const title = `采集来源：${text}`;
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
  initMovementBoard();
  const button = $("capture-btn");
  if (button && !button.dataset.bound) {
    button.dataset.bound = "1";
    button.addEventListener("click", doManualObservation);
  }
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

// ---------------- 硬件设备与隐私（设置页） ----------------
const deviceState = {
  status: null,
  privacy: null,
  regions: [],
  selected: -1,
  dirty: false,
  pollTimer: 0,
  pollBound: false,
  previewUrl: "",
  previewOk: false,
  camerasLoaded: false,
  drag: null,
};

function setDeviceBadge(id, text, kind) {
  const el = $(id);
  if (!el) return;
  el.textContent = text;
  el.className = `source-badge ${kind || "src-unknown"}`;
}

function setCapBadge(id, value) {
  const el = $(id);
  if (!el) return;
  if (value === true) {
    el.textContent = "已支持";
    el.className = "badge";
  } else if (value === false) {
    el.textContent = "不支持";
    el.className = "badge warn";
  } else {
    el.textContent = "—";
    el.className = "badge dim";
    el.title = "设备未返回该能力状态";
  }
}

function setNotVerifiedBadge(id, value) {
  const el = $(id);
  if (!el) return;
  if (value === true) {
    el.textContent = "已支持";
    el.className = "badge";
  } else if (value && value !== "NOT_VERIFIED") {
    el.textContent = String(value);
    el.className = "badge dim";
  } else {
    el.textContent = "NOT VERIFIED";
    el.className = "badge dim";
    el.title = "设备";
  }
}

function formatDuration(ms) {
  const total = Math.max(0, Math.floor(Number(ms) || 0) / 1000);
  if (total < 60) return `${Math.round(total)} 秒`;
  if (total < 3600) return `${Math.floor(total / 60)} 分钟`;
  if (total < 86400) return `${Math.floor(total / 3600)} 小时 ${Math.floor((total % 3600) / 60)} 分`;
  return `${Math.floor(total / 86400)} 天 ${Math.floor((total % 86400) / 3600)} 小时`;
}

function formatMs(value) {
  const number = Number(value);
  return Number.isFinite(number) && number >= 0 ? `${Math.round(number)} ms` : "—";
}

function clamp01(value, fallback) {
  const number = Number(value);
  if (!Number.isFinite(number)) return fallback;
  return Math.max(0, Math.min(1, number));
}

function normalizeRegions(regions) {
  return (Array.isArray(regions) ? regions : []).map((region) => {
    const x = Math.min(clamp01(region.x, 0), 0.99);
    const y = Math.min(clamp01(region.y, 0), 0.99);
    const w = Math.max(0.01, Math.min(clamp01(region.w, 0.2), 1 - x));
    const h = Math.max(0.01, Math.min(clamp01(region.h, 0.2), 1 - y));
    return {
      x,
      y,
      w,
      h,
      r: Math.max(0, Math.min(255, Math.round(Number(region.r) || 0))),
      g: Math.max(0, Math.min(255, Math.round(Number(region.g) || 0))),
      b: Math.max(0, Math.min(255, Math.round(Number(region.b) || 0))),
      mode: Number.isFinite(Number(region.mode)) ? Number(region.mode) : 0,
    };
  });
}

function pct(value) {
  return `${(Number(value) * 100).toFixed(2)}%`;
}

function renderCamera(camera) {
  const data = camera || {};
  const status = $("camera-status");
  if (status) {
    let text;
    if (data.supported === false) {
      text = "不可用";
    } else if (data.online) {
      text = `在线 · ${data.width || "?"}×${data.height || "?"}`;
    } else if (data.error && /未启动/.test(String(data.error))) {
      text = "未启动";
    } else {
      text = "未连接";
    }
    status.textContent = text;
  }
  const select = $("camera-device");
  if (select && data.device_name && document.activeElement !== select) {
    let found = false;
    for (const option of select.options) {
      if (option.value === data.device_name) { found = true; break; }
    }
    if (!found) {
      const option = document.createElement("option");
      option.value = data.device_name;
      option.textContent = data.device_name;
      select.appendChild(option);
    }
    select.value = data.device_name;
  }
  const resolution = $("camera-resolution");
  if (resolution && data.width && data.height && document.activeElement !== resolution) {
    const target = `${Number(data.width)}x${Number(data.height)}`;
    if ([...resolution.options].some((option) => option.value === target)) resolution.value = target;
  }
}

function renderPrivacyStatus(privacy) {
  if (!privacy) return;
  deviceState.privacy = privacy;
  const count = Array.isArray(privacy.regions) ? privacy.regions.length : 0;
  setText("privacy-status", count ? `${count} 个区域` : "未设置");
  const syncNote = $("privacy-sync-note");
  if (syncNote) syncNote.textContent = privacy.device_synced ? "已同步" : "未同步";
  const consent = $("upload-consent");
  if (consent) consent.checked = !!privacy.upload_authorized;
  setText("upload-consent-status", privacy.upload_authorized ? "已开启" : "已关闭");
  const empty = $("privacy-preview-empty");
  if (empty && !deviceState.previewOk) {
    empty.hidden = false;
    empty.textContent = privacy.preview_available ? "" : "暂无预览";
  }
  const editingRegions = $("privacy-regions")?.contains(document.activeElement);
  if (!deviceState.dirty && !editingRegions) {
    const regions = normalizeRegions(privacy.regions);
    deviceState.regions = regions;
    if (deviceState.selected >= regions.length) deviceState.selected = regions.length - 1;
    renderPrivacyRegions();
  }
}

function renderDeviceStatus(payload) {
  const device = payload.device || {};
  const camera = payload.camera || {};
  const privacy = payload.privacy || {};
  deviceState.status = payload;
  const online = !!device.online;
  const supported = device.supported !== false;
  let label;
  let kind;
  let line;
  if (!supported) {
    label = "不可用";
    kind = "src-unknown";
    line = "不可用";
  } else if (online) {
    label = "在线";
    kind = "src-esp32";
    line = "在线";
  } else {
    label = "未连接";
    kind = "src-unknown";
    line = "未连接";
  }
  setDeviceBadge("device-link-badge", label, kind);
  setText("device-status-line", line);
  setText("device-port", device.port || "—");
  setText("device-transport", device.transport === "usb_serial" ? "USB 串口（usb_serial）" : (device.transport || "—"));
  setText("device-firmware", device.firmware || "—");
  setText("device-name", device.device_name || "—");
  setText(
    "device-last-contact",
    device.last_contact_at_utc
      ? `${relativeFromNow(device.last_contact_at_utc)}（${isoUtcLocalLabel(device.last_contact_at_utc)}）`
      : "—"
  );
  setText(
    "device-psram",
    device.free_psram != null
      ? `${formatBytes(device.free_psram)} 可用 / ${formatBytes(device.psram)}`
      : "—"
  );
  const stats = device.stats || {};
  const decodeMs = stats.last_decode_ms ?? stats.decode_ms;
  const maskMs = stats.last_mask_ms ?? stats.mask_ms;
  const encodeMs = stats.last_encode_ms ?? stats.encode_ms;
  const totalMs = stats.last_total_ms ?? stats.total_ms;
  setText("device-frames", `${stats.frames_ok ?? "—"} / ${stats.frames_failed ?? "—"}`);
  setText("device-uptime", device.uptime_ms != null ? formatDuration(device.uptime_ms) : "—");
  const error = $("device-error");
  if (error) {
    const text = device.error || (!supported ? "设备不受支持" : "");
    error.hidden = !text;
    error.textContent = text
      ? (/COM\d|串口|serial|无响应|timed out|timeout/i.test(text) ? "设备未连接" : String(text).slice(0, 120))
      : "";
  }
  const capabilities = device.capabilities || {};
  setCapBadge("cap-decode", capabilities.decode);
  setCapBadge("cap-mask", capabilities.fixed_region_mask);
  setCapBadge("cap-encode", capabilities.encode);
  const dynamic = device.dynamic_detection || {};
  setNotVerifiedBadge("cap-face", dynamic.face);
  setNotVerifiedBadge("cap-screen", dynamic.screen);
  setText(
    "device-timings",
    totalMs != null
      ? `最近一帧耗时：解码 ${formatMs(decodeMs)} · 遮挡 ${formatMs(maskMs)} · 重编码 ${formatMs(encodeMs)} · 总计 ${formatMs(totalMs)}`
      : "最近一帧耗时：—（设备尚未返回处理帧）"
  );
  renderCamera(camera);
  renderPrivacyStatus(privacy);
}

function renderDeviceUnavailable(data) {
  const detail = data?.detail || data?.error || "HTTP 错误";
  setDeviceBadge("device-link-badge", "未支持", "src-unknown");
  setText("device-status-line", "");
  ["device-port", "device-transport", "device-firmware", "device-name", "device-last-contact", "device-psram", "device-frames", "device-uptime"].forEach((id) => setText(id, "—"));
  ["cap-decode", "cap-mask", "cap-encode", "cap-face", "cap-screen"].forEach((id) => setCapBadge(id, null));
  setText("device-timings", "最近一帧耗时：—");
  const error = $("device-error");
  if (error) {
    error.hidden = false;
    error.textContent = "读取失败";
  }
  setText("camera-status", "读取失败");
  setText("privacy-status", "读取失败");
  setText("privacy-sync-note", "");
  setText("upload-consent-status", "读取失败");
}

async function loadDeviceStatus(probe = false) {
  const card = $("device-card");
  if (!card) return;
  let data;
  try {
    data = await api(`/api/v2/device/status${probe ? "" : "?probe=false"}`);
  } catch (error) {
    data = null;
  }
  if (!data || !data.ok) {
    renderDeviceUnavailable(data);
    return;
  }
  renderDeviceStatus(data);
}

// 最近观察页：只读缓存状态（probe=false），避免和采集服务争抢串口
async function loadObserveDeviceStatus() {
  if (!$("observe-feature-source")) return;
  let data;
  try {
    data = await api("/api/v2/device/status?probe=false");
  } catch (error) {
    data = null;
  }
  state.observeDevice = data && data.ok ? data.device : null;
  renderObserveSourceBadge();
}

async function loadCameraList() {
  const select = $("camera-device");
  if (!select || deviceState.camerasLoaded) return;
  let data;
  try {
    data = await api("/api/v2/device/cameras");
  } catch (error) {
    data = null;
  }
  if (!data || !data.ok) {
    if (!select.options.length) {
      const option = document.createElement("option");
      option.value = "";
      option.textContent = "设备列表不可用";
      select.appendChild(option);
    }
    return;
  }
  const cameras = Array.isArray(data.cameras) ? data.cameras : [];
  select.innerHTML = "";
  if (!cameras.length) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "未检测到 USB 相机";
    select.appendChild(option);
  }
  cameras.forEach((camera) => {
    const name = camera?.name || camera?.device_name || "";
    if (!name) return;
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    select.appendChild(option);
  });
  deviceState.camerasLoaded = true;
  const current = deviceState.status?.camera?.device_name;
  if (current && [...select.options].some((option) => option.value === current)) select.value = current;
}

function renderPrivacyRegions() {
  const overlay = $("privacy-overlay");
  const list = $("privacy-regions");
  const hint = $("privacy-editor-hint");
  const regions = deviceState.regions;
  if (overlay) {
    overlay.querySelectorAll(".privacy-region").forEach((node) => node.remove());
    const fragment = document.createDocumentFragment();
    regions.forEach((region, index) => {
      const node = document.createElement("div");
      node.className = `privacy-region${index === deviceState.selected ? " is-selected" : ""}`;
      node.dataset.regionIndex = String(index);
      node.style.left = pct(region.x);
      node.style.top = pct(region.y);
      node.style.width = pct(region.w);
      node.style.height = pct(region.h);
      node.title = `区域 ${index + 1}`;
      const tag = document.createElement("span");
      tag.className = "privacy-region-index";
      tag.textContent = String(index + 1);
      node.appendChild(tag);
      fragment.appendChild(node);
    });
    overlay.appendChild(fragment);
  }
  if (list) {
    list.innerHTML = regions.length
      ? regions.map((region, index) => `<div class="privacy-region-row${index === deviceState.selected ? " is-selected" : ""}" data-row-index="${index}">
          <span class="privacy-region-index">#${index + 1}</span>
          ${["x", "y", "w", "h"].map((field) => `<label>${field.toUpperCase()}<input type="number" min="0" max="100" step="1" value="${Math.round(region[field] * 100)}" data-region-field="${field}" data-region-row="${index}" /></label>`).join("")}
          <button type="button" data-remove-region="${index}">删除</button>
        </div>`).join("")
      : '<p class="empty-note">未设置</p>';
  }
}

function updateRegionOverlay() {
  const overlay = $("privacy-overlay");
  if (!overlay) return;
  overlay.querySelectorAll(".privacy-region").forEach((node) => {
    const index = Number(node.dataset.regionIndex);
    const region = deviceState.regions[index];
    if (!region) { node.remove(); return; }
    node.style.left = pct(region.x);
    node.style.top = pct(region.y);
    node.style.width = pct(region.w);
    node.style.height = pct(region.h);
    node.classList.toggle("is-selected", index === deviceState.selected);
  });
}

function regionPoint(event, element) {
  const rect = element.getBoundingClientRect();
  if (!rect.width || !rect.height) return null;
  return {
    x: Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width)),
    y: Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height)),
  };
}

function bindPrivacyOverlay() {
  const stage = $("privacy-stage");
  const overlay = $("privacy-overlay");
  const image = $("privacy-preview");
  if (!stage || !overlay || overlay.dataset.bound) return;
  overlay.dataset.bound = "1";
  overlay.addEventListener("pointerdown", (event) => {
    if (!image || image.hidden || !image.src) return;
    const regionNode = event.target.closest("[data-region-index]");
    if (regionNode) {
      deviceState.selected = Number(regionNode.dataset.regionIndex);
      renderPrivacyRegions();
      return;
    }
    const point = regionPoint(event, image);
    if (!point) return;
    event.preventDefault();
    const draft = document.createElement("div");
    draft.className = "privacy-region privacy-region-draft";
    draft.style.left = pct(point.x);
    draft.style.top = pct(point.y);
    draft.style.width = "0%";
    draft.style.height = "0%";
    overlay.appendChild(draft);
    deviceState.drag = { startX: point.x, startY: point.y, draft };
    stage.setPointerCapture?.(event.pointerId);
  });
  stage.addEventListener("pointermove", (event) => {
    const drag = deviceState.drag;
    if (!drag) return;
    const point = regionPoint(event, image);
    if (!point) return;
    const x = Math.min(drag.startX, point.x);
    const y = Math.min(drag.startY, point.y);
    const width = Math.abs(point.x - drag.startX);
    const height = Math.abs(point.y - drag.startY);
    drag.draft.style.left = pct(x);
    drag.draft.style.top = pct(y);
    drag.draft.style.width = pct(width);
    drag.draft.style.height = pct(height);
    drag.current = { x, y, w: width, h: height };
  });
  const finish = () => {
    const drag = deviceState.drag;
    if (!drag) return;
    deviceState.drag = null;
    drag.draft.remove();
    const area = drag.current;
    if (!area || area.w < 0.02 || area.h < 0.02) return;
    deviceState.regions.push({ ...area, r: 0, g: 0, b: 0, mode: 0 });
    deviceState.selected = deviceState.regions.length - 1;
    deviceState.dirty = true;
    renderPrivacyRegions();
  };
  stage.addEventListener("pointerup", finish);
  stage.addEventListener("pointercancel", finish);
}

function updatePrivacyRegionField(index, field, percentValue) {
  const region = deviceState.regions[index];
  if (!region) return;
  const value = Math.max(0, Math.min(1, (Number(percentValue) || 0) / 100));
  if (field === "x") region.x = Math.min(value, 1 - region.w);
  else if (field === "y") region.y = Math.min(value, 1 - region.h);
  else if (field === "w") region.w = Math.min(Math.max(value, 0.01), 1 - region.x);
  else if (field === "h") region.h = Math.min(Math.max(value, 0.01), 1 - region.y);
  region.x = Math.max(0, region.x);
  region.y = Math.max(0, region.y);
  deviceState.dirty = true;
  updateRegionOverlay();
}

async function savePrivacyConfig() {
  const button = $("privacy-save");
  const invalid = deviceState.regions.some(
    (region) =>
      !(region.w > 0.001 && region.h > 0.001) ||
      region.x + region.w > 1.00001 ||
      region.y + region.h > 1.00001
  );
  if (invalid) {
    toast("存在超出画面边界或宽高为 0 的区域，请先修正");
    return;
  }
  if (button) button.disabled = true;
  try {
    const data = await api("/api/v2/device/privacy", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ regions: deviceState.regions }),
    });
    if (!data || !data.ok) {
      toast(`保存隐私配置失败：${data?.detail || data?.error || "未知错误"}`);
      return;
    }
    deviceState.dirty = false;
    if (deviceState.privacy) {
      const next = {
        ...deviceState.privacy,
        config_version: data.config_version ?? deviceState.privacy.config_version,
        device_synced: !!data.device_synced,
        device_config_version: data.device_config_version ?? deviceState.privacy.device_config_version,
      };
      renderPrivacyStatus(next);
    }
    toast(data.device_synced ? "隐私区域已保存并同步到设备" : "隐私区域已保存，设备端尚未同步", true);
    await loadDeviceStatus();
  } catch (error) {
    toast(`保存隐私配置失败：${error.message || error}`);
  } finally {
    if (button) button.disabled = false;
  }
}

async function loadDevicePreview(force) {
  const image = $("privacy-preview");
  const empty = $("privacy-preview-empty");
  const stage = $("privacy-stage");
  if (!image || !empty) return false;
  const markMissing = () => {
    deviceState.previewOk = false;
    image.hidden = true;
    stage?.classList.remove("has-preview");
  };
  if (deviceState.previewOk && !force) return true;
  try {
    const response = await fetch(`/api/v2/device/preview?t=${Date.now()}`, { cache: "no-store" });
    if (!response.ok) {
      markMissing();
      empty.hidden = false;
      empty.textContent = response.status === 404
        ? "还没有设备处理后的预览图：先点击“测试采集”"
        : `预览读取失败（HTTP ${response.status}）；图像不可用时不会用其他画面冒充`;
      return false;
    }
    const blob = await response.blob();
    if (deviceState.previewUrl) URL.revokeObjectURL(deviceState.previewUrl);
    deviceState.previewUrl = URL.createObjectURL(blob);
    image.src = deviceState.previewUrl;
    image.hidden = false;
    empty.hidden = true;
    deviceState.previewOk = true;
    stage?.classList.add("has-preview");
    return true;
  } catch (error) {
    markMissing();
    empty.hidden = false;
    empty.textContent = `预览读取失败：${error.message || error}`;
    return false;
  }
}

function renderCaptureSteps(data) {
  const wrap = $("camera-test-result");
  const box = $("camera-test-steps");
  const meta = $("camera-test-meta");
  if (!wrap || !box || !meta) return;
  wrap.hidden = false;
  const steps = data.steps || {};
  const rows = [
    ["相机", steps.camera_captured],
    ["设备", steps.device_processed],
    ["校验", steps.privacy_verified],
  ];
  box.innerHTML = rows
    .map(([label, ok]) => `<div class="device-step"><span class="device-step-label">${label}</span><span class="badge ${ok ? "" : "warn"}">${ok ? "通过" : "失败"}</span></div>`)
    .join("");
  const image = data.image || {};
  const device = data.device || {};
  const parts = [];
  if (image.width && image.height) parts.push(`${image.width}×${image.height}`);
  if (device.total_ms != null) parts.push(`${formatMs(device.total_ms)}`);
  meta.textContent = parts.join(" · ");
  if (data.ok === false || data.error) {
    const error = document.createElement("p");
    error.className = "device-test-error";
    error.textContent = `${data.error || "失败"}`;
    box.appendChild(error);
  }
}

async function runCameraTest() {
  const button = $("camera-test");
  const wrap = $("camera-test-result");
  if (button) button.disabled = true;
  if (wrap) {
    wrap.hidden = false;
    const box = $("camera-test-steps");
    if (box) box.innerHTML = '<p class="device-test-meta">采集中…</p>';
    const meta = $("camera-test-meta");
    if (meta) meta.textContent = "";
  }
  setText("camera-status", "采集中…");
  try {
    const data = await api("/api/v2/device/test-capture", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    if (!data || (!data.ok && !data.steps)) {
      if (wrap) wrap.hidden = true;
      setText("camera-status", `测试采集失败：${data?.detail || data?.error || "接口不可用"}`);
      toast(`测试采集失败：${data?.detail || data?.error || "接口不可用"}`);
      return;
    }
    renderCaptureSteps(data);
    if (data.ok) {
      await loadDevicePreview(true);
      setText("camera-status", "已完成");
      toast("已完成", true);
    } else {
      setText("camera-status", `测试采集失败：${data.error || "设备链路未完成"}`);
    }
    await loadDeviceStatus();
  } catch (error) {
    if (wrap) wrap.hidden = true;
    setText("camera-status", `测试采集失败：${error.message || error}`);
    toast(`测试采集失败：${error.message || error}`);
  } finally {
    if (button) button.disabled = false;
  }
}

async function saveCameraConfig() {
  const button = $("camera-save");
  const select = $("camera-device");
  const resolution = $("camera-resolution");
  const deviceName = (select?.value || "").trim();
  if (!deviceName) {
    toast("请选择一个 USB 相机设备");
    return;
  }
  const [width, height] = (resolution?.value || "1280x720").split("x").map(Number);
  if (button) button.disabled = true;
  try {
    const data = await api("/api/v2/device/camera", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ device_name: deviceName, width, height }),
    });
    if (!data || !data.ok) {
      toast(`保存相机配置失败：${data?.detail || data?.error || "未知错误"}`);
      return;
    }
    renderCamera(data.camera);
    toast("相机配置已保存", true);
    await loadDeviceStatus();
  } catch (error) {
    toast(`保存相机配置失败：${error.message || error}`);
  } finally {
    if (button) button.disabled = false;
  }
}

async function toggleUploadConsent() {
  const checkbox = $("upload-consent");
  if (!checkbox) return;
  const next = !!checkbox.checked;
  checkbox.disabled = true;
  try {
    const data = await api("/api/v2/vision/authorize", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: next }),
    });
    if (!data || !data.ok) {
      checkbox.checked = !next;
      toast(`切换上传授权失败：${data?.detail || data?.error || "未知错误"}`);
      return;
    }
    if (deviceState.privacy) deviceState.privacy.upload_authorized = next;
    setText(
      "upload-consent-status",
      next ? "已授权：只上传设备端隐私处理后的图像" : "未授权：不会上传任何图像到云端"
    );
    toast(next ? "已授权上传设备端处理后的图像" : "已关闭云端上传授权", true);
    await loadStatus();
  } catch (error) {
    checkbox.checked = !next;
    toast(`切换上传授权失败：${error.message || error}`);
  } finally {
    checkbox.disabled = false;
  }
}

function stopDevicePolling() {
  if (deviceState.pollTimer) {
    window.clearInterval(deviceState.pollTimer);
    deviceState.pollTimer = 0;
  }
}

function startDevicePolling() {
  if (deviceState.pollTimer || PAGE !== "settings") return;
  if (document.hidden) return;
  deviceState.pollTimer = window.setInterval(() => {
    if (!document.hidden) loadDeviceStatus();
  }, 5000);
}

function initDeviceSettings() {
  bindPrivacyOverlay();
  const test = $("camera-test");
  if (test && !test.dataset.bound) {
    test.dataset.bound = "1";
    test.addEventListener("click", runCameraTest);
  }
  const saveCamera = $("camera-save");
  if (saveCamera && !saveCamera.dataset.bound) {
    saveCamera.dataset.bound = "1";
    saveCamera.addEventListener("click", saveCameraConfig);
  }
  const addRegion = $("privacy-add-region");
  if (addRegion && !addRegion.dataset.bound) {
    addRegion.dataset.bound = "1";
    addRegion.addEventListener("click", () => {
      deviceState.regions.push({ x: 0.05, y: 0.05, w: 0.2, h: 0.2, r: 0, g: 0, b: 0, mode: 0 });
      deviceState.selected = deviceState.regions.length - 1;
      deviceState.dirty = true;
      renderPrivacyRegions();
    });
  }
  const savePrivacy = $("privacy-save");
  if (savePrivacy && !savePrivacy.dataset.bound) {
    savePrivacy.dataset.bound = "1";
    savePrivacy.addEventListener("click", savePrivacyConfig);
  }
  const reloadPreview = $("privacy-reload-preview");
  if (reloadPreview && !reloadPreview.dataset.bound) {
    reloadPreview.dataset.bound = "1";
    reloadPreview.addEventListener("click", () => loadDevicePreview(true));
  }
  const regions = $("privacy-regions");
  if (regions && !regions.dataset.bound) {
    regions.dataset.bound = "1";
    regions.addEventListener("input", (event) => {
      const input = event.target.closest("[data-region-field]");
      if (!input) return;
      updatePrivacyRegionField(Number(input.dataset.regionRow), input.dataset.regionField, input.value);
    });
    regions.addEventListener("click", (event) => {
      const remove = event.target.closest("[data-remove-region]");
      if (remove) {
        const index = Number(remove.dataset.removeRegion);
        deviceState.regions.splice(index, 1);
        deviceState.selected = Math.min(deviceState.selected, deviceState.regions.length - 1);
        deviceState.dirty = true;
        renderPrivacyRegions();
        return;
      }
      const row = event.target.closest("[data-row-index]");
      if (row) {
        deviceState.selected = Number(row.dataset.rowIndex);
        renderPrivacyRegions();
      }
    });
  }
  const consent = $("upload-consent");
  if (consent && !consent.dataset.bound) {
    consent.dataset.bound = "1";
    consent.addEventListener("change", toggleUploadConsent);
  }
  if (!deviceState.pollBound) {
    deviceState.pollBound = true;
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        stopDevicePolling();
      } else {
        loadDeviceStatus();
        startDevicePolling();
      }
    });
    window.addEventListener("pagehide", stopDevicePolling);
  }
}

async function loadDeviceSettings() {
  if (!$("device-card")) return;
  await Promise.all([loadDeviceStatus(true), loadCameraList()]);
  if (deviceState.privacy?.preview_available && !deviceState.previewOk) {
    await loadDevicePreview(false);
  }
  startDevicePolling();
}

// ---------------- 存储与记忆设置 ----------------
function formatCount(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  if (number >= 10000) return `${(number / 10000).toFixed(2)} 万`;
  return `${Math.round(number)}`;
}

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

async function loadObserveSettings() {
  const box = $("observe-settings-status");
  const badge = $("observe-settings-badge");
  if (!box) return;
  try {
    const data = await api("/api/v2/service/status");
    const service = data.service || {};
    const paused = !!service.paused || service.state === "PAUSED";
    const running = !!service.running;
    if (badge) {
      badge.textContent = paused ? "已暂停" : running ? "自动观察中" : service.state || "未运行";
      badge.className = `source-badge ${paused ? "src-unknown" : running ? "src-esp32" : ""}`;
    }
    box.textContent = paused
      ? "已暂停：不会继续抓拍；点击“恢复观察”后继续"
      : running
        ? `自动观察中 · 每 ${Number(service.interval_seconds || 5).toFixed(0)} 秒 · 最近成功 ${service.last_success_at_utc || "—"}`
        : `未运行${service.degraded_reason ? ` · ${service.degraded_reason}` : ""}`;
    const pause = $("observe-pause-btn");
    const resume = $("observe-resume-btn");
    if (pause) pause.disabled = paused;
    if (resume) resume.disabled = !paused;
  } catch (error) {
    box.textContent = "读取观察状态失败：本地服务不可用";
  }
}

async function setObservePaused(paused) {
  const data = await api(paused ? "/api/v2/service/pause" : "/api/v2/service/resume", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  if (!data || !data.ok) {
    toast(`操作失败：${data?.detail || data?.error || "未知错误"}`);
    return;
  }
  toast(paused ? "观察已暂停，不会再抓拍" : "观察已恢复", true);
  await Promise.all([loadObserveSettings(), loadStatus()]);
}

function initSettings() {
  initDeviceSettings();
  const pause = $("observe-pause-btn");
  if (pause && !pause.dataset.bound) {
    pause.dataset.bound = "1";
    pause.addEventListener("click", () => setObservePaused(true));
  }
  const resume = $("observe-resume-btn");
  if (resume && !resume.dataset.bound) {
    resume.dataset.bound = "1";
    resume.addEventListener("click", () => setObservePaused(false));
  }
  const vlmToggle = $("auto-vlm-toggle");
  if (vlmToggle && !vlmToggle.dataset.bound) {
    vlmToggle.dataset.bound = "1";
    vlmToggle.addEventListener("click", toggleAutoVlm);
  }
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
    await loadObserveDeviceStatus();
    return;
  }
  if (PAGE === "search") { // dead: unreachable（无 search 页面）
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
    // 深链接：兼容新 uid= 与旧 track=，值可能是 obj-... 字符串 UID
    const objectParam = (params.get("uid") || params.get("track") || "").trim();
    if (objectParam) {
      await openItemDetail(objectParam, document.body);
      history.replaceState(null, "", `/items?uid=${encodeURIComponent(objectParam)}`);
    }
    return;
  }
  if (PAGE === "settings") {
    await loadStorageSettings();
    await loadObserveSettings();
    await loadBackupStatus();
    await loadDeviceSettings();
    return;
  }
  if (PAGE === "timeline") { // dead: unreachable（无 timeline 页面）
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
    if (PAGE === "home") {
      await loadTodaySummary();
      await loadLongTermMemory();
      await loadHomeDeviceHint();
    }
    if (PAGE === "items") await loadObjects();
    if (PAGE === "observe") {
      await loadLatestCapture();
      await loadObserveItems();
      await loadObserveDeviceStatus();
    }
    if (PAGE === "timeline") await loadTimeline(); // dead: unreachable（无 timeline 页面）
  }, 6000);
}

document.addEventListener("DOMContentLoaded", initPage);

/* ---------------------------------------------------------------
 * 应用端（PWA）：注册 Service Worker，让页面可以被"安装为应用"
 * 只在 http(s) 同源下注册；本地回环（127.0.0.1/localhost）同样满足安全上下文
 * 注册失败不影响任何原有功能，因此静默处理
 * ------------------------------------------------------------- */
(function registerFindyServiceWorker() {
  if (!("serviceWorker" in navigator)) return;
  if (location.protocol !== "http:" && location.protocol !== "https:") return;
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {
      /* 忽略：部分浏览器/隐私模式下会拒绝注册 */
    });
  });
})();