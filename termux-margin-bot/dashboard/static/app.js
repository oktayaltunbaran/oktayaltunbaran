/* ORION — mobil panel. Saf JS, derleme yok.
   Guvenlik: dis kaynakli metinler (coin adlari vb.) ASLA innerHTML ile yazilmaz; el() textContent kullanir. */
"use strict";

const $ = (id) => document.getElementById(id);
const KIND = { real: "GERÇEK", computed: "HESAPLANAN", estimate: "TAHMİN", simulated: "SİMÜLASYON" };
const state = { tab: "home", prevTab: "markets", symbols: [], sym: null, tf: "2h", chart: null, curve: null, timers: {},
  online: true, lastOk: null, mk: { prices: null, perps: null, universe: null, scanner: null, filter: "all", err: {} } };
/* P6: JS hatalari sunucuya (yalniz mesaj + dosya adi + satir; sunucu ayrica ayiklar). Sayfa basina en fazla
   MAX_CLIENT_ERRORS, ayni mesaj bir kez; CSRF gelene kadar bekletilir. Islem tetiklemez. */
const MAX_CLIENT_ERRORS = 5;
const clientErr = { sent: new Set(), queue: [], n: 0 };
function reportError(msg, src, line) {
  const m = String(msg || "bilinmeyen hata").slice(0, 300);
  if (clientErr.sent.has(m) || clientErr.n >= MAX_CLIENT_ERRORS) return;
  clientErr.sent.add(m); clientErr.n += 1;
  clientErr.queue.push({ msg: m, src: String(src || "").slice(0, 200), line: Number.isInteger(line) ? line : 0 });
  flushErrors();
}
function flushErrors() {
  if (!state.csrf) return;
  while (clientErr.queue.length) {
    const body = JSON.stringify(clientErr.queue.shift());
    fetch("/api/clientlog", { method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": state.csrf }, body }).catch(() => {});
  }
}
window.addEventListener("error", (e) => reportError(e.message, e.filename, e.lineno));
window.addEventListener("unhandledrejection", (e) => reportError("Promise: " + (e.reason && e.reason.message || e.reason), "", 0));


function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") e.className = v;
    else if (k === "onclick") e.addEventListener("click", v);
    else e.setAttribute(k, v);
  }
  for (const c of kids.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    e.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  if (attrs && attrs.onclick && tag === "div") asButton(e);
  return e;
}
/* Dokunulan satir ekran okuyucu ve klavyede de dugmedir. Icinde baska dugme (yildiz) varsa dugme olan, satirin metin kismidir. */
function asButton(row) {
  const b = row.querySelector("button") ? row.querySelector(".grow") : row;
  if (!b) return;
  b.setAttribute("role", "button");
  b.setAttribute("tabindex", "0");
  b.addEventListener("keydown", (e) => { if (e.target === b && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); b.click(); } });
}
/* Simgeler index.html'deki kendi cizdigimiz sembollerden; emoji yalniz Telegram'da. */
function icon(name) {
  const NS = "http://www.w3.org/2000/svg", e = document.createElementNS(NS, "svg"), u = document.createElementNS(NS, "use");
  e.setAttribute("class", "ic"); e.setAttribute("aria-hidden", "true"); u.setAttribute("href", "#i-" + name);
  e.append(u);
  return e;
}
const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();  // renklerin tek kaynagi style.css
const noEmoji = (t) => String(t).replace(/[\u{1F000}-\u{1FAFF}\u2300-\u23FF\u2600-\u2604\u2607-\u27BF\u2B00-\u2BFF\uFE0F]/gu, "").trim();  // Telegram metni panelde
const clear = (node) => { while (node.firstChild) node.removeChild(node.firstChild); return node; };

// Bicim: dashboard/static/fmt.js (TRF) = bot/fmt.py (Telegram) — Turkce, birebir ayni kural (P4)
const fmtPx = (v) => TRF.px(v);
const fmtPct = (v, d = 2) => TRF.pct(v, d);
const fmtUsd = (v) => (v === null || v === undefined || isNaN(v)) ? "—" : TRF.usd(v) + " $";
const fmtVol = (v) => (v ? TRF.big(v) : "—");
const fmtTime = (ms) => TRF.ts(ms);
const cls = (v) => (v > 0 ? "up" : v < 0 ? "down" : "");
const base = (s) => String(s).split("/")[0];

// Veri yasi: "12 sn önce" (5 sn'de bir guncellenir); 2 dk'dan eskiyse sari (P5)
function meta(node, resp, extra) {
  clear(node).append(
    el("span", { class: "kind " + resp.kind }, KIND[resp.kind] || resp.kind),
    (resp.source && !["paper", "live"].includes(resp.source) ? resp.source + " · " : ""), el("span", { class: "age", "data-ts": String(resp.ts || "") }, TRF.age(resp.ts)),
    (extra ? " · " + extra : ""));
}
function refreshAges() {
  document.querySelectorAll(".age[data-ts]").forEach((n) => {
    const ts = Number(n.getAttribute("data-ts"));
    n.textContent = TRF.age(ts || null);
    n.classList.toggle("stale", !!ts && Date.now() - ts > 120000);
    n.title = ts ? fmtTime(ts) + " (" + TRF.utc(ts) + ")" : "";
  });
}
setInterval(() => { if (!document.hidden) refreshAges(); }, 5000);
const empty = (txt) => el("div", { class: "empty" }, txt);
const skel = () => el("span", { class: "skel" });
/* Yenileme basarisiz: elde veri varsa silinmez, altina "Güncellenemedi" yazilir; hic yoksa neden yazilir. */
const okAt = {};
function failed(ids, e) {
  ids.forEach((id) => {
    const n = $(id);
    if (!okAt[id]) clear(n).append(empty("Alınamadı: " + e.message));
    else if (!n.querySelector(".old")) n.append(el("div", { class: "hint warn old" }, "Güncellenemedi · son veri " + TRF.clock(okAt[id])));
  });
}
const loaded = (...ids) => ids.forEach((id) => { okAt[id] = Date.now(); });
/* Uzun liste: once n satir, "Daha fazla" ile artar; arka plan yenilemesi acilan satirlari kapatmaz. */
const shown = {};
const cut = (key, rows, n) => rows.slice(0, shown[key] || n);
function moreBtn(id, key, total, n, draw) {
  const box = clear($(id)), at = Math.min(shown[key] || n, total);
  if (at < total) box.append(el("button", { class: "btn wide mt8", onclick: () => { shown[key] = at + n; draw(); } }, "Daha fazla (" + at + "/" + total + ")"));
}
const isOpen = (...ids) => ids.some((id) => $(id).open);

/* Her istek en fazla API_TIMEOUT_MS bekler: yanit vermeyen bir uc nokta tarayicinin sunucu
   basina 6 baglantisini tutup tum sekmeleri bos birakmasin; bekleyen istek iptal edilir. */
const API_TIMEOUT_MS = 15000;
async function api(name, params) {
  const q = params ? "?" + new URLSearchParams(params) : "";
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), API_TIMEOUT_MS);
  let r;
  try {
    r = await fetch("/api/" + name + q, { cache: "no-store", credentials: "same-origin", signal: ctl.signal });
  } catch (e) {
    if (e && e.name === "AbortError") throw new Error("yanıt gecikti (bot meşgul, birazdan tekrar denenecek)");
    setOnline(false); throw new Error("bota bağlanılamıyor");
  } finally { clearTimeout(timer); }
  if (r.status === 401) { setOnline(false, "locked"); throw new Error("yetkisiz"); }
  setOnline(true);
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.status);
  return j;
}
/* Baglanti durumu: bot kapaliysa ne oldugu, son veri saati ve TEK adim yazar; ekrandaki eski veri soluklasir
   (canli gibi gosterilmez). Bu acilista hic veri gelmediyse bos ekranlar yerine yalniz bu kart gorunur. */
const LAST_KEY = "orion_last";
state.seen = false;
try { state.lastOk = Number(localStorage.getItem(LAST_KEY)) || null; } catch (e) { /* depolama kapali */ }
function setOnline(ok, why) {
  const back = ok && !state.online;
  if (ok) {
    state.lastOk = Date.now(); state.seen = true;
    if (state.lastOk - (state.lastSaved || 0) > 30000) { state.lastSaved = state.lastOk; try { localStorage.setItem(LAST_KEY, String(state.lastOk)); } catch (e) { /* depolama kapali */ } }
  }
  state.online = ok;
  const bar = $("offline");
  bar.classList.toggle("hidden", ok);
  document.body.classList.toggle("stale", !ok);
  document.body.classList.toggle("closed", !ok && !state.seen);
  $("dot").className = "dot " + (ok ? "ok" : "err");
  if (back) { state.offKey = null; checkVersion(); setTimeout(() => LOADERS[state.tab](), 0); }   // bot geri geldi: ekran hemen yenilenir
  if (ok) return;
  const locked = why === "locked", key = locked + "|" + state.seen;
  if (state.offKey === key) return;      // ayni kart her istekte yeniden cizilmesin (dugme basiliyken kaybolmasin)
  state.offKey = key;
  const retry = el("button", { class: "btn small" }, icon("refresh"), "Yeniden dene");
  retry.addEventListener("click", async () => { retry.disabled = true; await loadStatus(); retry.disabled = false; });
  clear(bar).append(el("div", { class: "off-t" }, icon("stop"), locked ? "Oturum kapalı" : "Bota ulaşılamıyor"),
    el("div", null, locked ? "Telegram'da /panel yazın ve gelen bağlantıyı bir kez açın." : "Termux uygulamasını açın ve bir dakika bekleyin."),
    el("div", { class: "small" }, state.lastOk ? "Son veri " + fmtTime(state.lastOk) + (state.seen ? " · ekrandaki sayılar CANLI DEĞİL" : "") : "Henüz hiç veri alınmadı."),
    locked ? null : el("div", { class: "small" }, "Düzelmezse Termux'a yazın: ", el("code", null, "sv up marginbot")), retry);
}
/* Yeni surum: sunucudaki kabuk surumu bu sayfaninkinden farkliysa "Yenile" seridi cikar (kendiliginden yenilenmez). */
const APP_SHELL = "shell-v28";      // sw.js VERSION ile ayni (testli)
async function checkVersion() {
  try {
    const m = /VERSION = "(shell-v\d+)"/.exec(await (await fetch("/sw.js", { cache: "no-store" })).text());
    if (m && m[1] !== APP_SHELL) $("update").classList.remove("hidden");
  } catch (e) { /* bot kapali: baglanti karti zaten yaziyor */ }
}
$("update-go").addEventListener("click", () => location.reload());

/* ------------------------------------------------------------ durum */
async function loadStatus() {
  try {
    const s = await api("status");
    const d = s.data;
    state.csrf = s.csrf;
    flushErrors();
    state.mode = d.mode;
    document.querySelectorAll(".demo-only").forEach((n) => n.classList.toggle("hidden", d.mode !== "paper"));
    const m = $("mode");
    m.textContent = d.mode === "live" ? "CANLI" + (d.testnet ? " · DEMO" : "") : "SİMÜLASYON";
    m.className = "badge " + (d.mode === "live" ? "live" : "paper");
    state.status = d;
    if (!state.symbols.length || state.symbols.join() !== d.symbols.join()) {
      state.symbols = d.symbols;
      const sel = clear($("sym"));
      d.symbols.forEach((x) => sel.appendChild(el("option", { value: x }, base(x))));
      if (!state.sym && d.symbols.length) state.sym = d.symbols[0];
      if (state.sym && ![...sel.options].some((o) => o.value === state.sym)) sel.append(el("option", { value: state.sym }, base(state.sym)));
      if (state.sym) sel.value = state.sym;
    }
    $("lockbar").classList.toggle("hidden", d.vault !== "locked");
    $("ex-card").classList.toggle("hidden", !d.fixed || d.mode === "live");    // sema deneyi yalniz sabit semada calisir
    if (state.tab === "settings") renderSystem(s);
  } catch (e) {
    // Ayarlar sekmesi bos kalmasin: neden alinamadigini yaz
    if (state.tab === "settings" && !state.status) ["system", "vault"].forEach((id) => clear($(id)).append(empty("Durum alınamadı: " + e.message)));
  }
}

/* ------------------------------------------------------------ piyasa ozeti */
function ageTxt(s) { return s === null || s === undefined ? "" : s < 10 ? "güncel" : s < 90 ? s + " sn önce" : Math.round(s / 60) + " dk önce"; }
function fresh(b) {  // tazelik rozeti: GUNCEL / BAYAT / VERI YOK
  if (b && b.loading) return el("span", { class: "fresh stale" }, "YÜKLENİYOR");
  if (!b || !b.ok) return el("span", { class: "fresh none" }, "VERİ YOK");
  return el("span", { class: "fresh " + (b.stale ? "stale" : "ok") }, (b.stale ? "BAYAT " : "") + ageTxt(b.age_s));
}
function blockHead(node, b) {
  clear(node);
  if (!b.ok) { node.append(el("div", { class: "unavail" }, fresh(b), " " + (b.error || "") + " · kaynak: " + b.source)); return false; }
  return true;
}
const FG = { extreme_fear: "Aşırı korku", fear: "Korku", neutral: "Nötr", greed: "Açgözlülük", extreme_greed: "Aşırı açgözlülük" };
const fmtBig = (v) => TRF.big(v);
function moverRows(node, rows) {
  clear(node);
  if (!rows.length) node.append(empty("—"));
  rows.forEach((r) => node.append(el("div", { class: "row" }, el("div", { class: "grow sym small" }, r.symbol), el("div", { class: "num small " + cls(r.change_pct) }, fmtPct(r.change_pct, 1)))));
}
const OV_IDS = ["ov-global", "ov-gainers", "ov-funding"];
async function loadOverview() {
  let r;
  try { r = await api("overview"); } catch (e) { failed(OV_IDS, e); if (!okAt["ov-global"]) fgTile(null); return; }
  loaded(...OV_IDS);
  meta($("ov-meta"), r);
  const d = r.data;
  // ilk acilista henuz gelmeyen bloklar (sunucu arka planda cekiyor): 2 sn sonra yalniz bir kez daha, en fazla 5 kez
  clearTimeout(state.ovRetry);
  if (Object.values(d).some((b) => b && b.loading) && (state.ovTries = (state.ovTries || 0) + 1) <= 5)
    state.ovRetry = setTimeout(() => { if (!document.hidden && (state.tab === "home" || state.tab === "markets")) loadOverview(); }, 2000);
  else if (!Object.values(d).some((b) => b && b.loading)) state.ovTries = 0;
  const g = $("ov-global");
  fgTile(d.global.ok ? d.global.data.fear_greed : null);
  if (blockHead(g, d.global)) {
    const x = d.global.data;
    [["Toplam piyasa değeri", fmtBig(x.mcap), ""], ["24s değişim", fmtPct(x.mcap_change_24h), cls(x.mcap_change_24h)],
     ["BTC dominansı", x.btc_dom === null ? "—" : TRF.num(x.btc_dom, 1) + "%", ""], ["ETH dominansı", x.eth_dom === null ? "—" : TRF.num(x.eth_dom, 1) + "%", ""],
     ["24s hacim", fmtBig(x.volume), ""],
     ["Korku/Açgözlülük", x.fear_greed ? x.fear_greed.value + " · " + (FG[x.fear_greed.sentiment] || x.fear_greed.sentiment) : "—",
       ""]]
      .forEach(([l, v, c]) => g.append(el("div", { class: "stat" }, el("div", { class: "l" }, l), el("div", { class: "v " + c }, v))));
    g.append(el("div", { class: "stat" }, el("div", { class: "l" }, "Kaynak"), el("div", { class: "small" }, d.global.source, fresh(d.global))));
  }
  const t = $("ov-trending");
  if (blockHead(t, d.trending)) {
    d.trending.data.forEach((c) => t.append(el("span", { class: "chip" }, c.symbol + " ", el("span", { class: cls(c.change_24h) }, fmtPct(c.change_24h, 1)))));
    t.append(fresh(d.trending));
  }
  if (blockHead($("ov-gainers"), d.movers)) {
    moverRows($("ov-gainers"), d.movers.data.gainers);
    moverRows($("ov-losers"), d.movers.data.losers);
    $("ov-gainers").append(el("div", { class: "hint" }, d.movers.data.scanned + " çift tarandı, " + d.movers.data.liquid + " likit (> 5 milyon $)", fresh(d.movers)));
  } else clear($("ov-losers"));
  const f = $("ov-funding");
  if (blockHead(f, d.funding)) {
    const col = (rows) => { const n = el("div", { class: "list" }); rows.forEach((x) => n.append(el("div", { class: "row" }, el("div", { class: "grow sym small" }, x.symbol), el("div", { class: "num small " + cls(x.rate_8h) }, TRF.num(x.rate_8h * 100, 4) + "%")))); return n; };
    f.append(col(d.funding.data.highest), col(d.funding.data.lowest));
    f.append(el("div", { class: "hint" }, "Ortalama " + (d.funding.data.avg_8h === null ? "—" : TRF.num(d.funding.data.avg_8h * 100, 4) + "%") + " · " + d.funding.data.count + " çift", fresh(d.funding)));
  }
  const o = $("ov-oi");
  if (blockHead(o, d.open_interest)) {
    if (!d.open_interest.data.length) o.append(empty("OI alınamadı."));
    d.open_interest.data.forEach((x) => o.append(el("div", { class: "row" }, el("div", { class: "grow sym small" }, x.symbol), el("div", { class: "num small" }, fmtBig(x.value_usd)))));
    o.append(el("div", { class: "hint" }, "", fresh(d.open_interest)));
  }
  blockHead($("ov-liq"), d.liquidations);
}

