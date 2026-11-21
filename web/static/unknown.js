(() => {
  const $ = (id) => document.getElementById(id);
  let items = [];
  let current = null;

  const escapeHtml = (value) => String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");

  async function load() {
    const grid = $("unknown-grid");
    try {
      const response = await fetch("/api/unknown");
      const data = await response.json();
      items = data.ok ? (data.items || []) : [];
      if (!items.length) {
        grid.innerHTML = '<p class="unknown-empty">暂未发现待认物品</p>';
        return;
      }
      grid.innerHTML = items.map((item) => `
        <article class="unknown-card" tabindex="0" role="button"
          data-candidate="${escapeHtml(item.id)}"
          aria-label="${escapeHtml(item.name || item.category)}，查看首次发现位置">
          <img src="${escapeHtml(item.crop_url)}" alt="${escapeHtml(item.name || item.category)}" loading="lazy" decoding="async" />
          <span class="unknown-card-name">${escapeHtml(item.name || item.category)}</span>
        </article>`).join("");
      grid.querySelectorAll(".unknown-card").forEach((card) => {
        const open = () => show(card.dataset.candidate);
        card.addEventListener("click", open);
        card.addEventListener("keydown", (event) => {
          if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); }
        });
      });
    } catch (error) {
      grid.innerHTML = '<p class="unknown-empty">读取待认物品失败</p>';
    }
  }

  function show(id) {
    const item = items.find((row) => row.id === id);
    if (!item) return;
    current = item;
    $("unknown-shot-image").src = item.first_image_url;
    $("unknown-name").value = item.name || "";
    $("unknown-log").value = item.log || "";
    $("unknown-photo").value = "";
    const preview = $("unknown-photo-preview");
    if (item.photo_url) {
      preview.src = `${item.photo_url}?t=${Date.now()}`;
      preview.hidden = false;
    } else {
      preview.hidden = true;
      preview.removeAttribute("src");
    }
    const bbox = item.bbox_norm || [];
    const box = $("unknown-bbox");
    if (bbox.length === 4) {
      box.hidden = false;
      box.style.left = `${bbox[0] * 100}%`;
      box.style.top = `${bbox[1] * 100}%`;
      box.style.width = `${(bbox[2] - bbox[0]) * 100}%`;
      box.style.height = `${(bbox[3] - bbox[1]) * 100}%`;
    } else {
      box.hidden = true;
    }
    $("unknown-detail").hidden = false;
    $("unknown-name").focus({ preventScroll: true });
  }

  function close() {
    $("unknown-detail").hidden = true;
    current = null;
  }

  async function save() {
    if (!current) return;
    const button = $("unknown-save");
    button.disabled = true;
    try {
      const name = $("unknown-name").value.trim();
      const log = $("unknown-log").value.trim();
      const response = await fetch(`/api/unknown/${encodeURIComponent(current.id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, log }),
      });
      const data = await response.json();
      if (!data.ok) throw new Error(data.detail || "保存失败");
      const photo = $("unknown-photo")?.files?.[0];
      if (photo) {
        const form = new FormData();
        form.append("image", photo);
        const upload = await fetch(`/api/unknown/${encodeURIComponent(current.id)}/photo`, {
          method: "POST",
          body: form,
        });
        const uploaded = await upload.json();
        if (!uploaded.ok) throw new Error(uploaded.detail || "照片上传失败");
      }
      close();
      await load();
    } catch (error) {
      const toast = $("toast");
      toast.textContent = `保存失败：${error.message || error}`;
      toast.classList.remove("hidden");
      window.clearTimeout(toast._timer);
      toast._timer = setTimeout(() => toast.classList.add("hidden"), 5000);
    } finally {
      button.disabled = false;
    }
  }

  $("unknown-save").addEventListener("click", save);
  $("unknown-photo").addEventListener("change", (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    const preview = $("unknown-photo-preview");
    preview.src = URL.createObjectURL(file);
    preview.hidden = false;
  });
  document.querySelectorAll("[data-unknown-close]").forEach((el) => el.addEventListener("click", close));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !$("unknown-detail").hidden) close();
  });
  load();
  window.setInterval(() => {
    if ($("unknown-detail").hidden) load();
  }, 10000);
})();
