/* 한·일 포카 시세표 — Service Worker v16 (network-first, 오프라인 시에만 캐시 폴백)
   원칙: 이 워커 때문에 페이지·이미지가 막히면 안 된다.
   - 썸네일(/thumbs/*)은 가로채지 않고 브라우저 HTTP 캐시에 맡김
   - 실패 시 Response.error 를 돌려주지 않음: 캐시 → 없으면 원래 네트워크 오류를 그대로 전달 */
const CACHE = 'pcb-shell-v16';
const SHELL = ['/', '/index.html', '/manifest.webmanifest', '/icon-192.png', '/icon-512.png', '/apple-touch-icon.png'];

self.addEventListener('install', function (e) {
  self.skipWaiting();
  e.waitUntil(caches.open(CACHE).then(function (c) {
    return c.addAll(SHELL.map(function (u) { return new Request(u, { cache: 'reload' }); }));
  }).catch(function () {}));
});

self.addEventListener('activate', function (e) {
  e.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(keys.filter(function (k) { return k !== CACHE; }).map(function (k) { return caches.delete(k); }));
    }).then(function () { return self.clients.claim(); })
  );
});

self.addEventListener('fetch', function (e) {
  const req = e.request;
  if (req.method !== 'GET') return;
  let url;
  try { url = new URL(req.url); } catch (err) { return; }
  if (url.origin !== self.location.origin) return;      // 외부 카드 사전 API·이미지 등 외부는 브라우저 기본 처리
  if (url.pathname === '/sw.js') return;
  if (url.pathname.indexOf('/thumbs/') === 0) return;   // 카드 썸네일은 HTTP 캐시에 맡김(SW 미개입)
  e.respondWith(networkFirst(req));
});

function networkFirst(req) {
  return fetch(req, { cache: 'no-cache' }).then(function (res) {
    if (res && res.ok && res.type === 'basic') {
      const copy = res.clone();
      caches.open(CACHE).then(function (c) { return c.put(req, copy); }).catch(function () {});
    }
    return res;
  }).catch(function (err) {
    return caches.match(req).catch(function () { return null; }).then(function (hit) {
      if (hit) return hit;
      if (req.mode === 'navigate') {
        return caches.match('/index.html').catch(function () { return null; }).then(function (shell) {
          if (shell) return shell;
          return caches.match('/').catch(function () { return null; }).then(function (root) {
            if (root) return root;
            throw err;
          });
        });
      }
      throw err;
    });
  });
}
