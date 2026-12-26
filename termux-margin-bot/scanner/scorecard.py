"""Bulgu karnesi: tarayici bulgularinin sonradan gercekten o yone gidip gitmedigini olcer.

Amac kanit toplamak, sinyal uretmek DEGIL. Kurallar (sonuclari sisirmemek icin):

* Kayit: her taramada bulgu cikan cift kaydedilir; ayni cift + ayni yon icin
  DEDUP_H saat icinde ikinci kayit acilmaz (art arda taramalar ayni hareketi
  defalarca sayip ornegi yapay olarak buyutmesin).
* Baslangic fiyati: kayit anindaki piyasa fiyati (BTC kiyasi gibi). Mum kapanisi kullanilsaydi kapanistan taramaya
  kadarki hareket de bulgunun basarisi sayilirdi.
* Olcum: ek istek YOK. Her taramanin zaten cektigi toplu fiyat listesi
  (fetch_tickers) kullanilir. Hedef zaman (kayit + 4s / 24s) gectikten sonraki ilk
  taramada olculur; tolerans asildiysa (bot kapaliydi vb.) olcum "kacirildi"
  sayilir ve istatistige GIRMEZ (yanlis zamanin fiyati kullanilmaz).
* Kiyas: ayni pencerede BTC'nin hareketi de kaydedilir; piyasa genel yukseliste
  iken 🟢 bulgularin "tutmasi" tarayicinin basarisi sayilmamali.
* Maliyet: yonlu getiri, bir gidis-donus islem maliyetiyle (komisyon x2 + kayma)
  birlikte raporlanir; maliyetin altindaki "dogru yon" para kazandirmaz.
"""

from __future__ import annotations

import json
import sqlite3
from statistics import median
from typing import Any, Dict, Iterable, List

from .detectors import BEAR, BULL

SCHEMA = """
CREATE TABLE IF NOT EXISTS scan_findings (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        INTEGER NOT NULL,       -- kayit (tarama) zamani, ms
    symbol    TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    bias      TEXT NOT NULL,          -- bull | bear | mixed
    score     REAL NOT NULL,
    price     REAL NOT NULL,
    btc       REAL,
    hits      TEXT NOT NULL,          -- bulgu turleri (json liste)
    p4 REAL, btc4 REAL, t4 INTEGER,   -- t4 = -1: olcum kacirildi
    p24 REAL, btc24 REAL, t24 INTEGER
);
CREATE INDEX IF NOT EXISTS ix_findings_ts ON scan_findings(ts);
"""

HORIZONS = {4: ("p4", "btc4", "t4"), 24: ("p24", "btc24", "t24")}
DEDUP_H = 4
KEEP_DAYS = 120
MIN_SAMPLE = 30
H_MS = 3_600_000
BTC = "BTC/USDT"


def _num(v, d, sign=False):
    from bot.fmt import num  # Turkce bicim (panel ile ayni, P4)
    return num(v, d, sign)


def tolerance_ms(hours: int) -> int:
    """Hedef zamandan en fazla bu kadar gec olculebilir (4s -> 1s, 24s -> 3s)."""
    return (1 if hours <= 4 else 3) * H_MS


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def record(conn: sqlite3.Connection, results: Iterable[Dict[str, Any]], ts: int, timeframe: str,
           prices: Dict[str, float]) -> int:
    """Taramanin bulgularini kaydet; eklenen satir sayisini dondur."""
    btc = prices.get(BTC)
    since = ts - DEDUP_H * H_MS
    n = 0
    for r in results:
        price = prices.get(r["symbol"]) or r.get("price")
        if not price or price <= 0:
            continue
        dup = conn.execute("SELECT 1 FROM scan_findings WHERE symbol=? AND bias=? AND ts>? LIMIT 1",
                           (r["symbol"], r["bias"], since)).fetchone()
        if dup:
            continue
        types = sorted({h["type"] for h in r.get("hits", [])})
        conn.execute(
            "INSERT INTO scan_findings(ts,symbol,timeframe,bias,score,price,btc,hits) VALUES(?,?,?,?,?,?,?,?)",
            (ts, r["symbol"], timeframe, r["bias"], float(r["score"]), float(price), btc, json.dumps(types)),
        )
        n += 1
    conn.execute("DELETE FROM scan_findings WHERE ts<?", (ts - KEEP_DAYS * 24 * H_MS,))
    conn.commit()
    return n


def evaluate(conn: sqlite3.Connection, prices: Dict[str, float], now: int) -> int:
    """Hedef zamani gelen kayitlari guncel toplu fiyatla olc; olculen/kacirilan sayisini dondur."""
    btc = prices.get(BTC)
    done = 0
    for hours, (pc, bc, tc) in HORIZONS.items():
        due = now - hours * H_MS
        rows = conn.execute(f"SELECT id, ts, symbol FROM scan_findings WHERE {tc} IS NULL AND ts<=?",  # nosec B608 - sutun adlari sabit
                            (due,)).fetchall()
        for fid, ts, sym in rows:
            late = now - (ts + hours * H_MS) > tolerance_ms(hours)
            px = prices.get(sym)
            if late or not px or px <= 0:
                if late:  # fiyat yoksa (gecici) bir sonraki taramayi bekle; tolerans gecince kacirildi
                    conn.execute(f"UPDATE scan_findings SET {tc}=-1 WHERE id=?", (fid,))  # nosec B608
                    done += 1
                continue
            conn.execute(f"UPDATE scan_findings SET {pc}=?, {bc}=?, {tc}=? WHERE id=?",  # nosec B608
                         (float(px), btc, now, fid))
            done += 1
    conn.commit()
    return done


# ---------------------------------------------------------------------- rapor
def _bucket(score: float) -> str:
    return "skor < 6" if score < 6 else "skor 6-9" if score < 9 else "skor 9+"


