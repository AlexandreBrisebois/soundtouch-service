const CACHE_NAME = 'soundtouch-v1';
const ASSETS = [
  '/',
  '/app-static/manifest.json',
  '/app-static/icon.png',
  '/app-static/theme.js'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return cache.addAll(ASSETS);
    })
  );
});

self.addEventListener('fetch', (event) => {
  event.respondWith(
    fetch(event.request).catch(() => {
      return caches.match(event.request);
    })
  );
});
