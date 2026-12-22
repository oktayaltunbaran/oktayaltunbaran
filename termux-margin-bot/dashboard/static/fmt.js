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
  function ts(ms) {  // "22.12 04:32 UTC" (bot/fmt.ts_str ile ayni)
    if (!ms) return "—";
    const d = new Date(ms), p = (n) => String(n).padStart(2, "0");
    return p(d.getUTCDate()) + "." + p(d.getUTCMonth() + 1) + " " + p(d.getUTCHours()) + ":" + p(d.getUTCMinutes()) + " UTC";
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
  return { num, px, pct, usd, money, g, ts, age };
})();
if (typeof module !== "undefined") module.exports = TRF;
