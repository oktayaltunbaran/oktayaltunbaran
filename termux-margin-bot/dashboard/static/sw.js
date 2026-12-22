/* Servis calisani: uygulama kabugunu (HTML/CSS/JS/simge) onbellege alir; bot kapaliyken
   bile uygulama acilir ve "baglanti yok" der. /api/ istekleri ASLA onbellekten verilmez:
   eski piyasa verisi canli veri gibi gosterilmez. Kabuk icin once ag, sonra onbellek. */
const VERSION = "shell-v14";
const SHELL = ["/", "/fmt.js", "/app.js", "/style.css", "/manifest.webmanifest", "/icons/icon-192.png",
  "/vendor/lightweight-charts.standalone.production.js", "/img/orion-bg.jpg", "/img/orion-hero.jpg"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(VERSION).then((c) => c.addAll(SHELL)).catch(() => null).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== VERSION).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/")) return;  // her zaman agdan (onbellek yok)
  if (url.search) return;  // ?t= giris baglantisi: dogrudan sunucuya
  e.respondWith(fetch(e.request).then((res) => {
    if (res.ok && res.type === "basic") {
      const copy = res.clone();
      caches.open(VERSION).then((c) => c.put(e.request, copy));
    }
    return res;
  }).catch(() => caches.match(e.request, { ignoreSearch: true }).then((m) => m || caches.match("/"))));
});
