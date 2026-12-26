"""Panel JS'ini (fmt.js + app.js) sahte bir tarayicida calistirir: davranis testi icin. node yoksa test atlanir (telefonda normal)."""
import json
import shutil
import subprocess
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "dashboard" / "static"

BROWSER = r"""
class Node { constructor() { this.parentNode = null; } }
class Txt extends Node { constructor(t) { super(); this.data = String(t); } get textContent() { return this.data; } }
const match = (e, sel) => {
  const m = /^([a-z0-9]*)((?:[.#][\w-]+|\[[^\]]+\])*)$/i.exec(sel.trim());
  if (!m || (m[1] && e.tag !== m[1])) return false;
  return (m[2].match(/[.#][\w-]+|\[[^\]]+\]/g) || []).every((p) => {
    if (p[0] === ".") return e.classList.contains(p.slice(1));
    if (p[0] === "#") return e.id === p.slice(1);
    const a = /^\[([\w-]+)(?:="([^"]*)")?\]$/.exec(p);
    return a[1] in e.attrs && (a[2] === undefined || e.attrs[a[1]] === a[2]);
  });
};
class El extends Node {
  constructor(tag) {
    super(); this.tag = tag; this.kids = []; this.attrs = {}; this.style = {}; this.on = {}; this.value = ""; this.isConnected = true; this.names = new Set();
    const s = this.names;
    this.classList = { add: (...c) => c.forEach((x) => s.add(x)), remove: (...c) => c.forEach((x) => s.delete(x)), contains: (c) => s.has(c),
      toggle: (c, on) => { if (on === undefined ? !s.has(c) : on) s.add(c); else s.delete(c); } };
    this.dataset = new Proxy({}, { get: (_, k) => this.attrs["data-" + String(k).replace(/[A-Z]/g, (c) => "-" + c.toLowerCase())] });
  }
  get id() { return this.attrs.id || ""; }
  get className() { return [...this.names].join(" "); }
  set className(v) { this.names.clear(); String(v).split(/\s+/).filter(Boolean).forEach((c) => this.names.add(c)); }
  get firstChild() { return this.kids[0] || null; }
  get children() { return this.kids.filter((k) => k instanceof El); }
  get options() { return this.children; }
  get textContent() { return this.kids.map((k) => k.textContent).join(""); }
  set textContent(t) { this.kids = [new Txt(t)]; }
  add(at, xs) { xs.forEach((x) => { const n = x instanceof Node ? x : new Txt(x); n.parentNode = this; this.kids.splice(at++, 0, n); }); }
  append(...xs) { this.add(this.kids.length, xs); }
  appendChild(x) { this.append(x); return x; }
  prepend(...xs) { this.add(0, xs); }
  after() {}
  removeChild(x) { this.kids = this.kids.filter((k) => k !== x); }
  setAttribute(k, v) { if (k === "class") this.className = v; else { this.attrs[k] = String(v); if (k === "value") this.value = String(v); } }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(k, f) { (this.on[k] = this.on[k] || []).push(f); }
  click() { (this.on.click || []).forEach((f) => f({ stopPropagation() {}, preventDefault() {}, currentTarget: this, target: this })); }
  focus() {} scrollIntoView() {}
  contains(x) { return x === this || this.children.some((k) => k.contains(x)); }
  all() { return this.children.flatMap((k) => [k, ...k.all()]); }
  querySelectorAll(sel) { return this.all().filter((e) => sel.split(",").some((s) => match(e, s.trim().split(/\s+/).pop()))); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  closest() { return this; }
}
const ids = {}, body = new El("body");
const document = { hidden: false, body, documentElement: body, activeElement: null, on: {},
  getElementById(id) { if (!ids[id]) { ids[id] = new El("div"); ids[id].attrs.id = id; body.append(ids[id]); } return ids[id]; },
  createElement: (t) => new El(t), createElementNS: (_, t) => new El(t), createTextNode: (t) => new Txt(t),
  querySelectorAll: (s) => body.querySelectorAll(s), querySelector: (s) => body.querySelector(s) || document.getElementById(s),
  addEventListener(k, f) { this.on[k] = f; } };
const store = {}, localStorage = { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } };
const getComputedStyle = () => ({ getPropertyValue: () => "#000" }), requestAnimationFrame = (f) => f();
const timers = [], setTimeout = (f, ms) => { timers.push({ f, ms }); return timers.length; }, clearTimeout = (n) => { if (timers[n - 1]) timers[n - 1].f = () => {}; };
const setInterval = () => 0, clearInterval = () => {}, location = { hash: "", reload() {} };
const history = { state: null, pushState(s) { this.state = s; }, replaceState(s) { this.state = s; }, back() {} };
let clock = 1766700000000;
const Date = class extends globalThis.Date { constructor(...a) { super(...(a.length ? a : [clock])); } static now() { return clock; } };
const calls = [], reply = {};
const settle = async () => { for (let i = 0; i < 20; i++) await null; };
const fetch = async (url, o) => {
  const u = new URL(url, "http://x"), name = u.pathname.replace("/api/", "");
  calls.push({ name, q: Object.fromEntries(u.searchParams), body: o && o.body ? JSON.parse(o.body) : null });
  const r = reply[name];
  if (r === undefined || r instanceof Error) throw r || new Error("yok: " + name);
  const bad = Object.keys(r).join() === "error";      // { error: "…" } = sunucu hatasi
  return { ok: !bad, status: bad ? 500 : 200, json: async () => (bad ? r : { ts: clock, kind: "real", source: "test", csrf: "c", data: r }), text: async () => "" };
};
const streams = [];
class EventSource { constructor(url) { this.url = url; this.readyState = 0; this.on = {}; streams.push(this); } addEventListener(k, f) { this.on[k] = f; } close() { this.readyState = 2; } }
const drawn = [], series = () => ({ setData() {}, update(x) { drawn.push({ ...x }); }, applyOptions() {}, createPriceLine: (o) => o, removePriceLine() {} });
const LightweightCharts = { createChart: () => ({ addSeries: series, priceScale: () => ({ applyOptions() {} }), timeScale: () => ({ setVisibleLogicalRange() {} }) }),
  createSeriesMarkers: () => ({ setMarkers() {} }) };
const navigator = {}, crypto = { getRandomValues: (a) => a };
const window = { addEventListener() {}, scrollTo() {}, matchMedia: () => ({ matches: false }), EventSource, LightweightCharts };
"""


def run(case, test: str):
    """test: app.js ile ayni kapsamda calisan JS (async); `return` ettigi deger JSON olarak doner."""
    node = shutil.which("node")
    if not node:
        case.skipTest("node yok (telefonda normal)")
    app = "\n".join((STATIC / n).read_text(encoding="utf-8") for n in ("fmt.js", "app.js"))
    js = ("(async function () {" + BROWSER + app + "\nawait settle(); calls.length = 0;\nconst out = await (async () => {" + test
          + "})();\nprocess.stdout.write(JSON.stringify(out === undefined ? null : out));\n})().catch((e) => { console.error(e); process.exit(1); });")
    p = subprocess.run([node, "-"], input=js, capture_output=True, text=True, timeout=30)
    case.assertEqual(p.returncode, 0, p.stderr[-1500:])
    return json.loads(p.stdout)
