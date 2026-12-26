"""Telegram mesaj bicimlendirme (sade, profesyonel, HTML parse_mode)."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Iterable, List, Optional

from .telegram_api import esc

if TYPE_CHECKING:  # calisirken bagimsiz: strateji, risk ve emir katmanlari da sayilarini buradan bicimler
    from .exchanges import MarketSnapshot
    from .risk import SizePlan
    from .storage import Trade
    from .strategy import Analysis


# ---------------------------------------------------------------- Turkce sayi bicimi
# Kural (panelde dashboard/static/fmt.js ile BIREBIR ayni; tests/test_parity.py iki tarafi karsilastirir):
#   ondalik ayirici "," · binlik "." · yuvarlama: yarim sifirdan uzaga (JS toFixed ile ayni)
#   fiyat: >= 1000 -> 2 ondalik · >= 1 -> en fazla 4 ondalik · < 1 -> 6 anlamli basamak (en fazla 12 ondalik)


def _fixed(v: float, d: int) -> str:
    q = Decimal(v).quantize(Decimal(1).scaleb(-d), rounding=ROUND_HALF_UP) if d > 0 else \
        Decimal(v).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    txt = f"{abs(q):f}"
    ip, _, fp = txt.partition(".")
    groups = []
    while len(ip) > 3:
        groups.insert(0, ip[-3:])
        ip = ip[:-3]
    groups.insert(0, ip)
    out = ".".join(groups) + ("," + fp if fp else "")
    return ("-" + out) if q < 0 else out


def num(v: Optional[float], d: int = 2, sign: bool = False) -> str:
    """Sabit ondalikli Turkce sayi: num(1234.5) = '1.234,50'; sign=True pozitife '+' ekler."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "—"
    out = _fixed(float(v), d)
    if out.lstrip("-").replace(".", "").replace(",", "").strip("0") == "":
        return out.lstrip("-")  # -0,00 yok
    return ("+" + out) if sign and v > 0 else out


def _strip(t: str) -> str:
    return t.rstrip("0").rstrip(",") if "," in t else t


def px(v: Optional[float]) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "—"
    a = abs(v)
    if a >= 1000:
        return num(v, 2)
    if a >= 1:
        return _strip(num(v, 4))
    if a == 0:
        return "0"
    d = min(12, 5 - math.floor(math.log10(a)))
    return _strip(num(v, d))


def pct(v: Optional[float], digits: int = 2, sign: bool = True) -> str:
    if v is None:
        return "—"
    return num(v, digits, sign) + "%"


def usd(v: Optional[float]) -> str:
    """Isaretli tutar: '+8,04' · '-21,00' · '0,00'."""
    return num(v, 2, sign=True)


def money(v: Optional[float]) -> str:
    """Isaretsiz tutar: '3.000,00'."""
    return num(v, 2)


def g(v: Optional[float]) -> str:
    """Gereksiz ondaligi atan kisa sayi (ayarlar icin): 300 -> '300', 7.5 -> '7,5'."""
    return _strip(num(v, 4)) if v is not None else "—"


def qty(v: Optional[float]) -> str:
    """Miktar (coin adedi): 375000 -> '375.000', 0.0123 -> '0,0123' (3e+06 gibi yazilmaz)."""
    return _strip(px(v))


def guarded_by(mode: str) -> str:
    """Yeni islem dururken / bot kapaliyken acik islemlerin stopunu kim izler."""
    return "borsadaki stop emirleriyle korunuyor" if mode == "live" else "bot tarafından izlenmeye devam ediyor (simülasyon)"


TR_TZ = timezone(timedelta(hours=3))  # Turkiye UTC+3 (yaz saati yok). Hesaplar UTC kalir; yalniz gosterim.


def ts_str(ms: int) -> str:
    """Ekranda gosterilen saat: Turkiye, '25.12 16:14'."""
    return datetime.fromtimestamp(ms / 1000, tz=TR_TZ).strftime("%d.%m %H:%M")


def utc_str(ms: int) -> str:
    """Ayrinti / UTC girdisiyle calisan komutlar icin: '25.12 13:14 UTC'."""
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%d.%m %H:%M UTC")


