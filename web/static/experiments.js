(() => {
  const $ = (id) => document.getElementById(id);
  const api = async (path, options = {}) => {
    const response = await fetch(path, options);
    let data = null;
    try { data = await response.json(); } catch (error) { data = { ok: false }; }
    return data;
  };
  const setText = (id, text) => { const el = $(id); if (el) el.textContent = text; };
  const toast = (message) => {
    const el = $("toast");
    if (!el) return;
    el.textContent = message;
    el.classList.remove("hidden");
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.add("hidden"), 5000);
  };

  async function loadLong() {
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

  async function loadRecord() {
    try {
      const data = await api("/api/record/status");
      const status = data.status || {};
      setText("record-status", status.running
        ? `运行中 · ${status.frames || 0} 帧 · 失败 ${status.failures || 0}`
        : `未运行 · 已记录 ${status.frames || 0} 帧`);
      const button = $("record-btn");
      if (button) button.textContent = status.running ? "停止连续拍图" : "开始连续拍图";
      const image = $("record-img");
      if (image && data.latest?.file) {
        image.hidden = false;
        image.src = `/api/record/latest/image?t=${Date.now()}`;
      }
    } catch (error) {
      setText("record-status", "状态不可用");
    }
  }

  async function toggleRecord() {
    const status = await api("/api/record/status");
    const running = !!status?.status?.running;
    await api(running ? "/api/record/stop" : "/api/record/start", { method: "POST" });
    await loadRecord();
    toast(running ? "连续拍图已停止" : "连续拍图已启动（只记录）");
  }

  async function analyzeLatestRecord() {
    try {
      const data = await api("/api/record/analyze-latest", { method: "POST" });
      if (!data.ok) throw new Error(data.error || "识别失败");
      toast(`最新录制帧：${(data.detections || []).length} 个物品`);
    } catch (error) {
      toast(`识别失败：${error.message || error}`);
    }
  }

  $("record-btn")?.addEventListener("click", toggleRecord);
  $("record-analyze")?.addEventListener("click", analyzeLatestRecord);
  loadLong();
  loadRecord();
  window.setInterval(loadLong, 5000);
  window.setInterval(loadRecord, 5000);
})();
