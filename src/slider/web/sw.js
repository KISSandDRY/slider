// Token-scoped static asset cache for slow-LAN / flaky Wi-Fi resilience.
// Never caches /api/* responses or non-GET requests.

const CACHE_PREFIX = "slider-static-v2";

self.addEventListener("install", (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(keys.filter((k) => k !== CACHE_PREFIX).map((k) => caches.delete(k)))
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (!req || req.method !== "GET") {
    return;
  }
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) {
    return;
  }
  if (url.pathname.includes("/api/") || url.pathname.endsWith("/ws")) {
    return;
  }
  const isStatic = /\.(?:css|js|svg)$/i.test(url.pathname);
  if (!isStatic) {
    return;
  }
  event.respondWith(
    fetch(req)
      .then((resp) => {
        if (resp && resp.ok) {
          const clone = resp.clone();
          caches.open(CACHE_PREFIX).then((cache) => cache.put(req, clone)).catch(() => {});
        }
        return resp;
      })
      .catch(() => caches.match(req))
  );
});
