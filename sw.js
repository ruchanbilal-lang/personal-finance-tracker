// PWA service worker: caches ONLY public static assets (never authenticated
// financial pages, HTML documents, or /api/* responses).
const CACHE_NAME = 'fpu-static-v3';
const STATIC_SHELL = [
  '/static/tailwind.css?v=20261231',
  '/static/chart.umd.min.js',
  '/static/icon.svg',
  '/static/apple-touch-icon.png',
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
  event.respondWith(
    fetch(event.request)
      .then((response) => {
        if (response && response.ok) {
          const clone = response.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
        }
        return response;
      })
      .catch(() => caches.match(event.request).then((cached) => cached || new Response('Offline', { status: 503 })))
  );
});