def dur(ms: Optional[int]) -> str:
    """Sure: '40 sn' · '12 dk' · '9 sa' · '3 gün 4 sa'."""
    if ms is None:
        return "—"
    s = max(0, int(ms)) // 1000
    if s < 60:
        return f"{s} sn"
    if s < 3600:
        return f"{s // 60} dk"
    if s < 86_400:
        return f"{s // 3600} sa" + (f" {s % 3600 // 60} dk" if s % 3600 >= 60 else "")
    return f"{s // 86_400} gün" + (f" {s % 86_400 // 3600} sa" if s % 86_400 >= 3600 else "")


def big(v: Optional[float]) -> str:
    """Buyuk tutar, birim yazili ('B' bin mi milyar mi karismasin): '9,0 milyar $' · '20 milyon $' · '100 bin $'."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "—"
    a, sg = abs(v), "-" if v < 0 else ""
    for lim, name in ((1e12, "trilyon"), (1e9, "milyar"), (1e6, "milyon")):
        if a >= lim:
            x = a / lim
            return f"{sg}{num(x, 2 if lim == 1e12 else 0 if x >= 100 or (lim == 1e6 and x >= 10) else 1)} {name} $"
    if a >= 1e3:
        return f"{sg}{num(a / 1e3, 0)} bin $"
    return ("" if num(a, 0) == "0" else sg) + num(a, 0) + " $"


def side_label(side: str) -> str:
    return "🟢 LONG" if side == "long" else "🔴 SHORT"


def market_block(snap: Optional[MarketSnapshot], oi_change: Optional[float]) -> List[str]:
    if snap is None:
        return ["<i>Piyasa verisi yok</i>"]
    lines = ["<b>Piyasa</b> · Binance / OKX / Bybit"]
    rows = []
    for name, s in snap.per_exchange.items():
        f = pct(s.funding_8h * 100, 4) if s.funding_8h is not None else "—"
        rows.append(f"{name[:3].upper():<4}{px(s.spot):>11} {px(s.perp):>11} {f:>9}")
    lines.append("<pre>" + esc(f"{'':<4}{'spot':>11} {'perp':>11} {'fund8s':>9}") + "\n" + esc("\n".join(rows)) + "</pre>")
    lines.append(
        f"Baz {pct(snap.basis_pct, 3)} · Sapma {pct(snap.divergence_pct, 3, False)} · "
        f"Fund. ort {pct(snap.funding_avg * 100 if snap.funding_avg is not None else None, 4)} · OI Δ {pct(oi_change)}"
    )
    return lines


def analysis_text(an: Analysis, snap: Optional[MarketSnapshot], oi_change: Optional[float], tf: str) -> str:
    bias = {"long": "Yukarı trend", "short": "Aşağı trend", "none": "Kararsız"}[an.bias]
    lines = [
        f"<b>{esc(an.symbol)}</b> · {tf} · {ts_str(an.bar_ts)} mumu",
        f"Fiyat <code>{px(an.close)}</code> · {bias}",
        f"EMA21 {px(an.ema_fast)} · EMA50 {px(an.ema_mid)} · EMA200 {px(an.ema_slow)}",
        f"RSI {num(an.rsi, 1)} · ADX {num(an.adx, 1)} · ATR {pct(an.atr_pct, 2, False)}",
    ]
    if an.checks:
        lines.append("")
        lines += [f"{'✅' if ok else '▫️'} {esc(name)}" for name, ok in an.checks]
    for b in an.blocks:
        lines.append(f"⛔ {esc(b)}")
    for n in an.notes:
        lines.append(f"ℹ️ {esc(n)}")
    lines.append("")
    lines += market_block(snap, oi_change)
    if an.signal:
        sg = an.signal
        lines.append(f"\n<b>Sonuç:</b> {side_label(sg.side)} SİNYALİ")
        lines.append(f"Giriş <code>{px(sg.entry_ref)}</code> · Stop <code>{px(sg.sl)}</code> · "
                     + (f"Hedef <code>{px(sg.tp)}</code>" if sg.tp > 0 else "Çıkış: Supertrend dönüşü"))
    elif an.plan:
        lines.append("")
        lines += plan_block(an.plan)
    else:
        lines.append("\n<b>Sonuç:</b> sinyal yok · trend net değil, işlem planı yok")
    return "\n".join(lines)


def plan_block(pl) -> list:
    if pl.trigger is not None:
        return st_plan_block(pl)
    d = 1 if pl.side == "long" else -1
    sl_pct = (pl.sl - pl.entry) / pl.entry * 100
    tp_pct = (pl.tp - pl.entry) / pl.entry * 100
    where = "aşağıda" if pl.distance_pct < 0 else "yukarıda"
    inv = "altında" if d == 1 else "üstünde"
    lines = [
        f"📍 <b>İşlem planı (tahmini)</b> · {side_label(pl.side)}",
        f"Giriş bölgesi <code>{px(pl.zone_low)} – {px(pl.zone_high)}</code>",
        f"  (şimdiki fiyatın %{num(abs(pl.distance_pct))} {where})",
        f"Stop  <code>{px(pl.sl)}</code> ({pct(sl_pct)})",
        f"Hedef <code>{px(pl.tp)}</code> ({pct(tp_pct)})",
        f"İptal: 2s kapanış EMA200 ({px(pl.invalidation)}) {inv}",
    ]
    if pl.waiting_for:
        lines.append("Beklenen: " + "; ".join(esc(w) for w in pl.waiting_for))
    lines.append("<i>Koşullar oluşunca bot sinyal verir; oto modda kendisi girer.</i>")
    return lines


def signal_text(
    an: Analysis, plan: SizePlan, snap: Optional[MarketSnapshot], oi_change: Optional[float], cfg, broker_name: str,
    expires_min: Optional[int],
) -> str:
    s = an.signal
    if s is None:
        raise ValueError("signal_text: sinyalsiz analiz")
    sl_pct = (plan.sl - plan.entry) / plan.entry * 100
    tp_pct = (plan.tp - plan.entry) / plan.entry * 100 if plan.tp > 0 else 0.0
    lines = [
        f"{side_label(s.side)} · <b>{esc(s.symbol)}</b> · {cfg.timeframe}",
        f"<i>{esc(broker_name)}</i>",
        "",
        f"Giriş  <code>{px(plan.entry)}</code>",
        f"Stop   <code>{px(plan.sl)}</code>  ({pct(sl_pct)})",
    ]
    if plan.tp > 0:
        rr = abs(plan.tp - plan.entry) / abs(plan.entry - plan.sl)
        lines.append(f"Hedef  <code>{px(plan.tp)}</code>  ({pct(tp_pct)})  R:R 1:{num(rr, 1)}")
        if cfg.fixed:
            lines.append(f"Sabit şema: hedefte +%{g(cfg.tp_roi_pct)} ROI · stopta -{g(cfg.sl_loss_usdt)}$ (net)")
    else:
        lines += [
            "Stop takibi: her 2s kapanışta Supertrend çizgisine (lehte) taşınır",
            "Çıkış  : 2s mum Supertrend'in ters tarafında kapanınca",
        ]
    lines += [
        f"Likid. ≈ <code>{px(plan.liq_est)}</code>",
        "",
        f"Nominal {money(plan.notional)} USDT · Marjin {money(plan.margin)} USDT ({cfg.leverage}x izole)",
        f"Stopta kayıp ≈ <b>{money(plan.loss_at_sl)} USDT</b>"
        + (f" · Hedefte kâr ≈ {money(plan.notional * (abs(tp_pct) / 100 - 2 * cfg.fee_rate))} USDT" if plan.tp > 0 else ""),
    ]
    if plan.capped_by_leverage:
        lines.append("<i>Nominal, kaldıraç/bakiye tavanına göre sınırlandı.</i>")
    lines.append(f"RSI {num(an.rsi, 1)} · ADX {num(an.adx, 1)} · ATR {pct(an.atr_pct, 2, False)}")
    lines.append("")
    lines += market_block(snap, oi_change)
    for n in an.notes:
        lines.append(f"ℹ️ {esc(n)}")
    if expires_min:
        lines.append(
            f"\n⏳ Onay süresi {expires_min} dk. Fiyat girişten 0,5R'den fazla uzaklaşırsa sinyal geçersiz olur."
        )
    return "\n".join(lines)


def trade_open_text(t: Trade, broker_name: str) -> str:
    return "\n".join(
        [
            f"✅ <b>Pozisyon açıldı</b> · {side_label(t.side)} {esc(t.symbol)}",
            f"<i>{esc(broker_name)}</i>",
            f"Giriş <code>{px(t.entry_price)}</code> · Miktar {qty(t.base_qty)}",
            f"Stop <code>{px(t.sl)}</code> · "
            + (f"Hedef <code>{px(t.tp)}</code>" if t.tp > 0 else "Çıkış: Supertrend dönüşü (iz süren stop)"),
            f"Likid. <code>{px(t.liq_price)}</code> · Nominal {money(t.notional_usdt)} USDT",
            "Stop borsada (sunucu taraflı) tanımlı." if t.mode == "live" else "Simülasyon: borsada emir yok, stopu bot izler.",
        ]
    )


EXIT_TEXT = {  # Trade.exit_reason -> ekranda gorunen neden (Telegram = panel)
    "TP": "hedefe ulaştı", "SL": "stop çalıştı", "IZ-STOP": "takip eden stop çalıştı", "BE": "başabaş stop çalıştı",
    "ST-DONUS": "trend döndü", "MANUEL": "elle kapatıldı", "KORUMA": "koruma kapattı", "ZAMAN": "süre doldu",
}


def exit_text(reason: Optional[str]) -> str:
    return EXIT_TEXT.get(str(reason or "").split(" ")[0], "diğer neden")


ACTION_TEXT = {  # signals.action -> gunluk satiri; yeni kod eklenince tests/test_faz1.py buraya da ister
    "analyzed": "tarandı", "opened": "pozisyon açıldı", "awaiting_confirm": "onay bekliyor", "user_skip": "geçildi",
    "expired": "onay süresi doldu", "risk_reject": "risk kuralı reddetti",
    "skipped_open_position": "zaten açık pozisyon vardı", "skipped_max_positions": "pozisyon sınırı dolu, atlandı",
    "skipped_just_closed": "yeni kapandı, aynı mumda tekrar girilmedi",
    "skipped_dominance": "BTC dominans filtresi eledi", "skipped_guard": "koruma kilidi devredeydi",
    "skipped_blocked": "coin kilitli listede", "skipped_unreconciled": "bot borsayla eşitlenmemişti",
    "open_failed": "emir gerçekleşmedi (hata)", "entry_pending": "giriş emrinin sonucu bekleniyor", "paper_reset": "simülasyon bakiyesi yeniden başlatıldı",
    "dom": "BTC dominansı ölçüldü",
    "panel:approve": "panelden onaylandı", "panel:reject": "panelden geçildi", "panel:close": "panelden kapatma",
    "panel:close_all": "panelden tümünü kapatma", "panel:pause": "panelden duraklatıldı",
    "panel:resume": "panelden sürdürüldü", "panel:auto_on": "oto işlem açıldı", "panel:auto_off": "oto işlem kapatıldı",
    "panel:emergency": "acil durdurma", "panel:unlock": "kasa kilidi açma", "panel:lock": "kasa kilitlendi",
}


def action_text(action: str, detail: object = None) -> str:
    """Gunluk satiri. Panel komutu basarisizsa (detail.ok = False) bunu da soyler."""
    failed = isinstance(detail, dict) and detail.get("ok") is False
    return ACTION_TEXT.get(action, "diğer olay") + (" (başarısız)" if failed else "")


def trade_close_text(t: Trade) -> str:
    from .views import r_mult as _r  # panel ile ayni hesap
    icon = "🟩" if (t.pnl_usdt or 0) >= 0 else "🟥"
    r_mult = _r(t, t.pnl_usdt)
    return "\n".join(
        [
            f"{icon} <b>Pozisyon kapandı</b> · {esc(exit_text(t.exit_reason))} · {side_label(t.side)} {esc(t.symbol)}",
            f"Giriş {px(t.entry_price)} → Çıkış {px(t.exit_price)}",
            f"Net K/Z <b>{usd(t.pnl_usdt)} USDT</b>"
            + (f" ({num(r_mult, 2, True)}R)" if r_mult is not None else "")
            + f" · Komisyon ≈ {money(t.fees_usdt or 0)}",
        ]
    )


def stats_text(trades: Iterable[Trade], title: str) -> str:
    from .views import stats  # panel ile ayni hesap
    st = stats(list(trades))
    if not st["trades"]:
        return f"<b>{esc(title)}</b>\nKapanmış işlem yok."
    pf = "— (kayıp yok)" if st["profit_factor"] is None else num(st["profit_factor"])
    return "\n".join(
        [
            f"<b>{esc(title)}</b>",
            f"İşlem {st['trades']} · Kazanan {st['wins']} · Kaybeden {st['losses']} · İsabet %{num(st['win_rate'], 0)}",
            f"Net K/Z <b>{usd(st['net'])} USDT</b> · Kâr faktörü {pf}",
            f"Ort. kazanç {money(st['avg_win'] or 0)} · Ort. kayıp {num(st['avg_loss'] or 0)}",
            f"Maks. düşüş {money(st['max_dd'])} USDT · Ort. {num(st['avg_r'], 2, True)}R",
        ]
    )


def st_plan_block(pl) -> list:
    """Supertrend: bir sonraki islemin giris/cikis semasi."""
    long_ = pl.side == "long"
    cur = {"long": "🟢 YUKARI", "short": "🔴 AŞAĞI"}.get(pl.current_trend or "", "—")
    where = "üstünde" if long_ else "altında"
    sl_pct = (pl.sl - pl.trigger) / pl.trigger * 100
    lines = [
        "📍 <b>Giriş / çıkış şeması</b>",
        f"Şimdiki trend: {cur} (bu yöndeki giriş fırsatı, dönüş anında verilmişti)",
        "",
        f"<b>Sonraki işlem:</b> {side_label(pl.side)}",
        f"Tetik  : 2s mum <code>{px(pl.trigger)}</code> {where} kapanırsa "
        f"(fiyattan %{num(abs(pl.distance_pct))} uzakta)",
        "Giriş  : tetik mumunun kapanışı (piyasa emri)",
        f"Stop   : ≈ <code>{px(pl.sl)}</code> ({pct(sl_pct)})",
        "Stop takibi: her 2s kapanışta yeni Supertrend çizgisine (yalnızca lehte) taşınır",
        "Çıkış  : 2s mum Supertrend'in ters tarafında kapanınca (sabit hedef yok, kazanan koşar)",
    ]
    if pl.waiting_for:
        lines.append("Ek şart: " + "; ".join(esc(w) for w in pl.waiting_for))
    lines.append("<i>Seviyeler tahminidir; kesin değerler tetik mumunun kapanışında hesaplanır.</i>")
    return lines


def summary_text(rows, tf: str) -> str:
    """/analiz (argumansiz): tum semboller tek mesajda."""
    lines = [f"{'Coin':<5}{'Fiyat':>10}  Trend  Sonraki işlem tetiği"]
    sig = []
    for an in rows:
        base = an.symbol.split("/")[0][:5]
        trend = {"long": "▲", "short": "▼"}.get(an.bias, "–")
        if an.signal:
            nxt = f"SİNYAL {an.signal.side.upper()}"
            sig.append(an.symbol)
        elif an.plan and an.plan.trigger is not None:
            pl = an.plan
            op = ">" if pl.side == "long" else "<"
            nxt = f"{pl.side.upper():<5} {op} {px(pl.trigger)} ({pct(pl.distance_pct, 1)})"
            if pl.waiting_for:
                nxt += " *"
        elif an.plan:
            nxt = f"{an.plan.side.upper()} bölge {px(an.plan.entry)}"
        else:
            nxt = "-"
        lines.append(f"{base:<5}{px(an.close):>10}  {trend:^5}  {nxt}")
    out = [f"🧭 <b>Piyasa özeti</b> · {tf} · son kapanan mum", f"<pre>{esc(chr(10).join(lines))}</pre>"]
    out.append("Tetik: 2s mum bu seviyenin ötesinde kapanırsa giriş. "
               "<i>* = ek şart var (EMA200/filtre)</i>")
    if sig:
        out.append("🔔 Sinyal: " + ", ".join(esc(x) for x in sig))
    out.append("Ayrıntı ve giriş/çıkış şeması: <code>/analiz ETH</code>")
    return "\n".join(out)


# ------------------------------------------------------------------ coin listeleri
_vol = big


def _chg(v) -> str:
    return pct(v, 1)


def top_text(coins, resolver, trading: set, source: str, exchange: str) -> str:
    lines = [f"📈 <b>24s hacme göre Top {len(coins)}</b> · {esc(source)}",
             "<i>stablecoin / altın / wrapped hariç</i>", ""]
    for i, c in enumerate(coins, 1):
        found = resolver(c.symbol)
        if found:
            perp = found[0].split("/")[0]
            mark = "✅ işlemde" if found[0] in trading else "⛔ riskli meme"
            perp_txt = f"{esc(perp)} · {mark}"
        else:
            perp_txt = f"{esc(exchange)} vadelide yok"
        lines.append(f"{i}. <b>{esc(c.symbol)}</b> {_vol(c.volume_24h)} {_chg(c.change_24h)} · {perp_txt}")
    lines.append("")
    lines.append(f"Bot {len(trading)} coini 2s grafikte izliyor (/analiz).")
    return "\n".join(lines)


def meme_text(memes, security: dict, source: str, pending: int) -> str:
    from .coins import LEVEL_ICON, UNKNOWN

    lines = [f"🐸 <b>24s hacme göre Top {len(memes)} meme coin</b> · {esc(source)}", ""]
    for i, m in enumerate(memes, 1):
        rep = security.get(m.id)
        lvl = LEVEL_ICON[rep.level if rep else UNKNOWN]
        chain = esc(m.chain_name) + (f" +{m.other_chains}" if m.other_chains else "")
        lines.append(f"{i}. <b>{esc(m.symbol)}</b> · {chain} · {_vol(m.volume_24h)} {_chg(m.change_24h)} · {lvl}")
    lines.append("")
    if pending:
        lines.append(f"⏳ {pending} coin için güvenlik taraması arka planda sürüyor.")
    lines.append("Ayrıntı: <code>/meme PEPE</code>")
    lines.append("<i>Etiket kontrat ve holder riskini ölçer (rug pull, honeypot, mint/freeze, vergi, "
                 "dağılım, likidite). Fiyat riskini ölçmez: meme coinler çok oynaktır.</i>")
    return "\n".join(lines)


def meme_detail(m, rep) -> str:
    from .coins import LEVEL_ICON, UNKNOWN

    lines = [f"🐸 <b>{esc(m.name)} ({esc(m.symbol)})</b>",
             f"Ağ: {esc(m.chain_name)}" + (f" (+{m.other_chains} ağda daha)" if m.other_chains else "")]
    if m.address:
        lines.append(f"Kontrat: <code>{esc(m.address)}</code>")
    lines.append(f"Fiyat {px(m.price)} · 24s {_chg(m.change_24h)} · hacim {_vol(m.volume_24h)}"
                 + (f" · sıra #{m.rank}" if m.rank else ""))
    lines.append("")
    if rep is None:
        lines.append(LEVEL_ICON[UNKNOWN] + " — güvenlik taraması sırada")
        return "\n".join(lines)
    lines.append(f"<b>Güvenlik: {LEVEL_ICON[rep.level]}</b>")
    facts = []
    if rep.holders:
        facts.append(f"holder {num(rep.holders, 0)}")
    if rep.top10_pct is not None:
        facts.append(f"ilk 10 cüzdan %{num(rep.top10_pct, 0)}")
    if rep.liquidity_usd is not None:
        facts.append(f"DEX likidite {_vol(rep.liquidity_usd)}")
    if rep.age_days is not None:
        facts.append(f"yaş {num(rep.age_days, 0)} gün")
    if facts:
        lines.append(" · ".join(facts))
    for r in rep.reasons:
        icon = "⛔" if rep.level == "RISKLI" and r == rep.reasons[0] else "•"
        lines.append(f"{icon} {esc(r)}")
    if rep.checked_at:
        lines.append(f"<i>Kaynak: {esc(', '.join(rep.sources))} · {ts_str(int(rep.checked_at * 1000))}</i>")
    lines.append("<i>İlk 10 cüzdan oranı borsa, yakım ve kilitli cüzdanlar hariç hesaplanır.</i>")
    return "\n".join(lines)