/* ------------------------------------------------------------ ana sayfa */
const SVGNS = "http://www.w3.org/2000/svg";
function svgEl(tag, attrs) { const e = document.createElementNS(SVGNS, tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); return e; }
function sparkline(svg, pts) {  // gercekleseb K/Z egrisi (history.curve); veri yoksa bos birakilir
  while (svg.firstChild) svg.removeChild(svg.firstChild);
  const none = !pts || pts.length < 2;
  document.querySelector(".pf-cap").textContent = none ? "henüz kapanan işlem yok" : "gerçekleşen K/Z";
  if (none) return;
  const v = [0, ...pts.map((p) => p.v)], lo = Math.min(...v), hi = Math.max(...v), span = hi - lo || 1;
  const xy = v.map((y, k) => [(k / (v.length - 1)) * 116 + 2, 52 - ((y - lo) / span) * 46]);
  const line = xy.map((p, k) => (k ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
  const up = v[v.length - 1] >= 0;
  svg.setAttribute("class", "spark " + (up ? "up" : "down"));
  svg.append(svgEl("path", { d: line + " L118 56 L2 56 Z", class: "spark-fill" }), svgEl("path", { d: line, class: "spark-line" }));
  const last = xy[xy.length - 1];
  svg.append(svgEl("circle", { cx: last[0], cy: last[1], r: 2.6, class: "spark-dot" }));
}
function tile(node, label, value, sub, c) {  // piyasa ozeti hucresi
  clear(node).append(el("div", { class: "mini-l" }, label), el("div", { class: "mini-v" }, value), el("div", { class: "mini-s " + (c || "") }, sub));
}
function fgTile(fg) {
  const ok = fg && fg.value !== null && fg.value !== undefined;
  tile($("home-fg"), "Duyarlılık", ok ? String(fg.value) : "—", ok ? FG[fg.sentiment] || "" : "veri yok");
}
function coinTile(node, b, r) {
  const has = r && r.change_pct !== null && r.change_pct !== undefined;
  tile(node, b, r && r.last ? fmtPx(r.last) : "—", has ? fmtPct(r.change_pct, 1) : "veri yok", has ? cls(r.change_pct) : "");
  node.onclick = () => openChart(b + "/USDT");
}
/* Ana sayfa karti: yukleniyor (iskelet) -> normal | bos | hata; elde eski veri varsa silinmez, "Güncellenemedi" yazar. */
const homeAt = {};
async function homeBlock(id, call, render) {
  try { const r = await call(); render(r); homeAt[id] = r.ts; }
  catch (e) {
    const n = $(id);
    if (id === "home-todo") {   // bota ulasilamiyorken "yapmaniz gereken bir sey yok" denmez
      n.className = "card todo bad";
      clear(n).append(el("div", { class: "todo-t" }, icon("stop"), state.online ? "Durum alınamadı" : "Bota ulaşılamıyor"),
        el("div", { class: "small" }, state.online ? e.message : "Termux'u açıp botun çalıştığını kontrol edin."),
        el("div", { class: "meta mt8" }, homeAt[id] ? "Son bilgi " + TRF.clock(homeAt[id]) : ""));
      return;
    }
    okAt[id] = homeAt[id];
    failed([id], e);
  }
}
function go(tab, anchor) {
  switchTab(tab);
  if (anchor) setTimeout(() => { const c = $(anchor).closest(".card"); if (c.tagName === "DETAILS") c.open = true; c.scrollIntoView({ block: "start" }); }, 350);
}
function renderBalance(r) {
  const d = r.data;
  state.bal = d;
  clear($("home-kind")).append(el("span", { class: "kind " + r.kind }, KIND[r.kind] || r.kind));
  $("home-equity").textContent = d.equity === null ? "—" : fmtMoney(d.equity);
  const old = d.equity_ts && Date.now() - d.equity_ts > 120000;
  clear($("home-today")).append(
    el("div", null, el("span", { class: "muted" }, "Bugün "), el("span", { class: cls(d.day) }, fmtUsd(d.day))),
    el("div", null, el("span", { class: "muted" }, "Açık işlemler "), el("span", { class: cls(d.unrealized), "data-live": "unrealized" }, fmtUsd(d.unrealized))));
  if (old) $("home-today").append(el("div", { class: "warn" }, "Bakiye eski: " + fmtTime(d.equity_ts)));
}
function openBalance() {
  const d = state.bal;
  if (!d) return;
  infoSheet("Bakiye", [el("div", { class: "grid" }, [["Kullanılabilir" + (d.available_is_estimate ? " (≈)" : ""), d.available === null ? "—" : fmtMoney(d.available), ""],
    ["Kullanılan marjin", fmtMoney(d.used_margin), ""], ["Toplam gerçekleşen", fmtUsd(d.realized), cls(d.realized)],
    ["Bugün", fmtUsd(d.day), cls(d.day)], ["7 gün", fmtUsd(d.week), cls(d.week)], ["30 gün", fmtUsd(d.month), cls(d.month)]]
    .map(([l, v, c]) => el("div", { class: "stat" }, el("div", { class: "l" }, l), el("div", { class: "v " + c }, v)))),
  "Bugün, Türkiye saatiyle 03:00'ten beri kapanan işlemleri sayar. Açık işlemler ayrıca gösterilir."]);
}
const SHEETS = { health: openHealth,
  vault: () => go("settings", "vault"),
  backup: () => infoSheet("Yedek", ["Telefon bozulursa kayıtlarınıza yalnız yedekle ulaşırsınız.",
    el("p", null, "Kurmak için Termux'ta: ", el("code", null, "python main.py yedek kur")), el("p", null, "Durumu görmek için: ", el("code", null, "python main.py yedek durum")),
    el("p", null, "Yedeğin açıldığını denemek için: ", el("code", null, "python main.py yedek prova"), " (geçici klasörde açar, hiçbir kaydı değiştirmez)."),
    el("p", null, "Yedekten geri dönmek için: ", el("code", null, "python main.py yedek-ac DOSYA"), " (eski kayıtlar silinmez, yeniden adlandırılır)."),
    "Yedek şifreniz yalnız sizde kalır; sohbete ya da Telegram'a yazmayın. Dosyayı arada bir Google Drive'a yükleyin."]),
  shadow: () => infoSheet("Gölge test hazır", ["Bot, bu kuralı gerçek işlemlere dokunmadan izledi ve yeterli kayıt toplandı.",
    "Sonuç bir kez açılır ve kararı siz verirsiniz. Bot ayarı kendiliğinden değişmez."]) };
function renderTodo(r) {
  const d = r.data, h = d.health, box = clear($("home-todo")), t = d.todo[0];
  state.home = d;
  const when = d.scanning ? "Tarama sürüyor: " + d.scanning[0] + "/" + d.scanning[1] + " coin"
    : (h.last_cycle_ms ? "Son tarama " + TRF.clock(h.last_cycle_ms) : "Henüz tarama bitmedi") + (h.next_cycle_ms ? " · sıradaki " + TRF.clock(h.next_cycle_ms) : "");
  box.className = "card todo" + (t ? " " + t.level : "");
  if (!t) box.append(el("div", { class: "todo-t" }, icon("check"), "Yapmanız gereken bir şey yok"));
  else box.append(el("div", { class: "todo-t" }, icon(t.level === "info" ? "flask" : "stop"), t.title), el("div", { class: "small" }, t.detail),
    el("button", { class: "btn wide mt8", onclick: () => (SHEETS[t.key === "vault" ? "vault" : t.go] || (() => switchTab(t.go)))() }, t.label));
  box.append(el("div", { class: "meta mt8" }, when + (d.todo.length > 1 ? " · " + (d.todo.length - 1) + " konu daha var" : "")));
  $("home-pos-n").textContent = h.open_count + "/" + h.max_open;
  tile($("home-dom"), "Dominans", d.dom ? d.dom.text : "—", d.dom ? (d.dom.stale ? "eski · " + TRF.clock(d.dom.ts) : d.dom.btc_d ? "BTC.D " + TRF.num(d.dom.btc_d, 1) + "%" : "") : "veri yok", d.dom && d.dom.stale ? "warn" : "");
}
function healthNodes(d) {      // saglik penceresi = Ayarlar > Saglik karti
  const h = d.health, ago = (m) => (m === null ? "—" : m < 60 ? m + " dk önce" : m < 2880 ? Math.floor(m / 60) + " sa önce" : Math.floor(m / 1440) + " gün önce");
  const rows = [["Yaşam işareti", ago(h.alive_age_min)], ["Son tarama", h.last_cycle_ms ? TRF.clock(h.last_cycle_ms) + (h.cycle_seconds ? " · " + TRF.num(h.cycle_seconds, 0) + " sn sürdü" : "") : "—"],
    ["Sıradaki tarama", h.next_cycle_ms ? TRF.clock(h.next_cycle_ms) : "—"], ["Yeni işlemler", h.paused ? "Duraklatıldı" : "Açık"], ["Oto işlem", h.auto ? "Açık (onaysız)" : "Kapalı (elle onay)"],
    ["Açık işlem", h.open_count + "/" + h.max_open], ["Bugün", fmtUsd(h.day_pnl) + " · sınır -" + TRF.g(h.max_daily_loss) + " $"], ["Üst üste kayıp", h.loss_streak + "/" + h.max_streak],
    ["Son yedek", backupAge(h)], ["Canlı fiyat", liveOk() ? "bağlı" : "bağlı değil (20 sn'de bir yenilenir)"]];
  const issues = d.todo.map((t) => t.title + ". " + t.detail).concat(h.drift_status === "alt" ? ["Sapma bekçisi: sonuçlar beklenen bandın altında."] : []);
  return [el("div", { class: issues.length ? "warnbox" : "okbox" }, issues.length ? issues.map((x) => el("div", null, "• " + x)) : "Her şey yolunda."), kvRows(rows)];
}
const backupAge = (h) => (h.backup_age_days === null ? "—" : h.backup_age_days === 0 ? "bugün" : h.backup_age_days + " gün önce");
async function openHealth() {
  try { infoSheet("Bot sağlığı", healthNodes((await api("home")).data)); }
  catch (e) { infoSheet("Bot sağlığı", ["Bota ulaşılamıyor: " + e.message, "Termux uygulamasını açın ve bir dakika bekleyin."]); }
}
const HOME_POS = 3, HOME_WATCH = 3;
const stopTxt = (v) => (v === null || v === undefined ? "fiyat bekleniyor" : v === 0 ? "stop seviyesinde" : "stopa %" + TRF.num(v, 1));
function renderHomePos(r) {
  const box = clear($("home-pos")), n = r.data.length;
  if (!n) { box.append(empty("Açık işlem yok.")); return; }
  const far = (t) => (t.stop_dist_pct === null ? 1e9 : t.stop_dist_pct);   // stopa en yakin once
  r.data.slice().sort((a, b) => far(a) - far(b)).slice(0, HOME_POS).forEach((t) => box.append(el("div", { class: "row click hpos", onclick: () => openTrade(t.id) },
    el("div", { class: "grow sym" }, base(t.symbol) + " ", el("span", { class: "pill " + t.side }, t.side.toUpperCase())),
    el("div", { class: "num" }, el("div", { class: cls(t.upnl), "data-pos-upnl": t.id }, posPnl(t)), el("div", { class: "small muted", "data-pos-stop": t.id }, stopTxt(t.stop_dist_pct))))));
}
const WHY_TABS = [["last", "Son mum"], ["24h", "24 saat"], ["7d", "7 gün"]];
const whySt = { p: "24h" };
function loadWhy() {
  const p = whySt.p;
  segBtns($("why-seg"), WHY_TABS, p, (k) => { whySt.p = k; homeAt.why = 0; clear($("why")).append(empty("Yükleniyor…")); loadWhy(); });
  return homeBlock("why", () => api("why", { period: p }), (r) => { if (p === whySt.p) renderWhy(r.data); });
}
function renderWhy(d) {
  const box = clear($("why"));
  $("why-h").textContent = d.opened ? "Yeni işlemler" : "Neden yeni işlem yok?";
  box.append(el("p", { class: "why-a" }, d.answer));
  if (d.scanned) box.append(el("div", { class: "funnel" }, [["taranan", d.scanned], ["sinyal", d.signals], ["elenen", d.dropped], ["açılan", d.opened]]
    .map(([l, v]) => el("div", null, el("b", null, TRF.num(v, 0)), el("span", null, l)))));
  d.reasons.forEach((x) => box.append(el("div", { class: "small" }, x.n + " × " + x.text)));
  d.notes.forEach((x) => box.append(el("div", { class: "hint" }, x)));
  if (d.items.length) box.append(el("button", { class: "more", onclick: () => infoSheet("Sinyaller · " + d.label, [el("div", { class: "list" }, d.items.map((x) =>
    el("div", { class: "row" }, el("div", { class: "grow" }, el("div", { class: "sym" }, base(x.symbol) + (x.side ? " " + x.side.toUpperCase() : "")), el("div", { class: "sub wrap" }, x.text)),
      el("div", { class: "num small muted" }, fmtTime(x.ts)))))]) }, "sinyalleri gör ›"));
}
function renderHomeWatch() {
  const box = clear($("home-watch"));
  if (!watchSt.rows.length) { box.append(empty("Şu an girişe yakın coin yok.")); return; }
  watchSt.rows.slice(0, HOME_WATCH).forEach((w) => {
    const b = base(w.symbol).toUpperCase();
    box.append(el("div", { class: "row click", onclick: () => openChart(w.symbol) },
      el("div", { class: "grow" }, el("div", { class: "sym" }, b + " ", el("span", { class: "pill " + w.side }, w.side.toUpperCase())), el("div", { class: "sub", "data-watch-sub": b }, "")),
      el("div", { class: "num", "data-watch-px": b }, fmtPx(w.close))));
  });
}
function closeCountdown() {
  const tf = state.home && state.home.tf_ms;
  if (!tf) return;
  const next = (Math.floor(Date.now() / tf) + 1) * tf, m = Math.ceil((next - Date.now()) / 60000);
  $("home-close").textContent = "Karar saati " + TRF.clock(next) + " (mum kapanışı) · " + (m >= 60 ? Math.floor(m / 60) + " sa " : "") + (m % 60) + " dk kaldı";
}
setInterval(() => { if (!document.hidden && state.tab === "home") closeCountdown(); }, 20000);
function loadHome() {
  homeBlock("home-todo", () => api("home"), (r) => { renderTodo(r); closeCountdown(); });
  homeBlock("home-today", () => api("portfolio"), renderBalance);
  homeBlock("home-pos", () => api("positions"), renderHomePos);
  loadWhy();
  loadWatch();
  loadOverview();
  api("history").then((h) => sparkline($("home-spark"), h.data.curve)).catch(() => { if (!$("home-spark").firstChild) document.querySelector(".pf-cap").textContent = "eğri alınamadı"; });
  api("prices").then((p) => ["BTC", "ETH"].forEach((b) => coinTile($("home-" + b.toLowerCase()), b, p.data.find((x) => base(x.symbol) === b))))
    .catch(() => ["BTC", "ETH"].forEach((b) => coinTile($("home-" + b.toLowerCase()), b, null)));
}
const fmtMoney = (v) => TRF.money(v) + " $";
/* ------------------------------------------------------------ ana sayfa: takip (giris seviyeleri, canli)
   Tetik = botun son taramasindaki bir sonraki Supertrend seviyesi (/api/watch). Cizgi yalniz bu ekran acikken
   akistan gelen gercek fiyatlar; gecmis uydurulmaz. */
const WATCH_PTS = 900;  // coin basina en fazla ~15 dk (1 sn'lik akis)
const watchSt = { rows: [], at: 0, hist: {} };
async function loadWatch() {
  watchSt.at = Date.now();
  try {
    const r = await api("watch");
    watchSt.rows = r.data.rows;
    meta($("watch-meta"), r, r.data.ready + " hazır · tarama " + fmtTime(r.data.cycle_ms));
    renderHomeWatch();
    renderWatch();
    startStream();  // takip coinleri canli izleme listesine girsin
  } catch (e) { ["watch", "home-watch"].forEach((id) => { if (!watchSt.rows.length) clear($(id)).append(empty("Alınamadı: " + e.message)); }); }
}
function watchInfo(w, px) {
  const long = w.side === "long";
  const crossed = long ? px >= w.trigger : px <= w.trigger;
  if (w.closes_at && Date.now() > w.closes_at) return { crossed, text: "Mum kapandı · yeni tarama bekleniyor", c: "warn" };
  if (crossed) return { crossed, text: "Tetik " + fmtPx(w.trigger) + " geçildi · karar mum kapanışında (" + TRF.clock(w.closes_at) + ")", c: long ? "up" : "down" };
  const d = Math.abs((w.trigger - px) / px * 100);
  return { crossed, text: "Tetik " + fmtPx(w.trigger) + " · " + (long ? "▲ " : "▼ ") + TRF.num(d, 2) + "% uzakta · stop ≈ " + TRF.num(w.sl_pct, 1) + "%", c: "" };
}
function renderWatch() {
  const box = clear($("watch"));
  if (!watchSt.rows.length) { box.append(empty("Henüz tarama yok ya da yalnız tetiği kalan coin yok.")); return; }
  watchSt.rows.forEach((w) => {
    const b = base(w.symbol).toUpperCase();
    const svg = svgEl("svg", { viewBox: "0 0 300 60", preserveAspectRatio: "none", class: "wchart", "data-watch-chart": b, "aria-label": b + " canlı fiyat ve giriş tetiği" });
    box.append(el("div", { class: "row click wrow", onclick: () => openChart(w.symbol) },
      el("div", { class: "grow" },
        el("div", { class: "wtop" }, el("span", { class: "sym" }, b), el("span", { class: "pill " + w.side }, w.side === "long" ? "LONG" : "SHORT"),
          el("span", { class: "grow" }), el("span", { class: "num", "data-watch-px": b }, fmtPx(w.close))),
        el("div", { class: "sub", "data-watch-sub": b }, ""), svg)));
    updateWatch(b);
  });
}
function updateWatch(b) {
  const w = watchSt.rows.find((x) => base(x.symbol).toUpperCase() === b);
  if (!w) return;
  const pts = watchSt.hist[b] || [];
  const px = pts.length ? pts[pts.length - 1][1] : w.close;
  const info = watchInfo(w, px);
  document.querySelectorAll('[data-watch-sub="' + b + '"]').forEach((n) => {
    n.textContent = info.text + (pts.length < 2 && n.closest("#watch") ? " · canlı fiyat bekleniyor" : ""); n.className = "sub wrap " + info.c; });
  const svg = document.querySelector('[data-watch-chart="' + b + '"]');
  if (!svg || state.tab !== "scanner") return;
  while (svg.firstChild) svg.removeChild(svg.firstChild);
  const vals = pts.map((p) => p[1]).concat([w.trigger, px]);
  let lo = Math.min(...vals), hi = Math.max(...vals);
  const pad = (hi - lo) * 0.12 || hi * 0.001 || 1; lo -= pad; hi += pad;
  const y = (v) => (56 - ((v - lo) / (hi - lo)) * 52).toFixed(1);
  svg.append(svgEl("line", { x1: 0, x2: 300, y1: y(w.trigger), y2: y(w.trigger), class: "wtrig " + w.side }));
  if (pts.length < 2) return;
  const xy = pts.map((p, k) => [(k / (pts.length - 1)) * 296 + 2, y(p[1])]);
  svg.append(svgEl("path", { d: xy.map((p, k) => (k ? "L" : "M") + p[0].toFixed(1) + " " + p[1]).join(" "), class: "wline " + (info.crossed ? "hit" : "") }));
  const last = xy[xy.length - 1];
  svg.append(svgEl("circle", { cx: last[0], cy: last[1], r: 3, class: "wdot" }));
}
function watchTick(d) {
  watchSt.rows.forEach((w) => {
    const b = base(w.symbol).toUpperCase(), r = d.prices[b];
    if (!r || !r.last) return;  // fiyat yoksa nokta eklenmez (uydurulmaz)
    const h = watchSt.hist[b] || (watchSt.hist[b] = []);
    if (!h.length || h[h.length - 1][0] !== r.ts) { h.push([r.ts, r.last]); if (h.length > WATCH_PTS) h.shift(); }
    if (state.tab === "home" || state.tab === "scanner") {
      document.querySelectorAll('[data-watch-px="' + b + '"]').forEach((n) => setLiveText(n, fmtPx(r.last), 0));
      updateWatch(b);
    }
  });
  if ((state.tab === "home" || state.tab === "scanner") && Date.now() - watchSt.at > 60000) loadWatch();  // yeni tarama sonrasi tetikler degisir
}
document.querySelectorAll(".more[data-go]").forEach((b) => b.addEventListener("click", () => go(b.dataset.go, b.dataset.anchor)));
$("home-bal").addEventListener("click", openBalance);
$("home-bal").addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openBalance(); } });
$("health-btn").addEventListener("click", openHealth);

/* ------------------------------------------------------------ piyasalar: arama, filtre, siralama, favoriler */
const FAV_KEY = "kt_favs";
function favs() { try { return new Set(JSON.parse(localStorage.getItem(FAV_KEY) || "[]")); } catch (e) { return new Set(); } }
function toggleFav(b) {
  const f = favs();
  if (f.has(b)) f.delete(b); else f.add(b);
  try { localStorage.setItem(FAV_KEY, JSON.stringify([...f])); } catch (e) { toast("Favori kaydedilemedi (tarayıcı depolaması kapalı)", true); }
  renderMarkets();
  updateFavBtn();
  startStream();  // favori fiyatlari da canli
}
function star(b) {
  const on = favs().has(b);
  return el("button", { class: "star" + (on ? " on" : ""), "aria-label": "favori", onclick: (ev) => { ev.stopPropagation(); toggleFav(b); } }, on ? "★" : "☆");
}
const MK_FILTERS = [["all", "Tümü"], ["fav", "★ Favori"], ["perp", "Botun coinleri"], ["scan", "Tarayıcı"], ["top", "Top 30"], ["meme", "Meme"]];
const MK_TITLE = { all: "Tüm vadeli coinler", fav: "Favoriler", perp: "Botun taradığı coinler", scan: "Tarayıcının bulduğu coinler", top: "Hacme göre ilk 30", meme: "Meme coinler" };
const MK_PAGE = 30;
function buildMkFilter() {
  segBtns($("mk-filter"), MK_FILTERS, state.mk.filter, (k) => { state.mk.filter = k; shown.mk = 0; buildMkFilter(); renderMarkets(); loadMkList(); });
}
function sortRows(rows) {
  const how = $("mk-sort").value, v = (x) => Number(x._v) || 0, c = (x) => Number(x._c) || 0;
  return rows.slice().sort(how === "chg" ? (a, b) => c(b) - c(a) : how === "chg_abs" ? (a, b) => Math.abs(c(b)) - Math.abs(c(a))
    : how === "name" ? (a, b) => a._b.localeCompare(b._b) : (a, b) => v(b) - v(a));
}
/* Bir suzgecin kaynagi; veri yalniz gerekince istenir (telefon + borsa istek butcesi). */
const MK_SRC = { all: "perps", fav: "perps", scan: "perps", perp: "prices", top: "universe", meme: "universe" };
async function loadMkList() {
  const need = new Set([MK_SRC[state.mk.filter], "perps", "universe", "scanner"]);
  await Promise.all([...need].map(async (k) => {
    try { state.mk[k] = await api(k); state.mk.err[k] = null; } catch (e) { state.mk.err[k] = e; }
    renderMarkets();
  }));
}
function loadMkFolds() {      // katli bolumler: veri yalniz aciksa istenir
  if (isOpen("mk-ov-card", "mk-mov-card", "mk-deriv-card")) loadOverview();
  if (isOpen("mk-hl-card", "mk-whale-card")) loadHL();
}
function loadMarket() { buildMkFilter(); loadMkList(); loadMkFolds(); }
/* ------------------------------------------------------------ Hyperliquid (yalniz bilgi, /api/hyperliquid) */
const fpct8 = (v) => (v === null || v === undefined ? "—" : TRF.num(v * 100, 4) + "%");
/* Balina karti (Ar-Ge 24.12.2026): once tek cumlelik ozet + genel yon, sonra ilk 5 coin, ayrinti katlanir.
   Tutarlar tek bicimde (bin / milyon / milyar yazili; "B $" milyar sanilmasin). */
