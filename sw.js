// PWA service worker: caches ONLY public static assets (never authenticated
// financial pages, HTML documents, or /api/* responses).
const CACHE_NAME = 'arma-kasam-static-v7';
const STATIC_SHELL = [
  '/static/tailwind.css?v=20270101i',
  '/static/chart.umd.min.js',
  '/static/apple-touch-icon.png?v=20270101c',
  '/static/icon-192.png?v=20270101c',
  '/static/icon-512.png?v=20270101c',
  '/static/favicon.ico?v=20270101c',
];

function isCacheableAsset(request) {
  if (request.method !== 'GET') return false;
  const url = new URL(request.url);
  if (url.origin === self.location.origin) {
    return url.pathname.startsWith('/static/') || url.pathname === '/manifest.json';
  }
  return false;
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_SHELL)).catch(() => {})
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener('fetch', (event) => {
  if (!isCacheableAsset(event.request)) {
    // Always hit the network for authenticated HTML pages and API endpoints.
    return;
  }
  // Stale-while-revalidate for static assets (instant CSS/JS even during Render cold start).
  event.respondWith(
    caches.open(CACHE_NAME).then((cache) =>
      cache.match(event.request).then((cached) => {
        const netFetch = fetch(event.request)
          .then((response) => {
            if (response && response.ok) {
              cache.put(event.request, response.clone());
            }
            return response;
          })
          .catch(() => cached || new Response('Offline', { status: 503 }));
        return cached || netFetch;
      })
    )
  );
});
