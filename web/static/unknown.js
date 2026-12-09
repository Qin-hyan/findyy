(() => {
  const $ = (id) => document.getElementById(id);
  let items = [];
  let current = null;
  let lastClaimId = null;
  let lastClaim = null; // { objectUid, name } for the post-claim verification
  let pendingCandidate = null;
  const zoom = { scale: 1, x: 0, y: 0, dragging: false, startX: 0, startY: 0, originX: 0, originY: 0 };
  const CLAIM_STORAGE_KEY = "findy-last-claim-object";

  const escapeHtml = (value) => String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");

  function showBanner(text, objectUid, objectName) {
    const banner = $("unknown-claim-banner");
    if (!banner) return;
    $("unknown-claim-text").textContent = text;
    const link = $("unknown-claim-link");
    if (link) {
      if (objectUid) {
        link.href = `/items?uid=${encodeURIComponent(objectUid)}`;
        link.hidden = false;
      } else {
        link.hidden = true;
        link.removeAttribute("href");
      }
    }
    const verify = $("unknown-verify");
    if (verify) verify.hidden = !objectUid;
    const accept = $("unknown-verify-accept");
    if (accept) {
      accept.hidden = true;
      accept.removeAttribute("data-candidate");
    }
    pendingCandidate = null;
    const result = $("unknown-verify-result");
    if (result) {
      result.hidden = true;
      result.textContent = "";
      result.className = "unknown-verify-result";
    }
    lastClaim = objectUid ? { objectUid, name: objectName || "" } : null;
    banner.hidden = false;
    if (objectUid) {
      try {
        sessionStorage.setItem(CLAIM_STORAGE_KEY, JSON.stringify({ objectUid, name: objectName || "" }));
      } catch (error) { /* ignore quota/private mode */ }
    }
  }

  function restoreBanner() {
    let saved = null;
    try {
      saved = JSON.parse(sessionStorage.getItem(CLAIM_STORAGE_KEY) || "null");
    } catch (error) {
      saved = null;
    }
    if (saved && saved.objectUid) {
      showBanner(`已创建「${saved.name || saved.objectUid}」`, saved.objectUid, saved.name || "");
    }
  }

  function clearBanner() {
    const banner = $("unknown-claim-banner");
    if (banner) banner.hidden = true;
    if ($("unknown-claim-text")) $("unknown-claim-text").textContent = "";
    const link = $("unknown-claim-link");
    if (link) {
      link.hidden = true;
      link.removeAttribute("href");
    }
    const verify = $("unknown-verify");
    if (verify) verify.hidden = true;
    const accept = $("unknown-verify-accept");
    if (accept) {
      accept.hidden = true;
      accept.removeAttribute("data-candidate");
    }
    pendingCandidate = null;
    const result = $("unknown-verify-result");
    if (result) {
      result.hidden = true;
      result.textContent = "";
      result.className = "unknown-verify-result";
    }
    lastClaim = null;
    try {
      sessionStorage.removeItem(CLAIM_STORAGE_KEY);
    } catch (error) { /* ignore */ }
  }

  function toast(text, ok = false) {
    const el = $("toast");
    if (!el) return;
    el.textContent = text;
    el.classList.remove("hidden");
    el.style.borderColor = ok ? "#d5dfb8" : "";
    el.style.background = ok ? "#eef2df" : "";
    window.clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.add("hidden"), 5000);
  }

  function cropUrl(item) {
    return item.observation_uid
      ? `/api/v2/observations/${encodeURIComponent(item.observation_uid)}/crop`
      : "";
  }

  function sourceKindName(kind) {
    return {
      esp32: "设备",
      esp32_serial: "设备",
      replay: "图片回放",
      upload: "上传图片",
      android: "Android 手机",
      webcam: "本机相机",
      unknown: "未知来源",
    }[kind] || "未知来源";
  }

  function identityStatusLabel(status) {
    return {
      confirmed: "已确认",
      candidate: "有候选",
      unresolved: "未解析",
      rejected: "已拒绝",
    }[status] || (status ? String(status) : "未知");
  }

  function pendingReasons(item) {
    const reasons = [];
    const confidence = Number(item.confidence);
    if (Number.isFinite(confidence) && confidence > 0) {
      reasons.push(`置信度 ${Math.round(confidence * 100)}%`);
    }
    if (item.uncertainty_reason) reasons.push(item.uncertainty_reason);
    if (item.identity_status) reasons.push(`身份状态：${identityStatusLabel(item.identity_status)}`);
    const candidates = Array.isArray(item.candidates) ? item.candidates : [];
    if (candidates.length) {
      const top = candidates.reduce(
        (best, row) => (Number(row.score) > Number(best.score) ? row : best),
        candidates[0]
      );
      const topScore = Number(top?.score);
      reasons.push(
        `${candidates.length} 个身份候选` + (Number.isFinite(topScore) ? `，最高 ${Math.round(topScore * 100)}%` : "")
      );
    } else if (item.object_uid) {
      reasons.push("已关联物品但未被用户确认");
    } else {
      reasons.push("没有可关联的已有物品");
    }
    return reasons;
  }

  function bboxOverlayHtml(item, isFullFrame) {
    if (!isFullFrame || !item.bbox_norm) return "";
    const parts = String(item.bbox_norm).split(",").map((value) => Number(value));
    if (parts.length !== 4 || !parts.every((value) => Number.isFinite(value))) return "";
    const x1 = Math.max(0, Math.min(1, parts[0]));
    const y1 = Math.max(0, Math.min(1, parts[1]));
    const x2 = Math.max(0, Math.min(1, parts[2]));
    const y2 = Math.max(0, Math.min(1, parts[3]));
    return `left:${(x1 * 100).toFixed(2)}%;top:${(y1 * 100).toFixed(2)}%;width:${(Math.max(0.01, x2 - x1) * 100).toFixed(2)}%;height:${(Math.max(0.01, y2 - y1) * 100).toFixed(2)}%`;
  }

  async function dismissNonObjects() {
    const button = $("unknown-dismiss-nonobjects");
    if (!button) return;
    button.disabled = true;
    try {
      const preview = await (await fetch("/api/v2/pending/dismiss-non-objects?dry_run=true&limit=500", {
        method: "POST",
      })).json();
      const matched = Number(preview.matched || 0);
      if (!matched) {
        window.alert("没有可清理的误检（当前类别里没有桌面/背景/未知等）");
        return;
      }
      if (!window.confirm(`将清理 ${matched} 条"不是物品"的观察（${(preview.categories || []).join("、")}），确定吗？`)) return;
      const result = await (await fetch("/api/v2/pending/dismiss-non-objects?dry_run=false&limit=500", {
        method: "POST",
      })).json();
      window.alert(`已清理 ${result.dismissed || 0} 条，剩余 ${result.pending_left ?? "?"} 条待确认`);
      await load();
    } catch (error) {
      window.alert("清理失败：" + (error.message || error));
    } finally {
      button.disabled = false;
    }
  }

  async function load() {
    const grid = $("unknown-grid");
    if (!grid) return;
    try {
      const response = await fetch("/api/v2/pending?limit=100", { cache: "no-store" });
      const data = await response.json();
      items = data.ok ? (data.items || []) : [];
      if (!items.length) {
        grid.innerHTML = '<p class="unknown-empty">暂无未确认观察；VLM 发现的新目标会先进入这里，不会直接成为正式物品</p>';
        return;
      }
      grid.innerHTML = items.map((item) => {
        return `
        <article class="unknown-card" tabindex="0" role="button"
          data-observation="${escapeHtml(item.observation_uid)}"
          aria-label="${escapeHtml(item.category || "未确认观察")}">
          <img src="${escapeHtml(cropUrl(item))}" alt="${escapeHtml(item.category || "观察裁剪图")}" loading="lazy" decoding="async" />
          <button class="unknown-card-del" type="button" title="不是物品？删除这条观察"
            data-del="${escapeHtml(item.observation_uid)}" aria-label="删除这条观察">×</button>
          <span class="unknown-card-name">${escapeHtml(item.category || "未确认观察")}</span>
          <span class="unknown-card-sub">${escapeHtml(item.description || "")}</span>
        </article>`;
      }).join("");
      grid.querySelectorAll(".unknown-card-del").forEach((button) => {
        button.addEventListener("click", async (event) => {
          event.stopPropagation();
          const uid = button.dataset.del;
          if (!uid) return;
          if (!window.confirm("确定删除这条观察？（不是物品的误检可以删掉）")) return;
          try {
            const res = await fetch(`/api/v2/observations/${encodeURIComponent(uid)}/dismiss`, {
              method: "POST",
            });
            if (!res.ok) {
              const detail = await res.json().catch(() => ({}));
              throw new Error(detail.detail || res.status);
            }
            button.closest(".unknown-card")?.remove();
            if (!grid.querySelector(".unknown-card")) {
              grid.innerHTML = '<p class="unknown-empty">暂无未确认观察</p>';
            }
          } catch (error) {
            window.alert("删除失败：" + (error.message || error));
          }
        });
      });
      grid.querySelectorAll(".unknown-card").forEach((card) => {
        const open = () => show(card.dataset.observation);
        card.addEventListener("click", open);
        card.addEventListener("keydown", (event) => {
          if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); }
        });
      });
    } catch (error) {
      grid.innerHTML = '<p class="unknown-empty">读取未确认观察失败</p>';
    }
  }

  function candidateOptions(item) {
    const select = $("unknown-existing");
    if (!select) return;
    const options = ['<option value="">新建独立 Object</option>'];
    const seen = new Set();
    (item.candidates || []).forEach((candidate) => {
      const uid = candidate.object_uid;
      if (!uid || seen.has(uid)) return;
      seen.add(uid);
      const target = candidate.candidate_object || {};
      const label = target.display_name || candidate.object_uid;
      options.push(`<option value="${escapeHtml(uid)}">已有：${escapeHtml(label)}（${escapeHtml(uid)}）</option>`);
    });
    select.innerHTML = options.join("");
    select.value = "";
  }

  function updateExistingUi() {
    const select = $("unknown-existing");
    const hasExisting = !!(select && select.value);
    const renameRow = $("unknown-rename-row");
    if (renameRow) renameRow.hidden = !hasExisting;
    const renameBox = $("unknown-rename");
    if (!hasExisting && renameBox) renameBox.checked = false;
    const nameEl = $("unknown-name");
    if (nameEl) {
      nameEl.placeholder = "物品名称";
    }
    const hint = $("unknown-suggestion");
    if (!hint) return;
    const best = (current?.candidates || [])[0] || null;
    if (hasExisting) {
      hint.textContent = "只把这条观察关联到已有物品，默认不修改物品名称";
    } else if (best) {
      hint.textContent = `系统找到相似物品「${best.candidate_object?.display_name || best.object_uid}」，但不会自动合并；可关联已有物品或新建`;
    } else {
      hint.textContent = "填写名称后才会创建正式物品，并回溯历史观察";
    }
  }

  function show(observationUid) {
    const item = items.find((row) => row.observation_uid === observationUid);
    if (!item) return;
    current = item;
    const shot = $("unknown-shot-image");
    const bbox = $("unknown-bbox");
    const captureId = item.capture_id;
    const candidateFull = item.image_url || (captureId ? `/api/v2/captures/${encodeURIComponent(captureId)}/image` : "");
    const isFullFrame = !!candidateFull && !/\/crop(\?|$)/.test(candidateFull);
    const imageUrl = isFullFrame ? candidateFull : (cropUrl(item) || candidateFull);
    if (shot) {
      shot.src = imageUrl;
      shot.alt = isFullFrame
        ? "该物品被发现时的观察画面（框选为观察位置）"
        : "该物品的观察裁剪图（无完整画面，不显示位置框）";
    }
    if (bbox) {
      const style = bboxOverlayHtml(item, isFullFrame);
      if (style) {
        bbox.setAttribute("style", style);
        bbox.hidden = false;
      } else {
        bbox.hidden = true;
        bbox.removeAttribute("style");
      }
    }
    if ($("unknown-name")) $("unknown-name").value = "";
    if ($("unknown-description")) $("unknown-description").value = "";
    candidateOptions(item);
    updateExistingUi();
    resetZoom();
    if ($("unknown-detail")) $("unknown-detail").hidden = false;
    $("unknown-name")?.focus({ preventScroll: true });
  }

  function close() {
    if ($("unknown-detail")) $("unknown-detail").hidden = true;
    current = null;
  }

  async function save() {
    if (!current) return;
    const button = $("unknown-save");
    if (button) button.disabled = true;
    const original = button?.textContent;
    if (button) button.textContent = "正在创建 Object 并回溯…";
    try {
      const rawName = ($("unknown-name")?.value || "").trim();
      const objectUid = $("unknown-existing")?.value || null;
      const description = ($("unknown-description")?.value || "").trim();
      const renameChecked = !!(objectUid && $("unknown-rename")?.checked);
      let name = null;
      if (!objectUid) {
        name = rawName || (current.category || "").trim();
        if (!name) throw new Error("请填写物品名称，或选择一个已有物品");
      } else if (renameChecked) {
        name = rawName;
        if (!name) throw new Error("勾选“同时重命名”后请填写新名称");
      }
      const payload = { name, object_uid: objectUid, backfill: true };
      if (description) payload.description = description;
      const response = await fetch(`/api/v2/observations/${encodeURIComponent(current.observation_uid)}/claim`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error(data.detail || data.error || "认领失败");
      lastClaimId = data.claim_uid;
      const backfill = data.backfill || {};
      const action = data.created ? "已创建" : "已关联";
      const claimedName = name || current.category || "";
      showBanner(`${action}「${claimedName}」`, data.object_uid, claimedName);
      close();
      await load();
      toast("已完成", true);
    } catch (error) {
      toast(`认领失败：${error.message || error}`);
    } finally {
      if (button) { button.disabled = false; button.textContent = original; }
    }
  }

  async function undo() {
    if (!lastClaimId) return;
    const button = $("unknown-undo-last");
    if (button) button.disabled = true;
    try {
      const response = await fetch(`/api/v2/claims/${encodeURIComponent(lastClaimId)}/undo`, {
        method: "POST",
      });
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error(data.detail || "撤销失败");
      clearBanner();
      lastClaimId = null;
      await load();
      toast("已撤销身份关系；观察证据仍保留", true);
    } catch (error) {
      toast(`撤销失败：${error.message || error}`);
    } finally {
      if (button) button.disabled = false;
    }
  }

  // ---------- evidence image zoom (wheel zoom + drag pan + double-click reset) ----------
  function zoomLayer() {
    return $("unknown-zoom");
  }

  function applyZoom() {
    const layer = zoomLayer();
    if (!layer) return;
    layer.style.transform = `translate(${zoom.x}px, ${zoom.y}px) scale(${zoom.scale})`;
    layer.classList.toggle("is-zoomed", zoom.scale > 1.001);
  }

  function clampPan() {
    const layer = zoomLayer();
    if (!layer) return;
    const container = layer.parentElement;
    if (!container) return;
    const width = layer.offsetWidth * zoom.scale;
    const height = layer.offsetHeight * zoom.scale;
    const minX = Math.min(0, container.clientWidth - width);
    const minY = Math.min(0, container.clientHeight - height);
    zoom.x = Math.max(minX, Math.min(0, zoom.x));
    zoom.y = Math.max(minY, Math.min(0, zoom.y));
  }

  function resetZoom() {
    zoom.scale = 1;
    zoom.x = 0;
    zoom.y = 0;
    zoom.dragging = false;
    const layer = zoomLayer();
    if (layer) {
      layer.style.transform = "";
      layer.classList.remove("is-zoomed", "is-dragging");
    }
  }

  function zoomAt(clientX, clientY, factor) {
    const layer = zoomLayer();
    if (!layer) return;
    const container = layer.parentElement;
    if (!container) return;
    const rect = container.getBoundingClientRect();
    const pointX = clientX - rect.left;
    const pointY = clientY - rect.top;
    const next = Math.max(1, Math.min(6, zoom.scale * factor));
    const ratio = next / zoom.scale;
    zoom.x = pointX - (pointX - zoom.x) * ratio;
    zoom.y = pointY - (pointY - zoom.y) * ratio;
    zoom.scale = next;
    clampPan();
    applyZoom();
  }

  function setupZoom() {
    const shot = document.querySelector(".unknown-shot");
    const layer = zoomLayer();
    if (!shot || !layer) return;
    shot.addEventListener("wheel", (event) => {
      if (!current) return;
      event.preventDefault();
      zoomAt(event.clientX, event.clientY, event.deltaY < 0 ? 1.18 : 1 / 1.18);
    }, { passive: false });
    shot.addEventListener("pointerdown", (event) => {
      if (!current || zoom.scale <= 1.001) return;
      zoom.dragging = true;
      zoom.startX = event.clientX;
      zoom.startY = event.clientY;
      zoom.originX = zoom.x;
      zoom.originY = zoom.y;
      layer.classList.add("is-dragging");
      try { shot.setPointerCapture(event.pointerId); } catch (error) { /* ignore */ }
    });
    shot.addEventListener("pointermove", (event) => {
      if (!zoom.dragging) return;
      zoom.x = zoom.originX + (event.clientX - zoom.startX);
      zoom.y = zoom.originY + (event.clientY - zoom.startY);
      clampPan();
      applyZoom();
    });
    const endDrag = () => {
      zoom.dragging = false;
      layer.classList.remove("is-dragging");
    };
    shot.addEventListener("pointerup", endDrag);
    shot.addEventListener("pointercancel", endDrag);
    shot.addEventListener("dblclick", () => resetZoom());
  }

  // ---------- after claiming: immediately re-observe to verify auto-recognition ----------
  async function verifyAutoRecognition() {
    if (!lastClaim || !lastClaim.objectUid) return;
    const button = $("unknown-verify");
    const result = $("unknown-verify-result");
    if (button) button.disabled = true;
    if (result) {
      result.hidden = false;
      result.className = "unknown-verify-result";
      result.textContent = "观察中…";
    }
    try {
      // Respect the persisted upload authorization: no per-request override here.
      let authorized = false;
      try {
        const statusRes = await fetch("/api/v2/device/status?probe=false", { cache: "no-store" });
        const deviceStatus = await statusRes.json();
        authorized = !!deviceStatus?.privacy?.upload_authorized;
      } catch (error) {
        authorized = false;
      }
      if (!authorized) {
        result.className = "unknown-verify-result is-warn";
        result.textContent = "未开启云端识别授权";
        return;
      }
      const response = await fetch("/api/v2/captures?authorize_cloud=true&process=true", { method: "POST" });
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error(data.detail || data.error || "采集或识别失败");
      const captureId = data.capture?.id;
      if (!captureId) throw new Error("没有返回 capture id");
      let detail = null;
      for (let attempt = 0; attempt < 25; attempt += 1) {
        const res = await fetch(`/api/v2/captures/${encodeURIComponent(captureId)}`, { cache: "no-store" });
        detail = await res.json();
        if ((detail.detections || []).length || detail.capture?.processing_status === "done"
            || detail.capture?.processing_status === "skipped") break;
        await new Promise((resolve) => setTimeout(resolve, 1000));
      }
      const skipped = detail?.capture?.skip_reason;
      if (skipped === "cloud_upload_not_authorized") {
        result.className = "unknown-verify-result is-warn";
        result.textContent = "未开启云端识别授权，无法验证自动识别；请先到设置页开启“云端识别授权”，再点一次。";
        return;
      }
      const detections = detail?.detections || [];
      const uid = lastClaim.objectUid;
      const name = lastClaim.name || uid;
      const linked = detections.filter((row) => row.object_uid === uid);
      if (linked.length) {
        result.className = "unknown-verify-result is-ok";
        result.textContent = "已自动关联";
        toast("已自动关联", true);
      } else {
        // Honest fallback: Findy never force-merges on weak evidence, but the new
        // observation usually becomes a *candidate* for this object. Surface it so
        // the user can confirm the link in one click.
        let acceptUid = null;
        let acceptScore = 0;
        try {
          const pendingRes = await fetch("/api/v2/pending?limit=200", { cache: "no-store" });
          const pendingData = await pendingRes.json();
          const rows = (pendingData.items || []).filter((row) => Number(row.capture_id) === Number(captureId));
          rows.forEach((row) => {
            (row.candidates || []).forEach((candidate) => {
              const score = Number(candidate.score) || 0;
              if (candidate.object_uid === uid && score > acceptScore) {
                acceptScore = score;
                acceptUid = candidate.candidate_uid;
              }
            });
          });
        } catch (error) { /* candidate lookup is best-effort */ }
        const acceptButton = $("unknown-verify-accept");
        if (acceptUid) {
          pendingCandidate = acceptUid;
          if (acceptButton) {
            acceptButton.hidden = false;
            acceptButton.dataset.candidate = acceptUid;
          }
          result.className = "unknown-verify-result is-warn";
          result.textContent = `未自动关联 · 候选 ${Math.round(acceptScore * 100)}%`;
        } else {
          if (acceptButton) {
            acceptButton.hidden = true;
            acceptButton.removeAttribute("data-candidate");
          }
          pendingCandidate = null;
          result.className = "unknown-verify-result is-warn";
          result.textContent = "未自动关联";
        }
      }
      await load();
    } catch (error) {
      if (result) {
        result.className = "unknown-verify-result is-warn";
        result.textContent = `失败：${error.message || error}`;
      }
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function acceptPendingCandidate() {
    const button = $("unknown-verify-accept");
    const candidateUid = button?.dataset.candidate || pendingCandidate;
    if (!candidateUid) return;
    if (button) button.disabled = true;
    try {
      const response = await fetch(`/api/v2/candidates/${encodeURIComponent(candidateUid)}/accept`, {
        method: "POST",
      });
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error(data.detail || data.error || "关联失败");
      const result = $("unknown-verify-result");
      const name = lastClaim?.name || lastClaim?.objectUid || "";
      if (result) {
        result.className = "unknown-verify-result is-ok";
        result.textContent = "已关联";
      }
      if (button) {
        button.hidden = true;
        button.removeAttribute("data-candidate");
      }
      pendingCandidate = null;
      toast("已关联", true);
      await load();
    } catch (error) {
      toast(`关联失败：${error.message || error}`);
    } finally {
      if (button) button.disabled = false;
    }
  }

  $("unknown-save")?.addEventListener("click", save);
  $("unknown-verify")?.addEventListener("click", verifyAutoRecognition);
  $("unknown-verify-accept")?.addEventListener("click", acceptPendingCandidate);
  $("unknown-undo-last")?.addEventListener("click", undo);
  $("unknown-existing")?.addEventListener("change", updateExistingUi);
  document.querySelectorAll("[data-unknown-close]").forEach((el) => el.addEventListener("click", close));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !$("unknown-detail")?.hidden) close();
  });
  setupZoom();
  window.addEventListener("resize", () => { if ($("unknown-detail")?.hidden) resetZoom(); });
  restoreBanner();
  $("unknown-dismiss-nonobjects")?.addEventListener("click", dismissNonObjects);
  load();
  window.setInterval(() => {
    if ($("unknown-detail")?.hidden) load();
  }, 10000);
})();