def _stats(rows: List[Dict[str, Any]], cost_pct: float) -> Dict[str, Any]:
    n = len(rows)
    if not n:
        return {"n": 0}
    dret = [x["dret"] for x in rows]
    hits = sum(1 for v in dret if v > 0)
    beat = sum(1 for v in dret if v > cost_pct)
    btc = [x["btc_dret"] for x in rows if x["btc_dret"] is not None]
    return {
        "n": n,
        "hit_pct": round(hits / n * 100, 1),
        "beat_cost_pct": round(beat / n * 100, 1),
        "avg_pct": round(sum(dret) / n, 3),
        "median_pct": round(median(dret), 3),
        "net_avg_pct": round(sum(dret) / n - cost_pct, 3),
        "btc_avg_pct": round(sum(btc) / len(btc), 3) if btc else None,
        "enough": n >= MIN_SAMPLE,
    }


def report(conn: sqlite3.Connection, cost_pct: float, since_ms: int = 0) -> Dict[str, Any]:
    """Yonlu getiri: 🟢 icin fiyat degisimi, 🔴 icin tersi (dususte pozitif).
    btc_dret: ayni pencerede BTC'nin AYNI yonlu getirisi (piyasa kiyasi)."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scan_findings'").fetchone():
        return {"total": 0, "since": None, "cost_pct": round(cost_pct, 3), "min_sample": MIN_SAMPLE, "horizons": {}}
    total = conn.execute("SELECT COUNT(*) FROM scan_findings WHERE ts>=?", (since_ms,)).fetchone()[0]
    first = conn.execute("SELECT MIN(ts) FROM scan_findings WHERE ts>=?", (since_ms,)).fetchone()[0]
    out: Dict[str, Any] = {"total": total, "since": first, "cost_pct": round(cost_pct, 3),
                           "min_sample": MIN_SAMPLE, "horizons": {}}
    for hours, (pc, bc, tc) in HORIZONS.items():
        rows = conn.execute(
            f"SELECT bias, score, price, btc, {pc}, {bc}, {tc} FROM scan_findings WHERE ts>=?",  # nosec B608
            (since_ms,)).fetchall()
        pending = sum(1 for r in rows if r[6] is None)
        missed = sum(1 for r in rows if r[6] == -1)
        measured: List[Dict[str, Any]] = []
        mixed_moves: List[float] = []
        for bias, score, p0, b0, p1, b1, t in rows:
            if t is None or t == -1 or not p1:
                continue
            ret = (p1 - p0) / p0 * 100
            bret = (b1 - b0) / b0 * 100 if b0 and b1 else None
            if bias not in (BULL, BEAR):
                mixed_moves.append(abs(ret))
                continue
            sgn = 1 if bias == BULL else -1
            measured.append({"bias": bias, "score": score, "dret": sgn * ret,
                             "btc_dret": sgn * bret if bret is not None else None})
        groups = {"Tümü (🟢+🔴)": measured,
                  "🟢 yükseliş yönlü": [x for x in measured if x["bias"] == BULL],
                  "🔴 düşüş yönlü": [x for x in measured if x["bias"] == BEAR]}
        for b in ("skor < 6", "skor 6-9", "skor 9+"):
            groups[b] = [x for x in measured if _bucket(x["score"]) == b]
        out["horizons"][f"{hours}s"] = {
            "pending": pending, "missed": missed,
            "groups": {k: _stats(v, cost_pct) for k, v in groups.items()},
            "mixed": {"n": len(mixed_moves),
                      "avg_abs_pct": round(sum(mixed_moves) / len(mixed_moves), 3) if mixed_moves else None},
        }
    return out


def report_text(rep: Dict[str, Any], esc=lambda s: s, ts_str=None) -> str:
    lines = ["📒 <b>Bulgu karnesi</b>"]
    if not rep["total"]:
        lines.append("Henüz kayıtlı bulgu yok. Tarayıcı her taramada bulguları kaydeder; "
                     "ilk ölçümler 4 saat sonra gelir.")
        return "\n".join(lines)
    since = ts_str(rep["since"]) if ts_str and rep.get("since") else "-"
    lines.append(f"{rep['total']} bulgu · ilk kayıt {esc(since)} · işlem maliyeti ~%{_num(rep['cost_pct'], 2)}")
    for h, hz in rep["horizons"].items():
        lines.append(f"\n<b>{h} sonra</b> (bekleyen {hz['pending']}, kaçırılan {hz['missed']})")
        for name, s in hz["groups"].items():
            if not s["n"]:
                continue
            warn = "" if s["enough"] else " ⚠️ az örnek"
            btc = f" · BTC aynı yön %{_num(s['btc_avg_pct'], 2, True)}" if s.get("btc_avg_pct") is not None else ""
            lines.append(f"{esc(name)}: n={s['n']} · doğru yön %{_num(s['hit_pct'], 0)} · maliyeti aşan %{_num(s['beat_cost_pct'], 0)}"
                         f" · ort. %{_num(s['avg_pct'], 2, True)} (net %{_num(s['net_avg_pct'], 2, True)}){btc}{warn}")
        if hz["mixed"]["n"]:
            lines.append(f"⚪ karışık: n={hz['mixed']['n']} · ort. mutlak hareket %{_num(hz['mixed']['avg_abs_pct'], 2)}")
    lines.append(f"<i>{MIN_SAMPLE} örnekten azı istatistik değildir. Doğru yön %50 civarı = yazı-tura. "
                 "BTC aynı yönde benzer gidiyorsa başarı tarayıcının değil piyasanındır. "
                 "Geçmiş sonuç geleceği garanti etmez.</i>")
    return "\n".join(lines)
