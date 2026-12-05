/* Findy 桌面应用外壳（PWA Service Worker）
 *
 * 目标：让 Findy 可以像应用一样安装到 Windows（Edge/Chrome「安装此站点为应用」），
 * 打开后是独立窗口，没有地址栏。
 *
 * 策略（保守，避免"看起来离线其实数据是旧的"）：
 * - 导航请求：网络优先；断网时回退到缓存的页面外壳（只回退 HTML，不回退数据）。
 * - 静态资源（/static、/brand）：缓存优先，后台更新。
 * - 所有 /api 请求：**完全不拦截**，永远走网络（数据绝不能来自缓存）。
 * - 版本升级：CACHE_VERSION 变化时清掉旧缓存。
 */

const CACHE_VERSION = "findy-shell-v1";
const SHELL_ASSETS = [
  "/",
  "/items",
  "/observe",
  "/order-cards",
  "/unknown",
  "/logs",
  "/settings",
  "/static/styles.css",
  "/static/main.css",
  "/static/warm.css",
  "/static/items-wall.css",
  "/static/app.js",
  "/brand/svg/logo-lockup.svg",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE_VERSION)
      .then((cache) => cache.addAll(SHELL_ASSETS).catch(() => undefined))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE_VERSION).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  // 数据接口一律不缓存
  if (url.pathname.startsWith("/api/")) return;

  // 页面导航：网络优先，断网回退外壳
  if (request.mode === "navigate") {
    event.respondWith(
      fetch(request)
        .then((response) => {
          const copy = response.clone();
          caches.open(CACHE_VERSION).then((cache) => cache.put(request, copy)).catch(() => undefined);
          return response;
        })
        .catch(() => caches.match(request).then((hit) => hit || caches.match("/")))
    );
    return;
  }

  // 静态资源：缓存优先
  if (url.pathname.startsWith("/static/") || url.pathname.startsWith("/brand/")) {
    event.respondWith(
      caches.match(request).then((hit) => {
        if (hit) {
          fetch(request)
            .then((response) => caches.open(CACHE_VERSION).then((c) => c.put(request, response)))
            .catch(() => undefined);
          return hit;
        }
        return fetch(request).then((response) => {
          const copy = response.clone();
          caches.open(CACHE_VERSION).then((c) => c.put(request, copy)).catch(() => undefined);
          return response;
        });
      })
    );
  }
});