const WHALE_TOP = 5;
const usdShort = (v) => TRF.big(v);  // bin / milyon / milyar yazili
function sideBar(longPct, big) {  // yesil = long payi, kirmizi = short payi; yuzdeler yazili
  const share = (v) => (v > 0 && v < 1 ? "%1'den az" : v < 100 && v > 99 ? "%99+" : "%" + Math.round(v));  // 1 hesap varken "%0" yazmasin
  return el("div", { class: "sidebar" + (big ? " big" : "") },
    lsBar(Math.round(longPct)), el("div", { class: "sidebar-l" }, el("span", { class: "up" }, "▲ Long " + share(longPct)),
      el("span", { class: "down" }, "Short " + share(100 - longPct) + " ▼")));
}
const hlSym = (coin) => String(coin).replace(/^k(?=[A-Z])/, "1000") + "/USDT";   // Hyperliquid kPEPE = borsalarda 1000PEPE
function whaleCoinRow(c) {
  const lp = c.gross_usd ? c.long_usd / c.gross_usd * 100 : 50;
  const lean = c.net_usd > 0 ? "çoğu LONG" : c.net_usd < 0 ? "çoğu SHORT" : "dengeli";
  return el("div", { class: "row click", onclick: () => openChart(hlSym(c.coin)) },
    el("div", { class: "grow" },
      el("div", { class: "wtop" }, el("span", { class: "sym" }, c.coin), el("span", { class: "grow" }),
        el("span", { class: "small " + cls(c.net_usd) }, lean)),
      sideBar(lp),
      el("div", { class: "sub" }, c.n_long + " hesap long · " + c.n_short + " hesap short · toplam " + usdShort(c.gross_usd))));
}
function renderWhales(w, x) {
  const pos = x.wallets.filter((r) => r.positions).sort((a, b) => a.rank - b.rank);  // #1 = en cok kazanan
  const lean = x.long_share === null ? null : x.long_share >= 55 ? "LONG" : x.long_share <= 45 ? "SHORT" : "dengeli";
  const box = el("div", { class: "whale-sum" },
    el("div", {}, "Son 30 günde en çok kazanan ", el("b", {}, x.read + " hesaptan " + pos.length), " tanesi şu an pozisyonda."),
    lean === null ? el("div", { class: "muted" }, "Açık pozisyon yok.")
      : el("div", { class: "whale-lean " + (lean === "LONG" ? "up" : lean === "SHORT" ? "down" : "") },
        lean === "dengeli" ? "Ağırlık: dengeli" : "Ağırlık: " + lean),
    x.long_share === null ? null : sideBar(x.long_share, true),
    x.long_share === null ? null : el("div", { class: "sub" }, "Long " + usdShort(x.long_usd) + " · Short " + usdShort(x.short_usd)));
  if (x.failed) box.append(el("div", { class: "hint warn" }, x.failed + " hesap okunamadı; toplamlara girmedi."));
  w.append(box);
  if (!x.coins.length) return;
  w.append(el("h3", {}, "En çok tutulan coinler"));
  const top = el("div", { class: "list" });
  x.coins.slice(0, WHALE_TOP).forEach((c) => top.append(whaleCoinRow(c)));
  w.append(top);
  if (x.coins.length > WHALE_TOP) {
    const more = el("div", { class: "list" });
    x.coins.slice(WHALE_TOP).forEach((c) => more.append(whaleCoinRow(c)));
    w.append(el("details", { class: "fold" }, el("summary", {}, "Diğer " + (x.coins.length - WHALE_TOP) + " coin"), more));
  }
  const wl = el("div", { class: "list" });
  pos.forEach((r) => wl.append(el("div", { class: "row" }, el("div", { class: "grow" },
    el("div", { class: "wtop" }, el("span", { class: "sym" }, "Hesap #" + r.rank), el("span", { class: "grow" }),
      el("span", { class: "small " + cls(r.month_pnl) }, "30 günde " + (r.month_pnl > 0 ? "+" : "") + usdShort(r.month_pnl))),
    el("div", { class: "sub wrap" }, "Pozisyonlar: " + r.top.map((t) => (t.side === "long" ? "▲" : "▼") + t.coin + " " + usdShort(t.value_usd)).join(" · ")
      + (r.positions > r.top.length ? " · +" + (r.positions - r.top.length) + " daha" : "")),
    el("div", { class: "sub" }, "Toplam " + usdShort(r.gross_usd) + " · açık K/Z ", el("span", { class: cls(r.upnl) }, (r.upnl > 0 ? "+" : "") + usdShort(r.upnl)),
      el("span", { class: "muted" }, " · " + shortAddr(r.address)))))));
  const idle = x.wallets.length - pos.length;
  w.append(el("details", { class: "fold" }, el("summary", {}, "Hesap ayrıntıları (" + pos.length + " pozisyonda" + (idle ? ", " + idle + " boşta" : "") + ")"), wl,
    el("div", { class: "hint" }, "Hesap #1 = son 30 günde en çok kazanan. Adresler herkese açık blokzincir adresleridir.")));
}
function lsBar(longPct) {  // CSP satir ici style'a izin vermez: genislik CSSOM ile
  const l = el("span", { class: "l" }); l.style.width = longPct + "%";
  return el("div", { class: "lsbar", title: "long %" + longPct }, l);
}
const shortAddr = (a) => String(a).slice(0, 6) + "…" + String(a).slice(-4);
async function loadHL() {
  let r;
  try { r = await api("hyperliquid"); } catch (e) { failed(["hl-market", "hl-whales"], e); return; }
  loaded("hl-market", "hl-whales");
  meta($("hl-meta"), r);
  const d = r.data;
  clearTimeout(state.hlRetry);
  if (Object.values(d).some((b) => b && b.loading) && (state.hlTries = (state.hlTries || 0) + 1) <= 5)
    state.hlRetry = setTimeout(() => { if (!document.hidden && state.tab === "markets") loadHL(); }, 2000);
  else if (!Object.values(d).some((b) => b && b.loading)) state.hlTries = 0;
  const m = $("hl-market");
  if (blockHead(m, d.market)) {
    const x = d.market.data;
    const g = el("div", { class: "grid" });
    [["Toplam açık pozisyon", fmtBig(x.oi_total_usd)], ["24s hacim", fmtBig(x.volume_total_usd)], ["Coin", x.coins + " · likit " + x.liquid]]
      .forEach(([l, v]) => g.append(el("div", { class: "stat" }, el("div", { class: "l" }, l), el("div", { class: "v" }, v))));
    const oi = el("div", { class: "list" });
    x.top_oi.forEach((c) => oi.append(el("div", { class: "row click", onclick: () => openChart(hlSym(c.coin)) },
      el("div", { class: "grow" }, el("div", { class: "sym small" }, c.coin), el("div", { class: "sub" }, "funding " + fpct8(c.funding_8h) + " · 24s " + fmtPct(c.change_pct, 1))),
      el("div", { class: "num small" }, fmtBig(c.oi_usd)))));
    const col = (rows) => { const n = el("div", { class: "list" }); if (!rows.length) n.append(empty("—")); rows.forEach((c) => n.append(el("div", { class: "row" }, el("div", { class: "grow sym small" }, c.coin), el("div", { class: "num small " + cls(c.funding_8h) }, fpct8(c.funding_8h))))); return n; };
    m.append(g, el("h3", {}, "En büyük açık pozisyon"), oi, el("h3", {}, "Funding uç değerleri ", el("span", { class: "muted small" }, "(hacim > 5 milyon $)")),
      el("div", { class: "two" }, col(x.highest_funding), col(x.lowest_funding)), el("div", { class: "hint" }, "", fresh(d.market)));
  }
  const p = $("hl-pred");
  if (blockHead(p, d.predicted)) {
    const V = { binance: "Bin", hyperliquid: "HL", bybit: "Byb" };
    if (!d.predicted.data.widest.length) p.append(empty("—"));
    d.predicted.data.widest.forEach((c) => p.append(el("div", { class: "row" },
      el("div", { class: "grow" }, el("div", { class: "sym small" }, c.coin),
        el("div", { class: "sub" }, Object.entries(c.rates_8h).map(([k, v]) => (V[k] || k) + " " + fpct8(v)).join(" · "))),
      el("div", { class: "num small" }, "fark " + fpct8(c.spread_8h)))));
    p.append(el("div", { class: "hint" }, "Fark büyükse borsalar arasında kaldıraç talebi ayrışıyor demektir; tek başına yön sinyali değildir.", fresh(d.predicted)));
  }
  const w = $("hl-whales");
  clear($("whale-meta"));
  if (blockHead(w, d.whales)) {
    const x = d.whales.data;
    if (!x.configured) {
      w.append(el("div", { class: "unavail" }, "İzlenecek cüzdan listesi yok. Termux'ta bir kez (tercihen Wi-Fi'da, ~40 MB indirir):"),
        el("pre", { class: "small" }, "python main.py balina-sec"));
      return;
    }
    $("whale-meta").append(x.read + "/" + x.tracked + " hesap · liste " + fmtTime(x.selected_at));
    renderWhales(w, x);
    w.append(el("div", { class: "hint" }, "", fresh(d.whales)));
  }
}
function renderMarkets() {
  const q = $("mk-search").value.trim().toUpperCase(), flt = state.mk.filter, src = MK_SRC[flt], f = favs();
  const res = state.mk[src], err = state.mk.err[src], box = $("mk-list");
  $("mk-title").textContent = MK_TITLE[flt];
  ["mk-ov-card", "mk-mov-card", "mk-deriv-card", "mk-hl-card", "mk-whale-card"].forEach((id) => $(id).classList.toggle("hidden", !!q || flt !== "all"));
  if (!res) {      // yukleniyor (iskelet) ya da hata
    clear($("mk-meta")); clear($("mk-more"));
    clear(box).append(err ? empty("Alınamadı: " + err.message) : skel());
    return;
  }
  const U = state.mk.universe ? state.mk.universe.data : { top: [], memes: [] };
  const SC = new Set(((state.mk.scanner && state.mk.scanner.data.results) || []).map((r) => base(r.symbol)));
  const priceRow = (r) => el("div", { class: "row click", onclick: () => openChart(r.symbol) }, star(r._b),
    el("div", { class: "grow" }, el("div", { class: "sym" }, r._b, SC.has(r._b) ? el("span", { class: "small warn" }, "  tarayıcı") : ""), el("div", { class: "sub" }, "hacim " + fmtVol(r.quote_volume) + (r.listed ? " · " + r.listed.map((x) => x === r.venue ? x.toUpperCase() : x).join(", ") : ""))),
    el("div", { class: "num" }, el("div", null, fmtPx(r.last)), el("div", { class: "small " + cls(r.change_pct) }, fmtPct(r.change_pct))));
  const topRow = (c) => el("div", { class: "row click", onclick: () => openChart(c.perp || c._b + "/USDT") }, star(c._b),
    el("div", { class: "grow" }, el("div", { class: "sym" }, c._b, el("span", { class: "muted small" }, c.rank ? "  #" + c.rank : "")), el("div", { class: "sub" }, c.name)),
    el("div", { class: "num" }, el("div", null, c.price ? fmtPx(c.price) : fmtVol(c.volume_24h)), el("div", { class: "small " + cls(c.change_24h) }, fmtPct(c.change_24h, 1))));
  const memeRow = (m) => {
    const lvl = m.security ? m.security.level : "BILINMIYOR";
    const pill = { GUVENLI: ["safe", "Güvenli"], ORTA: ["mid", "Orta derece"], RISKLI: ["risky", "Riskli"] }[lvl] || ["", "Taranıyor"];
    return el("div", { class: "row click", onclick: () => openChart(m.perp || m._b + "/USDT") }, star(m._b),
      el("div", { class: "grow" },
        el("div", { class: "sym" }, m._b, el("span", { class: "muted small" }, " · " + m.chain_name + (m.other_chains ? " +" + m.other_chains : ""))),
        el("div", { class: "sub" }, m.security && m.security.reasons ? m.security.reasons[0] : "")),
      el("div", { class: "num" }, el("div", { class: "small" }, fmtVol(m.volume_24h)), el("span", { class: "pill " + pill[0] }, pill[1])));
  };
  const pair = (r) => ({ ...r, _b: base(r.symbol), _v: r.quote_volume, _c: r.change_pct, _row: priceRow });
  const T = U.top.map((c) => ({ ...c, _b: c.symbol, _v: c.volume_24h, _c: c.change_24h, _row: topRow }));
  const M = U.memes.map((c) => ({ ...c, _b: c.symbol, _v: c.volume_24h, _c: c.change_24h, _row: memeRow }));
  let rows, none;
  if (flt === "top") [rows, none] = [T, "Liste arka planda yükleniyor…"];
  else if (flt === "meme") [rows, none] = [M, "Meme listesi arka planda yükleniyor…"];
  else {
    const all = res.data.map(pair), have = new Set(all.map((r) => r._b)), rest = [...T, ...M].filter((c) => !have.has(c._b) && have.add(c._b));
    if (flt === "fav") {
      rows = [...f].map((b) => all.find((r) => r._b === b) || rest.find((r) => r._b === b)
        || { _b: b, _row: () => el("div", { class: "row click", onclick: () => openChart(b + "/USDT") }, star(b), el("div", { class: "grow sym" }, b), el("div", { class: "num small muted" }, "fiyat yok")) });
      none = "Henüz favori yok. Bir coinin yanındaki ☆ işaretine dokunun.";
    } else if (flt === "scan") [rows, none] = [all.filter((r) => SC.has(r._b)), "Tarayıcı şu an bulgu göstermiyor."];
    else [rows, none] = [q ? all.concat(rest) : all, "Fiyat alınamadı (borsa erişimi?)"];
  }
  const hit = sortRows(rows.filter((r) => !q || r._b.toUpperCase().includes(q) || (r.name || "").toUpperCase().includes(q)));
  meta($("mk-meta"), res, src === "universe" ? "liste " + fmtTime(flt === "top" ? res.data.top_ts : res.data.memes_ts) : hit.length + " coin");
  clear(box);
  if (!hit.length) box.append(empty(q ? "“" + q + "” bulunamadı." : none));
  cut("mk", hit, MK_PAGE).forEach((r) => box.append(r._row(r)));
  moreBtn("mk-more", "mk", hit.length, MK_PAGE, renderMarkets);
  if (err) { okAt["mk-list"] = res.ts; failed(["mk-list"], err); }
}

/* ------------------------------------------------------------ grafik */
const TFS = ["5m", "15m", "1h", "2h", "4h", "1d"];
const TF_SEC = { "5m": 300, "15m": 900, "1h": 3600, "2h": 7200, "4h": 14400, "1d": 86400 };
function buildTfButtons() {
  const box = clear($("tfs"));
  TFS.forEach((tf) => box.append(el("button", { class: tf === state.tf ? "on" : "", onclick: () => { state.tf = tf; buildTfButtons(); loadChart(); } }, tf)));
}
function selectCoin(sym, prev) {
  state.sym = sym;
  if (prev) state.prevTab = prev;
  const sel = $("sym");
  if (![...sel.options].some((o) => o.value === sym)) sel.append(el("option", { value: sym }, base(sym)));  // tarayicidan gelen sembol
  sel.value = sym;
}
function openChart(sym) {
  selectCoin(sym, DETAIL.has(state.tab) ? null : state.tab);
  setTimeout(startStream, 0);  // izleme listesine bu coin eklenir
  if (state.tab !== "coin") history.pushState({ nav: 1, coin: sym, prev: state.prevTab }, "", "#coin");
  showTab("coin");
}
function updateFavBtn() {
  const b = state.sym ? base(state.sym) : null;
  $("fav-toggle").textContent = b && favs().has(b) ? "★ Favoride" : "☆ Favori";
}

