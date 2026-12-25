"""Telegram ve panelin ORTAK hesaplari (P4, docs/PANEL_PARITY.md).

Gosterilen her sayi burada bir kez hesaplanir; Telegram metni (bot/fmt.py) ve panel JSON'u
(dashboard/api.py) ayni fonksiyonu cagirir. Bicim kurallari bot/fmt.py = dashboard/static/fmt.js.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Optional

from .storage import Trade


def _by_close(trades: Iterable[Trade]) -> List[Trade]:
    return sorted(trades, key=lambda t: (t.closed_at or 0, t.id or 0))


def stats(trades: Iterable[Trade]) -> Dict[str, Any]:
    """Kapanmis islem istatistigi. Kar faktoru kayip yoksa None (Telegram ve panel '— (kayip yok)')."""
    ts = _by_close(trades)
    pnls = [t.pnl_usdt or 0.0 for t in ts]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gp, gl = sum(wins), -sum(losses)
    eq = peak = mdd = 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    rs = [r for r in (r_mult(t, t.pnl_usdt) for t in ts) if r is not None]
    return {
        "trades": len(ts), "wins": len(wins), "losses": len(losses),
        "win_rate": (len(wins) / len(ts) * 100) if ts else None,
        "profit_factor": (gp / gl) if gl > 0 else None,
        "net": sum(pnls), "max_dd": mdd,
        "avg_win": (gp / len(wins)) if wins else None,
        "avg_loss": (-gl / len(losses)) if losses else None,
        "avg_r": (sum(rs) / len(rs)) if rs else None,
    }


def r_mult(t: Trade, usdt: Optional[float]) -> Optional[float]:
    """Tutarin R karsiligi: R = islem acilirken goze alinan zarar (ilk stopa kadar, komisyonsuz)."""
    return usdt / t.risk_usdt if usdt is not None and t.risk_usdt and t.risk_usdt > 0 else None


def day_pnl(closed_today: Iterable[Trade]) -> float:
    return sum(t.pnl_usdt or 0.0 for t in closed_today)


def loss_streak(recent_closed: Iterable[Trade]) -> int:
    """Sondan geriye ust uste zararli islem sayisi (risk motoru ve panel ayni sayiyi kullanir)."""
    streak = 0
    for t in reversed(_by_close(recent_closed)):
        if (t.pnl_usdt or 0.0) < 0:
            streak += 1
        else:
            break
    return streak


def roi_at(t: Trade, price: Optional[float], leverage: int) -> Optional[float]:
    """Pozisyonun verilen fiyattaki BRUT ROI'si (% marjin, komisyon haric). Hedef/stop icin."""
    if not price or price <= 0 or not t.notional_usdt or leverage <= 0:
        return None
    margin = t.notional_usdt / leverage
    return t.direction * (price - t.entry_price) * t.base_qty / margin * 100


def armed_symbols(analyses: Dict[str, Dict[str, Any]], cfg, n: int) -> List[str]:
    """G2 hizli giris: son taramada tetigi HAZIR coinler (EMA200 sarti tamam, tahmini stop <= MAX_SL_PCT; panel
    'Takip' karti ile ayni kural), fiyata en yakin n tanesi. analyses = engine.live['analyses'] (analysis_to_dict)."""
    rows = []
    for sym, d in (analyses or {}).items():
        p = d.get("plan")
        if d.get("signal") or not p or not p.get("trigger") or p.get("sl") is None or not d.get("close"):
            continue
        if p.get("waiting_for"):
            continue
        trig = float(p["trigger"])
        dist = max(abs(trig - float(p["sl"])), 0.5 * float(d.get("atr") or 0), trig * cfg.min_sl_pct / 100)
        if not cfg.fixed and dist / trig * 100 > cfg.max_sl_pct:
            continue
        rows.append((abs(trig - d["close"]) / d["close"], sym))
    rows.sort()
    return [s for _, s in rows[:n]]


def close_now(t: Trade, mark: Optional[float], fee_rate: float, slip_pct: float) -> Optional[float]:
    """Pozisyon SIMDI piyasadan kapatilsa NET K/Z: botun paper kapanis formulu (cikis fiyatina kayma, iki bacak
    komisyon; execution.PaperBroker.close_position + fee_for). Canlida gercek dolum farkli olabilir (tahmin)."""
    if not mark:
        return None
    from .risk import realized_pnl
    s = slip_pct / 100
    px = mark * (1 - s) if t.side == "long" else mark * (1 + s)
    return realized_pnl(t.side, t.entry_price, px, t.base_qty, fee_rate)[0]


def position_rows(trades: Iterable[Trade], price_of: Callable[[str], Optional[float]], leverage: int,
                  fee_rate: Optional[float] = None, slip_pct: float = 0.0) -> List[Dict[str, Any]]:
    """Acik pozisyon satirlari. price_of(sembol) -> anlik fiyat ya da None (uydurulmaz).
    upnl = brut (giris fiyatina gore); upnl_net = simdi kapatilsa (fee_rate verilirse; komisyon + kayma);
    roi_* = marjine gore yuzde (marjin = acilis nominali / kaldirac)."""
    rows = []
    for t in trades:
        try:
            mark = price_of(t.symbol)
        except Exception:  # noqa: BLE001
            mark = None
        upnl = t.direction * (mark - t.entry_price) * t.base_qty if mark else None
        net = close_now(t, mark, fee_rate, slip_pct) if fee_rate is not None else None
        stop_net = close_now(t, t.sl, fee_rate, slip_pct) if fee_rate is not None and t.sl and t.sl > 0 else None
        margin = t.notional_usdt / leverage if t.notional_usdt and leverage > 0 else None
        rows.append({
            "id": t.id, "symbol": t.symbol, "side": t.side, "mode": t.mode, "entry": t.entry_price, "mark": mark,
            "sl": t.sl, "tp": t.tp or None, "liq": t.liq_price, "qty": t.base_qty, "notional": t.notional_usdt,
            "upnl": upnl, "upnl_net": net,
            "roi_pct": upnl / margin * 100 if upnl is not None and margin else None,
            "roi_net_pct": net / margin * 100 if net is not None and margin else None,
            "r_net": r_mult(t, net), "stop_net": stop_net, "stop_r": r_mult(t, stop_net),   # stop simdi calisirsa
            "initial_sl": t.initial_sl, "leverage": leverage,
            "liq_dist_pct": max(0.0, t.direction * (mark - t.liq_price) / mark * 100) if mark and t.liq_price else None,
            "risk": t.risk_usdt, "opened_at": t.opened_at, "breakeven": bool(t.breakeven_done),
            "tp_roi": roi_at(t, t.tp, leverage) if t.tp and t.tp > 0 else None,
            "sl_roi": roi_at(t, t.sl, leverage),
            # stopa kalan yol (%): 0 = stopta/gecti; fiyat ya da stop yoksa None
            "stop_dist_pct": max(0.0, t.direction * (mark - t.sl) / mark * 100) if mark and t.sl and t.sl > 0 else None,
        })
    return rows


