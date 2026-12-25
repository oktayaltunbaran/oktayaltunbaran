/* Turkce sayi bicimi: bot/fmt.py ile BIREBIR ayni kural (tests/test_parity.py iki tarafi karsilastirir).
   ondalik "," · binlik "." · yuvarlama yarim sifirdan uzaga (toFixed) ·
   fiyat: >= 1000 -> 2 ondalik, >= 1 -> en fazla 4 ondalik, < 1 -> 6 anlamli basamak (en fazla 12 ondalik). */
"use strict";
const TRF = (() => {
  const bad = (v) => v === null || v === undefined || typeof v !== "number" || isNaN(v);
  function fixed(v, d) {
    let t = Math.abs(v).toFixed(d);
    const neg = v < 0 && /[1-9]/.test(t);
    let [ip, fp] = t.split(".");
    ip = ip.replace(/\B(?=(\d{3})+(?!\d))/g, ".");
    return (neg ? "-" : "") + ip + (fp ? "," + fp : "");
  }
  function num(v, d = 2, sign = false) {
    if (bad(v)) return "—";
    const out = fixed(v, d);
    return sign && v > 0 && /[1-9]/.test(out) ? "+" + out : out;
  }
  const strip = (t) => (t.indexOf(",") >= 0 ? t.replace(/0+$/, "").replace(/,$/, "") : t);
  function px(v) {
    if (bad(v)) return "—";
    const a = Math.abs(v);
    if (a >= 1000) return num(v, 2);
    if (a >= 1) return strip(num(v, 4));
    if (a === 0) return "0";
    return strip(num(v, Math.min(12, 5 - Math.floor(Math.log10(a)))));
  }
  const pct = (v, d = 2, sign = true) => (bad(v) ? "—" : num(v, d, sign) + "%");
  const usd = (v) => num(v, 2, true);
  const money = (v) => num(v, 2);
  const g = (v) => (bad(v) ? "—" : strip(num(v, 4)));
  const p2 = (n) => String(n).padStart(2, "0");
  const dm = (d) => p2(d.getUTCDate()) + "." + p2(d.getUTCMonth() + 1) + " " + p2(d.getUTCHours()) + ":" + p2(d.getUTCMinutes());
  const TR_MS = 3 * 3600 * 1000;  // Turkiye UTC+3 (yaz saati yok); telefonun saat dilimine bagli degil
  const ts = (ms) => (ms ? dm(new Date(ms + TR_MS)) : "—");           // "22.12 07:32" (bot/fmt.ts_str ile ayni)
  const utc = (ms) => (ms ? dm(new Date(ms)) + " UTC" : "—");         // ayrinti (bot/fmt.utc_str)
  const clock = (ms) => (ms ? dm(new Date(ms + TR_MS)).slice(6) : "—");  // "07:32"
  function big(v) {  // buyuk tutar, birim yazili (bot/fmt.big ile ayni)
    if (bad(v)) return "—";
    const a = Math.abs(v), sg = v < 0 ? "-" : "";
    for (const [lim, name] of [[1e12, "trilyon"], [1e9, "milyar"], [1e6, "milyon"]])
      if (a >= lim) { const x = a / lim; return sg + num(x, lim === 1e12 ? 2 : x >= 100 || (lim === 1e6 && x >= 10) ? 0 : 1) + " " + name + " $"; }
    if (a >= 1e3) return sg + num(a / 1e3, 0) + " bin $";
    return (num(a, 0) === "0" ? "" : sg) + num(a, 0) + " $";
  }
  function dur(ms) {  // sure (bot/fmt.dur ile ayni): "40 sn" · "12 dk" · "9 sa 5 dk" · "3 gün 4 sa"
    if (bad(ms)) return "—";
    const s = Math.floor(Math.max(0, ms) / 1000), F = Math.floor;
    if (s < 60) return s + " sn";
    if (s < 3600) return F(s / 60) + " dk";
    if (s < 86400) return F(s / 3600) + " sa" + (s % 3600 >= 60 ? " " + F((s % 3600) / 60) + " dk" : "");
    return F(s / 86400) + " gün" + (s % 86400 >= 3600 ? " " + F((s % 86400) / 3600) + " sa" : "");
  }
  function age(ms, now) {  // veri yasi: "az önce" · "12 sn önce" · "3 dk önce" · "2 sa önce" · 1 gunden eskiyse tarih
    if (!ms) return "—";
    const s = Math.floor(((now === undefined ? Date.now() : now) - ms) / 1000);
    if (s < 5) return "az önce";
    if (s < 60) return s + " sn önce";
    if (s < 3600) return Math.floor(s / 60) + " dk önce";
    if (s < 86400) return Math.floor(s / 3600) + " sa önce";
    return ts(ms);
  }
  return { num, px, pct, usd, money, g, big, ts, utc, clock, age, dur };
})();
if (typeof module !== "undefined") module.exports = TRF;