/* Grafik temasi: renkler style.css'ten, saat Turkiye (veri UTC kalir, yalniz etiket cevrilir). */
function chartTheme() {
  const grid = cssVar("--grid");
  return {
    autoSize: true,
    layout: { background: { type: "solid", color: cssVar("--solid") }, textColor: cssVar("--muted"), fontSize: 12 },
    grid: { vertLines: { color: grid }, horzLines: { color: grid } },
    rightPriceScale: { borderColor: grid },
    localization: { priceFormatter: (v) => TRF.px(v), timeFormatter: (t) => TRF.ts(t * 1000) },
    timeScale: { borderColor: grid, timeVisible: true,
      tickMarkFormatter: (t, type) => (type >= 3 ? TRF.clock(t * 1000) : TRF.ts(t * 1000).slice(0, 5)) },  // 3-4 = saat, 0-2 = gun
  };
}
/* Fiyat ekseninin adimi coinin fiyatina gore: 0,00001234 $'lik coinde eksen 0,01 adimla "0,00" yazmasin. */
function priceStep(C, cs) {
  const px = cs.length ? cs[cs.length - 1].c : 0;
  if (!(px > 0)) return;
  const precision = Math.min(12, Math.max(2, 4 - Math.floor(Math.log10(px))));
  C.s.candle.applyOptions({ priceFormat: { type: "price", precision, minMove: Math.pow(10, -precision) } });
}
function makeChart(node) {
  const LW = window.LightweightCharts;
  const chart = LW.createChart(node, { ...chartTheme(), crosshair: { mode: 0 } });
  const s = {
    candle: chart.addSeries(LW.CandlestickSeries, { upColor: cssVar("--up"), downColor: cssVar("--down"), borderVisible: false, wickUpColor: cssVar("--up"), wickDownColor: cssVar("--down") }),
    vol: chart.addSeries(LW.HistogramSeries, { priceFormat: { type: "volume" }, priceScaleId: "vol", lastValueVisible: false, priceLineVisible: false }),
    ema20: chart.addSeries(LW.LineSeries, { color: cssVar("--ema20"), lineWidth: 1, priceLineVisible: false, lastValueVisible: false }),
    ema50: chart.addSeries(LW.LineSeries, { color: cssVar("--ema50"), lineWidth: 1, priceLineVisible: false, lastValueVisible: false }),
    ema200: chart.addSeries(LW.LineSeries, { color: cssVar("--ema200"), lineWidth: 2, priceLineVisible: false, lastValueVisible: false }),
    vwap: chart.addSeries(LW.LineSeries, { color: cssVar("--vwap"), lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false }),
    stUp: chart.addSeries(LW.LineSeries, { color: cssVar("--up"), lineWidth: 2, priceLineVisible: false, lastValueVisible: false }),
    stDn: chart.addSeries(LW.LineSeries, { color: cssVar("--down"), lineWidth: 2, priceLineVisible: false, lastValueVisible: false }),
  };
  chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
  return { chart, s, markers: null, priceLines: [], posLines: [] };
}
/* Coin grafigi: gostergeler ac/kapa (secim telefonda saklanir). Varsayilan: botun kullandiklari + hacim. */
const INDS = [["st", "Supertrend", ["stUp", "stDn"]], ["ema200", "EMA200", ["ema200"]], ["ema50", "EMA50", ["ema50"]], ["ema20", "EMA20", ["ema20"]], ["vwap", "VWAP", ["vwap"]], ["vol", "Hacim", ["vol"]]];
const IND_KEY = "orion_inds";
state.inds = new Set(["st", "ema200", "vol"]);
try { const v = JSON.parse(localStorage.getItem(IND_KEY)); if (Array.isArray(v)) state.inds = new Set(v); } catch (e) { /* varsayilan */ }
function buildInds() {
  const box = clear($("inds"));
  INDS.forEach(([k, l, series]) => {
    const on = state.inds.has(k);
    if (state.chart) series.forEach((s) => state.chart.s[s].applyOptions({ visible: on }));
    box.append(el("button", { class: "lg " + k + (on ? " on" : ""), "aria-pressed": String(on), onclick: () => {
      if (on) state.inds.delete(k); else state.inds.add(k);
      try { localStorage.setItem(IND_KEY, JSON.stringify([...state.inds])); } catch (e) { /* bu oturumda gecerli */ }
      buildInds();
    } }, l));
  });
}
function ensureChart() {
  if (state.chart) return state.chart;
  const C = state.chart = makeChart($("chart"));
  C.s.candle.applyOptions({ autoscaleInfoProvider: (orig) => {     // acik islemin giris ve stop cizgisi hep gorunur
    const a = orig(), lv = (state.coinOpen || []).flatMap((o) => [o.entry, o.sl]).filter(Boolean);
    if (a && a.priceRange && lv.length) { a.priceRange.minValue = Math.min(a.priceRange.minValue, ...lv); a.priceRange.maxValue = Math.max(a.priceRange.maxValue, ...lv); }
    return a;
  } });
  buildInds();
  return C;
}
function dropLines(C, key) { C[key].forEach((pl) => C.s.candle.removePriceLine(pl)); C[key] = []; }
function blankCoin() {      // baska coin / zaman dilimi: eski cizim yeni adin altinda durmaz
  const C = state.chart;
  state.chartKey = null; state.lastCandle = null; state.coinOpen = [];
  if (C) { Object.values(C.s).forEach((s) => s.setData([])); if (C.markers) C.markers.setMarkers([]); dropLines(C, "priceLines"); dropLines(C, "posLines"); }
  clear($("chart-meta")).append("Yükleniyor…");
  $("coin-pos").classList.add("hidden");
}

function lineData(candles, arr, pick) {
  const out = [];
  candles.forEach((c, i) => {
    const v = arr[i];
    if (v === null || v === undefined) return;
    if (pick && !pick(i)) { out.push({ time: c.t / 1000 }); return; } // bosluk (whitespace) noktasi
    out.push({ time: c.t / 1000, value: v });
  });
  return out;
}

async function loadChart() {
  if (!state.sym) return;
  const box = $("chart-meta"), sym = state.sym, tf = state.tf, key = sym + "|" + tf, first1 = state.chartKey !== key;
  if (first1) blankCoin();
  if (state.anSym !== sym) { state.anSym = null; clear($("an-meta")); clear($("analysis")).append(skel()); }
  try {
    const r = await api("candles", { symbol: sym, tf, limit: 300 });
    if (sym !== state.sym || tf !== state.tf) return;      // bu arada baska coin secildi
    const d = r.data;
    state.coinOpen = d.open;
    const C = ensureChart();
    const cs = d.candles;
    priceStep(C, cs);
    C.s.candle.setData(cs.map((c) => ({ time: c.t / 1000, open: c.o, high: c.h, low: c.l, close: c.c })));
    const lc = cs[cs.length - 1];  // H1: son mum canli fiyatla guncellenir (yalniz bu sembol)
    state.lastCandle = lc ? { sym: d.symbol, end: lc.t + TF_SEC[d.tf] * 1000, time: lc.t / 1000, open: lc.o, high: lc.h, low: lc.l, close: lc.c } : null;
    const upVol = cssVar("--up-vol"), downVol = cssVar("--down-vol");
    C.s.vol.setData(cs.map((c) => ({ time: c.t / 1000, value: c.v, color: c.c >= c.o ? upVol : downVol })));
    C.s.ema20.setData(lineData(cs, d.ind.ema20));
    C.s.ema50.setData(lineData(cs, d.ind.ema50));
    C.s.ema200.setData(lineData(cs, d.ind.ema200));
    C.s.vwap.setData(lineData(cs, d.ind.vwap));
    C.s.stUp.setData(lineData(cs, d.ind.st_line, (i) => d.ind.st_dir[i] === 1));
    C.s.stDn.setData(lineData(cs, d.ind.st_line, (i) => d.ind.st_dir[i] === -1));
    // islem isaretleri (bar acilisina hizalanir)
    const tfSec = TF_SEC[d.tf];
    const first = cs.length ? cs[0].t / 1000 : 0;
    const mk = d.marks.filter((m) => m.t / 1000 >= first).map((m) => {
      const t = Math.floor(m.t / 1000 / tfSec) * tfSec;
      const longEntry = m.type === "entry" && m.side === "long";
      const shortEntry = m.type === "entry" && m.side === "short";
      return {
        time: t, position: longEntry ? "belowBar" : "aboveBar",
        color: m.type === "entry" ? (m.side === "long" ? cssVar("--up") : cssVar("--down")) : cssVar("--warn"),
        shape: longEntry ? "arrowUp" : shortEntry ? "arrowDown" : "circle",
        text: m.type === "entry" ? (m.side === "long" ? "L" : "S") : (m.pnl !== null && m.pnl !== undefined ? TRF.num(m.pnl, 2) : "X"),
      };
    }).sort((a, b) => a.time - b.time);
    if (C.markers) C.markers.setMarkers(mk); else C.markers = window.LightweightCharts.createSeriesMarkers(C.s.candle, mk);
    dropLines(C, "posLines");
    addLines(C, d.open.flatMap((o) => [[o.entry, cssVar("--accent-text"), "Giriş"], [o.sl, cssVar("--down"), "Stop"], o.tp ? [o.tp, cssVar("--up"), "Hedef"] : null]), "posLines");
    const pb = $("coin-pos"), o = d.open[0];
    pb.classList.toggle("hidden", !o);
    if (o) { pb.textContent = "Açık işlem: " + o.side.toUpperCase() + " · giriş " + fmtPx(o.entry) + " ›"; pb.onclick = () => openTrade(o.id); }
    if (first1 && cs.length) C.chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, cs.length - 90), to: cs.length + 4 });
    state.chartKey = key; state.chartAt = r.ts;
    meta(box, r, d.tf + (d.live_bar_open ? " · son mum kapanmadı" : ""));
  } catch (e) {
    if (sym !== state.sym || tf !== state.tf) return;
    if (first1) clear(box).append("Grafik alınamadı: " + e.message); else { okAt["chart-meta"] = state.chartAt; failed(["chart-meta"], e); }
  }
  loadAnalysis();
}

async function loadAnalysis() {
  const box = $("analysis"), sym = state.sym;
  try {
    const r = await api("analysis", { symbol: sym });
    if (sym !== state.sym) return;
    const a = r.data;
    clear(box); state.anSym = sym; loaded("analysis");
    meta($("an-meta"), r, "2s kapanmış mum " + fmtTime(a.bar_ts));
    const C = state.chart;
    if (C) dropLines(C, "priceLines");
    const trend = a.bias === "long" ? ["up", "▲ YUKARI trend"] : a.bias === "short" ? ["down", "▼ AŞAĞI trend"] : ["", "Kararsız"];
    box.append(el("div", { class: "kv" },
      el("div", { class: "k" }, "Trend"), el("div", { class: "v " + trend[0] }, trend[1] + " (Supertrend)"),
      el("div", { class: "k" }, "Fiyat"), el("div", { class: "v" }, fmtPx(a.close)),
      el("div", { class: "k" }, "Supertrend"), el("div", { class: "v" }, fmtPx(a.st_line)),
      el("div", { class: "k" }, "EMA200"), el("div", { class: "v" }, fmtPx(a.ema200)),
      el("div", { class: "k" }, "RSI / ADX"), el("div", { class: "v" }, TRF.num(a.rsi, 1) + " / " + TRF.num(a.adx, 1)),
      el("div", { class: "k" }, "ATR"), el("div", { class: "v" }, TRF.num(a.atr_pct, 2) + "%")));
    box.append(el("ul", { class: "checks" }, a.checks.map(([n, ok]) => el("li", { class: ok ? "" : "muted" }, icon(ok ? "check" : "circle"), n)),
      a.blocks.map((b) => el("li", { class: "down" }, icon("x"), b))));
    if (a.signal) {
      const s = a.signal;
      box.append(el("div", null, el("span", { class: "kind computed" }, "SİNYAL"),
        el("b", { class: s.side === "long" ? "up" : "down" }, s.side === "long" ? "LONG" : "SHORT"),
        " · giriş " + fmtPx(s.entry) + " · stop " + fmtPx(s.sl) + (s.tp ? " · hedef " + fmtPx(s.tp) : "")));
      if (C) addLines(C, [[s.sl, cssVar("--down"), "Stop"], s.tp ? [s.tp, cssVar("--up"), "Hedef"] : null]);
    } else if (a.plan) {
      const p = a.plan;
      const op = p.side === "long" ? "üstünde" : "altında";
      box.append(el("div", null, el("span", { class: "kind estimate" }, "TAHMİN"),
        "Sonraki işlem: ", el("b", { class: p.side === "long" ? "up" : "down" }, p.side === "long" ? "LONG" : "SHORT"),
        p.trigger !== null ? " · 2s mum " + fmtPx(p.trigger) + " " + op + " kapanırsa (" + fmtPct(p.distance_pct) + ")" : " · bölge " + fmtPx(p.zone_low) + "–" + fmtPx(p.zone_high),
        " · tahmini stop ≈ " + fmtPx(p.sl)));
      if (p.waiting_for.length) box.append(el("div", { class: "hint" }, "Ek şart: " + p.waiting_for.join("; ")));
      if (C) addLines(C, [[p.trigger ?? p.entry, cssVar("--warn"), "Tetik"], (state.coinOpen || []).length ? null : [p.sl, cssVar("--down"), "Tahmini stop"]]);
    }
    if (a.note) box.append(el("div", { class: "hint" }, a.note));
  } catch (e) { if (sym !== state.sym) return; if (state.anSym !== sym) okAt.analysis = 0; failed(["analysis"], e); }
}
function addLines(C, lines, key = "priceLines") {
  lines.filter(Boolean).forEach(([price, color, title]) => {
    if (price === null || price === undefined) return;
    C[key].push(C.s.candle.createPriceLine({ price, color, lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title }));
  });
}

/* ------------------------------------------------------------ tarayici */
const SCAN_TYPES = { volume_spike: "Hacim", momentum: "Momentum", breakout: "Kırılım", reversal: "Dönüş", overbought: "Aşırı alım",
  oversold: "Aşırı satım", sweep: "Likidite süpürmesi", vol_expansion: "Volatilite", accumulation: "Birikim", funding: "Funding", oi_change: "OI" };
const scanF = { types: new Set(), dir: "all", score: 0, vol: 0, open: null };
function scanChanged() { shown.scan = 0; buildScanControls(); renderScan(); }
function buildScanControls() {
  const t = clear($("scan-types"));
  Object.entries(SCAN_TYPES).forEach(([k, v]) => t.append(el("span", { class: "chip btn" + (scanF.types.has(k) ? " on" : ""),
    onclick: () => { scanF.types.has(k) ? scanF.types.delete(k) : scanF.types.add(k); scanChanged(); } }, v)));
  const d = clear($("scan-dir"));
  [["all", "Tümü"], ["bull", "▲ Yükseliş"], ["bear", "▼ Düşüş"]].forEach(([k, v]) => d.append(el("button", { class: scanF.dir === k ? "on" : "",
    onclick: () => { scanF.dir = k; scanChanged(); } }, v)));
  const n = scanF.types.size + (scanF.dir !== "all") + (scanF.score > 0) + (scanF.vol > 0);
  $("scan-flt").textContent = "Süzgeçler" + (n ? " · " + n + " seçili" : "");
}
/* Bulgunun olculen degerleri: ad (scanner/detectors.py kodu -> okunur ad) + Turkce sayi. */
const EV_NAMES = { hacim_kati: "hacim (kat)", medyan_mum: "karşılaştırılan mum", mum_degisim_pct: "mum değişimi %", hareket_atr: "hareket (ATR)", mum: "mum sayısı",
  adx: "ADX", adx_yukseliyor: "ADX yükseliyor", seviye: "seviye", kapanis: "kapanış", supertrend: "Supertrend", rsi: "RSI", delinen_zirve: "delinen zirve",
  delinen_dip: "delinen dip", fitil_orani: "fitil oranı", tur: "tür", bb_genislik_kati: "bant genişliği (kat)", atr_kati: "ATR (kat)", sikisma_mum: "sıkışma (mum)",
  aralik_atr: "aralık (ATR)", obv_net_orani: "OBV net oranı", funding_8s_pct: "8 saatlik funding %", oi_24s_pct: "OI 24 saat %", fiyat_24s_pct: "fiyat 24 saat %", yorum: "yorum" };
const evVal = (v) => (typeof v === "boolean" ? (v ? "evet" : "hayır") : typeof v === "number" ? TRF.px(v) : v === null || v === undefined ? "—" : String(v));
let scanData = null;
async function loadScanner() {
  try {
    const r = await api("scanner");
    scanData = r;
    const d = r.data;
    const info = clear($("scan-info"));
    $("scan-body").classList.toggle("hidden", !d.enabled);
    loaded("scan-list");
    if (!d.enabled) { clear($("scan-meta")); info.append("Tarayıcı kapalı."); return; }
    meta($("scan-meta"), r);
    const fb = { ok: d.ok && !!d.ts, stale: d.stale, age_s: d.age_s === null ? null : Math.round(d.age_s) };
    info.append(fresh(fb), " ",
      d.ts ? (d.scanned + " çift tarandı (" + d.liquid_pairs + "/" + d.total_pairs + " çift ≥ " + fmtVol(d.config.min_volume) + ") · " +
        d.timeframe + " mumlar · " + TRF.num(d.duration_s, 0) + " sn · her " + d.config.interval_min + " dk") : "İlk tarama sürüyor…",
      d.running ? " · tarama sürüyor" : "", d.error ? " · " + d.error : "");
    renderScan();
  } catch (e) { failed(["scan-list"], e); }
}
function renderScan() {
  const box = $("scan-list");
  if (!scanData || !scanData.data.results) return;
  clear(box); clear($("scan-more"));
  const rows = scanData.data.results.filter((r) =>
    r.score >= scanF.score && (r.quote_volume || 0) >= scanF.vol &&
    (scanF.dir === "all" || r.bias === scanF.dir) &&
    (!scanF.types.size || r.hits.some((h) => scanF.types.has(h.type))));
  if (!rows.length) { box.append(empty(scanData.data.results.length ? "Filtreye uyan bulgu yok." : "Bu taramada bulgu yok.")); return; }
  moreBtn("scan-more", "scan", rows.length, 10, renderScan);
  cut("scan", rows, 10).forEach((r) => {
    const sym = base(r.symbol);
    const arrow = r.bias === "bull" ? ["up", "▲"] : r.bias === "bear" ? ["down", "▼"] : ["muted", "◆"];
    const row = el("div", { class: "row click", onclick: () => { scanF.open = scanF.open === r.symbol ? null : r.symbol; renderScan(); } },
      el("div", { class: "grow" },
        el("div", { class: "sym" }, el("span", { class: arrow[0] }, arrow[1] + " "), sym,
          el("span", { class: "muted small" }, "  " + fmtPx(r.price) + " · " + fmtVol(r.quote_volume))),
        el("div", { class: "tags" }, r.hits.map((h) => el("span", { class: "tag " + h.direction }, SCAN_TYPES[h.type] || h.label)))),
      el("div", { class: "num" }, el("span", { class: "score" + (r.score >= 5 ? " hi" : "") }, TRF.num(r.score, 1)),
        el("div", { class: "small " + cls(r.change_24h) }, fmtPct(r.change_24h, 1))));
    box.append(row);
    if (scanF.open === r.symbol) {
      const ev = el("div", { class: "ev" });
      r.hits.forEach((h) => ev.append(el("div", null, el("b", null, h.label + " "),
        "(" + (h.direction === "bull" ? "yükseliş" : h.direction === "bear" ? "düşüş" : "nötr") + ", skor " + TRF.num(h.score, 1) + "): ",
        Object.entries(h.evidence).map(([k, v]) => (EV_NAMES[k] || k) + " " + evVal(v)).join(" · "))));
      ev.append(el("div", { class: "muted" }, "Mum: " + fmtTime(r.bar_ts) + (r.funding_8h !== null && r.funding_8h !== undefined ? " · funding " + TRF.num(r.funding_8h * 100, 4) + "%" : "") +
        (r.oi_change_24h !== null && r.oi_change_24h !== undefined ? " · OI 24s " + fmtPct(r.oi_change_24h, 1) : "")));
      ev.append(el("button", { class: "btn small", onclick: (e) => { e.stopPropagation(); openChart(r.symbol); } }, "Grafikte aç"));
      box.append(ev);
    }
  });
}
$("scan-score").addEventListener("change", (e) => { scanF.score = +e.target.value; scanChanged(); });
$("scan-vol").addEventListener("change", (e) => { scanF.vol = +e.target.value; scanChanged(); });
buildScanControls();

