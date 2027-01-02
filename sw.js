/* 한·일 포카 시세표 — Service Worker v44 (network-first, 오프라인 시에만 캐시 폴백)
   원칙: 이 워커 때문에 페이지·이미지가 막히면 안 된다.
   - 썸네일(/thumbs/*)은 가로채지 않고 브라우저 HTTP 캐시에 맡김
   - 카드 데이터(/data.json, ?v= 쿼리 포함)는 network-first + 실패 시 캐시 폴백
   - 일본 응모(/raffles.json)·한글판(/data_kr.json)·북미판(/data_en.json)도 /data.json 과 같은 network-first + 실패 시 캐시 폴백
   - 실패 시 Response.error 를 돌려주지 않음: 캐시 → 없으면 원래 네트워크 오류를 그대로 전달 */
const CACHE = 'pcb-shell-v44';
const SHELL = ['/', '/index.html', '/manifest.webmanifest', '/icon-192.png', '/icon-512.png', '/apple-touch-icon.png'];
const DATA_PATH = '/data.json';
const RAFFLES_PATH = '/raffles.json';
const DATA_KR_PATH = '/data_kr.json';
const DATA_EN_PATH = '/data_en.json';
const DATA_PATHS = [DATA_PATH, RAFFLES_PATH, DATA_KR_PATH, DATA_EN_PATH];

self.addEventListener('install', function (e) {
  self.skipWaiting();
  e.waitUntil(
    caches.open(CACHE).then(function (c) {
      return c.addAll(SHELL.map(function (u) { return new Request(u, { cache: 'reload' }); })).catch(function () {}).then(function () {
        // 카드 데이터·응모 데이터도 미리 캐시(오프라인 첫 실행 대비). 실패해도 설치는 계속 진행.
        return Promise.all(DATA_PATHS.map(function (p) {
          return fetch(new Request(p, { cache: 'reload' })).then(function (res) {
            if (res && res.ok) return c.put(p, res.clone());
          }).catch(function () {});
        }));
      });
    }).catch(function () {})
  );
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
  if (url.pathname === DATA_PATH) { e.respondWith(dataNetworkFirst(req, DATA_PATH)); return; }
  if (url.pathname === RAFFLES_PATH) { e.respondWith(dataNetworkFirst(req, RAFFLES_PATH)); return; }
  if (url.pathname === DATA_KR_PATH) { e.respondWith(dataNetworkFirst(req, DATA_KR_PATH)); return; }
  if (url.pathname === DATA_EN_PATH) { e.respondWith(dataNetworkFirst(req, DATA_EN_PATH)); return; }
  e.respondWith(networkFirst(req));
});

/* 카드·응모 데이터: 네트워크 우선(갱신 반영) → 실패 시 오프라인 캐시(쿼리 ?v= 무시하고 매칭) */
function dataNetworkFirst(req, path) {
  return fetch(req, { cache: 'no-cache' }).then(function (res) {
    if (res && res.ok) {
      const copy = res.clone();
      caches.open(CACHE).then(function (c) { return c.put(path, copy); }).catch(function () {});
    }
    return res;
  }).catch(function (err) {
    return caches.match(path).then(function (hit) {
      if (hit) return hit;
      return caches.match(req, { ignoreSearch: true }).then(function (hit2) {
        if (hit2) return hit2;
        throw err;
      });
    }).catch(function () { throw err; });
  });
}

function networkFirst(req) {
  return fetch(req, { cache: 'no-cache' }).then(function (res) {
    if (res && res.ok && res.type === 'basic') {
      const copy = res.clone();
      caches.open(CACHE).then(function (c) { c.put(req, copy); }).catch(function () {});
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
