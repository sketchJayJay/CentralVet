const CACHE_NAME = 'centralvet-financeiro-v12-20261207';
const STATIC_ASSETS = [
  '/static/style.css?v=20261110-financeiro',
  '/static/impressora_mptii.js?v=20261103',
  '/static/pagamento_fiscal.js?v=20261117',
  '/static/conferencia_fiscal.css?v=20261117',
  '/static/conferencia_fiscal.js?v=20261117',
  '/static/nfce_lote.css?v=20261117',
  '/static/nfce_lote.js?v=20261117',
  '/static/notas_emitidas.css?v=20261118',
  '/static/notas_emitidas.js?v=20261118',
  '/static/venda_pagamento_corrigir.css?v=20261118',
  '/static/venda_pagamento_corrigir.js?v=20261118',
  '/static/financeiro_ajustes.css?v=20261207',
  '/static/venda_pagamento_editar.js?v=20261207',
  '/static/centralvet_logo.png',
  '/static/icon-192.png',
  '/static/icon-512.png',
  '/manifest.json'
];

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE_NAME).then(cache => cache.addAll(STATIC_ASSETS).catch(() => null))
  );
  self.skipWaiting();
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(keys => Promise.all(keys.filter(key => key !== CACHE_NAME).map(key => caches.delete(key))))
  );
  self.clients.claim();
});

self.addEventListener('fetch', event => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  if (url.pathname.startsWith('/static/') || url.pathname === '/manifest.json') {
    event.respondWith(caches.match(req).then(cached => cached || fetch(req)));
    return;
  }
  event.respondWith(fetch(req).catch(() => caches.match(req)));
});