/* ------------------------------------------------------------ islemler (onay + acil durdurma) */
function toast(text, err) {
  const t = $("toast");
  t.textContent = noEmoji(text);
  t.className = "toast" + (err ? " err" : "");
  clearTimeout(state.timers.toast);
  state.timers.toast = setTimeout(() => t.classList.add("hidden"), err ? 9000 : 6000);
}
function confirmSheet({ title, body, okText, danger, requireText, requireAmount, info }) {
  return new Promise((resolve) => {
    $("modal-title").textContent = title;
    const b = clear($("modal-body"));
    body.forEach((n) => b.append(n instanceof Node ? n : el("p", null, n)));
    $("modal-cancel").classList.toggle("hidden", !!info);
    if (state.mode === "live" && !info) b.append(el("div", { class: "warnbox" }, "CANLI MOD: bu işlem gerçek parayla borsada emir gönderir."));
    const inp = $("modal-input");
    inp.value = "";
    inp.classList.toggle("hidden", !requireText && !requireAmount);
    inp.type = requireAmount ? "number" : "text";
    inp.inputMode = requireAmount ? "decimal" : "text";
    inp.placeholder = requireText ? "Onay için " + requireText + " yazın" : requireAmount ? "Tutar (USDT), örn. 3000" : "";
    const ok = $("modal-ok");
    ok.textContent = okText || "Onayla";
    ok.className = "btn " + (danger ? "danger" : "primary");
    // Pencere bir gecmis kaydi tutar: Android geri tusu uygulamadan cikmak yerine pencereyi kapatir (= Vazgec)
    let result = false;
    const from = document.activeElement;
    const finish = () => {
      if (state.modalPop !== finish) return;
      state.modalPop = null;
      setBehind(false);
      if (from && from.isConnected) from.focus({ preventScroll: true });     // odak, pencereyi acan dugmeye doner
      $("modal").classList.add("hidden"); ok.onclick = null; $("modal-cancel").onclick = null; resolve(result);
    };
    const close = (v) => { result = v; ok.onclick = null; $("modal-cancel").onclick = null; $("modal").classList.add("hidden"); history.back(); };
    if (state.modalPop) { state.modalPop(); history.replaceState({ modal: true }, ""); } else history.pushState({ modal: true }, "");
    state.modalPop = finish;
    ok.onclick = () => {
      if (requireAmount) {
        const v = Number(String(inp.value).replace(",", "."));
        if (!(v >= 1 && v <= 1000000)) { inp.focus(); toast("Tutar 1 ile 1.000.000 arasında olmalı", true); return; }
        close(Math.round(v * 100) / 100); return;
      }
      if (requireText && inp.value.trim().toUpperCase() !== requireText) { inp.focus(); toast("Onay metni hatalı: " + requireText + " yazın", true); return; }
      close(true);
    };
    $("modal-cancel").onclick = () => close(false);
    $("modal").classList.remove("hidden");
    setBehind(true);
    $("modal-sheet").focus({ preventScroll: true });      // onay dugmesi kendiliginden odaklanmaz: yanlislikla Enter ile onaylanmasin
    $("modal-sheet").scrollTop = 0;
  });
}
/* Pencere acikken arkadaki sayfa odak ve ekran okuyucuya kapalidir. */
function setBehind(on) { document.querySelectorAll("header, main, nav, #lockbar, #offline, #update").forEach((n) => { n.inert = on; }); }
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && state.modalPop && !$("modal").classList.contains("hidden")) ($("modal-cancel").onclick || (() => {}))();
});
/* "?" dugmesi: karttaki uzun aciklama (p.help) alt pencerede okunur, metin tek yerde (index.html) kalir. */
function infoSheet(title, nodes) { return confirmSheet({ title, body: nodes, okText: "Tamam", info: true }); }
function buildHelp() {
  document.querySelectorAll(".card").forEach((card) => {
    const ps = [...card.querySelectorAll("p.help")], h = card.querySelector("h2");
    if (!ps.length || !h) return;
    const title = h.textContent;
    const q = el("button", { class: "help-btn", "aria-label": title + ": açıklama",
      onclick: (e) => { e.preventDefault(); infoSheet(title, ps.map((p) => el("p", null, p.textContent.replace(/\s+/g, " ").trim()))); } }, el("b", null, "?"));
    const sum = card.querySelector("summary");      // katli kartin basligi zaten dugme: "?" acilinca, govdenin saginda durur
    (sum && sum.contains(h) ? sum : h).after(q);
  });
}
buildHelp();
function nonce() { const a = new Uint8Array(12); crypto.getRandomValues(a); return Array.from(a, (x) => x.toString(16).padStart(2, "0")).join(""); }
async function act(action, args, btn) {
  if (!state.csrf) await loadStatus();
  if (btn) btn.disabled = true;
  try {
    const r = await fetch("/api/action", {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": state.csrf || "" },
      body: JSON.stringify({ action, args: args || {}, nonce: nonce() }),
    });
    const j = await r.json();
    if (!r.ok) { toast("Reddedildi: " + (j.error || r.status), true); return null; }
    const d = j.data;
    const extra = (d.messages || []).filter((m) => !m.includes("Panel işlemi:")).slice(-3).join("\n");
    const head = (d.ok === null ? "Bekliyor: " : "") + d.message;
    toast(d.ok && extra ? extra : head + (extra ? "\n" + extra : ""), d.ok === false);
    return d;
  } catch (e) { toast("Bağlantı hatası: " + e.message, true); return null; }
  finally { if (btn) btn.disabled = false; refreshAfterAction(); }
}
function refreshAfterAction() { loadPendingBadge(); if (LOADERS[state.tab]) LOADERS[state.tab](); }

async function loadPendingBadge() {
  try {
    const r = await api("pending");
    const n = r.data.pending.length;
    const b = $("pend-badge");
    b.textContent = n;
    b.classList.toggle("hidden", !n);
    state.pending = r;
  } catch (e) { /* rozet kritik degil */ }
}
function fmtLeft(ms) { const s = Math.max(0, Math.round(ms / 1000)); return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); }
async function loadPending() {
  const box = $("pending"), card = $("pend-card");
  try {
    const r = await api("pending");
    state.pending = r;
    const d = r.data;
    clear(box); loaded("pending");
    card.classList.toggle("hidden", !d.pending.length);
    if (!d.pending.length) return;
    meta($("pend-meta"), r, d.auto_trade ? "oto işlem AÇIK" : "elle onay");
    if (d.paused) box.append(el("div", { class: "warnbox" }, "Bot duraklatılmış: onaylasanız da yeni işlem açılmaz (Ayarlar → Kontrol merkezi)."));
    d.pending.forEach((p) => {
      const left = p.expires_ms - Date.now();
      const side = p.side === "long" ? ["up", "LONG"] : ["down", "SHORT"];
      const okB = el("button", { class: "btn ok" }, icon("check"), "Pozisyonu aç");
      const noB = el("button", { class: "btn no" }, icon("x"), "Geç");
      okB.addEventListener("click", async () => {
        const yes = await confirmSheet({ title: side[1] + " " + base(p.symbol) + " açılsın mı?", okText: "Pozisyonu aç",
          body: ["Giriş ≈ " + fmtPx(p.entry) + " (piyasa emri; fiyat sinyalden 0,5R'den fazla kaydıysa bot reddeder)",
                 "Stop " + fmtPx(p.sl) + (p.tp ? " · Hedef " + fmtPx(p.tp) : " · Trend dönünce çıkar"),
                 "Kalan süre: " + fmtLeft(p.expires_ms - Date.now())] });
        if (yes) act("approve", { pid: p.pid }, okB);
      });
      noB.addEventListener("click", async () => { if (await confirmSheet({ title: base(p.symbol) + " sinyali geçilsin mi?", body: [], okText: "Geç" })) act("reject", { pid: p.pid }, noB); });
      box.append(el("div", { class: "pend" },
        el("div", { class: "head" }, el("div", { class: "sym" }, el("span", { class: side[0] }, side[1] + " "), base(p.symbol)),
          el("span", { class: "meta" }, fmtLeft(left))),
        el("div", { class: "lv" }, el("div", null, el("span", null, "Giriş"), fmtPx(p.entry)), el("div", null, el("span", null, "Stop"), fmtPx(p.sl)),
          el("div", null, el("span", null, "Hedef"), p.tp ? fmtPx(p.tp) : "trend dönünce")),
        el("div", { class: "actions" }, okB, noB)));
    });
  } catch (e) { if (state.online) card.classList.remove("hidden"); failed(["pending"], e); }
}

const keepTxt = () => (state.mode === "live" ? "Açık pozisyonlar borsadaki stoplarla korunmaya devam eder" : "Açık işlemler sürer; stoplarını bot izler (simülasyon: borsada emir yok)");
/* Acil durdurma sayfada sabittir: veri gelmese de gorunur, kutusu arka plan yenilemesinde sifirlanmaz. */
$("estop").addEventListener("click", async () => {
  const closeAll = $("estop-close").checked;
  const yes = await confirmSheet({ title: "ACİL DURDURMA", danger: true, okText: "DURDUR",
    requireText: closeAll ? "KAPAT" : null,
    body: ["• Yeni işlemler durdurulur", "• Oto işlem kapatılır", "• Bekleyen onaylar iptal edilir",
      closeAll ? el("div", { class: "warnbox" }, "• TÜM açık pozisyonlar piyasa fiyatından KAPATILIR") : "• " + keepTxt()] });
  if (yes) { $("estop-close").checked = false; act("emergency", { close_all: closeAll }, $("estop")); }
});
async function loadControl() {
  const box = $("control");
  try {
    const r = await api("pending");
    const d = r.data;
    clear(box); loaded("control");
    meta($("ctl-meta"), r);
    box.append(el("div", { class: "kv" },
      el("div", { class: "k" }, "Yeni işlemler"), el("div", { class: "v " + (d.paused ? "warn" : "") }, d.paused ? "Duraklatıldı" : "Açık"),
      el("div", { class: "k" }, "Oto işlem"), el("div", { class: "v" }, d.auto_trade ? "Açık (onaysız)" : "Kapalı (elle onay)"),
      el("div", { class: "k" }, "Mod"), el("div", { class: "v" }, d.mode === "live" ? "CANLI" : "Simülasyon")));
    const pauseB = el("button", { class: "btn" }, icon(d.paused ? "play" : "pause"), d.paused ? "Sürdür" : "Duraklat");
    pauseB.addEventListener("click", async () => {
      if (await confirmSheet({ title: d.paused ? "Bot sürdürülsün mü?" : "Yeni işlemler duraklatılsın mı?",
        body: [d.paused ? "Yeni sinyallerde işlem açılabilir. Üst üste kayıp sayacı sıfırlanır." : keepTxt() + "."] }))
        act(d.paused ? "resume" : "pause", {}, pauseB);
    });
    const autoB = el("button", { class: "btn" }, icon(d.auto_trade ? "hand" : "auto"), d.auto_trade ? "Oto işlemi kapat" : "Oto işlemi aç");
    autoB.addEventListener("click", async () => {
      if (await confirmSheet({ title: d.auto_trade ? "Oto işlem kapatılsın mı?" : "Oto işlem açılsın mı?",
        body: [d.auto_trade ? "Her sinyal elle onay bekleyecek." : "Sinyaller ONAYSIZ uygulanır."], danger: !d.auto_trade }))
        act(d.auto_trade ? "auto_off" : "auto_on", {}, autoB);
    });
    box.append(el("div", { class: "actions" }, pauseB, autoB));
  } catch (e) { failed(["control"], e); }
}

/* ------------------------------------------------------------ sinyaller */
let sigData = null;
async function loadSignals() {
  loadPending();
  try {
    sigData = await api("signals");
    loaded("signals", "siglog");
    renderSignals();
  } catch (e) { failed(["signals", "siglog"], e); }
}
const nearPlan = (a) => (a.signal ? -1 : a.plan && a.plan.trigger ? Math.abs(a.plan.distance_pct) : 1e9);   // sinyal, sonra tetige yakinlik
function renderSignals() {
  const r = sigData, box = clear($("signals")), rows = r.data.current.slice().sort((a, b) => nearPlan(a) - nearPlan(b));
  meta($("sig-meta"), r, r.data.cycle_ms ? rows.length + " coin · tarama " + fmtTime(r.data.cycle_ms) : "");
  if (!rows.length) box.append(empty("Bot açıldığından beri tarama bitmedi. Tarama, 2 saatlik mum kapanınca başlar."));
  cut("sig", rows, 10).forEach((a) => {
    let right;
    if (a.signal) right = el("span", { class: "pill " + a.signal.side }, (a.signal.side === "long" ? "LONG" : "SHORT") + " sinyal");
    else if (a.plan && a.plan.trigger !== null && a.plan.trigger !== undefined)
      right = el("span", { class: "num small muted" }, (a.plan.side === "long" ? "L > " : "S < ") + fmtPx(a.plan.trigger) + " (" + fmtPct(a.plan.distance_pct, 1) + ")");
    else right = el("span", { class: "small muted" }, "—");
    box.append(el("div", { class: "row click", onclick: () => openChart(a.symbol) },
      el("div", { class: "grow" }, el("div", { class: "sym" }, base(a.symbol), el("span", { class: a.bias === "long" ? "up small" : "down small" }, a.bias === "long" ? "  ▲" : a.bias === "short" ? "  ▼" : "")),
        el("div", { class: "sub" }, "RSI " + TRF.num(a.rsi, 0) + " · ADX " + TRF.num(a.adx, 0) + " · " + fmtPx(a.close))), right));
  });
  moreBtn("sig-more", "sig", rows.length, 10, renderSignals);
  const lg = clear($("siglog")), log = r.data.log;
  if (!log.length) lg.append(empty("Kayıt yok."));
  cut("log", log, 15).forEach((x) => lg.append(el("div", { class: "row" },
    el("div", { class: "grow" }, el("div", { class: "sym" }, (x.symbol === "-" ? "Bot" : base(x.symbol)) + (x.side ? " " + x.side.toUpperCase() : "")), el("div", { class: "sub wrap" }, x.text)),
    el("div", { class: "num small muted" }, fmtTime(x.ts)))));
  moreBtn("log-more", "log", log.length, 15, renderSignals);
}

/* ------------------------------------------------------------ golge testler: yalniz ilerleme (on kayit: getiri gosterilmez) */
const SH_STATE = { suruyor: ["", "sürüyor"], bekliyor: ["", "ilk kayıt bekleniyor"], durdu: ["mid", "durdu"], hazir: ["demo", "karar için hazır"], arsiv: ["demo", "süre doldu"] };
function progBar(label, v, need) {
  const i = el("i", { class: "p" });
  i.style.width = Math.min(100, v / need * 100) + "%";
  return el("div", null, el("div", { class: "prog-l" }, el("span", null, label), el("span", null, TRF.num(Math.min(v, need), 0) + "/" + TRF.num(need, 0))), el("div", { class: "bar" }, i));
}
async function loadShadows() {
  try {
    const r = await api("shadows"), box = clear($("shadows"));
    loaded("shadows");
    meta($("sh-meta"), r, "gerçek işlemlere dokunmaz");
    r.data.forEach((x) => {
      const st = SH_STATE[x.state];
      box.append(el("div", { class: "row" }, el("div", { class: "grow" },
        el("div", { class: "wtop" }, el("span", { class: "sym" }, x.name), el("span", { class: "muted small" }, x.id), el("span", { class: "grow" }), el("span", { class: "pill " + st[0] }, st[1])),
        el("div", { class: "sub wrap" }, x.question), progBar("Gün", x.days, x.need_days),
        x.need_n ? progBar(x.unit === "işlem" ? "İşlem" : "Ek alım", x.n, x.need_n) : el("div", { class: "sub wrap" }, "İşlem sayısı, süre dolunca arşivden sayılır."))));
    });
  } catch (e) { failed(["shadows"], e); }
}

/* ------------------------------------------------------------ bulgu karnesi */
const SC_NAMES = { "Tümü (+)": "Tümü", "yükseliş yönlü": "▲ Yükseliş yönlü", "düşüş yönlü": "▼ Düşüş yönlü" };  // anahtar: noEmoji(sunucu adi)
async function loadScorecard() {
  try {
    const r = await api("scorecard");
    meta($("sc-meta"), r);
    loaded("scorecard");
    const d = r.data, box = clear($("scorecard"));
    if (!d.total) { box.append(empty("Henüz kayıtlı bulgu yok. İlk ölçümler kayıttan 4 saat sonra gelir.")); return; }
    box.append(el("div", { class: "sub" }, d.total + " bulgu · ilk kayıt " + fmtTime(d.since) + " · işlem maliyeti ≈ %" + TRF.num(d.cost_pct, 2)));
    Object.entries(d.horizons).forEach(([h, hz]) => {
      box.append(el("div", { class: "sym mt8" }, h.replace("s", " saat") + " sonra", el("span", { class: "small muted" }, "  bekleyen " + hz.pending + " · kaçırılan " + hz.missed)));
      let any = false;
      Object.entries(hz.groups).forEach(([name, g]) => {
        if (!g.n) return;
        any = true;
        const btc = g.btc_avg_pct === null || g.btc_avg_pct === undefined ? "" : " · BTC aynı yön " + fmtPct(g.btc_avg_pct, 2);
        box.append(el("div", { class: "row" },
          el("div", { class: "grow" }, el("div", { class: "sym small" }, SC_NAMES[noEmoji(name)] || noEmoji(name), g.enough ? "" : el("span", { class: "small muted" }, "  az örnek")),
            el("div", { class: "sub wrap" }, "n=" + g.n + " · doğru yön %" + TRF.num(g.hit_pct, 0) + " · maliyeti aşan %" + TRF.num(g.beat_cost_pct, 0) + btc)),
          el("div", { class: "num small " + cls(g.net_avg_pct) }, "net " + fmtPct(g.net_avg_pct, 2))));
      });
      if (hz.mixed.n) box.append(el("div", { class: "sub" }, "karışık: n=" + hz.mixed.n + " · ort. mutlak hareket %" + TRF.num(hz.mixed.avg_abs_pct, 2)));
      if (!any) box.append(empty("Henüz ölçülmüş bulgu yok."));
    });
  } catch (e) { failed(["scorecard"], e); }
}

const EX_NAMES = { "Sizin şema (gerçek paper)": "Sizin şemanız (gerçek simülasyon)", "Supertrend (gölge)": "Supertrend (gölge)",
  "Botun gerçek Supertrend modu (gölge, stop <= max)": "Botun gerçek Supertrend modu (gölge, stop ≤ %6)" };
const R5_VERDICT = { dustu: "aday düştü (fark ≤ 0)", aday_insana: "fark > 0: karar sizin (ayar değişmez)", yetersiz: "180 günde yeterli işlem yok" };
async function loadExperiment() {
  const box = $("experiment");
  try {
    const r = await api("experiment");
    clear(box); loaded("experiment");
    meta($("ex-meta"), r);
    const d = r.data;
    if (d.live) { box.append(empty("Canlı modda kapalı.")); return; }
    if (!d.active) { box.append(empty("Deney başlamadı: simülasyonda ve sabit hedef/stop şemasında bot açılınca başlar.")); return; }
    box.append(el("div", { class: "sub" }, "Başlangıç " + fmtTime(d.since)));
    d.rows.forEach((x) => {
      const name = EX_NAMES[x.name] || x.name;
      const sub = x.n
        ? "n=" + x.n + " · kazanma %" + TRF.num(x.win_pct, 0) + " · KF " + (x.pf === null ? "—" : TRF.num(x.pf, 2)) +
          " · en büyük düşüş " + TRF.num(x.max_dd, 2) + " $ · en uzun kayıp serisi " + x.max_loss_streak + " · açık " + x.open
        : "Kapanan işlem yok · açık " + x.open;
      box.append(el("div", { class: "row" },
        el("div", { class: "grow" }, el("div", { class: "sym small" }, name, x.n && !x.enough ? el("span", { class: "small muted" }, "  az örnek") : ""),
          el("div", { class: "sub wrap" }, sub)),
        el("div", { class: "num small " + cls(x.net) }, x.n ? fmtUsd(x.net) : "—")));
    });
    if (d.r5) {
      const v = d.r5.decision ? R5_VERDICT[d.r5.decision] || d.r5.decision : "karar için bekleniyor";
      box.append(el("div", { class: "sub wrap" }, "R5 testi (gerçek ST modu − sizin şema, " + fmtTime(d.r5.since) + "'den beri): fark " +
        fmtUsd(d.r5.diff) + " · gölge kapanan " + d.r5.shadow.n + "/" + d.r5.min_n + " · " + Math.floor(d.r5.days) + "/" +
        d.r5.min_days + " gün · " + v));
    }
  } catch (e) { failed(["experiment"], e); }
}

/* ------------------------------------------------------------ portfoy */
/* Islemler: dort bolme; yalniz acik olan yuklenir. */
const SECS = [["open", "Açık"], ["history", "Geçmiş"], ["perf", "Performans"], ["demo", "Demo"]];
const SEC_LOAD = { open: loadOpen, history: () => loadTrades(false), perf: () => { loadPerf(); loadPortfolio(); loadRisk(); }, demo: loadDemo };
state.sec = "open";
function segBtns(node, items, cur, pick) {
  clear(node);
  items.forEach(([k, l]) => node.append(el("button", { class: k === cur ? "on" : "", "aria-pressed": String(k === cur), onclick: () => pick(k) }, l)));
}
function showSec(sec) {
  if (state.mode === "live" && sec === "demo") sec = "open";   // canlida demo hesap yok
  state.sec = sec;
  segBtns($("pf-secs"), SECS.filter(([k]) => k !== "demo" || state.mode !== "live"), sec, (k) => { showSec(k); window.scrollTo(0, 0); });
  document.querySelectorAll("#tab-portfolio [data-sec]").forEach((n) => n.classList.toggle("hidden", n.dataset.sec !== sec));
  SEC_LOAD[sec]();
}
const rTxt = (v) => (v === null || v === undefined ? "" : TRF.num(v, 1, true) + "R");
const netR = (t) => (t.upnl_net === null || t.upnl_net === undefined ? "—" : posNet(t) + (rTxt(t.r_net) ? " · " + rTxt(t.r_net) : ""));
/* Stop / giris / fiyat cubugu. Yalniz konum cizer; sayilar bot/views.py'den gelir. */
function drawTrack(n, mark) {
  const d = n.dataset.side === "long" ? 1 : -1, stop = d * n.dataset.sl, entry = d * n.dataset.entry, px = d * mark;
  const lo = Math.min(stop, entry, px), span = Math.max(stop, entry, px) - lo || 1, at = (v) => ((v - lo) / span) * 100;
  const [fill, st, en, dot] = n.children;
  fill.style.left = Math.min(at(entry), at(px)) + "%"; fill.style.width = Math.abs(at(px) - at(entry)) + "%";
  fill.className = "f " + (px >= entry ? "gain" : "loss");
  st.style.left = at(stop) + "%"; en.style.left = at(entry) + "%"; dot.style.left = at(px) + "%";
}
function track(t) {
  const n = el("div", { class: "track", "data-pos-track": t.id, "data-side": t.side, "data-sl": t.sl, "data-entry": t.entry, "aria-hidden": "true" },
    el("i", { class: "f" }), el("i", { class: "s" }), el("i", { class: "e" }), el("i", { class: "p" }));
  if (t.mark && t.sl) drawTrack(n, t.mark); else n.classList.add("off");
  return n;
}
const POS_SORT = [["stop", "Stopa yakın"], ["pnl", "K/Z"], ["new", "En yeni"]];
const posSt = { sort: "stop", rows: [] };
const NONE = (v, d) => (v === null || v === undefined ? d : v);
const POS_CMP = { stop: (a, b) => NONE(a.stop_dist_pct, 1e9) - NONE(b.stop_dist_pct, 1e9), pnl: (a, b) => NONE(b.upnl_net, -1e18) - NONE(a.upnl_net, -1e18),
  new: (a, b) => b.opened_at - a.opened_at || b.id - a.id };
