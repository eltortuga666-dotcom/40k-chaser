// Guarda la app para usarla sin conexión. Con conexión, siempre intenta traer lo último.
const CAJA = '40kchaser-1';
const ARCHIVOS = ['./', 'manifest.webmanifest', 'icono-180.png', 'icono-192.png', 'icono-512.png'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CAJA).then(c => c.addAll(ARCHIVOS.map(u => new Request(u, {cache: 'reload'})))).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  // Las cachés de otras páginas de la misma dirección no se tocan.
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k.startsWith('40kchaser-') && k !== CAJA).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});

async function pagina(e) {
  const caja = await caches.open(CAJA);
  const red = fetch(e.request.url, {cache: 'no-cache'}).then(async r => {
    if (r.ok) await caja.put('./', r.clone());
    return r;
  });
  e.waitUntil(red.catch(() => {}));
  const guardada = await caja.match('./');
  if (!guardada) return red;
  // Con mala cobertura no se espera más de 4 segundos.
  const espera = new Promise(ok => setTimeout(ok, 4000, guardada));
  return Promise.race([red.then(r => r.ok ? r : guardada, () => guardada), espera]);
}

self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.origin !== location.origin || u.pathname.endsWith('version.json')) return;
  if (e.request.mode === 'navigate') e.respondWith(pagina(e));
  else e.respondWith(caches.open(CAJA).then(c => c.match(e.request)).then(r => r || fetch(e.request)));
});