def open_summary(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Acik islemler toplami. all_stop = hepsi su anki stopunda kapanirsa net (tahmin); biri hesaplanamiyorsa None."""
    def total(k):
        v = [r[k] for r in rows]
        return None if any(x is None for x in v) else sum(v)
    return {"n": len(rows), "net": total("upnl_net"), "all_stop": total("stop_net")}


# ---------------------------------------------------------------- islem ayrintisi ve gecmis (Faz 3)
PROOF_N = 1700      # karli oldugunu kanitlamak icin gereken yaklasik islem (docs/orion/ROADMAP.md, K0)
TRADES_PAGE = 50


def trade_events(t: Trade, timeframe_ms: int) -> Dict[str, Any]:
    """Islemin zaman cizelgesi: YALNIZ kayitli olaylar. Stop tasimalari meta.stops'tan (Faz 3'ten beri yazilir);
    daha once tasinmis stopun zamani bilinmez, uydurulmaz: stops_missing=True."""
    m = t.meta or {}
    ev: List[Dict[str, Any]] = []
    sig = t.opened_bar_ts + timeframe_ms if t.opened_bar_ts else None
    if sig and sig <= t.opened_at:
        ev.append({"ts": sig, "kind": "signal", "price": m.get("signal_close")})
    ev.append({"ts": t.opened_at, "kind": "entry", "price": t.entry_price,
               "delay_ms": t.opened_at - sig if sig and sig <= t.opened_at else None})
    stops = m.get("stops") or []
    for ts, old, new in stops:
        ev.append({"ts": ts, "kind": "stop", "from": old, "price": new})
    for h in m.get("tp_history") or []:
        ev.append({"ts": h["ts"], "kind": "target", "from": h.get("old"), "price": h.get("new")})
    if t.closed_at:
        ev.append({"ts": t.closed_at, "kind": "exit", "price": t.exit_price})
    first = stops[0][1] if stops else t.sl
    return {"events": sorted(ev, key=lambda e: e["ts"]),
            "stops_missing": bool(t.initial_sl) and abs(first - t.initial_sl) > 1e-9 * abs(t.initial_sl)}


def exit_rule(t: Trade) -> str:
    if (t.meta or {}).get("must_close"):
        return "Stop konulamadı: bot bu pozisyonu kapatmayı deniyor. Borsa uygulamasından kontrol edin."
    if t.tp and t.tp > 0:
        return "Fiyat hedefe ya da stopa değerse kapanır."
    return "2 saatlik mumda trend dönerse ya da fiyat stopa değerse kapanır."


def closed_row(t: Trade) -> Dict[str, Any]:
    from .fmt import exit_text
    return {"id": t.id, "symbol": t.symbol, "side": t.side, "entry": t.entry_price, "exit": t.exit_price,
            "pnl": t.pnl_usdt, "r": r_mult(t, t.pnl_usdt), "fees": t.fees_usdt, "reason": exit_text(t.exit_reason),
            "opened_at": t.opened_at, "closed_at": t.closed_at}


def closed_page(trades: Iterable[Trade], *, result: str = "", coin: str = "", days: int = 0, offset: int = 0,
                now_ms: Optional[int] = None) -> Dict[str, Any]:
    """Suzulmus gecmis, yeniden eskiye. Gun = botun gunu (UTC; Turkiye 03:00'te baslar), "Bugun" sayisiyla ayni.
    Gun toplami sayfadaki satirlardan degil, suzgece uyan BUTUN islemlerden."""
    if result not in ("", "win", "loss") or days < 0 or offset < 0:
        raise ValueError("geçersiz süzgeç")
    now = _now_ms() if now_ms is None else now_ms
    c = coin.strip().upper()
    sel = [t for t in reversed(_by_close(trades))
           if (not result or ((t.pnl_usdt or 0) > 0) == (result == "win"))
           and t.symbol.split("/")[0].startswith(c)
           and (not days or (t.closed_at or 0) >= now - days * DAY_MS)]
    sums: Dict[int, Dict[str, Any]] = {}
    for t in sel:
        d = sums.setdefault((t.closed_at or 0) // DAY_MS * DAY_MS, {"n": 0, "net": 0.0})
        d["n"] += 1
        d["net"] += t.pnl_usdt or 0.0
    page = [{**closed_row(t), "day": (t.closed_at or 0) // DAY_MS * DAY_MS} for t in sel[offset:offset + TRADES_PAGE]]
    return {"total": len(sel), "net": sum(t.pnl_usdt or 0.0 for t in sel), "offset": offset, "rows": page,
            "days": {d: sums[d] for d in dict.fromkeys(r["day"] for r in page)}, "today": now // DAY_MS * DAY_MS}


DRIFT_TEXT = {"bant": "Beklenen bandın içinde", "alt": "Beklenen bandın altında", "ust": "Beklenen bandın üstünde",
              "az": "Karşılaştırma için henüz az işlem var", "referans_yok": "Referans dosyası yok", "yok": "—"}


def drift_view(trades: Iterable[Trade], cfg, mode: str) -> Dict[str, Any]:
    """Performans bolmesi: sapma bekcisi durumu (/sapma ile ayni drift.report) ve ornek sayisi."""
    from . import drift
    ts = list(trades)
    if cfg.risk_mode != "risk":
        return {"status": "kapali", "text": "Yalnız trend çıkışı modunda çalışır", "n": len(ts), "proof_n": PROOF_N}
    r = drift.report(ts, mode, cfg.risk_per_trade_usdt)
    bad_ref = drift.ref_mismatch(cfg)
    return {"status": "referans_farkli" if bad_ref else r["status"], "n": r["n"], "window": r.get("N"),
            "next_n": r.get("next_n"), "proof_n": PROOF_N,
            "text": "Referans başka pozisyon sayısıyla üretilmiş; karşılaştırma geçersiz" if bad_ref
            else DRIFT_TEXT.get(r["status"], "—")}


def scheme_text(cfg) -> str:
    """Sabit sema ozeti (Telegram /ayarlar ve panel Ayarlar ayni metni gosterir)."""
    from .fmt import g, money
    if not cfg.fixed:
        return f"risk bazlı · işlem başı risk {g(cfg.risk_per_trade_usdt)}$"
    sl = (f"-%{g(cfg.sl_roi_pct)} ROI (~{g(cfg.sl_loss_usdt)}$ net)" if cfg.sl_roi_pct > 0
          else f"-{g(cfg.sl_loss_usdt)}$ net")
    return (f"{g(cfg.fixed_margin_usdt)}$ x {cfg.leverage} = {money(cfg.fixed_margin_usdt * cfg.leverage)}$ nominal · "
            f"hedef +%{g(cfg.tp_roi_pct)} ROI (~{g(cfg.fixed_margin_usdt * cfg.tp_roi_pct / 100)}$ net) · stop {sl}")


def universe_line(cfg) -> str:
    """Taranan coin listesi, tek cumle."""
    from .fmt import big
    if not cfg.auto_symbols:
        return f"sabit liste ({len(cfg.symbols)} coin)"
    if not cfg.volume_symbols:
        return f"en hacimli {cfg.universe_size} coin"
    head = "tüm vadeli coinler" if cfg.volume_count >= 1000 else f"en hacimli {cfg.volume_count} vadeli coin"
    return f"{head}, günlük hacmi en az {big(cfg.volume_min_usd)}"


def active_settings(cfg) -> Dict[str, Any]:
    """Botun su an kullandigi ayarlar, Turkce ve SALT OKUNUR (panel Ayarlar). rows: [ad, deger, aciklama].
    conflicts: birbirini bosa cikaran ayarlar; notes: bilinmesi gereken sinirlar. Hicbir ayari degistirmez."""
    from .fmt import g, num
    c, live = cfg, cfg.is_live
    tf = {"1h": "1 saatlik", "2h": "2 saatlik", "4h": "4 saatlik", "1d": "günlük"}.get(c.timeframe, c.timeframe)
    risk = c.sl_loss_usdt if c.fixed else c.risk_per_trade_usdt
    if c.fixed:
        size, out = f"{g(c.fixed_margin_usdt)} $ marjin, {c.leverage}x", scheme_text(c)
    else:
        size = f"en çok {g(c.margin_usdt)} $ marjin, {c.leverage}x"
        out = "trend dönünce ya da stopta" if c.trailing else f"hedef {g(c.tp_r_mult)}R ya da stopta"
    rows = [
        ["Karar", f"{tf} mum kapanınca", "Mum kapanmadan işlem açılmaz."],
        ["Strateji", "Supertrend + EMA200 yönü" if c.strategy == "supertrend" else "geri çekilme (eski)",
         ("Trend dönerse ve fiyat uzun vadeli ortalamanın doğru tarafındaysa sinyal çıkar." if c.strategy == "supertrend"
          else "Trend yönünde geri çekilme bitince sinyal çıkar.")],
        ["Taranan coinler", universe_line(c), "Fiyat, " + ", ".join({"okx": "OKX"}.get(x, x.capitalize()) for x in c.data_exchanges) + " verisinden okunur."],
        ["İşlem büyüklüğü", size, "Stop uzaksa bot daha küçük işlem açar." if not c.fixed else "Her işlem aynı büyüklükte açılır."],
        ["İşlem başı risk", f"≈ {g(risk)} $", "Stop çalışırsa beklenen zarar; anı hareketlerde biraz fazla olabilir."],
        ["Çıkış", out, "Stop her zaman konur."],
        ["En geniş stop", f"%{g(c.max_sl_pct)}", "Stopu bundan uzakta kalan sinyal açılmaz."],
        ["Aynı anda işlem", f"en çok {c.max_open_positions}", "Yer doluysa yeni sinyal atlanır."],
        ["Günlük zarar sınırı", f"{g(c.max_daily_loss_usdt)} $", "Dolunca o gün yeni işlem açılmaz; 03:00'te sıfırlanır."],
        ["Üst üste kayıp sınırı", str(c.max_consecutive_losses), "Dolunca siz sürdürene kadar yeni işlem açılmaz."],
        ["En düşük bakiye", f"{g(c.min_equity_usdt)} $", "Bakiye bunun altındaysa yeni işlem açılmaz."],
        ["Öncelik", "hacmi büyük olan" if c.entry_priority == "hacim" else "trendi güçlü olan",
         "Aynı anda birden çok sinyal varsa sıra böyle belirlenir."],
        ["Hızlı giriş", f"açık, tetiğe en yakın {c.fast_entry_n} coin" if c.fast_entry and not live else "kapalı",
         "Önce girişe yakın coinler taranır, sinyali hemen açılır. Yalnız simülasyonda."],
        ["BTC dominans filtresi", "kapalı, yalnız ölçer" if live or c.dom_filter == "kapali" else "açık",
         "Açıkken piyasanın genel yönüne ters sinyaller elenir. Yalnız simülasyonda."],
        ["Açık işlem kontrolü", f"{c.monitor_interval_sec} saniyede bir", "Stop ve hedef bu sıklıkla kontrol edilir."],
    ]
    conflicts: List[str] = []
    if live:
        off = [n for n, on in (("Hızlı giriş", c.fast_entry), ("BTC dominans filtresi", c.dom_filter != "kapali")) if on]
        if off:
            conflicts.append(" ve ".join(off) + " açık ayarlanmış ama canlı modda çalışmaz.")
    elif c.fast_entry and c.dom_filter != "kapali":
        conflicts.append("Hızlı giriş ile BTC dominans filtresi birlikte açık: filtre bütün taramanın bitmesini beklediği için "
                         "hızlı giriş işe yaramıyor. Birini kapatmak sizin kararınız.")
    notes: List[str] = []
    worst = c.max_open_positions * risk
    if worst > c.max_daily_loss_usdt:
        notes.append(f"{c.max_open_positions} işlemin hepsi aynı gün stop olursa zarar ≈ {num(worst, 0)} $ olur. Günlük "
                     f"{g(c.max_daily_loss_usdt)} $ sınırı yalnız kapanan zararı sayar; açık işlemleri kapatmaz.")
    return {"rows": rows, "conflicts": conflicts, "notes": notes}


# E032 takvimi on kayittan (orion/lab/e032.WINDOW); telefon orion'u yuklemeden gosterir, esitlik testli.
E032_WINDOW = (1_798_070_400_000, 1_814_400_000_000)


def shadow_tests(conn, cfg, now_ms: Optional[int] = None) -> List[Dict[str, Any]]:
    """Suren golge deneyler: ad, soru, gun ve islem ilerlemesi. On kayit geregi getiri/sonuc ASLA burada yer almaz."""
    from . import addon_shadow, tol_shadow
    now = _now_ms() if now_ms is None else now_ms
    out: List[Dict[str, Any]] = []
    for key, name, question, unit, mod in (
            ("E044", "Esneme payı", "Mum tetiğin hemen yakınında kapanınca da girilse sonuç değişir mı?", "işlem", tol_shadow),
            ("E040", "Kârda ek alım", "İşlem iyi gidince ikinci bir parça eklemek işe yarar mı?", "ek alım", addon_shadow)):
        blank = {"n": 0, "need_n": mod.READY_N, "start": None, "days": 0, "need_days": mod.READY_DAYS}
        p = mod.progress(conn, now) if conn is not None else blank
        run = mod.enabled_for(cfg)
        done = conn is not None and mod.ready(conn, now)
        out.append({"id": key, "name": name, "question": question, "unit": unit, **p,
                    "state": "hazir" if done else "durdu" if not run else "suruyor" if p["start"] else "bekliyor"})
    lo, hi = E032_WINDOW
    day = 86_400_000
    out.append({"id": "E032", "name": "Seçici giriş", "question": "Yalnız belirli koşuldaki sinyallere girmek daha mı iyi?",
                "unit": "işlem", "n": None, "need_n": None, "start": lo, "days": min(max(0, (now - lo) // day), (hi - lo) // day),
                "need_days": (hi - lo) // day, "state": "bekliyor" if now < lo else "suruyor" if now < hi else "arsiv"})
    return out


DAY_MS = 86_400_000
WEEKLY_NOTE = "Geçmiş haftalar kâr garantisi değildir; ~1.700 işlem olmadan kesin sonuç yok."


def weekly_report(trades: Iterable[Trade], start_ms: int, end_ms: int, risk_per_trade: Optional[float] = None,
                  equity_now: Optional[float] = None, reset_in_window: bool = False,
                  max_daily_loss: Optional[float] = None, mode: str = "", drift: Optional[Dict[str, Any]] = None,
                  drift_warn: bool = False, backup_on: bool = False,
                  backup_last_day: Optional[int] = None) -> Dict[str, Any]:
    """S4 haftalik rapor (ag yok). trades = botun modundaki kapanan islemler (en az onceki haftanin basindan
    bugune). Pencere [start_ms, end_ms); onceki hafta ayni uzunlukta hemen oncesi. Sayilar stats() ile (panel =
    Telegram). risk_per_trade yalniz risk modunda verilir (R). equity_now = simdiki bakiye; pencereden sonra kapanan
    islemlerin K/Z'si cikarilip hafta sonu bakiyesi, ondan haftanin net'i cikarilip hafta basi bulunur (paper'da
    birebir; pencerede sim-sifirla varsa bas bakiye bilinmez -> None). Bilinmeyen = None (uydurulmaz)."""
    ts = [t for t in trades if t.pnl_usdt is not None and t.closed_at is not None]
    span = end_ms - start_ms
    week = _by_close(t for t in ts if start_ms <= t.closed_at < end_ms)
    prev = [t for t in ts if start_ms - span <= t.closed_at < start_ms]
    after = sum(t.pnl_usdt for t in ts if t.closed_at >= end_ms)
    st, pst = stats(week), stats(prev)
    best = max(week, key=lambda t: t.pnl_usdt) if week else None
    worst = min(week, key=lambda t: t.pnl_usdt) if week else None
    eq_end = equity_now - after if equity_now is not None else None
    days: Dict[int, List[Trade]] = {}
    for t in week:
        days.setdefault(t.closed_at // DAY_MS, []).append(t)
    lim_days = (sum(1 for d in days.values() if day_pnl(d) <= -max_daily_loss)
                if max_daily_loss is not None and max_daily_loss > 0 else None)
    return {
        "mode": mode, "start_ms": start_ms, "end_ms": end_ms,
        "trades": st["trades"], "wins": st["wins"], "win_rate": st["win_rate"], "net": st["net"],
        "net_r": st["net"] / risk_per_trade if week and risk_per_trade and risk_per_trade > 0 else None,
        "max_dd": st["max_dd"] if week else None,
        "best": {"symbol": best.symbol, "pnl": best.pnl_usdt} if best else None,
        "worst": {"symbol": worst.symbol, "pnl": worst.pnl_usdt} if worst else None,
        "equity_end": eq_end,
        "equity_start": eq_end - st["net"] if eq_end is not None and not reset_in_window else None,
        "prev_trades": pst["trades"], "prev_net": pst["net"],
        "diff_trades": st["trades"] - pst["trades"], "diff_net": st["net"] - pst["net"],
        "daily_limit_days": lim_days,
        "drift": drift, "drift_warn": bool(drift_warn),
        "backup_on": bool(backup_on), "backup_last_day": backup_last_day,
    }


def weekly_text(r: Dict[str, Any], extra_sections: Optional[Iterable[Optional[str]]] = None) -> str:
    """Haftalik rapor metni (Telegram HTML, Turkce sayi bicimi). extra_sections: istege bagli ek bolumler (or. F1b
    golge ozeti); bos/None olanlar atlanir. Uyari cumlesi hep en sonda."""
    from datetime import datetime, timezone

    from .drift import LABEL
    from .fmt import money, num, usd
    from .telegram_api import esc

    def day(ms: int, f: str = "%d.%m") -> str:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime(f)

    mode = f" · {esc(r['mode'].upper())}" if r.get("mode") else ""
    L = [f"📅 <b>Haftalık rapor</b>{mode} · {day(r['start_ms'])}–{day(r['end_ms'] - 1)} (son 7 gün, UTC)"]
    rr = f" ({num(r['net_r'], 2, sign=True)}R)" if r.get("net_r") is not None else ""
    wr = "—" if r["win_rate"] is None else "%" + num(r["win_rate"], 0)
    L.append(f"Kapanan işlem {r['trades']} · kazanan {wr} · net <b>{usd(r['net'])} USDT</b>{rr}")

    def tr(x):
        return "—" if not x else f"{esc(x['symbol'])} {usd(x['pnl'])}"
    L.append(f"En iyi: {tr(r['best'])} · En kötü: {tr(r['worst'])}")
    L.append("Haftalık en büyük düşüş: " + ("—" if r["max_dd"] is None else money(r["max_dd"]) + " USDT"))
    eb, ee = r["equity_start"], r["equity_end"]
    ap = "~" if r.get("mode") == "live" else ""   # canli: funding/transfer dahil degil (gerceklesen K/Z'den geri hesap)
    L.append(f"Bakiye: {'—' if eb is None else ap + money(eb)} → {'—' if ee is None else ap + money(ee)} USDT")
    L.append(f"Önceki haftaya göre: işlem {r['diff_trades']:+d} · net {usd(r['diff_net'])} USDT "
             f"(önceki: {r['prev_trades']} işlem, {usd(r['prev_net'])})")
    if r.get("daily_limit_days") is not None:
        L.append(f"Günlük kayıp limitine ulaşılan gün: {r['daily_limit_days']} (kapanışlardan hesap)")
    d = r.get("drift")
    if d is None:
        L.append("🧭 Sapma bekçisi: yalnız Supertrend modunda")
    elif r.get("drift_warn"):
        L.append("🧭 Sapma bekçisi: ⚠️ referans pozisyon sayısı farklı, karşılaştırma geçersiz (/sapma)")
    else:
        L.append(f"🧭 Sapma bekçisi: {LABEL.get(d.get('status'), esc(str(d.get('status'))))} "
                 f"(ST işlem {d.get('n', 0)}) · ayrıntı /sapma")
    if r.get("backup_on"):
        last = r.get("backup_last_day")
        L.append(f"💾 Son yedek: {'—' if last is None else day(int(last), '%d.%m.%Y')} · "
                 "Bu hafta en yeni .orionbak dosyasını Google Drive'a yükleyin.")
    for s in extra_sections or ():
        if s:
            L.append("")
            L.append(s)
    L.append(f"<i>{WEEKLY_NOTE}</i>")
    return "\n".join(L)


# ---------------------------------------------------------------- S1 /saglik (docs/AJAN_EKIBI_PROMPT.md §4)
# Tek hesap yeri: Telegram /saglik, panel /api/health, `python main.py saglik` ayni health() + health_text().
ALIVE_WARN_MIN = 30         # yasam isareti bundan eskiyse dikkat
CYCLE_WARN_MIN = 180        # son tur 3 saatten eskiyse dikkat
BACKUP_WARN_DAYS = 2        # en yeni yedek 2 gunden eskiyse dikkat
_DAY = 86_400_000
_BASE = None                # yedek klasoru tabani (None = proje koku; engine.backup_tick ile ayni)


def _now_ms() -> int:
    import time
    return int(time.time() * 1000)


def backup_file_ms(name: str) -> Optional[int]:
    """orion-yedek-YYYYMMDD-HHMM.orionbak -> UTC ms (bot/backup.create'in adlandirmasi); taninmazsa None."""
    import datetime as dt
    from .backup import PREFIX, SUFFIX
    if not (name.startswith(PREFIX) and name.endswith(SUFFIX)):
        return None
    try:
        t = dt.datetime.strptime(name[len(PREFIX):-len(SUFFIX)], "%Y%m%d-%H%M").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None
    return int(t.timestamp() * 1000)


def backup_scan(data_dir, base=None) -> Dict[str, Any]:
    """Yedek durumu (yalniz okur). Klasor/anahtar okunamazsa hata metni doner, istisna FIRLATMAZ."""
    from pathlib import Path
    from . import backup as B
    out: Dict[str, Any] = {"key": None, "files": None, "error": None}
    errs = []
    try:
        out["key"] = B.load_key(Path(data_dir)) is not None
    except Exception as e:  # noqa: BLE001 - saglik raporu yedek hatasiyla bozulmaz
        errs.append(type(e).__name__)
    try:
        b = Path(base) if base is not None else (Path(_BASE) if _BASE else Path(__file__).resolve().parent.parent)
        out["files"] = [p.name for p in B.backups(B.default_dir(b))]
    except Exception as e:  # noqa: BLE001
        errs.append(f"{type(e).__name__}: {str(e)[:80]}")
    out["error"] = "; ".join(errs) or None
    return out


def health(*, now_ms: int, mode: str, auto: bool, paused: bool, alive_ms: Optional[int],
           last_cycle_ms: Optional[int], cycle_seconds: Optional[float], next_cycle_ms: Optional[int],
           open_count: int, max_open: int, closed_today: Iterable[Trade], recent_closed: Iterable[Trade],
           max_daily_loss: float, max_streak: int, equity: Optional[float], min_equity: float,
           drift_state: Optional[Dict[str, Any]], fast_entry: bool, fast_entry_n: int,
           backup_last_day: Optional[int], backup: Dict[str, Any], vault_locked: bool = False, must_close: int = 0) -> Dict[str, Any]:
    """Saf hesap (ag/disk yok). Cikti yalniz JSON tipleri; bilinmeyen deger None (metinde '—')."""
    def as_ms(v):
        try:
            return int(v) if v and int(v) > 0 else None
        except (TypeError, ValueError):
            return None   # beklenmeyen bicim: uydurma yok, '—'

    alive_ms, last_cycle_ms, next_cycle_ms, backup_last_day = (as_ms(alive_ms), as_ms(last_cycle_ms),
                                                               as_ms(next_cycle_ms), as_ms(backup_last_day))

    def age_min(ms):
        return max(0, int((now_ms - ms) // 60_000)) if ms else None

    dpnl = day_pnl(closed_today)
    streak = loss_streak(recent_closed)
    files = backup.get("files")
    newest = files[-1] if files else None
    newest_ms = backup_file_ms(newest) if newest else None
    ds = drift_state if isinstance(drift_state, dict) else None
    h: Dict[str, Any] = {
        "now_ms": now_ms, "mode": mode, "auto": bool(auto), "paused": bool(paused),
        "alive_ms": alive_ms, "alive_age_min": age_min(alive_ms),
        "last_cycle_ms": last_cycle_ms, "cycle_age_min": age_min(last_cycle_ms),
        "cycle_seconds": cycle_seconds, "next_cycle_ms": next_cycle_ms,
        "open_count": open_count, "max_open": max_open,
        "day_pnl": dpnl, "max_daily_loss": max_daily_loss, "loss_streak": streak, "max_streak": max_streak,
        "equity": equity, "min_equity": min_equity,
        "drift_status": ds.get("status") if ds else None, "drift_n": ds.get("n") if ds else None,
        "fast_entry": bool(fast_entry), "fast_entry_n": fast_entry_n,
        "backup_last_day": backup_last_day,
        "backup_key": backup.get("key"), "backup_count": len(files) if files is not None else None,
        "backup_newest": newest,
        "backup_age_days": int((now_ms - newest_ms) // _DAY) if newest_ms else None,
        "backup_error": backup.get("error"), "vault_locked": bool(vault_locked), "must_close": int(must_close),
    }
    w: List[str] = []
    if must_close:
        w.append(f"{must_close} pozisyon stopsuz: bot kapatmayı deniyor, borsadan kontrol edin")
    if h["alive_age_min"] is not None and h["alive_age_min"] > ALIVE_WARN_MIN:
        w.append(f"yaşam işareti {h['alive_age_min']} dk önce")
    if h["cycle_age_min"] is not None and h["cycle_age_min"] > CYCLE_WARN_MIN:
        w.append(f"son tur {h['cycle_age_min'] // 60} saat önce")
    if backup.get("error"):
        w.append("yedek klasörü ya da anahtarı okunamadı")
    elif h["backup_key"] is False:
        w.append("yedek kurulu değil (python main.py yedek kur)")
    elif h["backup_key"] and files is not None and newest_ms is None:
        w.append("yedek dosyası yok")
    elif newest_ms is not None and now_ms - newest_ms > BACKUP_WARN_DAYS * _DAY:
        w.append(f"son yedek {h['backup_age_days']} gün önce")
    # Kilitler: risk.check_guards ile ayni kurallar ve sira
    if paused:
        w.append("kilit: yeni işlemler duraklatıldı")
    if equity is not None and equity < min_equity:
        w.append("kilit: bakiye alt sınırın altında")
    if dpnl <= -max_daily_loss:
        w.append("kilit: günlük kayıp sınırı doldu")
    if streak >= max_streak:
        w.append("kilit: üst üste kayıp sınırı doldu")
    if vault_locked:
        w.append("kilit: kasa kilitli")
    if h["drift_status"] == "alt":
        w.append("sapma bekçisi: sonuç beklenen bandın altında")
    h["warnings"], h["ok"] = w, not w
    return h


def _ago(m: Optional[int]) -> str:
    if m is None:
        return "—"
    if m < 60:
        return f"{m} dk önce"
    if m < 48 * 60:
        return f"{m // 60} sa önce"
    return f"{m // 1440} gün önce"


def health_text(h: Dict[str, Any], esc: Callable[[Any], str] = None) -> str:
    """Telegram metni (HTML). CLI etiketleri soyar. esc verilmezse telegram_api.esc."""
    import datetime as dt
    from . import drift
    from .fmt import g, money, num, ts_str, usd
    if esc is None:
        from .telegram_api import esc
    dash = "—"
    L = ["🩺 <b>Sağlık</b>",
         f"Mod: <b>{esc(str(h['mode']).upper())}</b> · Oto işlem: {'AÇIK' if h['auto'] else 'KAPALI'} · "
         + ("⏸ DURAKLATILDI" if h["paused"] else "▶️ aktif")]
    L.append("Yaşam işareti: " + (f"{ts_str(h['alive_ms'])} ({_ago(h['alive_age_min'])})" if h["alive_ms"] else dash))
    if h["last_cycle_ms"]:
        sec = f", {num(h['cycle_seconds'], 0)} sn" if h["cycle_seconds"] is not None else ""
        cyc = f"{ts_str(h['last_cycle_ms'])} ({_ago(h['cycle_age_min'])}{sec})"
    else:
        cyc = dash
    L.append(f"Son tur: {cyc} · sıradaki {ts_str(h['next_cycle_ms']) if h['next_cycle_ms'] else dash}")
    L.append(f"Pozisyon: {h['open_count']}/{h['max_open']}")
    L.append(f"Bugün K/Z: {usd(h['day_pnl'])} / limit -{g(h['max_daily_loss'])} USDT")
    L.append(f"Kayıp serisi: {h['loss_streak']}/{h['max_streak']}")
    L.append("Bakiye: " + (f"{money(h['equity'])} USDT" if h["equity"] is not None else dash)
             + f" (min {money(h['min_equity'])})")
    dl = (f"{drift.LABEL.get(h['drift_status'], esc(h['drift_status']))} (n={h['drift_n']})"
          if h["drift_status"] else dash)
    L.append(f"Sapma bekçisi: {dl} · Hızlı giriş: " + (f"AÇIK (N={h['fast_entry_n']})" if h["fast_entry"] else "KAPALI"))
    key = {True: "kurulu", False: "kurulu değil", None: dash}[h["backup_key"]]
    if h["backup_newest"]:
        last = f"{esc(h['backup_newest'])} ({h['backup_age_days'] if h['backup_age_days'] is not None else dash} gün önce)"
    else:
        last = dash
    day = (dt.datetime.fromtimestamp(h["backup_last_day"] / 1000, tz=dt.timezone.utc).strftime("%d.%m")
           if h["backup_last_day"] else dash)
    L.append(f"Yedek: anahtar {key} · son {last} · son deneme günü {day}")
    if h["backup_error"]:
        L.append(f"Yedek hatası: <code>{esc(h['backup_error'])}</code>")
    L.append("Durum: ✅ iyi" if h["ok"] else "Durum: ⚠️ dikkat: " + esc(", ".join(h["warnings"])))
    return "\n".join(L)


def health_from_storage(storage, cfg, *, live: Optional[Dict[str, Any]] = None, next_cycle_ms: Optional[int] = None,
                        mode: Optional[str] = None, vault_locked: bool = False, now_ms: Optional[int] = None,
                        backup_base=None) -> Dict[str, Any]:
    """Veriyi DB'den (Storage ya da Storage.reader; None = DB yok) toplar ve health() cagirir. Ag istegi YOK:
    bakiye paper'da kv paper_equity (PaperBroker.equity ile ayni), canlida son okunan live['equity']."""
    import sqlite3
    from .risk import utc_day_start_ms
    now = _now_ms() if now_ms is None else now_ms
    mode = mode or cfg.mode
    live = live or {}

    def kv(k, d=None):
        if storage is None:
            return d
        try:
            return storage.get(k, d)
        except (sqlite3.Error, ValueError):
            return d

    def closed(since):
        if storage is None:
            return []
        try:
            return storage.closed_trades(since, mode=mode)
        except sqlite3.Error:
            return []
    try:
        opened = [t for t in storage.open_trades() if t.mode == mode] if storage is not None else []
    except sqlite3.Error:
        opened = []
    equity = kv("paper_equity", cfg.paper_start_equity) if mode == "paper" else live.get("equity")
    return health(
        now_ms=now, mode=mode, auto=bool(kv("auto_trade", cfg.auto_trade)), paused=bool(kv("paused", False)),
        alive_ms=kv("alive_ms"), last_cycle_ms=live.get("last_cycle_ms"), cycle_seconds=live.get("cycle_seconds"),
        next_cycle_ms=next_cycle_ms, open_count=len(opened), max_open=cfg.max_open_positions,
        closed_today=closed(utc_day_start_ms(now)), recent_closed=closed(int(kv("streak_reset_ms", 0) or 0)),
        max_daily_loss=cfg.max_daily_loss_usdt, max_streak=cfg.max_consecutive_losses,
        equity=float(equity) if equity is not None else None, min_equity=cfg.min_equity_usdt,
        drift_state=kv("drift:state"), fast_entry=bool(cfg.fast_entry and not cfg.is_live),
        fast_entry_n=cfg.fast_entry_n, backup_last_day=kv("backup:last_day"),
        backup=backup_scan(cfg.data_dir, backup_base), vault_locked=vault_locked,
        must_close=sum(1 for t in opened if (t.meta or {}).get("must_close")))


# ---------------------------------------------------------------- Ana Sayfa: yapilacak karti (Faz 2)
BACKUP_TODO_DAYS = 3


def todo(h: Dict[str, Any], *, pending: int = 0, reconciled: Optional[bool] = True,
         shadows_ready: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """Kullanicinin yapmasi gerekenler, SABIT oncelik sirasiyla (tests/test_faz2.py). h = health(). Bos liste =
    yapilacak is yok. go: panelde nereye gidilir (tab adi ya da 'health' / 'backup' / 'shadow' penceresi)."""
    out: List[Dict[str, Any]] = []

    def add(key, title, detail, label, go, level="warn"):
        out.append({"key": key, "level": level, "title": title, "detail": detail, "label": label, "go": go})
    if h.get("must_close"):
        add("unprotected", f"{h['must_close']} pozisyon stopsuz", "Bot kapatmayı deniyor. Borsa uygulamasından kontrol edin.",
            "Pozisyonlara git", "portfolio", "bad")
    if h["vault_locked"]:
        add("vault", "Kasa kilitli", "Canlı işlemler durdu. Kasayı açın.", "Kasayı aç", "settings", "bad")
    if h["alive_age_min"] is not None and h["alive_age_min"] > ALIVE_WARN_MIN:
        add("data", "Bot yanıt vermiyor", f"Son yaşam işareti {h['alive_age_min']} dk önce.", "Sağlığa bak", "health", "bad")
    elif reconciled is False:
        add("data", "Bot borsayla eşitlenemedi", "Eşitlenene kadar yeni işlem açılmaz.", "Sağlığa bak", "health", "bad")
    elif h["cycle_age_min"] is not None and h["cycle_age_min"] > CYCLE_WARN_MIN:
        add("data", "Tarama gecikti", f"Son tarama {h['cycle_age_min'] // 60} saat önce bitti.", "Sağlığa bak", "health", "bad")
    if h["paused"]:
        add("guard", "Yeni işlemler duraklatıldı", "Açık işlemler izlenmeye devam ediyor.", "Kontrol merkezi", "settings")
    elif h["equity"] is not None and h["equity"] < h["min_equity"]:
        add("guard", "Bakiye alt sınırın altında", "Koruma devrede: yeni işlem açılmaz.", "Sağlığa bak", "health")
    elif h["day_pnl"] <= -h["max_daily_loss"]:
        add("guard", "Günlük kayıp sınırı doldu", "Yeni işlem açılmaz; 03:00'te kendiliğinden sıfırlanır.", "Sağlığa bak", "health")
    elif h["loss_streak"] >= h["max_streak"]:
        add("guard", "Üst üste kayıp sınırı doldu", "Yeni işlem açılmaz. Sürdürmek için Telegram'da /devam yazın.", "Sağlığa bak", "health")
    if pending:
        add("pending", f"{pending} sinyal onay bekliyor", "Süre dolmadan onaylayın ya da geçin.", "Sinyale bak", "scanner")
    if h["backup_error"]:
        add("backup", "Yedek okunamadı", "Yedek klasörüne erişilemiyor.", "Ne yapmalıyım?", "backup")
    elif h["backup_key"] is False:
        add("backup", "Yedek kurulu değil", "Telefon bozulursa kayıtlar kaybolur.", "Nasıl kurulur?", "backup")
    elif h["backup_key"] and h["backup_count"] == 0:
        add("backup", "Henüz yedek dosyası yok", "Bot günde bir kez yedek alır.", "Ne yapmalıyım?", "backup")
    elif h["backup_age_days"] is not None and h["backup_age_days"] > BACKUP_TODO_DAYS:
        add("backup", f"Son yedek {h['backup_age_days']} gün önce", "Günlük yedek alınamıyor olabilir.", "Ne yapmalıyım?", "backup")
    for name in shadows_ready:
        add("shadow", f"{name} testi karar için hazır", "Yeterli kayıt toplandı; karar sizin.", "Ne demek?", "shadow", "info")
    return out


# ---------------------------------------------------------------- "Neden islem yok?" hunisi (Faz 2)
# Tek hesap yeri: panel /api/why ve Telegram /neden. Kaynak yalniz `signals` tablosu (bot/engine.py yazar).
WHY_PERIODS = {"last": "Son mum", "24h": "Son 24 saat", "7d": "Son 7 gün"}
_OUTCOMES = ("opened", "awaiting_confirm", "user_skip", "expired", "risk_reject", "open_failed", "skipped_open_position",
             "skipped_max_positions", "skipped_just_closed", "skipped_dominance", "skipped_guard", "skipped_blocked",
             "skipped_unreconciled", "entry_pending")


def why_no_trade(conn, cfg, period: str = "24h", now_ms: Optional[int] = None) -> Dict[str, Any]:
    """Taranan -> sinyal -> elenen (nedeniyle) -> acilan. Ayni mum yeniden baslatmada iki kez taranirsa bir sayilir.
    Sinyal = trend dondu ve EMA200 yonu uygun; stop siniri asan donus de sinyaldir ('stop mesafesi' ile elenir)."""
    import json
    import sqlite3
    from .fmt import ACTION_TEXT
    if period not in WHY_PERIODS:
        raise ValueError("geçersiz süre")
    now = _now_ms() if now_ms is None else now_ms
    tf = cfg.timeframe_ms
    cur = now // tf
    out: Dict[str, Any] = {"period": period, "label": WHY_PERIODS[period], "now_ms": now, "since": None, "bars": 0,
                           "bars_expected": 0, "coins": 0, "scanned": 0, "signals": 0, "opened": 0, "waiting": 0,
                           "dropped": 0, "reasons": [], "items": [], "answer": "", "notes": []}
    try:
        # id sirasi = zaman sirasi; MIN/MAX butun tabloyu okurdu (telefonda yuz binlerce satir)
        mm = [(conn.execute(f"SELECT ts FROM signals WHERE action='analyzed' ORDER BY id {o} LIMIT 1").fetchone() or (None,))[0]  # nosec B608 - sabit
              for o in ("ASC", "DESC")] if conn is not None else (None, None)
    except sqlite3.OperationalError:
        mm = (None, None)
    if not mm[1]:
        out["answer"] = "Henüz tarama kaydı yok."
        return out
    if period == "last":
        b0 = b1 = mm[1] // tf
    else:
        b0, b1 = cur - (86_400_000 if period == "24h" else 7 * 86_400_000) // tf + 1, cur
        b0 = max(b0, mm[0] // tf)
    out["since"] = b0 * tf
    end = (b1 + 1) * tf
    per_bar = dict(conn.execute("SELECT ts/?, COUNT(DISTINCT symbol) FROM signals WHERE ts>=? AND ts<? AND action='analyzed' "
                                "GROUP BY 1", (tf, b0 * tf, end)).fetchall())
    exp = b1 - b0 + 1
    if b1 == cur and cur not in per_bar and now - cur * tf < 30 * 60_000:
        exp -= 1        # bu mumun taramasi yeni basladi: eksik sayilmaz
    out.update(bars=len(per_bar), bars_expected=exp, coins=max(per_bar.values(), default=0), scanned=sum(per_bar.values()))
    sig: Dict[Any, Dict[str, Any]] = {}
    for ts, sym, side, det in conn.execute(
            "SELECT ts,symbol,side,detail FROM signals WHERE ts>=? AND ts<? AND action='analyzed' "
            "AND (side IS NOT NULL OR detail LIKE '%> max %') ORDER BY id", (b0 * tf, end)):
        try:
            d = json.loads(det) or {}
        except (TypeError, ValueError):
            d = {}
        sig[(sym, ts // tf)] = {"ts": ts, "symbol": sym, "side": side,
                                "why": "wide" if side is None else "stale" if d.get("fresh") is False else None}
    acts: Dict[str, List[Any]] = {}
    marks = ",".join("?" * len(_OUTCOMES))
    for ts, sym, act in conn.execute("SELECT ts,symbol,action FROM signals WHERE ts>=? AND action IN (" + marks + ") ORDER BY id",  # nosec B608 - yalniz ? isaretleri
                                     (b0 * tf, *_OUTCOMES)):
        acts.setdefault(sym, []).append((ts, act))
    extra = {"wide": "stop mesafesi sınırdan geniş", "stale": "tarama geç bitti, sinyal bayatladı",
             "unknown": "nedeni kaydedilmemiş (eski sürüm)"}
    cnt: Dict[str, int] = {}
    for s in sorted(sig.values(), key=lambda x: x["ts"]):
        why = s["why"]
        if why is None:
            hit = [a for t, a in acts.get(s["symbol"], []) if s["ts"] <= t < s["ts"] + tf]
            why = "opened" if "opened" in hit else hit[-1] if hit else "unknown"
        cnt[why] = cnt.get(why, 0) + 1
        out["items"].append({"ts": s["ts"], "symbol": s["symbol"], "side": s["side"], "why": why,
                             "text": extra.get(why) or ACTION_TEXT.get(why, "diğer olay")})
    out["items"] = out["items"][::-1][:20]
    out["signals"], out["opened"], out["waiting"] = len(sig), cnt.pop("opened", 0), cnt.pop("awaiting_confirm", 0)
    out["dropped"] = sum(cnt.values())
    out["reasons"] = [{"why": k, "n": n, "text": extra.get(k) or ACTION_TEXT.get(k, "diğer olay")}
                      for k, n in sorted(cnt.items(), key=lambda x: (-x[1], x[0]))]
    if not out["scanned"]:
        out["answer"] = "Bu sürede tarama yapılmadı; bot kapalı olabilir."
    elif out["opened"]:
        out["answer"] = f"{out['opened']} işlem açıldı."
    elif out["waiting"]:
        out["answer"] = f"{out['waiting']} sinyal onayınızı bekliyor."
    elif out["signals"]:
        out["answer"] = f"{out['signals']} sinyal çıktı, hepsi elendi."
    else:
        out["answer"] = "Hiçbir coinde trend dönmedi, bu yüzden işlem açılmadı."
        if cfg.strategy == "supertrend" and not cfg.fixed:
            out["notes"].append("Bu olağandır: geçmiş veride 12 saatlik dilimlerin %63'ünde hiç sinyal yoktu.")
    miss = exp - len(per_bar)
    if miss > 0 and out["scanned"]:
        out["notes"].append(f"{exp} mumdan {miss} tanesi taranmadı; bot o sırada kapalıydı ya da ağ yoktu.")
    elif period != "last" and out["scanned"]:
        out["notes"].append(f"Bu sürede eksik tarama yok ({exp} mumun hepsi tarandı).")
    return out


def why_text(r: Dict[str, Any], esc: Callable[[Any], str] = str) -> str:
    """Telegram /neden metni; sayilar panelle ayni."""
    L = [f"❔ <b>Neden yeni işlem yok? · {r['label']}</b>", esc(r["answer"])]
    if r["scanned"]:
        L.append(f"{r['coins']} coin × {r['bars']} mum tarandı → {r['signals']} sinyal → {r['dropped']} elendi → {r['opened']} açıldı"
                 + (f" ({r['waiting']} onay bekliyor)" if r["waiting"] else ""))
    L += [f"• {x['n']} × {esc(x['text'])}" for x in r["reasons"]]
    L += [f"<i>{esc(n)}</i>" for n in r["notes"]]
    return "\n".join(L)