function renderPositions() {
  const box = clear($("positions")), rows = posSt.rows;
  segBtns($("pos-sort"), POS_SORT, posSt.sort, (k) => { posSt.sort = k; renderPositions(); });
  $("pos-sort").classList.toggle("hidden", rows.length < 2);
  if (!rows.length) box.append(empty("Açık pozisyon yok. Yeni işlem neden yok? Ana Sayfa'da yazar."));
  rows.map((t) => ({ ...t, ...livePos(t) })).sort(POS_CMP[posSt.sort]).forEach((t) => box.append(el("div", { class: "row click trow", role: "button", tabindex: "0", onclick: () => openTrade(t.id) },
    el("div", { class: "grow" }, el("div", { class: "sym" }, base(t.symbol) + " ", el("span", { class: "pill " + t.side }, t.side.toUpperCase() + " " + t.leverage + "x")), track(t)),
    el("div", { class: "num" }, el("div", { class: cls(t.upnl_net), "data-pos-net": t.id }, netR(t)),
      el("div", { class: "small muted" }, el("span", { "data-pos-stop": t.id }, stopTxt(t.stop_dist_pct)), " · " + TRF.dur(Date.now() - t.opened_at))))));
}
function loadOpen() {
  homeBlock("pos-sum", () => api("portfolio"), (r) => {
    const o = r.data.open_summary, box = clear($("pos-sum"));
    $("pos-n").textContent = String(o.n);
    if (!o.n) return;
    [["Hepsi şimdi kapansa ≈", o.net, "open_net"], ["Hepsi stopta kapansa ≈", o.all_stop, ""]].forEach(([l, v, k]) => box.append(el("div", { class: "stat" },
      el("div", { class: "l" }, l), el("div", { class: "v " + cls(v), "data-live": k }, v === null ? "fiyat bekleniyor" : fmtUsd(v)))));
  });
  homeBlock("positions", () => api("positions"), (r) => {
    meta($("pos-meta"), r);
    posSt.rows = r.data;
    renderPositions();
    const pa = clear($("pos-actions")), n = r.data.length;
    if (n > 1) {
      const all = el("button", { class: "btn no" }, "Tümünü kapat (" + n + ")");
      all.addEventListener("click", async () => {
        if (await confirmSheet({ title: "Tüm pozisyonlar kapatılsın mı?", danger: true, okText: "Tümünü kapat", requireText: "KAPAT",
          body: [n + " pozisyon piyasa fiyatından kapatılır."] })) act("close_all", {}, all);
      });
      pa.append(all);
    }
  });
}
/* Gecmis: suzgec ve gun toplami sunucuda (views.closed_page); burada yalniz cizilir. */
const HS_RESULT = [["", "Tümü"], ["win", "Kazanan"], ["loss", "Kaybeden"]];
const hs = { result: "", coin: "", days: "0", shown: 0, total: 0, day: null, seq: 0 };
function histRow(t) {
  return el("div", { class: "row click", role: "button", tabindex: "0", onclick: () => openTrade(t.id) },
    el("div", { class: "grow" }, el("div", { class: "sym" }, base(t.symbol) + " ", el("span", { class: "pill " + t.side }, t.side.toUpperCase())),
      el("div", { class: "sub" }, t.reason + " · " + fmtTime(t.closed_at))),
    el("div", { class: "num" }, el("div", { class: cls(t.pnl) }, fmtUsd(t.pnl)), el("div", { class: "small muted" }, rTxt(t.r))));
}
async function loadTrades(user, more) {
  segBtns($("hs-result"), HS_RESULT, hs.result, (k) => { hs.result = k; loadTrades(true); });
  if (!user && !more && hs.shown > 50) return;    // kullanici sayfa acmisken arka plan yenilemesi listeyi kisaltmaz
  const seq = ++hs.seq, box = $("history");
  try {
    const r = await api("trades", { result: hs.result, coin: hs.coin, days: hs.days, offset: more ? hs.shown : 0 }), d = r.data;
    if (seq !== hs.seq) return;                    // eski suzgecin gec gelen cevabi
    if (more && d.total !== hs.total) return loadTrades(true);   // arada islem kapandi: satirlar kaydi, bastan alinir
    hs.total = d.total;
    if (!more) { clear(box); hs.shown = 0; hs.day = null; }
    meta($("tr-meta"), r, d.total + " işlem · net " + fmtUsd(d.net));
    d.rows.forEach((t) => {
      if (t.day !== hs.day) {
        hs.day = t.day;
        const x = d.days[t.day], ago = (d.today - t.day) / 86400000;
        box.append(el("div", { class: "day" }, el("b", null, ago === 0 ? "Bugün" : ago === 1 ? "Dün" : TRF.utc(t.day).slice(0, 5)),
          el("span", { class: "muted" }, x.n + " işlem"), el("span", { class: cls(x.net) }, fmtUsd(x.net))));
      }
      box.append(histRow(t));
    });
    hs.shown += d.rows.length;
    if (!d.total) box.append(empty(hs.result || hs.coin || hs.days !== "0" ? "Bu süzgece uyan işlem yok." : "Kapanmış işlem yok."));
    const m = clear($("hs-more"));
    if (hs.shown < d.total) m.append(el("button", { class: "btn wide", onclick: () => loadTrades(true, true) }, "Daha fazla (" + hs.shown + "/" + d.total + ")"));
  } catch (e) {
    if (seq !== hs.seq) return;
    if (!hs.shown || user) { if (!more) { clear(box); hs.shown = 0; } box.append(empty("Alınamadı: " + e.message)); }
  }
}
async function loadPerf() {
  try {
    const h = await api("history");
    meta($("hist-meta"), h);
    const s = h.data.stats, d = h.data.drift, g = clear($("stats"));
    [["Net", fmtUsd(s.net), cls(s.net)], ["Kâr faktörü", s.profit_factor === null ? (s.trades ? "— (kayıp yok)" : "—") : TRF.num(s.profit_factor, 2), ""],
     ["Maks. düşüş", s.max_dd ? "-" + TRF.num(s.max_dd, 2) + " $" : "—", s.max_dd ? "down" : ""],
     ["Ortalama R", s.avg_r === null ? "—" : TRF.num(s.avg_r, 2, true) + "R", cls(s.avg_r)],
     ["İşlem / isabet", s.trades + (s.win_rate === null ? "" : " · %" + TRF.num(s.win_rate, 0)), ""],
     ["Ort. kazanç / kayıp", (s.avg_win ? TRF.num(s.avg_win, 2) : "—") + " / " + (s.avg_loss ? TRF.num(s.avg_loss, 2) : "—"), ""]]
      .forEach(([l, v, c]) => g.append(el("div", { class: "stat" }, el("div", { class: "l" }, l), el("div", { class: "v " + c }, v))));
    clear($("proof")).append(el("div", { class: "hint" }, "Kârı kanıtlamak için ≈ " + TRF.num(d.proof_n, 0) + " işlem gerekir; şu an " + d.n + ". Bu sayıya kadar sonuç şans olabilir."),
      el("div", { class: "kv" }, el("div", { class: "k" }, "Sapma bekçisi"), el("div", { class: "v " + (d.status === "alt" || d.status === "referans_farkli" ? "warn" : "") },
        d.text + (d.window ? " (son " + d.window + " işlem)" : d.next_n ? " (" + d.n + "/" + d.next_n + ")" : ""))));
    drawCurve(h.data.curve);
    loaded("stats");
  } catch (e) { failed(["stats"], e); }
}
async function loadPortfolio() {
  try {
    const r = await api("portfolio");
    meta($("pf-meta"), r);
    const d = r.data;
    const g = clear($("pf"));
    const stale = d.equity_ts && Date.now() - d.equity_ts > 120000;  // F6: eski bakiye canli gibi gosterilmez
    [["Bakiye" + (stale ? " · BAYAT (" + fmtTime(d.equity_ts) + ")" : ""), d.equity === null ? "—" : TRF.num(d.equity, 2) + " $", stale ? "warn" : ""],
     ["Kullanılabilir" + (d.available_is_estimate ? " (≈)" : ""), d.available === null ? "—" : TRF.num(d.available, 2) + " $", ""],
     ["Kullanılan marjin", TRF.num(d.used_margin, 2) + " $", ""],
     ["Gerçekleşen K/Z", fmtUsd(d.realized), cls(d.realized)], ["Açık işlemler K/Z", fmtUsd(d.unrealized), cls(d.unrealized)],
     ["Açık pozisyon", String(d.open_positions), ""],
     ["Bugün", fmtUsd(d.day), cls(d.day)], ["7 gün", fmtUsd(d.week), cls(d.week)], ["30 gün", fmtUsd(d.month), cls(d.month)]]
      .forEach(([l, v, c]) => g.append(el("div", { class: "stat" }, el("div", { class: "l" }, l),
        el("div", { class: "v small " + c, "data-live": l === "Açık işlemler K/Z" ? "unrealized" : "" }, v))));
    loaded("pf");
  } catch (e) { failed(["pf"], e); }
}

/* ------------------------------------------------------------ islem ayrintisi (Faz 3) */
const closing = new Map();        // islem no -> kapatma isteginin saati; "kapandi" YALNIZ kayittan okununca yazilir
const CLOSE_WAIT = 90000;
function openTrade(id) {
  const prev = DETAIL.has(state.tab) ? state.prevTab : state.tab;
  history.pushState({ nav: 1, trade: id, prev }, "", "#trade");
  selectTrade(id, prev);
  showTab("trade");
}
function selectTrade(id, prev) {
  state.trade = id;
  if (prev) state.prevTab = prev;
  homeAt["tr-head"] = 0;
  state.trData = null;
  clear($("tr-head")).append(el("span", { class: "skel" }));
  ["tr-info", "tr-time", "tr-act", "tr-chart-meta"].forEach((k) => clear($(k)));
  $("tr-info").classList.add("hidden");
}
function loadTrade() {
  const id = state.trade;
  return homeBlock("tr-head", () => api("trade", { id }), (r) => {
    if (id !== state.trade) return;
    const first = !state.trData || state.trData.status !== r.data.status || (r.data.events || []).length !== state.trData.events.length;
    state.trData = r.data;
    renderTrade(r);
    if (r.data.found && (first || Date.now() - (state.trChartAt || 0) > 55000)) loadTradeChart(id);
  });
}
const kvRows = (rows) => el("div", { class: "kv" }, rows.filter(Boolean).map(([k, v, c, at]) => [el("div", { class: "k" }, k), el("div", { class: "v " + (c || ""), ...(at || {}) }, v)]).flat());
function renderTrade(r) {
  const d = r.data, id = state.trade, head = clear($("tr-head")), info = clear($("tr-info"));
  if (!d.found) { $("title").textContent = "İşlem"; head.append(empty("Bu işlem kayıtlarda yok.")); return; }
  const p = d.pos ? { ...d.pos, ...livePos(d.pos) } : null, c = d.closed;
  $("title").textContent = base(d.symbol);
  if (c) closing.delete(id);
  head.append(el("div", { class: "card-h" }, el("h2", null, base(d.symbol), el("span", { class: "pill " + d.side }, d.side.toUpperCase() + " " + d.leverage + "x"),
    el("span", { class: "pill" }, c ? "kapandı" : "açık")), el("button", { class: "more", onclick: () => openChart(d.symbol) }, "coin ›")));
  head.append(el("div", { class: "pf-l" }, el("span", { class: "kind " + (c ? r.kind : "estimate") }, c ? KIND[r.kind] : "TAHMİN"), c ? "Net sonuç" : "Şimdi kapatırsan ≈ net"),
    el("div", { class: "pf-big " + cls(c ? c.pnl : p && p.upnl_net), ...(c ? {} : { "data-pos-netbig": id }) }, fmtUsd(c ? c.pnl : p && p.upnl_net)),
    el("div", { class: "small muted" }, c ? (rTxt(c.r) ? rTxt(c.r) + " · " : "") + c.reason + " · " + TRF.dur(c.closed_at - c.opened_at) + " sürdü"
      : el("span", null, el("span", { "data-pos-r": id }, rTxt(p && p.r_net)), " · ", el("span", { "data-pos-stop": id }, stopTxt(p && p.stop_dist_pct)), " · " + TRF.dur(Date.now() - d.opened_at) + " önce açıldı")));
  if (p) head.append(track(p));
  info.classList.remove("hidden");
  info.append(kvRows([["Giriş", fmtPx(d.entry)],
    c ? ["Çıkış", fmtPx(c.exit)] : ["Şimdi", fmtPx(p && p.mark), "", { "data-pos-mark": id }],
    ["Stop", fmtPx(d.sl) + (d.sl !== d.initial_sl ? " (ilk " + fmtPx(d.initial_sl) + ")" : "")],
    d.tp ? ["Hedef", fmtPx(d.tp)] : null,
    p ? ["Stop çalışırsa ≈ net", fmtUsd(p.stop_net) + (rTxt(p.stop_r) ? " · " + rTxt(p.stop_r) : ""), cls(p.stop_net)] : null,
    p ? ["Fiyat farkı (komisyonsuz)", posPnl(p), cls(p.upnl), { "data-pos-upnl": id }] : ["Komisyon", TRF.money(c.fees) + " $"],
    d.liq ? ["Likidasyon ≈", el("span", null, fmtPx(d.liq), p ? el("span", { "data-pos-liq": id }, liqTxt(p.liq_dist_pct)) : "")] : null,
    ["Büyüklük / marjin", TRF.num(d.notional, 0) + " $ / " + TRF.num(d.notional / d.leverage, 0) + " $"],
    ["Göze alınan zarar (1R)", TRF.money(d.risk) + " $"]]));
  if (!c) info.append(el("p", { class: "hint" }, "Çıkış kuralı: " + d.rule));
  renderTimeline(d);
  renderCloseBtn(d, p);
}
const liqTxt = (v) => (v === null || v === undefined ? "" : " · %" + TRF.num(v, 1) + " uzakta");
const EVENT = {
  signal: (e) => ["Sinyal", e.price ? "mum kapanışı " + fmtPx(e.price) : "mum kapandı"],
  entry: (e) => ["Giriş", fmtPx(e.price) + (e.delay_ms !== null && e.delay_ms !== undefined ? " · sinyalden " + TRF.dur(e.delay_ms) + " sonra" : "")],
  stop: (e) => ["Stop taşındı", fmtPx(e.from) + " → " + fmtPx(e.price)],
  target: (e) => ["Hedef değişti", fmtPx(e.from) + " → " + fmtPx(e.price)],
  exit: (e, d) => ["Çıkış", fmtPx(e.price) + " · " + d.closed.reason],
};
function renderTimeline(d) {
  const box = clear($("tr-time")), stops = d.events.filter((e) => e.kind === "stop"), hide = new Set(state.trAll ? [] : stops.slice(0, -3));
  let folded = false;
  d.events.forEach((e) => {
    if (hide.has(e)) {
      if (!folded) box.append(el("button", { class: "more", onclick: () => { state.trAll = true; renderTimeline(d); } }, stops.length - 3 + " stop taşıması daha ›"));
      folded = true;
      return;
    }
    const [t, x] = EVENT[e.kind](e, d);
    box.append(el("div", { class: "ev-row " + e.kind }, el("span", { class: "muted" }, fmtTime(e.ts)), el("div", null, el("b", null, t), el("div", { class: "small muted" }, x))));
  });
  if (d.stops_missing) box.append(el("div", { class: "hint" }, "Stop, kayıt tutulmaya başlamadan önce de taşınmış; o taşımaların saati bilinmiyor."));
}
function renderCloseBtn(d, p) {
  const box = clear($("tr-act")), id = state.trade;
  if (d.status !== "open") return;
  const at = closing.get(id), wait = at && Date.now() - at < CLOSE_WAIT;
  if (at && !wait) box.append(el("div", { class: "warnbox" }, "Kapatma isteği gönderildi ama onay gelmedi. Kayıtta işlem hâlâ açık."));
  const b = el("button", { class: "btn danger wide" }, wait ? "Kapatılıyor…" : "İşlemi kapat");
  b.disabled = !!wait;
  b.addEventListener("click", async () => {
    const l = p ? livePos(p) : null;
    const yes = await confirmSheet({ title: base(d.symbol) + " " + d.side.toUpperCase() + " kapatılsın mı?", danger: true, okText: "Piyasadan kapat",
      body: ["Giriş " + fmtPx(d.entry) + " · şimdi " + fmtPx(l && l.mark), "Kapatınca ≈ net " + fmtUsd(l && l.upnl_net) + " (komisyon + kayma dahil, tahmin)"] });
    if (!yes) return;
    closing.set(id, Date.now());
    renderCloseBtn(d, p);
    const res = await act("close", { trade_id: String(id) });
    if (!res || res.ok === false) closing.delete(id);      // reddedildi: dugme geri gelir, neden bildirimde
    if (state.trade === id && state.tab === "trade") loadTrade();
  });
  box.append(b);
  if (wait) setTimeout(() => { if (state.tab === "trade" && state.trade === id) loadTrade(); }, 3000);
}
const TF_2H = 7200000;
async function loadTradeChart(id) {
  const d = state.trData, note = $("tr-chart-meta");
  state.trChartAt = Date.now();
  try {
    const bars = Math.ceil((Date.now() - d.opened_at) / TF_2H) + 60;
    const r = await api("candles", { symbol: d.symbol, tf: "2h", limit: Math.max(120, Math.min(1000, bars)) });
    if (id !== state.trade || state.tab !== "trade") return;
    const cs = r.data.candles, C = state.trChart || (state.trChart = makeChart($("tr-chart")));
    const lv = [d.entry, d.sl, d.initial_sl, d.closed && d.closed.exit].filter(Boolean);
    C.s.candle.applyOptions({ autoscaleInfoProvider: (orig) => {     // giris ve stop cizgisi hep gorunur; likidasyon uzaktaysa kaydirinca
      const a = orig();
      if (a && a.priceRange) { a.priceRange.minValue = Math.min(a.priceRange.minValue, ...lv); a.priceRange.maxValue = Math.max(a.priceRange.maxValue, ...lv); }
      return a;
    } });
    priceStep(C, cs);
    C.s.candle.setData(cs.map((c) => ({ time: c.t / 1000, open: c.o, high: c.h, low: c.l, close: c.c })));
    C.s.stUp.setData(lineData(cs, r.data.ind.st_line, (i) => r.data.ind.st_dir[i] === 1));
    C.s.stDn.setData(lineData(cs, r.data.ind.st_line, (i) => r.data.ind.st_dir[i] === -1));
    C.last = cs.length ? cs[cs.length - 1] : null;
    C.priceLines.forEach((x) => C.s.candle.removePriceLine(x)); C.priceLines = [];
    addLines(C, [[d.entry, cssVar("--accent-text"), "Giriş"], [d.sl, cssVar("--down"), "Stop"], d.initial_sl !== d.sl ? [d.initial_sl, cssVar("--muted"), "İlk stop"] : null,
      d.tp ? [d.tp, cssVar("--up"), "Hedef"] : null, d.liq ? [d.liq, cssVar("--warn"), "Likidasyon"] : null]);
    const first = cs.length ? cs[0].t : Infinity, snap = (t) => Math.floor(t / TF_2H) * TF_2H / 1000, mk = [];
    if (d.opened_at >= first) mk.push({ time: snap(d.opened_at), position: d.side === "long" ? "belowBar" : "aboveBar", color: cssVar("--accent-text"), shape: d.side === "long" ? "arrowUp" : "arrowDown", text: "Giriş" });
    if (d.closed && d.closed.closed_at >= first) mk.push({ time: snap(d.closed.closed_at), position: d.side === "long" ? "aboveBar" : "belowBar", color: cssVar("--warn"), shape: "circle", text: "Çıkış" });
    if (C.markers) C.markers.setMarkers(mk); else C.markers = window.LightweightCharts.createSeriesMarkers(C.s.candle, mk);
    if (C.shown !== id && cs.length) {      // ilk acilista girisin biraz oncesinden bugune; sonra kullanicinin yakinlastirmasi korunur
      const at = cs.findIndex((c) => c.t + TF_2H > d.opened_at);
      C.chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, (at < 0 ? cs.length : at) - 30), to: cs.length + 4 });
      C.shown = id;
    }
    meta(note, r, "2 saatlik mumlar" + (d.opened_at < first ? " · giriş bu grafikten daha eski" : ""));
  } catch (e) { if (id === state.trade) clear(note).append("Grafik alınamadı: " + e.message); }
}
function drawCurve(curve) {
  const LW = window.LightweightCharts;
  if (!state.curve) {
    const ch = LW.createChart($("curve"), chartTheme());
    state.curve = ch.addSeries(LW.BaselineSeries, { baseValue: { type: "price", price: 0 }, lineWidth: 2 });
  }
  const byTime = new Map(); // ayni saniyede kapanan islemlerde SON birikimli deger gecerli
  curve.forEach((p) => byTime.set(Math.floor(p.t / 1000), p.v));
  state.curve.setData([...byTime].map(([time, value]) => ({ time, value })));
}

