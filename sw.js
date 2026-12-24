// 標案追蹤：僅快取本站範圍內的靜態檔案；API 和 Firebase 直接連線。
const CACHE = 'tt-cache-v4';
const ASSETS = ['./index.html', './jsqr.min.js', './qrcode.min.js', './manifest.webmanifest', './icon-192.png', './icon-512.png', './apple-touch-icon.png'];
const scope = new URL(self.registration.scope);
const page = new URL('./index.html', scope).href;
const assets = new Set(ASSETS.map(p => new URL(p, scope).href));

self.addEventListener('install', e => {
  e.waitUntil((async () => {
    const c = await caches.open(CACHE);
    // 主頁一定要成功，避免新版快取不完整時刪掉可用的舊版。
    await c.add(new Request(page, { cache: 'reload' }));
    await Promise.all([...assets].filter(u => u !== page).map(u => c.add(u).catch(() => {})));
    await self.skipWaiting();
  })());
});
self.addEventListener('activate', e => {
  e.waitUntil((async () => {
    for (const k of await caches.keys()) if (k.startsWith('tt-cache-') && k !== CACHE) await caches.delete(k);
    await self.clients.claim();
  })());
});
self.addEventListener('fetch', e => {
  const req = e.request, url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== scope.origin || !url.pathname.startsWith(scope.pathname)) return;
  if (req.mode === 'navigate' && (url.pathname === scope.pathname || url.pathname === new URL(page).pathname)){
    e.respondWith((async () => {
      const c = await caches.open(CACHE);
      try {
        const res = await fetch(req, { cache: 'no-cache' });
        if (res.ok) { await c.put(page, res.clone()); return res; }
        return (await c.match(page)) || res;
      } catch(err){ return (await c.match(page)) || Response.error(); }
    })());
    return;
  }
  if (!assets.has(url.href)) return;
  e.respondWith((async () => {
    const c = await caches.open(CACHE);
    const hit = await c.match(req);
    if (hit) return hit;
    try {
      const res = await fetch(req);
      if (res.ok) await c.put(req, res.clone());
      return res;
    } catch(e){ return Response.error(); }
  })());
});
self.addEventListener('notificationclick', e => {
  e.notification.close();
  e.waitUntil((async () => {
    const clients = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    const path = e.notification.data && e.notification.data.url, url = path ? new URL(path, scope.href).href : scope.href;
    const existing = clients.find(c => c.url.startsWith(scope.href));
    if (existing) { await existing.focus(); if (path) existing.postMessage({ open: url }); return; }
    await self.clients.openWindow(url);
  })());
});