/* ------------------------------------------------------------ risk */
function bar(frac) {
  const f = Math.max(0, Math.min(1, frac || 0));
  return el("div", { class: "bar" }, el("i", { class: f > 0.8 ? "d" : f > 0.5 ? "w" : "" }));
}
async function loadRisk() {
  try {
    const r = await api("risk"), d = r.data, box = clear($("risk"));
    meta($("risk-meta"), r);
    const rows = [
      ["Bakiye", (d.equity === null || d.equity === undefined ? "—" : TRF.num(d.equity, 2) + " USDT") + " · alt sınır " + TRF.g(d.min_equity) + " USDT",
        d.equity ? Math.max(0, (d.min_equity * 1.5 - d.equity) / (d.min_equity * 0.5)) : 0],
      ["Bugünkü K/Z", fmtUsd(d.day_pnl) + " · zarar limiti -" + TRF.g(d.max_daily_loss) + " $", d.day_pnl < 0 ? -d.day_pnl / d.max_daily_loss : 0],
      ["Üst üste kayıp", d.loss_streak + " / " + d.max_streak, d.loss_streak / d.max_streak],
      ["Açık pozisyon", d.open_positions + " / " + d.max_positions + " · açılışta göze alınan toplam zarar " + TRF.num(d.open_risk, 2) + " $", d.open_positions / d.max_positions],
    ];
    rows.forEach(([k, v, f]) => {
      const b = bar(f);
      b.firstChild.style.width = Math.round(Math.max(0, Math.min(1, f)) * 100) + "%";
      box.append(el("div", { class: "kv" }, el("div", { class: "k" }, k), el("div", { class: "v" }, v)), b);
    });
    box.append(el("div", { class: "kv" },
      el("div", { class: "k" }, "İşlem başı zarar"), el("div", { class: "v" }, TRF.g(d.per_trade) + " $ · " + d.leverage + "x izole"),
      el("div", { class: "k" }, "Durum"), el("div", { class: "v " + (d.paused ? "warn" : "up") }, d.paused ? "Duraklatıldı" : "▶ Aktif"),
      el("div", { class: "k" }, "Kilitli coinler"), el("div", { class: "v" }, d.blocked_symbols.length ? d.blocked_symbols.join(", ") : "yok")));
    loaded("risk");
  } catch (e) { failed(["risk"], e); }
}

/* ------------------------------------------------------------ sistem */
function renderSystem(s) {
  const d = s.data;
  meta($("sys-meta"), s);
  const box = clear($("system"));
  const kv = [
    ["Mod", d.mode === "live" ? "CANLI" : "Simülasyon"], ["Borsa", d.exchange + (d.testnet ? " (demo)" : "")],
    ["Strateji", d.strategy + " · " + d.timeframe], ["Risk şeması", d.scheme + (d.fixed ? " · ayar değişince açık pozisyonların hedefi de güncellenir" : "")],
    ["Oto işlem", d.auto_trade ? "AÇIK" : "kapalı (onaylı)"], ["Duraklatma", d.paused ? "EVET" : "hayır"],
    ["Borsa uzlaştırma", d.reconciled === null ? "—" : d.reconciled ? "tamam" : "bekliyor"],
    ["Son analiz", fmtTime(d.last_cycle_ms) + (d.cycle_seconds ? " (" + TRF.num(d.cycle_seconds, 0) + " sn)" : "")],
    ["Sonraki analiz", fmtTime(d.next_cycle_ms)], ["İzlenen coin", d.symbols.length + " (" + (d.universe_source || "sabit liste") + ")"],
    ["Coin verisi", d.universe_error || "tamam"], ["Saat", "Türkiye (UTC+3)"], ["Panel açık", Math.round(d.dashboard_uptime_s / 60) + " dk"],
  ];
  box.append(el("div", { class: "kv" }, kv.map(([k, v]) => [el("div", { class: "k" }, k), el("div", { class: "v" }, v)])));
  renderVault(d);
  const eb = clear($("errors"));
  if (!d.errors.length) eb.append(empty("Hata yok."));
  d.errors.slice().reverse().forEach((e) => eb.append(el("div", { class: "row" },
    el("div", { class: "grow" }, el("div", { class: "sym small" }, e.where), el("div", { class: "sub" }, e.msg)), el("div", { class: "num small muted" }, fmtTime(e.ts)))));
}

/* ------------------------------------------------------------ kasa */
function renderVault(d) {
  const key = d.vault + "|" + d.mode;
  if (state.vaultKey === key) return;  // durum degismedikce yeniden cizme (yazilan parola silinmesin)
  state.vaultKey = key;
  const box = clear($("vault"));
  box.className = "vault";
  const p = (...c) => el("p", {}, ...c);
  if (d.vault === "none") {
    box.append(p("Kasa yok. ", d.mode === "live" ? "Anahtarlar .env dosyasında düz metin." : "Simülasyonda API anahtarı gerekmez."),
      p("Canlıya geçmeden önce Termux'ta: ", el("code", {}, "python main.py kasa olustur")),
      p(el("span", { class: "muted" }, "Anahtarlar AES-256-GCM ile şifrelenir; parola hiçbir yere kaydedilmez.")));
  } else if (d.vault === "present") {
    box.append(p("Kasa var (şifreli). Simülasyon modunda kullanılmıyor."),
      p(el("span", { class: "muted" }, "Canlı modda bot kilitli açılır; parolayı buradan girersiniz.")));
  } else if (d.vault === "locked") {
    const inp = el("input", { type: "password", id: "vault-pass", autocomplete: "off", autocapitalize: "off", spellcheck: "false", placeholder: "Kasa parolası", maxlength: "256" });
    const btn = el("button", { class: "btn primary" }, icon("unlock"), "Kilidi aç");
    const go = async () => {
      const v = inp.value;
      inp.value = "";  // parola sayfada tutulmaz
      if (!v) { toast("Parolayı yazın", true); return; }
      const r = await act("unlock", { passphrase: v }, btn);
      if (r && r.ok) { state.vaultKey = null; loadStatus(); }
    };
    btn.addEventListener("click", go);
    inp.addEventListener("keydown", (e) => { if (e.key === "Enter") go(); });
    box.append(el("div", { class: "warnbox" }, "Kasa KİLİTLİ: yeni işlem, stop bekçisi ve uzlaştırma çalışmıyor. Açık pozisyonların stopları borsada duruyor."),
      inp, el("div", { class: "actions" }, btn),
      p(el("span", { class: "muted" }, "Parola yalnızca bu telefondaki bota gider, kaydedilmez. Telegram'a asla yazmayın. 3 hatalı denemeden sonra bekleme süresi uygulanır.")));
  } else {
    const btn = el("button", { class: "btn" }, icon("lock"), "Kasayı kilitle");
    btn.addEventListener("click", async () => {
      if (await confirmSheet({ title: "Kasa kilitlensin mi?", danger: true, okText: "Kilitle",
        body: ["• Anahtarlar bellekten silinir", "• Yeni işlem, stop bekçisi ve uzlaştırma durur", "• Açık pozisyonların stopları borsada kalır", "• Tekrar açmak için parola gerekir"] })) {
        const r = await act("lock", {}, btn);
        if (r && r.ok) { state.vaultKey = null; loadStatus(); }
      }
    });
    box.append(p("Kasa açık — anahtarlar yalnızca bellekte, diskte şifreli."), el("div", { class: "actions" }, btn));
  }
}

/* ------------------------------------------------------------ uygulama (PWA) */
let installPrompt = null;
window.addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); installPrompt = e; renderInstall(); });
window.addEventListener("appinstalled", () => { installPrompt = null; toast("Uygulama ana ekrana kuruldu"); renderInstall(); });
function renderInstall() {
  const box = clear($("install"));
  const standalone = window.matchMedia("(display-mode: standalone)").matches;
  if (standalone) box.append(el("p", {}, "Uygulama olarak çalışıyor."));
  else if (installPrompt) {
    const b = el("button", { class: "btn primary" }, icon("phone"), "Uygulamayı ana ekrana kur");
    b.addEventListener("click", async () => { installPrompt.prompt(); await installPrompt.userChoice.catch(() => null); installPrompt = null; renderInstall(); });
    box.append(b);
  } else box.append(el("p", { class: "small" }, "Chrome menüsü ⋮ → “Uygulamayı yükle” veya “Ana ekrana ekle”. Kurulunca kendi simgesiyle, tarayıcı çubuğu olmadan açılır."));
  box.append(el("p", { class: "hint" }, "Uygulama Termux'taki bota bağlanır. Bot kapalıysa uygulama açılır ve ne yapmanız gerektiğini yazar. Bot güncellenince üstte “Yeni sürüm hazır” çıkar. Bildirimler Telegram'dan gelir."));
}
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => null);

/* ------------------------------------------------------------ sekmeler ve yonlendirme */
function loadScannerTab() { loadWatch(); loadSignals(); loadScanner(); loadShadows(); if (isOpen("sc-card")) loadScorecard(); if (isOpen("ex-card")) loadExperiment(); }
/* Katli kart: veri ilk acilista istenir, acik kaldikca sekmeyle birlikte yenilenir. */
[["mk-ov-card", loadMkFolds], ["mk-mov-card", loadMkFolds], ["mk-deriv-card", loadMkFolds], ["mk-hl-card", loadMkFolds], ["mk-whale-card", loadMkFolds],
  ["sc-card", loadScorecard], ["ex-card", loadExperiment], ["adv-card", loadDiag]].forEach(([id, load]) => $(id).addEventListener("toggle", () => { if ($(id).open) load(); }));
/* ------------------------------------------------------------ demo hesap (yalnizca simulasyon) */
const DEMO_REASON = { manual: "elle", sl: "stop", tp: "hedef", liq: "likidasyon" };
const LEVS = [1, 2, 3, 5, 10, 15, 20];
state.dt = { side: "long" };
function usd(v, d = 2) { return v === null || v === undefined ? "—" : TRF.num(Number(v), d) + " $"; }
async function loadDemo() {
  if (state.mode !== "paper") return;
  try {
    const r = await api("demo");
    const d = r.data;
    if (!d.enabled) return;
    state.demo = d;
    meta($("demo-meta"), r, d.price_ok ? "" : "bazı fiyatlar alınamadı");
    const sum = clear($("demo-sum"));
    sum.append(el("div", { class: "equity" },
      el("div", { class: "sub" }, "Varlık (bakiye + anlık K/Z)"),
      el("div", { class: "big" }, usd(d.equity)),
      el("div", { class: "sub" }, "Kullanılabilir " + usd(d.free) + " · marjinde " + usd(d.used_margin))));
    const g = el("div", { class: "grid" });
    [["Anlık K/Z", fmtUsd(d.unrealized), cls(d.unrealized)], ["Gerçekleşen K/Z", fmtUsd(d.realized), cls(d.realized)],
     ["Toplam K/Z (yatırılana göre)", fmtUsd(d.net_pnl), cls(d.net_pnl)], ["Yatırılan", usd(d.deposits), ""],
     ["İşlem / kazanan", d.stats.trades + " / " + d.stats.wins + (d.stats.win_rate === null ? "" : " (%" + TRF.num(d.stats.win_rate, 0) + ")"), ""],
     ["Likidasyon", String(d.stats.liquidations), d.stats.liquidations ? "down" : ""]]
      .forEach(([l, v, c]) => g.append(el("div", { class: "stat" }, el("div", { class: "l" }, l), el("div", { class: "v small " + c }, v))));
    sum.append(g);
    const box = clear($("demo-pos"));
    if (!d.positions.length) box.append(empty("Açık demo pozisyon yok. Yeni işlem ile bir coin seçip açın."));
    d.positions.forEach((p) => {
      const warn = p.liq_dist_pct !== null && p.liq_dist_pct < 2;
      box.append(el("div", { class: "row" },
        el("div", { class: "grow click", onclick: () => openChart(p.symbol) },
          el("div", { class: "sym" }, base(p.symbol) + " ", el("span", { class: "pill " + p.side }, p.side.toUpperCase() + " " + p.leverage + "x")),
          el("div", { class: "sub wrap" }, "giriş " + fmtPx(p.entry) + " · şimdi " + (p.price ? fmtPx(p.price) : "—") + " · marjin " + usd(p.margin, 0) + " · nominal " + usd(p.notional, 0)),
          el("div", { class: "sub wrap" + (warn ? " down" : "") }, "likidasyon ≈ " + fmtPx(p.liq) + (p.liq_dist_pct === null ? "" : " (%" + TRF.num(p.liq_dist_pct, 1) + " uzakta)") +
            (p.sl ? " · stop " + fmtPx(p.sl) : "") + (p.tp ? " · hedef " + fmtPx(p.tp) : ""))),
        el("div", { class: "right" },
          el("div", { class: "num " + cls(p.pnl) }, fmtUsd(p.pnl)),
          el("div", { class: "num small " + cls(p.roi_pct) }, fmtPct(p.roi_pct, 1)),
          el("button", { class: "btn small danger mt8", onclick: (ev) => demoClose(p, ev.currentTarget) }, "Kapat"))));
    });
    const h = clear($("demo-hist"));
    if (!d.history.length) h.append(empty("Henüz kapanmış demo işlem yok."));
    d.history.slice(0, 20).forEach((x) => h.append(el("div", { class: "row" },
      el("div", { class: "grow" }, el("div", { class: "sym" }, base(x.symbol) + " " + x.side.toUpperCase() + " " + x.leverage + "x",
        el("span", { class: "small " + (x.reason === "liq" ? "down" : "muted") }, "  " + (DEMO_REASON[x.reason] || x.reason))),
        el("div", { class: "sub" }, fmtPx(x.entry) + " → " + fmtPx(x.exit) + " · " + fmtTime(x.closed_at))),
      el("div", { class: "right" }, el("div", { class: "num " + cls(x.pnl) }, fmtUsd(x.pnl)), el("div", { class: "num small " + cls(x.roi_pct) }, fmtPct(x.roi_pct, 1))))));
    updateTicket();
    loaded("demo-pos");
  } catch (e) { failed(["demo-pos"], e); }
}
async function demoClose(p, btn) {
  const ok = await confirmSheet({ title: "Demo " + base(p.symbol) + " " + p.side.toUpperCase() + " kapatılsın mı?",
    body: ["Giriş " + fmtPx(p.entry) + " · şimdi " + (p.price ? fmtPx(p.price) : "—"), "Anlık net K/Z ≈ " + fmtUsd(p.pnl) + " (sanal para)"],
    okText: "Kapat", danger: true });
  if (ok) { await act("demo_close", { pos_id: String(p.id) }, btn); loadDemo(); }
}
async function demoDeposit() {
  const ok = await confirmSheet({ title: "Demo hesaba bakiye ekle", body: ["Sanal USDT eklenir (1 – 1.000.000). Toplam K/Z yatırılan tutara göre hesaplanmaya devam eder."],
    okText: "Ekle", requireAmount: true });
  if (ok === false || ok === null) return;
  await act("demo_deposit", { amount: String(ok) }, $("demo-deposit"));
  loadDemo();
}
function updateTicket() {
  const lev = Number($("dt-lev").value || 5), m = Number($("dt-margin").value || 0), d = state.demo;
  const fee = m * lev * (d ? d.limits.fee_rate : 0.0006);
  const liqPct = (1 / lev - (d ? d.limits.mmr : 0.005)) * 100;
  $("dt-preview").textContent = m > 0 ? "Nominal " + usd(m * lev, 0) + " · giriş komisyonu ≈ " + usd(fee) +
    " · likidasyon girişten ≈ %" + TRF.num(liqPct, 1) + " " + (state.dt.side === "long" ? "aşağıda" : "yukarıda") + " · en fazla kayıp ≈ marjin (" + usd(m, 0) + ")" : "Marjin girin.";
  $("dt-bal").textContent = d ? "Kullanılabilir " + usd(d.free) : "";
  const b = $("dt-open");
  b.textContent = (state.dt.side === "long" ? "LONG" : "SHORT") + " aç";
  b.className = "btn wide mt8 " + (state.dt.side === "long" ? "primary" : "danger");
}
function buildTicket() {
  const sel = $("dt-lev");
  LEVS.forEach((l) => sel.append(el("option", { value: l }, l + "x")));
  sel.value = "5";
  document.querySelectorAll("#dt-side button").forEach((b) => b.addEventListener("click", () => {
    state.dt.side = b.dataset.side;
    document.querySelectorAll("#dt-side button").forEach((x) => x.classList.toggle("on", x === b));
    updateTicket();
  }));
  ["dt-margin", "dt-lev"].forEach((id) => $(id).addEventListener("input", updateTicket));
  $("dt-open").addEventListener("click", demoOpen);
  $("demo-deposit").addEventListener("click", demoDeposit);
  $("demo-new").addEventListener("click", () => { openChart(state.sym || "BTC/USDT"); setTimeout(() => $("demo-ticket-card").scrollIntoView({ behavior: "smooth" }), 300); });
  updateTicket();
}
function cleanNum(v) { v = String(v || "").trim().replace(",", "."); return v === "" ? "" : v; }
async function demoOpen() {
  if (!state.sym) { toast("Önce bir coin seçin", true); return; }
  const side = state.dt.side, lev = $("dt-lev").value, margin = cleanNum($("dt-margin").value);
  const sl = cleanNum($("dt-sl").value), tp = cleanNum($("dt-tp").value);
  if (!(Number(margin) >= 1)) { toast("Marjin en az 1 USDT olmalı", true); return; }
  const ok = await confirmSheet({ title: "Demo " + side.toUpperCase() + " " + base(state.sym) + " açılsın mı?",
    body: ["Marjin " + usd(Number(margin), 2) + " × " + lev + "x = " + usd(Number(margin) * lev, 0) + " nominal (piyasa fiyatından)",
      (sl ? "Stop " + sl : "Stop yok") + " · " + (tp ? "Hedef " + tp : "Hedef yok"), "Sanal para; borsaya emir gitmez."],
    okText: side === "long" ? "LONG aç" : "SHORT aç", danger: side === "short" });
  if (!ok) return;
  const r = await act("demo_open", { symbol: base(state.sym).toUpperCase(), side, margin: String(Number(margin).toFixed(2)), leverage: lev, sl, tp }, $("dt-open"));
  if (r && r.ok) { $("dt-sl").value = ""; $("dt-tp").value = ""; loadDemo(); }
}
buildTicket();
setInterval(() => { if (!document.hidden && state.mode === "paper" && ((state.tab === "portfolio" && state.sec === "demo") || state.tab === "coin")) loadDemo(); }, 5000);

function loadPortfolioTab() { showSec(state.sec); }
{
  let wait = null;
  $("hs-coin").addEventListener("input", (e) => { hs.coin = e.target.value.trim(); clearTimeout(wait); wait = setTimeout(() => loadTrades(true), 300); });
  $("hs-days").addEventListener("change", (e) => { hs.days = e.target.value; loadTrades(true); });
}
// P6: "Telegram ile ayni mi?" — sunucu Telegram'in kod yoluyla metni uretir; panel kendi sayisini TRF ile bicimler
const PARITY_FMT = { int: (v) => (v === null || v === undefined ? "—" : String(v)), usd: TRF.usd, money: TRF.money,
  num0: (v) => TRF.num(v, 0), pf: (v) => (v === null || v === undefined ? "— (kayıp yok)" : TRF.num(v, 2)) };
async function loadDiag() {
  const box = $("diag"), errBox = $("client-errors");
  try {
    const r = await api("diag");
    meta($("diag-meta"), r);
    const d = r.data;
    clear(box); loaded("diag");
    let allSame = true;
    d.parity.forEach((x) => {
      const panelText = (PARITY_FMT[x.kind] || String)(x.panel);
      const same = x.same && panelText === x.telegram;
      allSame = allSame && same;
      box.append(el("div", { class: "row" },
        el("div", { class: "grow" }, el("div", { class: "sym small" }, x.label),
          el("div", { class: "sub" }, "Telegram " + x.telegram + " · Panel " + panelText)),
        el("div", { class: "num " + (same ? "up" : "down") }, same ? "aynı" : "farklı")));
    });
    box.prepend(el("div", { class: d.parity.length ? (allSame ? "okbox" : "warnbox") : "empty" },
      !d.parity.length ? "Veritabanı henüz yok." : allSame ? "Panel ve Telegram aynı sayıları gösteriyor."
        : "Fark var. Ekran görüntüsünü gönderin; işlem yapmayın, önce kontrol edelim."));
    if (d.note) box.append(el("div", { class: "hint" }, d.note));
    // H0 hiz olcumu: telefondaki gercek sureler
    const sp = clear($("speed"));
    const fv = Object.entries(d.feed || {});
    const wsOn = fv.some(([, x]) => x.ws && x.ws.state === "canli");
    sp.append(el("div", { class: "sub wrap" }, "Canlı akış: " + (liveOk() ? "bağlı (" + (wsOn ? "WebSocket, 1 sn" : "yoklama, 2 sn") + ")"
      : d.feed_active ? "bağlanıyor" : "kapalı (yoklama 20 sn)")));
    fv.forEach(([v, x]) => sp.append(el("div", { class: "row" },
      el("div", { class: "grow" }, el("div", { class: "sym small" }, v + " fiyat akışı"),
        el("div", { class: "sub" }, x.n + " coin · borsa gidiş-dönüş " + (x.rtt_ms === null ? "—" : x.rtt_ms + " ms") + (x.errors ? " · hata " + x.errors : "")),
        x.ws ? el("div", { class: "sub" }, "WebSocket: " + ({ canli: "canlı", bagli: "bağlandı", hata: "hata, REST yedeği", kapali: "kapalı" }[x.ws.state] || x.ws.state)
          + " · " + x.ws.msgs + " mesaj" + (x.ws.errors ? " · " + x.ws.errors + " kopma" : "")) : null),
      el("div", { class: "num small" }, TRF.age(x.ts ? x.ts * 1000 : null)))));
    (d.perf || []).filter((x) => x.name !== "diag").forEach((x) => sp.append(el("div", { class: "row" },
      el("div", { class: "grow" }, el("div", { class: "sym small" }, "/api/" + x.name), el("div", { class: "sub" }, "ort. " + TRF.num(x.avg, 0) + " ms · en kötü " + TRF.num(x.max, 0) + " ms · " + x.n + " istek")),
      el("div", { class: "num small " + (x.last > 1500 ? "down" : x.last > 500 ? "warn" : "up") }, TRF.num(x.last, 0) + " ms"))));
    clear(errBox);
    if (!d.client_errors.length) errBox.append(empty("Panel hatası yok."));
    d.client_errors.forEach((e) => errBox.append(el("div", { class: "row" },
      el("div", { class: "grow" }, el("div", { class: "sub wrap" }, e.msg), el("div", { class: "sub" }, e.src + ":" + e.line)),
      el("div", { class: "num small" }, TRF.age(e.ts)))));
  } catch (e) { failed(["diag"], e); }
}
async function loadHealthCards() {
  try {
    const r = await api("home"), h = r.data.health;
    loaded("health", "backup");
    meta($("health-meta"), r);
    clear($("health")).append(...healthNodes(r.data));
    const b = clear($("backup")), none = h.backup_key === false, old = h.backup_age_days !== null && h.backup_age_days > 3;
    b.append(el("div", { class: h.backup_error || none || old ? "warnbox" : "okbox" }, h.backup_error ? "Yedek klasörüne erişilemiyor." : none ? "Yedek kurulu değil. Telefon bozulursa kayıtlar kaybolur."
      : h.backup_age_days === null ? "Henüz yedek dosyası yok. Bot günde bir kez alır." : "Son yedek " + backupAge(h) + " alındı. Şifreli, telefonda " + h.backup_count + " dosya var."),
    el("button", { class: "btn wide", onclick: SHEETS.backup }, none ? "Nasıl kurulur?" : "Saklama ve geri dönme"));
  } catch (e) { failed(["health", "backup"], e); }
}
async function loadActive() {
  try {
    const r = await api("settings"), d = r.data, box = clear($("set-list")), n = d.conflicts.length, bad = $("set-badge");
    loaded("set-list");
    meta($("set-meta"), r, "yalnız okunur");
    bad.classList.toggle("hidden", !n);
    bad.textContent = n + " uyarı";
    d.conflicts.forEach((x) => box.append(el("div", { class: "warnbox" }, x)));
    d.rows.forEach(([k, v, why]) => box.append(el("div", { class: "row set-row" }, el("div", { class: "grow" }, el("div", { class: "set-h" }, el("span", null, k), el("b", null, v)), el("div", { class: "sub wrap" }, why)))));
    d.notes.forEach((x) => box.append(el("div", { class: "hint" }, "Bilgi: " + x)));
  } catch (e) { failed(["set-list"], e); }
}
function loadSettings() { loadStatus(); loadControl(); loadHealthCards(); loadActive(); renderInstall(); if (isOpen("adv-card")) loadDiag(); }
function loadCoin() { updateFavBtn(); loadChart(); loadDemo(); }
/* ------------------------------------------------------------ H1 canli akis (Server-Sent Events)
   Sunucu 2 sn'de bir: pozisyon fiyat/K-Z (Telegram ile ayni formul), izlenen coinler, DB imzasi.
   Akis yoksa / koparsa eski 20 sn yoklama aynen calisir; eski veri canli gibi gosterilmez (nokta + yas). */
const live = { es: null, watch: "", last: 0, tick: null, sig: null, sigAt: 0 };
const liveOk = () => Date.now() - live.last < 8000;
function watchList() {
  const w = new Set(["BTC", "ETH"]);
  if (state.sym) w.add(base(state.sym).toUpperCase());
  [...favs()].slice(0, 20).forEach((b) => w.add(String(b).toUpperCase()));
  watchSt.rows.forEach((x) => w.add(base(x.symbol).toUpperCase()));
  return [...w].filter((b) => /^[A-Z0-9]{1,20}$/.test(b)).slice(0, 40).join(",");
}
function startStream() {
  if (!window.EventSource || document.hidden) return;
  const w = watchList();
  if (live.es && live.watch === w) return;
  stopStream();
  live.watch = w;
  const es = live.es = new EventSource("/api/stream?w=" + encodeURIComponent(w));
  es.addEventListener("tick", (e) => { try { applyTick(JSON.parse(e.data)); } catch (err) { reportError("tick: " + err.message, "app.js", 0); } });
  es.onerror = () => {   // ag koparsa EventSource kendisi yeniden baglanir; sunucu reddederse (yer dolu, oturum) tarayici vazgecer
    if (es !== live.es) return;
    $("dot").classList.remove("live");
    if (es.readyState === 2) { stopStream(); clearTimeout(state.timers.es); state.timers.es = setTimeout(startStream, 15000); }
  };
}
function stopStream() { if (live.es) { live.es.close(); live.es = null; } $("dot").classList.remove("live"); }
// K/Z gosterimi (24.12.2026): brut = giris fiyatina gore; net = simdi kapatilsa (komisyon + kayma), bot/views.close_now
const roiTxt = (v) => (v === null || v === undefined ? "" : " (" + TRF.num(v, 1, true) + "%)");
const posPnl = (t) => fmtUsd(t.upnl) + roiTxt(t.roi_pct);
const posNet = (t) => (t.upnl_net === null || t.upnl_net === undefined ? "" : "net " + fmtUsd(t.upnl_net));
function livePos(t) {
  const p = live.tick && liveOk() && live.tick.positions.find((x) => x.id === t.id);
  return p && p.mark ? p : t;
}
let flashQ = [];
function setLiveText(node, txt, value) {
  if (!node || node.textContent === txt) return;
  node.textContent = txt;
  node.classList.remove("up", "down", "flash");
  const c = cls(value); if (c) node.classList.add(c);
  if (!flashQ.length) requestAnimationFrame(() => { void document.body.offsetWidth; flashQ.forEach((n) => n.classList.add("flash")); flashQ = []; });  // tek yeniden cizim
  flashQ.push(node);
}
const POS_LIVE = [["data-pos-mark", (p) => fmtPx(p.mark)], ["data-pos-upnl", posPnl, "upnl"], ["data-pos-net", netR, "upnl_net"], ["data-pos-netbig", (p) => fmtUsd(p.upnl_net), "upnl_net"],
  ["data-pos-r", (p) => rTxt(p.r_net)], ["data-pos-stop", (p) => stopTxt(p.stop_dist_pct)], ["data-pos-liq", (p) => liqTxt(p.liq_dist_pct)]];
function livePositions(list) {       // 27 pozisyonda da alan basina tek arama
  const by = new Map(list.filter((p) => p.mark !== null && p.mark !== undefined).map((p) => [String(p.id), p]));  // fiyat yoksa eski deger kalir (uydurulmaz)
  POS_LIVE.forEach(([at, txt, k]) => document.querySelectorAll("[" + at + "]").forEach((n) => { const p = by.get(n.getAttribute(at)); if (p) setLiveText(n, txt(p), k ? p[k] : 0); }));
  document.querySelectorAll("[data-pos-track]").forEach((n) => { const p = by.get(n.dataset.posTrack); if (p && Number(n.dataset.sl)) { n.classList.remove("off"); drawTrack(n, p.mark); } });
  const C = state.trChart, p = state.tab === "trade" && by.get(String(state.trade));
  if (p && C && C.last && C.shown === state.trade && Date.now() < C.last.t + TF_2H) {
    const c = C.last; c.c = p.mark; c.h = Math.max(c.h, p.mark); c.l = Math.min(c.l, p.mark);
    C.s.candle.update({ time: c.t / 1000, open: c.o, high: c.h, low: c.l, close: c.c });
  }
}
function applyTick(d) {
  live.tick = d; live.last = Date.now();
  $("dot").classList.add("live");
  $("dot").title = "canlı · " + TRF.clock(d.ts);
  livePositions(d.positions);
  if (d.unrealized !== null && d.unrealized !== undefined)
    document.querySelectorAll('[data-live="unrealized"]').forEach((n) => setLiveText(n, fmtUsd(d.unrealized), d.unrealized));
  if (d.open_net !== null && d.open_net !== undefined)
    document.querySelectorAll('[data-live="open_net"]').forEach((n) => setLiveText(n, fmtUsd(d.open_net), d.open_net));
  ["BTC", "ETH"].forEach((b) => { const r = d.prices[b]; if (r && state.tab === "home") coinTile($("home-" + b.toLowerCase()), b, r); });
  watchTick(d);
  const lc = state.lastCandle, cr = state.sym && d.prices[base(state.sym).toUpperCase()];
  if (state.tab === "coin" && lc && cr && cr.last && lc.sym === state.sym && state.chart) {
    if (Date.now() >= lc.end) {      // mum kapandi: canli fiyat ona yazilmaz, yeni mum sunucudan istenir
      if (Date.now() - (state.chartAsk || 0) > 10000) { state.chartAsk = Date.now(); loadChart(); }
    } else {
      lc.close = cr.last; lc.high = Math.max(lc.high, cr.last); lc.low = Math.min(lc.low, cr.last);
      try { state.chart.s.candle.update({ time: lc.time, open: lc.open, high: lc.high, low: lc.low, close: lc.close }); } catch (e) { /* yeni mum: sonraki yuklemede */ }
    }
  }
  // DB degisti (yeni/kapanan islem, hedef/stop, bekleyen onay): ilgili ekran hemen yenilenir (en sik 3 sn'de bir;
  // o arada gelen degisiklik unutulmaz: imza yalniz yenilenince kabul edilir)
  if (live.sig === null) live.sig = d.sig;
  else if (d.sig !== live.sig && Date.now() - live.sigAt > 3000) {
    live.sig = d.sig; live.sigAt = Date.now(); loadPendingBadge(); if (LOADERS[state.tab]) LOADERS[state.tab]();
  }
}

const LOADERS = { home: loadHome, markets: loadMarket, coin: loadCoin, scanner: loadScannerTab, portfolio: loadPortfolioTab, trade: loadTrade, settings: loadSettings };
const DETAIL = new Set(["coin", "trade"]);   // sekme ustunde acilan ayrinti sayfalari
const TITLES = { home: "ORION", markets: "Piyasa", scanner: "Araştırma", portfolio: "İşlemler", trade: "İşlem", settings: "Ayarlar" };
function showTab(tab) {  // yalniz cizer; gecmisi switchTab / openChart / popstate yonetir
  state.tab = tab;
  document.querySelectorAll(".tab").forEach((s) => s.classList.toggle("active", s.id === "tab-" + tab));
  const navTab = DETAIL.has(tab) ? state.prevTab : tab;
  document.querySelectorAll(".tabs button").forEach((b) => { const on = b.dataset.tab === navTab; b.classList.toggle("active", on); if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current"); });
  $("back").classList.toggle("hidden", !DETAIL.has(tab));
  $("title").textContent = tab === "coin" ? base(state.sym || "") : TITLES[tab];
  window.scrollTo(0, 0);
  if (tab === "trade") state.trAll = false;
  LOADERS[tab]();
  clearInterval(state.timers.tab);
  // Canli akis varken fiyat/K-Z akistan gelir; agir uclar 60 sn'de bir (ya da DB degisince hemen) yenilenir
  state.timers.tab = setInterval(() => { if (!document.hidden && !(liveOk() && (state.polls = (state.polls || 0) + 1) % 3)) LOADERS[state.tab](); },
    tab === "coin" ? 30000 : 20000);
}
/* Geri tusu sirasi: acik pencere -> ayrinti (coin / islem) -> sekme -> Ana Sayfa -> cikis. Gecmiste Ana Sayfa hep en alttadir;
   uzerinde en cok bir sekme, onun uzerinde coin sayfasi durur. */
function switchTab(tab) {
  if (!LOADERS[tab] || DETAIL.has(tab)) tab = "home";
  if (tab === "portfolio" && state.tab !== "portfolio") state.sec = "open";
  if (DETAIL.has(state.tab)) { state.navTo = tab; history.back(); return; }   // once ayrinti kaydindan cik, sonra gec
  if (tab === state.tab) { showTab(tab); return; }
  if (tab === "home") { history.back(); return; }
  history[state.tab === "home" ? "pushState" : "replaceState"]({ nav: 1, tab }, "", "#" + tab);
  showTab(tab);
}
/* Uygulama kisayollari (manifest): #why ve #health Ana Sayfa'da acilir; hicbiri islem yapmaz. */
const LINKS = { why: () => go("home", "why"), health: openHealth };
function openLink(hash) {      // acik uygulamaya kisayoldan / adresle gelindi
  const tab = LOADERS[hash] && !DETAIL.has(hash) ? hash : "home";
  if (tab === "portfolio") state.sec = "open";
  history.replaceState({ nav: 1, tab }, "", "#" + tab);
  showTab(tab);
  if (LINKS[hash]) LINKS[hash]();
}
window.addEventListener("popstate", () => {
  const link = !history.state && location.hash.slice(1);
  if (state.modalPop) { state.modalPop(); if (!link) return; }
  if (link) { openLink(link); return; }
  const h = history.state || {}, to = state.navTo;
  state.navTo = null;
  if (to && (h.coin || h.trade)) { state.navTo = to; history.back(); return; }   // islem -> coin: iki ayrinti ust uste
  if (to) { state.tab = h.tab || "home"; switchTab(to); return; }
  if (h.coin) selectCoin(h.coin, h.prev);
  if (h.trade) selectTrade(h.trade, h.prev);
  showTab(h.coin ? "coin" : h.trade ? "trade" : h.tab || "home");
});
document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => {
  switchTab(b.dataset.tab);
}));
$("back").addEventListener("click", () => history.back());
$("lockbar").addEventListener("click", () => go("settings", "vault"));
$("sym").addEventListener("change", (e) => { state.sym = e.target.value; history.replaceState({ nav: 1, coin: state.sym, prev: state.prevTab }, "", "#coin"); $("title").textContent = base(state.sym); updateFavBtn(); loadChart(); });
$("fav-toggle").addEventListener("click", () => { if (state.sym) toggleFav(base(state.sym)); });
$("mk-search").addEventListener("input", () => { shown.mk = 0; renderMarkets(); });
$("mk-sort").addEventListener("change", () => { shown.mk = 0; renderMarkets(); });
$("diag-run").addEventListener("click", () => loadDiag());
setInterval(() => { $("clock").textContent = TRF.clock(Date.now()); }, 1000);
setInterval(() => { if (!document.hidden) { loadStatus(); loadPendingBadge(); } }, 15000);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) { stopStream(); return; }   // arka planda akis kapali: panel borsaya istek atmaz
  loadStatus(); LOADERS[state.tab](); startStream(); checkVersion();
});
loadPendingBadge();
buildTfButtons();
buildInds();
let bootLink = null;
{  // acilis: yenilemede (gecmis kaydi varsa) ayni yerde kal; ilk acilista Ana Sayfa en alta konur
  const h = (history.state && history.state.nav && history.state) || {}, hash = location.hash.slice(1);
  if (h.coin) { selectCoin(h.coin, h.prev); state.tab = "coin"; }
  else if (h.trade) { selectTrade(h.trade, h.prev); state.tab = "trade"; }
  else if (LOADERS[h.tab]) state.tab = h.tab;
  else {
    history.replaceState({ nav: 1, tab: "home" }, "", "#home");
    if (LINKS[hash]) bootLink = LINKS[hash];
    if (LOADERS[hash] && hash !== "home" && !DETAIL.has(hash)) { history.pushState({ nav: 1, tab: hash }, "", "#" + hash); state.tab = hash; }
  }
}
startStream();  // akis ekranlardan once: ilk yukleme de canli fiyatla (sunucu akisi hemen baslatir)
loadStatus().then(() => { showTab(state.tab); if (bootLink) bootLink(); checkVersion(); });
setInterval(() => { if (!document.hidden) checkVersion(); }, 3600000);
