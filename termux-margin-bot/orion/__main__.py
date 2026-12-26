"""ORION komut satiri (yalnizca arastirma; emir gondermez).

    python -m orion veri-indir [--coin ALL|CEKIRDEK|BTC,ETH] [--since 2021-01] [--metrics 2026-10] [--workers 4]
    python -m orion kalite [--coin BTC] [--json]
    python -m orion ozellik [--coin ALL|CEKIRDEK|BTC] [--dogrula 5]
    python -m orion etiketle [--coin ALL] [--tam]  # sinyal hafizasi; varsayilan yalnizca yeni kisim
    python -m orion taban [--likidite 20] [--coin ALL] [--fundingsiz]   # E000: iki sema, funding dahil
    python -m orion deneyler [E001]

Veri: data/orion.sqlite3 (ORION_DB ile degistirilebilir). Botun veritabanina dokunmaz.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import statistics
import sys
import time
from pathlib import Path

from . import UNIVERSE
from .data import archive, quality, universe
from .lab.registry import Registry, summary_text

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = Path(__file__).resolve().parent / "experiments" / "registry.jsonl"


def db_path() -> Path:
    return Path(os.environ.get("ORION_DB") or ROOT / "data" / "orion.sqlite3")


def _coins(arg: str, conn=None):
    """ALL = arsivdeki tum kripto USDT vadeliler (listeden cikmislar dahil); CEKIRDEK = sabit 25 coin."""
    a = (arg or "ALL").strip().upper()
    if a == "CEKIRDEK":
        return list(UNIVERSE)
    if a == "ALL":
        if conn is None:
            raise SystemExit("ALL icin veritabani gerekli")
        found = universe.coins(conn)
        if not found:
            raise SystemExit("Coin listesi yok: once `python -m orion veri-indir` calistirin")
        return found
    coins = [c.strip().upper() for c in arg.split(",") if c.strip()]
    bad = [c for c in coins if not c.replace("1000", "").isalnum()]
    if bad:
        raise SystemExit(f"gecersiz coin: {bad}")
    return coins


# Sayacak kaydi arsivde arayan komutlar -> tablo (bos arsivde Python dokumu yerine ne yapilacagi yazilir)
_NEEDS = {**dict.fromkeys(("dakika", "e032", "tetik1dk", "sahte", "k0", "k1", "k2", "k3", "maliyet", "f3", "kanal", "portfoy", "seviye", "tetik", "usta"), "signals"),
          "esneme": "klines"}


def _need(conn, table: str) -> None:
    try:
        ok = conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()  # nosec B608 - tablo adi _NEEDS'ten
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
        ok = None
    if not ok:
        raise SystemExit("Arsiv bos: once `python -m orion veri-indir`" +
                         (", sonra `python -m orion etiketle`" if table == "signals" else "") + " calistirin")


def _online(get, *args, **kw):
    """Ag yoksa Python dokumu yerine tek satir; indirilenler kalir, ayni komut kaldigi yerden surer."""
    try:
        return get(*args, **kw)
    except OSError as e:
        raise SystemExit(f"Binance arsivine ulasilamadi ({getattr(e, 'reason', None) or e}); internet gelince ayni "
                         "komutu yeniden calistirin") from None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m orion")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("veri-indir", help="Binance arsivinden 2s mum, funding (ve istege bagli metrics)")
    f.add_argument("--coin", default="ALL", help="ALL (varsayilan) | CEKIRDEK (25 coin) | BTC,ETH")
    f.add_argument("--since", default="2021-01")
    f.add_argument("--metrics-son", dest="metrics_until", default="", help="metrics bitis gunu (YYYY-MM-DD, dahil)")
    f.add_argument("--metrics", default="", help="bu tarihten (YYYY-MM veya YYYY-MM-DD) itibaren OI/oran verisi")
    f.add_argument("--workers", type=int, default=4)
    f.add_argument("--retry-missing", action="store_true")
    q = sub.add_parser("kalite", help="veri kalitesi raporu")
    q.add_argument("--coin", default="")
    q.add_argument("--json", action="store_true")
    o = sub.add_parser("ozellik", help="Faz 3 davranis olculeri: dagilim + bakis-ileri dogrulamasi")
    o.add_argument("--coin", default="ALL")
    o.add_argument("--dogrula", type=int, default=5, help="bakis-ileri testi yapilacak coin sayisi (BTC dahil)")
    lb = sub.add_parser("etiketle", help="A1 sinyal hafizasi")
    lb.add_argument("--coin", default="ALL")
    lb.add_argument("--tam", action="store_true", help="kismi degil, her coini bastan etiketle")
    tb = sub.add_parser("taban", help="E000 taban cizgisi: sizin sema vs Supertrend (ayni sinyaller)")
    tb.add_argument("--coin", default="ALL")
    tb.add_argument("--fundingsiz", action="store_true", help="funding'i yok say (eski hesapla kiyas icin)")
    tb.add_argument("--likidite", type=float, default=20.0, help="sinyal anindaki 30g ort. gunluk hacim alt siniri (milyon $)")
    d = sub.add_parser("deneyler", help="deney kaydi")
    d.add_argument("id", nargs="?")
    yp = sub.add_parser("yol", help="R2: yol etiketleri (mum mum fiyat yolu + MFE/MAE) ve kapi kontrolu")
    yp.add_argument("--coin", default="ALL")
    yp.add_argument("--likidite", type=float, default=20, help="milyon $ (30 gunluk ortalama hacim)")
    yp.add_argument("--tam", action="store_true", help="tum yollari bastan hesapla")
    yp.add_argument("--kontrol", action="store_true", help="yalnizca kapi: yoldan cikislar = l3 etiketleri")
    yp.add_argument("--ozet", action="store_true", help="MFE/MAE ozeti (YALNIZCA egitim donemi)")
    rp = sub.add_parser("r3", help="R3: cikis ailesi deneyi E017-E021 (on kayit ROADMAP §20)")
    rp.add_argument("--likidite", type=float, default=20, help="milyon $ (30 gunluk ortalama hacim)")
    rp.add_argument("--mc", type=int, default=500, help="portfoy Monte Carlo tekrari")
    rp.add_argument("--egitim", action="store_true", help="yalnizca egitim: secim + PBO (dogrulamaya bakmaz)")
    rp.add_argument("--kaydet", action="store_true", help="sonuclari deney kaydina yaz (motor karari)")
    gp = sub.add_parser("golge", help="R5 (E024): botun gercek ST modu golgesi vs gercek paper (salt okunur)")
    gp.add_argument("--bot-db", default=str(ROOT / "data" / "bot.sqlite3"), help="botun veritabani")
    gp.add_argument("--kaydet", action="store_true", help="durdurma kosulu saglandiysa sonucu kayda yaz (tek bakis)")
    d4p = sub.add_parser("d4", help="D4 (E030): destek yakinligi kuralinin ileriye donuk golgesi (salt okunur)")
    d4p.add_argument("--bot-db", default=str(ROOT / "data" / "bot.sqlite3"), help="botun veritabani")
    d4p.add_argument("--kaydet", action="store_true", help="durdurma kosulu saglandiysa sonucu kayda yaz (tek bakis)")
    mp = sub.add_parser("r4", help="R4: meta-etiketleme E022-E023 (on kayit ROADMAP §22)")
    mp.add_argument("--likidite", type=float, default=20, help="milyon $ (30 gunluk ortalama hacim)")
    mp.add_argument("--mc", type=int, default=500, help="portfoy Monte Carlo tekrari")
    mp.add_argument("--egitim", action="store_true", help="yalnizca egitim: lambda, PBO, kalibrasyon (dogrulamaya bakmaz)")
    mp.add_argument("--kaydet", action="store_true", help="sonuclari deney kaydina yaz (motor karari)")
    dp = sub.add_parser("d2", help="D2: destek/direnc giris filtreleri E025-E027 (on kayit ROADMAP §26)")
    dp.add_argument("--likidite", type=float, default=20, help="milyon $ (30 gunluk ortalama hacim)")
    dp.add_argument("--mc", type=int, default=300, help="portfoy Monte Carlo tekrari")
    dp.add_argument("--kaydet", action="store_true", help="sonuclari deney kaydina yaz (motor karari)")
    d3p = sub.add_parser("d3", help="D3: hedefi dirence bagla E028-E029 (on kayit ROADMAP §28)")
    d3p.add_argument("--likidite", type=float, default=20, help="milyon $ (30 gunluk ortalama hacim)")
    d3p.add_argument("--mc", type=int, default=300, help="portfoy Monte Carlo tekrari")
    d3p.add_argument("--egitim", action="store_true", help="yalnizca egitim: tampon secimi + PBO (dogrulamaya bakmaz)")
    d3p.add_argument("--kaydet", action="store_true", help="sonuclari deney kaydina yaz (motor karari)")
    sub.add_parser("odak", help="odak motoru: kazanc kaniti olan alani one alir (yalniz oneri, docs/orion/ODAK.md)")
    ep = sub.add_parser("e031", help="E031: E027 kurali botun gercek ST modunda (on kayit ROADMAP §31)")
    ep.add_argument("--likidite", type=float, default=20, help="milyon $ (30 gunluk ortalama hacim)")
    ep.add_argument("--mc", type=int, default=300, help="portfoy Monte Carlo tekrari")
    ep.add_argument("--kaydet", action="store_true", help="asama 1 (dogrulama) sonucunu kayda yaz")
    ep.add_argument("--dokunulmaz", action="store_true",
                    help="asama 2: 2026 dokunulmaz testi AC (deney basina bir kez; yalniz kullanici onayiyla)")
    e2 = sub.add_parser("e032", help="E032: E013 ileriye donuk golge (on kayit ROADMAP §34); getiri tek bakista")
    e2.add_argument("--on-kayit", dest="on_kayit", action="store_true", help="on kaydi yaz (bir kez)")
    e2.add_argument("--karar", action="store_true", help="pencere bitip veri tamamsa TEK bakis karari yaz")
    sub.add_parser("maliyet", help="Maliyet dokumu: komisyon/kayma/funding payi (sayim, salt okunur)")
    sub.add_parser("k3", help="K3: evren bandi + kazanma orani haritasi (sayim, salt okunur)")
    f3p = sub.add_parser("f3", help="E047: kesitsel momentum (docs/orion/F3_MOMENTUM.md)")
    f3p.add_argument("--kaydet", action="store_true", help="sonucu kayda yaz (tek bakis)")
    kn = sub.add_parser("kanal", help="E048: iki yonlu tetik K1/K2 (docs/orion/KANAL_PROMPT.md)")
    kn.add_argument("--kaydet", action="store_true", help="sonucu kayda yaz (tek bakis)")
    sh = sub.add_parser("sahte", help="E046: sahte kirilim tahmini + H yolu (docs/orion/SAHTE_PROMPT.md)")
    sh.add_argument("--onbellek", default=str(ROOT / "data" / "orion_1m.sqlite3"), help="1 dk mum onbellek DB")
    sh.add_argument("--kaydet", action="store_true", help="sonucu kayda yaz (tek bakis)")
    t1 = sub.add_parser("tetik1dk", help="T1: tetikte 1 dk kapanis teyidiyle piyasa girisi sayimi (1 dk arsivi indirir)")
    t1.add_argument("--onbellek", default=str(ROOT / "data" / "orion_1m.sqlite3"), help="1 dk mum onbellek DB")
    sub.add_parser("tetik", help="G1: tetikten giris (stop-giris / geri-test limiti) sayimi, salt okunur")
    dk = sub.add_parser("dakika", help="M1: 1 dk dusus + sert donus teyidiyle giris sayimi (1 dk arsivi indirir)")
    dk.add_argument("--onbellek", default=str(ROOT / "data" / "orion_1m.sqlite3"), help="1 dk mum onbellek DB")
    km = sub.add_parser("k2mc", help="K2 sigorta kurallari E037-E039: on kayit ve esli Monte Carlo")
    km.add_argument("--on-kayit", action="store_true", help="E037-E039 on kaydini yaz (TESTING)")
    km.add_argument("--kaydet", action="store_true", help="sonucu kayit defterine yaz (tek bakis)")
    km.add_argument("--mc", type=int, default=300, help="esli Monte Carlo tekrari (on kayit: 300)")
    sub.add_parser("k2", help="K2: portfoy yigilmasi olcumu (sayim, salt okunur)")
    sub.add_parser("k1", help="K1: kilitlerin kacirdigi buyuk kazananlar (sayim, salt okunur)")
    sub.add_parser("usta", help="U1: F1 piramit + F2 boyut kurallari, yalniz egitim donemi sayimi (USTA_PROMPT)")
    k0 = sub.add_parser("k0", help="K0: sapma bekcisinin referans bandini uret (bot/drift_ref.json)")
    k0.add_argument("--yaz", action="store_true", help="bot/drift_ref.json dosyasina yaz")
    k0.add_argument("--pozisyon", type=int, default=9, help="MAX_OPEN_POSITIONS (botla ayni olmali)")
    k0.add_argument("--bakiye", type=float, default=3000.0, help="PAPER_START_EQUITY")
    e6 = sub.add_parser("e036", help="E036: 2026 sema karsilastirmasi (on kayit ROADMAP §37), tek bakis")
    e6.add_argument("--on-kayit", dest="on_kayit", action="store_true", help="on kaydi yaz (bir kez)")
    e6.add_argument("--dokunulmaz", action="store_true", help="2026'yi AC ve karar ver (bir kez; kullanici onayiyla)")
    e6.add_argument("--mc", type=int, default=300)
    yo = sub.add_parser("yon", help="Y1-Y2: piyasa yonunde islem E033-E035 (docs/orion/YON_PROMPT.md)")
    yo.add_argument("--egitim", action="store_true", help="Y1: yalniz egitim betimlemesi (dogrulama gosterilmez)")
    yo.add_argument("--on-kayit", dest="on_kayit", action="store_true", help="E033-E035 on kaydini yaz (bir kez)")
    yo.add_argument("--kaydet", action="store_true", help="Y2 dogrulama sonucunu kayda yaz")
    yo.add_argument("--likidite", type=float, default=20)
    yo.add_argument("--mc", type=int, default=300)
    dfp = sub.add_parser("defter", help="research/experiments.csv'yi deney kaydindan yeniden yaz (research/AGENT.md)")
    dfp.add_argument("--cikti", default=str(ROOT / "research" / "experiments.csv"))
    f4p = sub.add_parser("f4", help="F4/E045: coinin gunluk ST yonuyle hizali sinyaller (research/AGENT.md)")
    f4p.add_argument("--on-kayit", dest="on_kayit", action="store_true", help="on kaydi yaz (bir kez)")
    f4p.add_argument("--likidite", type=float, default=20, help="milyon $ (30 gunluk ortalama hacim)")
    f4p.add_argument("--mc", type=int, default=300, help="portfoy Monte Carlo tekrari (on kayit: 300)")
    f4p.add_argument("--kaydet", action="store_true", help="sonucu kayda yaz (tek bakis)")
    es = sub.add_parser("esneme", help="E043: Supertrend esneme payi %1 (docs/orion/ESNEME_PROMPT.md)")
    es.add_argument("--on-kayit", dest="on_kayit", action="store_true", help="E043 on kaydini yaz (bir kez)")
    es.add_argument("--dogrulama", action="store_true", help="dogrulama donemini de ac (on kayittan sonra, bir kez)")
    es.add_argument("--kaydet", action="store_true", help="dogrulama sonucunu kayda yaz")
    e44 = sub.add_parser("e044", help="E044: esneme payi 0,1 x ATR ileriye donuk golge (botun DB'sini salt okur)")
    e44.add_argument("--bot-db", default=str(ROOT / "data" / "bot.sqlite3"), help="botun veritabani")
    e44.add_argument("--on-kayit", dest="on_kayit", action="store_true", help="E044 on kaydini yaz (bir kez)")
    e44.add_argument("--karar", action="store_true", help="hazirlik doluysa tek bakis + kayda yaz")
    dm = sub.add_parser("dominans", help="B1-B2: BTC + BTC.D matrisi E041-E042 (docs/orion/DOMINANS_PROMPT.md)")
    dm.add_argument("--egitim", action="store_true", help="B1: yalniz egitim betimlemesi (dogrulama gosterilmez)")
    dm.add_argument("--on-kayit", dest="on_kayit", action="store_true", help="E041-E042 on kaydini yaz (bir kez)")
    dm.add_argument("--kaydet", action="store_true", help="B2 dogrulama sonucunu kayda yaz")
    dm.add_argument("--likidite", type=float, default=20)
    dm.add_argument("--mc", type=int, default=300)
    sp = sub.add_parser("seviye", help="D1: destek/direnc olculeri, bakis-ileri testi + yalniz egitim dagilimi")
    sp.add_argument("--likidite", type=float, default=20, help="milyon $ (30 gunluk ortalama hacim)")
    sp.add_argument("--json", action="store_true")
    pp = sub.add_parser("portfoy", help="R1: portfoy simulasyonu (9 pozisyon, kilitler, Monte Carlo)")
    pp.add_argument("--sema", default="fx,st", help="fx (sizin sema), st (Supertrend) ya da ikisi")
    pp.add_argument("--bolum", default="egitim,dogrulama", help="egitim, dogrulama (2026 kilitli)")
    pp.add_argument("--likidite", type=float, default=20, help="milyon $ (30 gunluk ortalama hacim)")
    pp.add_argument("--mc", type=int, default=500, help="Monte Carlo tekrar sayisi (0 = yok)")
    pp.add_argument("--baslangic", type=float, default=3000)
    pp.add_argument("--min-bakiye", dest="min_bakiye", type=float, default=2000, help="telefondaki MIN_EQUITY_USDT")
    pp.add_argument("--devam", default="ertesi_gun", help="seri kilidinden sonra: ertesi_gun | hemen | yok")
    pp.add_argument("--komisyon", type=float, default=1.0, help="stres: komisyon carpani")
    pp.add_argument("--fundingsiz", action="store_true")
    pp.add_argument("--kaydet", default="", help="sonucu bu deneye referans olcum olarak yaz (or. E016)")
    tp = sub.add_parser("topla", help="T2: Binance/OKX/Bybit trader oranlarini topla (saatlik calistirin)")
    tp.add_argument("--coin", default="CEKIRDEK")
    tp.add_argument("--borsa", default="binance,okx,bybit")
    tp.add_argument("--durum", action="store_true", help="yalnizca biriken veriyi goster")
    a3p = sub.add_parser("a3", help="A3 deneyleri E001 E002 E004 E006 (varsayilan yalnizca gosterir)")
    a3p.add_argument("--t1", action="store_true", help="T1 trader deneyleri E010-E012 (metrics gerekir)")
    a3p.add_argument("--takip", action="store_true", help="takip deneyleri E013-E015 (2026 onayi zorunlu)")
    a3p.add_argument("--coin", default="ALL")
    a3p.add_argument("--likidite", type=float, default=20.0, help="sinyal anindaki 30g ort. gunluk hacim, M$")
    a3p.add_argument("--kaydet", action="store_true", help="sonuclari deney kaydina yaz (yalnizca kaydi tutan makinede)")
    rp = sub.add_parser("rapor", help="12 baslikli deney raporu")
    rp.add_argument("id")
    ds = sub.add_parser("durum", help="deney durumunu degistir (insan); kapilar motor tarafindan denetlenir")
    ds.add_argument("id")
    ds.add_argument("yeni", help="TESTING | FAILED | REJECTED | PROMISING | SHADOW_TESTING | PAPER_TRADING | "
                                 "APPROVED_FOR_HUMAN_REVIEW")
    ds.add_argument("--not", dest="note", default="", help="gerekce (TESTING disinda zorunlu)")
    yr = sub.add_parser("yorum", help="rapora insan yorumu ekle")
    yr.add_argument("id")
    yr.add_argument("baslik", help="soru|hipotez|kanit|veri|yontem|taban|sonuclar|risk|zayiflik|sonuc|sonraki|durum")
    yr.add_argument("metin")
    a = ap.parse_args(argv)
    if a.cmd == "e044":  # yalnizca botun veritabanini okur; ORION arsivine dokunmaz
        from .lab import e044
        reg = Registry(REGISTRY)
        if a.on_kayit:
            print("on kayit: " + e044.preregister(reg))
            return 0
        p = Path(a.bot_db)
        if not p.exists():
            raise SystemExit(f"Botun veritabani yok: {p}")
        conn_b = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
        try:
            d = e044.load(conn_b)
        except sqlite3.Error as e:
            raise SystemExit(f"tol_shadow okunamadi ({e}); golge henuz baslamadi mi, bot guncel mi?")
        finally:
            conn_b.close()
        print(e044.record(reg, d) if a.karar else e044.text(d))
        return 0
    if a.cmd == "golge":  # yalnizca botun veritabanini okur; ORION arsivine dokunmaz
        return golge_cmd(a)
    if a.cmd == "odak":  # yalnizca deney kaydini okur
        from .lab import focus
        print(focus.text(focus.analyze(Registry(REGISTRY).experiments())))
        return 0
    if a.cmd == "d4":  # yalnizca botun veritabanini okur
        return d4_cmd(a)

    if a.cmd == "deneyler":
        print(summary_text(Registry(REGISTRY).experiments(), a.id))
        return 0
    if a.cmd in ("rapor", "durum", "yorum"):
        from .lab import report
        from .lab.registry import RegistryError
        reg = Registry(REGISTRY)
        try:
            if a.cmd == "durum":
                reg.set_status(a.id, a.yeni.upper(), a.note, actor="insan")
                print(f"{a.id} -> {a.yeni.upper()} kaydedildi")
            elif a.cmd == "yorum":
                reg.add_comment(a.id, a.baslik, a.metin, actor="insan")
                print("yorum eklendi")
            else:
                print(report.build(reg.get(a.id)))
        except RegistryError as e:
            print(f"HATA: {e}")
            return 1
        return 0
    conn = archive.connect(db_path())
    if a.cmd in _NEEDS and not getattr(a, "on_kayit", False):
        _need(conn, _NEEDS[a.cmd])
    if a.cmd == "veri-indir":
        kinds = ["klines", "funding"] + (["metrics"] if a.metrics else [])
        t0 = time.time()
        workers = min(max(a.workers, 1), 8)
        if (a.coin or "ALL").upper() == "ALL":
            u = _online(universe.refresh, conn, archive.http_text)
            print(f"arsivde {u['pairs']} USDT vadeli: kripto {u['coin']}, kripto-disi {u['noncrypto']} "
                  f"(Binance siniflandirmasi {'alindi' if u['exchange_info'] else 'ALINAMADI, elle liste kullanildi'})",
                  flush=True)
        coins = _coins(a.coin, conn)
        print(f"{len(coins)} coin icin arsiv dosya listesi aliniyor...", flush=True)
        listed = _online(universe.listings, conn, coins, archive.http_text, workers=workers,
                         progress=lambda m: print(m, flush=True))
        st = archive.fetch(conn, coins, since=a.since, kinds=kinds, metrics_since=a.metrics or None,
                           metrics_until=a.metrics_until or None, workers=workers, retry_missing=a.retry_missing, listed=listed,
                           progress=lambda s: print(s, flush=True))
        print(f"bitti {time.time() - t0:.0f} sn: {st}  ->  {db_path()}")
        return 1 if st["error"] else 0
    if a.cmd == "etiketle":
        from .lab import labels
        t0 = time.time()
        st = labels.build(conn, _coins(a.coin, conn), progress=lambda m: print(m, flush=True), full=a.tam)
        print(f"bitti {time.time() - t0:.0f} sn: {st}")
        return 0
    if a.cmd == "taban":
        from .lab import baseline
        coins = None if (a.coin or "ALL").upper() == "ALL" else _coins(a.coin, conn)
        info: dict = {}
        recs = baseline.load(conn, min_qv=a.likidite * 1e6, symbols=coins, with_funding=not a.fundingsiz, stats=info)
        if not recs:
            print("Sinyal yok: once `python -m orion etiketle` calistirin")
            return 1
        rep = baseline.report(recs)
        rep["no_funding"] = info.get("no_funding", 0)
        print(baseline.text(rep, f"E000 taban cizgisi · likidite >= {a.likidite:g}M$ · "
                                 f"funding {'YOK SAYILDI' if a.fundingsiz else 'DAHIL'} · dokunulmaz test (2026) KILITLI"))
        return 0
    if a.cmd == "a3":
        return a3_cmd(conn, a)
    if a.cmd == "topla":
        return topla_cmd(conn, a)
    if a.cmd == "portfoy":
        return portfoy_cmd(conn, a)
    if a.cmd == "yol":
        return yol_cmd(conn, a)
    if a.cmd == "r3":
        return r3_cmd(conn, a)
    if a.cmd == "r4":
        return r4_cmd(conn, a)
    if a.cmd == "dakika":
        from .lab import dakika
        cache = sqlite3.connect(a.onbellek)
        try:
            print(dakika.text(dakika.run(conn, cache, progress=lambda m: print(m, flush=True))))
        finally:
            cache.close()
        return 0
    if a.cmd == "sahte":
        return sahte_cmd(conn, a)
    if a.cmd == "f3":
        return f3_cmd(conn, a)
    if a.cmd == "kanal":
        return kanal_cmd(conn, a)
    if a.cmd == "tetik1dk":
        from .lab import tetik1dk
        cache = sqlite3.connect(a.onbellek)
        out = tetik1dk.run(conn, cache, progress=lambda m: print(m, flush=True))
        print(tetik1dk.text(out))
        (db_path().parent / "orion_tetik1dk.json").write_text(json.dumps(out, ensure_ascii=False, default=str),
                                                              encoding="utf-8")
        return 0
    if a.cmd == "tetik":
        from .lab import tetik
        print(tetik.text(tetik.run(conn, progress=lambda m: print(m, flush=True))))
        return 0
    if a.cmd == "maliyet":
        from .lab import maliyet
        print(maliyet.text(maliyet.run(conn)))
        return 0
    if a.cmd == "k3":
        from .lab import k3
        print(k3.text(k3.run(conn, progress=lambda m: print(m, flush=True))))
        return 0
    if a.cmd == "k2mc":
        from .lab import k2mc
        reg = Registry(REGISTRY)
        if a.on_kayit:
            print("on kayit: " + ", ".join(k2mc.preregister(reg)))
            return 0
        for eid in k2mc.FAMILY:
            if reg.get(eid)["status"] != "TESTING" or reg.get(eid).get("results"):
                raise SystemExit(f"{eid} {reg.get(eid)['status']}: zaten degerlendirildi (tek bakis)")
        if a.kaydet and a.mc != k2mc.REPS:
            raise SystemExit(f"kayit yalniz on kayitli tekrar sayisiyla ({k2mc.REPS})")
        out = k2mc.run(conn, a.mc, progress=lambda m: print(m, flush=True))
        print(k2mc.text(out))
        if a.kaydet:
            print("\n".join(k2mc.record(reg, out)))
        return 0
    if a.cmd == "k2":
        from .lab import k2
        print(k2.text(k2.run(conn, progress=lambda m: print(m, flush=True))))
        return 0
    if a.cmd == "k1":
        from .lab import k1
        print(k1.text(k1.run(conn, progress=lambda m: print(m, flush=True))))
        return 0
    if a.cmd == "usta":
        from .lab import usta
        print(usta.text(usta.run(conn, progress=lambda m: print(m, flush=True))))
        return 0
    if a.cmd == "k0":
        from .lab import k0
        ref = k0.build(conn, progress=lambda m: print(m, flush=True), max_positions=a.pozisyon, start_equity=a.bakiye)
        print(f"{ref['trades']} islem, ort {ref['mean_r']:+.3f}R")
        for n, g in ref["grid"].items():
            print(f"  N={n:>3}: kumulatif R %5 {g['cum_r']['p05']:+.1f} · medyan {g['cum_r']['p50']:+.1f} · %95 "
                  f"{g['cum_r']['p95']:+.1f} · dusus %95 {g['dd_r']['p95']:.1f}R · seri %95 {g['streak']['p95']:.0f}")
        if a.yaz:
            print(f"yazildi: {k0.write(ref)}")
        return 0
    if a.cmd == "e036":
        return e036_cmd(conn, a)
    if a.cmd == "yon":
        return yon_cmd(conn, a)
    if a.cmd == "dominans":
        return dom_cmd(conn, a)
    if a.cmd == "f4":
        return f4_cmd(conn, a)
    if a.cmd == "defter":
        from .lab import defter
        out = Path(a.cikti)
        out.parent.mkdir(parents=True, exist_ok=True)
        exps = Registry(REGISTRY).experiments()
        out.write_text(defter.to_csv(exps), encoding="utf-8")
        print(f"{len(exps)} deney -> {out}")
        return 0
    if a.cmd == "esneme":
        from .lab import esneme
        reg = Registry(REGISTRY)
        if a.on_kayit:
            print("on kayit: " + esneme.preregister(reg))
            return 0
        if a.dogrulama and reg.get(esneme.EID)["status"] not in ("RESEARCHING", "TESTING"):
            raise SystemExit(f"E043 {reg.get(esneme.EID)['status']}: dogrulama zaten kayitli")
        out = esneme.run(conn, ("egitim", "dogrulama") if a.dogrulama else ("egitim",),
                         progress=lambda m: print(m, flush=True))
        print(esneme.text(out))
        if a.dogrulama and a.kaydet:
            st, why = esneme.record(reg, out)
            print(f"E043: kayda yazildi -> {st} ({why})")
        return 0
    if a.cmd == "e032":
        from .lab import e032
        reg = Registry(REGISTRY)
        if a.on_kayit:
            print(e032.preregister(reg))
        if a.karar:
            print(e032.decide(conn, reg))
        print(e032.text(e032.coverage(conn, reg), reg.get(e032.EID)))
        return 0
    if a.cmd == "e031":
        return e031_cmd(conn, a)
    if a.cmd == "d3":
        return d3_cmd(conn, a)
    if a.cmd == "d2":
        return d2_cmd(conn, a)
    if a.cmd == "seviye":
        from .lab import d1
        r = d1.run(conn, a.likidite * 1e6, progress=lambda m: print(m, flush=True))
        print(json.dumps(r, ensure_ascii=False, indent=1) if a.json else d1.text(r))
        return 1 if r["leak_errors"] else 0
    if a.cmd == "ozellik":
        return features_cmd(conn, _coins(a.coin, conn), max(1, a.dogrula))
    rep = quality.report(conn, _coins(a.coin, conn) if a.coin else None)
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    else:
        print(quality.report_text(rep))
    return 1 if rep["counts"].get("SORUNLU") else 0


def d4_cmd(a) -> int:
    from .lab import d4
    r = d4.read(Path(a.bot_db))
    print(d4.text(r))
    if a.kaydet and r is not None:
        print(d4.record(Registry(REGISTRY), r))
    return 0


def golge_cmd(a) -> int:
    from .lab import shadow5
    reg = Registry(REGISTRY)
    r5 = shadow5.read(Path(a.bot_db))
    print(shadow5.text(r5))
    if not a.kaydet or r5 is None:
        return 0
    res = shadow5.record(reg, r5)
    print(res)
    return 0


def r4_cmd(conn, a) -> int:
    from .lab import meta
    t0 = time.time()
    if a.egitim:
        for eid, m in meta.train_only(conn, a.likidite * 1e6).items():
            c = m["calib_train_wf"]
            print(f"{eid}: egitim n={m['n_train']} lambda={m['lambda']:g} CV {m['cv_logloss']} PBO {m['pbo']['pbo']:.3f} "
                  f"AUC(ileriye yuruyen) {c['auc']:.3f} Brier {c['brier']:.4f} vs {c['brier_base']:.4f}")
            print("   katsayilar:", {k: round(v, 3) for k, v in m["coef"].items()})
        print(f"{time.time() - t0:.0f} sn · dogrulamaya bakilmadi")
        return 0
    reg = Registry(REGISTRY)
    for eid in meta.FAMILY:
        if reg.get(eid)["status"] not in ("RESEARCHING", "TESTING"):
            raise SystemExit(f"{eid} {reg.get(eid)['status']}: R4 zaten kayitli; yeniden calistirma veri butcesini bozar")
    res = meta.run(conn, a.likidite * 1e6, a.mc, progress=lambda m: print(m, flush=True))
    print(meta.text(res))
    path = db_path().parent / "orion_r4.json"
    path.write_text(json.dumps(res, ensure_ascii=False, sort_keys=True, default=str), encoding="utf-8")
    print(f"bitti {time.time() - t0:.0f} sn · ayrintili sonuc: {path}")
    if not a.kaydet:
        print("Kayda yazilmadi (--kaydet yok).")
        return 0
    for eid in meta.FAMILY:
        r = res[eid]
        if reg.get(eid)["status"] == "RESEARCHING":
            reg.set_status(eid, "TESTING", "R4 motoru", actor="motor")
        reg.add_result(eid, r)
        st, why = r["decision"]
        if st == "PROMISING" and str(reg.get(eid).get("holdout_required", "")).strip() == "evet":
            reg.open_holdout(eid, "dogrulamada R4 kapisi gecildi; on kayitli 2026 testi")
            h = meta.holdout(conn, eid, a.likidite * 1e6)
            h["checks"] = r["checks"]
            reg.add_result(eid, h)
            st, why = ("PROMISING", "dogrulama + dokunulmaz test tuttu") if h["holdout_ok"] else \
                ("FAILED", "dokunulmaz testte tutmadi: " + "; ".join(h["holdout_fails"]))
            print(f"{eid} dokunulmaz test: {'TUTTU' if h['holdout_ok'] else 'TUTMADI'} {'; '.join(h['holdout_fails'])}")
        reg.set_status(eid, st, why, actor="motor")
        print(f"{eid}: kayda yazildi -> {st}")
    return 0


def e031_cmd(conn, a) -> int:
    from .lab import e031
    reg = Registry(REGISTRY)
    eid = e031.EID
    exp = reg.get(eid)
    if a.dokunulmaz:
        st1 = [r for r in exp.get("results", []) if r.get("split") == "dogrulama"]
        if exp["status"] != "TESTING" or not st1 or st1[-1]["decision"][0] != "TESTING":
            raise SystemExit(f"{eid} {exp['status']}: asama 1 gecilip kayda yazilmadan 2026 acilmaz")
        if exp["holdout"]:
            raise SystemExit(f"{eid}: 2026 zaten acildi (deney basina bir kez)")
        cov = e031.coverage(conn, a.likidite * 1e6)
        print(f"2026 kapsama: {cov['known']}/{cov['n']} sinyalde olcu var (%{100 * cov['share']:.1f})")
        if not cov["ok"]:
            raise SystemExit("kapsama %95'in altinda: 2026 ACILMADI")
        reg.open_holdout(eid, "asama 1 gecildi; kullanici onayiyla 2026 bir kez acildi")
        h = e031.stage2(conn, a.likidite * 1e6)
        h["checks"] = st1[-1]["checks"]
        reg.add_result(eid, h)
        from .lab import evaluate as E
        fails = E.gate_failures(reg.get(eid), "PROMISING")
        st, why = ("PROMISING", "dogrulama + 2026 tuttu (yalniz golge adayligi)") if h["holdout_ok"] and not fails else \
            ("FAILED", "; ".join(h["holdout_fails"] + fails))
        reg.set_status(eid, st, why, actor="motor")
        v = h.get("stats") or {}
        print(f"2026: hepsi n={v.get('n_all')} · tutulan n={v.get('n_kept')} · fark {v.get('delta')} %95 {v.get('delta_ci')}")
        print(f"{eid}: {st} · {why}")
        return 0
    if exp["status"] not in ("RESEARCHING", "TESTING") or any(r.get("split") == "dogrulama" for r in exp.get("results", [])):
        raise SystemExit(f"{eid} {exp['status']}: asama 1 zaten kayitli; yeniden calistirma veri butcesini bozar")
    r = e031.stage1(conn, a.likidite * 1e6, a.mc, progress=lambda m: print(m, flush=True))
    print(e031.text(r))
    if not a.kaydet:
        print("Kayda yazilmadi (--kaydet yok).")
        return 0
    if exp["status"] == "RESEARCHING":
        reg.set_status(eid, "TESTING", "E031 motoru", actor="motor")
    reg.add_result(eid, r)
    st, why = r["decision"]
    if st != "TESTING":
        reg.set_status(eid, st, why, actor="motor")
    print(f"{eid}: kayda yazildi -> {st}")
    return 0


def d3_cmd(conn, a) -> int:
    from .lab import d3
    t0 = time.time()
    if a.egitim:
        out = d3.run(conn, a.likidite * 1e6, 0, progress=lambda m: print(m, flush=True), train_only=True)
        print(d3.text(out))
        print(f"{time.time() - t0:.0f} sn · dogrulamaya bakilmadi")
        return 0
    reg = Registry(REGISTRY)
    for eid in d3.FAMILY:
        if reg.get(eid)["status"] not in ("RESEARCHING", "TESTING"):
            raise SystemExit(f"{eid} {reg.get(eid)['status']}: D3 zaten kayitli; yeniden calistirma veri butcesini bozar")
    out = d3.run(conn, a.likidite * 1e6, a.mc, progress=lambda m: print(m, flush=True))
    print(d3.text(out))
    path = db_path().parent / "orion_d3.json"
    path.write_text(json.dumps(out, ensure_ascii=False, sort_keys=True, default=str), encoding="utf-8")
    print(f"bitti {time.time() - t0:.0f} sn · ayrintili sonuc: {path}")
    if out["counts"]["label_mismatch"] or out["counts"]["base_mismatch"]:
        print("UYARI: yol tekrari etiketle uyusmadi; kayda yazilmaz.")
        return 1
    if not a.kaydet:
        print("Kayda yazilmadi (--kaydet yok).")
        return 0
    for eid in d3.FAMILY:
        r = out["results"][eid]
        if reg.get(eid)["status"] == "RESEARCHING":
            reg.set_status(eid, "TESTING", "D3 motoru", actor="motor")
        reg.add_result(eid, r)
        st, why = r["decision"]
        reg.set_status(eid, st, why, actor="motor")
        print(f"{eid}: kayda yazildi -> {st}")
    return 0


def e036_cmd(conn, a) -> int:
    from .lab import e036
    reg = Registry(REGISTRY)
    if a.on_kayit:
        e036.preregister(reg)
        print(f"{e036.EID} on kaydi yazildi (TESTING)")
    exp = reg.get(e036.EID)
    if exp["holdout"]:
        print(f"{e036.EID}: 2026 zaten acildi; yeniden calistirilmaz (tek bakis)")
        return 0
    col = e036.collect(conn, progress=lambda m: None)
    cov = e036.coverage(col)
    print(f"kapsam (sonucsuz): {cov['usable']}/{cov['seen']} likit sinyal hesaplanabilir (%{100 * cov['share']:.1f}) "
          f"· sayilar {cov['counts']}")
    if not a.dokunulmaz:
        print("2026 acilmadi (--dokunulmaz yok).")
        return 0
    if exp["status"] != "TESTING":
        raise SystemExit(f"{e036.EID} {exp['status']}: 2026 acilmaz")
    if not cov["ok"]:
        raise SystemExit(f"kapsam %{100 * cov['share']:.1f} < %{100 * e036.MIN_COVERAGE:.0f} ya da etiket uyusmazligi: "
                         "2026 acilmaz (veri butcesi bosa gitmesin)")
    reg.open_holdout(e036.EID, "kullanici onayi 23.12.2026: sema karsilastirmasi 2026 tek bakis")
    out = e036.run(conn, col, a.mc, progress=lambda m: print(m, flush=True))
    print(e036.text(out))
    print(e036.record(reg, out))
    return 0


def dom_cmd(conn, a) -> int:
    from .lab import dom
    reg = Registry(REGISTRY)
    if a.on_kayit:
        print("on kayit: " + ", ".join(dom.preregister(reg)))
        return 0
    if a.egitim:
        col = dom.collect(conn, a.likidite * 1e6, progress=lambda m: None)
        print(dom.training_text(dom.describe_training(col["recs"])))
        return 0
    for eid in dom.FAMILY:
        if reg.get(eid)["status"] not in ("RESEARCHING", "TESTING"):
            raise SystemExit(f"{eid} {reg.get(eid)['status']}: B2 zaten kayitli; yeniden calistirma veri butcesini bozar")
    t0 = time.time()
    out = dom.run(conn, a.likidite * 1e6, a.mc, progress=lambda m: print(m, flush=True))
    print(dom.text(out))
    path = db_path().parent / "orion_dominans.json"
    path.write_text(json.dumps(out, ensure_ascii=False, sort_keys=True, default=str), encoding="utf-8")
    print(f"bitti {time.time() - t0:.0f} sn · ayrintili sonuc: {path}")
    if not a.kaydet:
        print("Kayda yazilmadi (--kaydet yok).")
        return 0
    for eid in dom.FAMILY:
        r = out["results"][eid]
        if reg.get(eid)["status"] == "RESEARCHING":
            reg.set_status(eid, "TESTING", "B2 motoru", actor="motor")
        reg.add_result(eid, r)
        st, why = r["decision"]
        reg.set_status(eid, st, why, actor="motor")
    return 0


def f3_cmd(conn, a) -> int:
    from .lab import f3
    reg = Registry(REGISTRY)
    if reg.get(f3.EID)["status"] not in ("RESEARCHING", "TESTING"):
        raise SystemExit(f"{f3.EID} {reg.get(f3.EID)['status']}: sonuc zaten kayitli; yeniden calistirma veri butcesini bozar")
    t0 = time.time()
    out = f3.run(conn, progress=lambda m: print(m, flush=True))
    print(f3.text(out))
    path = db_path().parent / "orion_f3.json"
    path.write_text(json.dumps(out, ensure_ascii=False, sort_keys=True, default=str), encoding="utf-8")
    print(f"bitti {time.time() - t0:.0f} sn · ayrintili sonuc: {path}")
    if not a.kaydet:
        print("Kayda yazilmadi (--kaydet yok).")
        return 0
    if reg.get(f3.EID)["status"] == "RESEARCHING":
        reg.set_status(f3.EID, "TESTING", "f3 motoru", actor="motor")
    st, why = out["decision"]
    reg.add_result(f3.EID, {"kind": "kural", "split": "dogrulama" if out["stage2"] else "egitim",
                            "checks": out["checks"], "stage1": out["stage1"], "stage2": out["stage2"],
                            "decision": [st, why], "rule": "haftalik 14 gun momentum ust/alt beste bir, piyasa notr"})
    reg.set_status(f3.EID, st, why, actor="motor")
    return 0


def kanal_cmd(conn, a) -> int:
    from .lab import kanal_run as KR
    reg = Registry(REGISTRY)
    if reg.get(KR.EID)["status"] not in ("RESEARCHING", "TESTING"):
        raise SystemExit(f"{KR.EID} {reg.get(KR.EID)['status']}: sonuc zaten kayitli; yeniden calistirma veri butcesini bozar")
    if not a.kaydet:
        raise SystemExit("E048 tek bakis: yalniz --kaydet ile calisir (sonuc gorulup kayit atlanamaz)")
    t0 = time.time()
    if reg.get(KR.EID)["status"] == "RESEARCHING":
        reg.set_status(KR.EID, "TESTING", "kanal motoru", actor="motor")
    out = KR.run(conn, progress=lambda m: print(m, flush=True))
    print(KR.text(out))
    path = db_path().parent / "orion_kanal.json"
    path.write_text(json.dumps(out, ensure_ascii=False, sort_keys=True, default=str), encoding="utf-8")
    print(f"bitti {time.time() - t0:.0f} sn · ayrintili sonuc: {path}")
    st, why = out["decision"]
    keep = ("n", "mean", "ci", "total", "win", "top10", "fee2_mean", "long")
    s1 = {arm: {k: {f: v.get(f) for f in keep} for k, v in out["arms"][arm].items() if isinstance(v, dict)}
          for arm in KR.ARMS}
    reg.add_result(KR.EID, {"kind": "kural", "split": "dogrulama" if out["stage2"] else "egitim",
                            "checks": out["checks"], "stage1": s1,
                            "stage2": {k: {f: v.get(f) for f in keep + ("quarters", "fails")} for k, v in out["stage2"].items()},
                            "decision": [st, why], "rule": "K1 ST iki yonlu EMA200 suzgecsiz; K2 84 mum kanal kirilimi stop-giris"})
    reg.set_status(KR.EID, st, why, actor="motor")
    return 0


def sahte_cmd(conn, a) -> int:
    from .lab import sahte
    reg = Registry(REGISTRY)
    if reg.get(sahte.EID)["status"] not in ("RESEARCHING", "TESTING"):
        raise SystemExit(f"{sahte.EID} {reg.get(sahte.EID)['status']}: sonuc zaten kayitli; yeniden calistirma veri butcesini bozar")
    t0 = time.time()
    out = sahte.run(conn, sqlite3.connect(a.onbellek), progress=lambda m: print(m, flush=True))
    print(sahte.text(out))
    path = db_path().parent / "orion_sahte.json"
    path.write_text(json.dumps(out, ensure_ascii=False, sort_keys=True, default=str), encoding="utf-8")
    print(f"bitti {time.time() - t0:.0f} sn · ayrintili sonuc: {path}")
    if not a.kaydet:
        print("Kayda yazilmadi (--kaydet yok).")
        return 0
    if reg.get(sahte.EID)["status"] == "RESEARCHING":
        reg.set_status(sahte.EID, "TESTING", "sahte motoru", actor="motor")
    st, why = out["decision"]
    res = {"kind": "kural", "split": "dogrulama" if out["stage2"] else "egitim", "checks": out["checks"],
           "stage1": out["stage1"], "stage2": out["stage2"], "decision": [st, why],
           "rule": "H: 1 dk teyitte p >= esik ise erken gir, degilse 2s kapanisi bekle (L2 lojistik, 9 olcu b1)"}
    reg.add_result(sahte.EID, res)
    reg.set_status(sahte.EID, st, why, actor="motor")
    return 0


def f4_cmd(conn, a) -> int:
    from .lab import f4
    reg = Registry(REGISTRY)
    if a.on_kayit:
        print("on kayit: " + f4.preregister(reg))
        return 0
    if reg.get(f4.EID)["status"] not in ("RESEARCHING", "TESTING"):
        raise SystemExit(f"{f4.EID} {reg.get(f4.EID)['status']}: sonuc zaten kayitli; yeniden calistirma veri butcesini bozar")
    t0 = time.time()
    out = f4.run(conn, a.likidite * 1e6, a.mc, progress=lambda m: print(m, flush=True))
    f4.finalize(out["result"], a.likidite * 1e6)
    print(f4.text(out))
    path = db_path().parent / "orion_f4.json"
    path.write_text(json.dumps(out, ensure_ascii=False, sort_keys=True, default=str), encoding="utf-8")
    print(f"bitti {time.time() - t0:.0f} sn · ayrintili sonuc: {path}")
    if not a.kaydet:
        print("Kayda yazilmadi (--kaydet yok).")
        return 0
    r = out["result"]
    if reg.get(f4.EID)["status"] == "RESEARCHING":
        reg.set_status(f4.EID, "TESTING", "F4 motoru", actor="motor")
    reg.add_result(f4.EID, r)
    st, why = r["decision"]
    reg.set_status(f4.EID, st, why, actor="motor")
    return 0


def yon_cmd(conn, a) -> int:
    from .lab import yon
    reg = Registry(REGISTRY)
    if a.on_kayit:
        print("on kayit: " + ", ".join(yon.preregister(reg)))
        return 0
    if a.egitim:
        col = yon.collect(conn, a.likidite * 1e6, progress=lambda m: None)
        print(yon.training_text(yon.describe_training(col["recs"])))
        return 0
    for eid in yon.FAMILY:
        if reg.get(eid)["status"] not in ("RESEARCHING", "TESTING"):
            raise SystemExit(f"{eid} {reg.get(eid)['status']}: Y2 zaten kayitli; yeniden calistirma veri butcesini bozar")
    t0 = time.time()
    out = yon.run(conn, a.likidite * 1e6, a.mc, progress=lambda m: print(m, flush=True))
    print(yon.text(out))
    path = db_path().parent / "orion_yon.json"
    path.write_text(json.dumps(out, ensure_ascii=False, sort_keys=True, default=str), encoding="utf-8")
    print(f"bitti {time.time() - t0:.0f} sn · ayrintili sonuc: {path}")
    if out["counts"]["label_mismatch"]:
        print("UYARI: TP %20 tekrari etiketle uyusmadi; kayda yazilmaz.")
        return 1
    if not a.kaydet:
        print("Kayda yazilmadi (--kaydet yok).")
        return 0
    for eid in yon.FAMILY:
        r = out["results"][eid]
        if reg.get(eid)["status"] == "RESEARCHING":
            reg.set_status(eid, "TESTING", "Y2 motoru", actor="motor")
        reg.add_result(eid, r)
        st, why = r["decision"]
        reg.set_status(eid, st, why, actor="motor")
        print(f"{eid}: kayda yazildi -> {st}")
    return 0


def d2_cmd(conn, a) -> int:
    from .lab import d2
    t0 = time.time()
    reg = Registry(REGISTRY)
    for eid in d2.FAMILY:
        if reg.get(eid)["status"] not in ("RESEARCHING", "TESTING"):
            raise SystemExit(f"{eid} {reg.get(eid)['status']}: D2 zaten kayitli; yeniden calistirma veri butcesini bozar")
    out = d2.run(conn, a.likidite * 1e6, a.mc, progress=lambda m: print(m, flush=True))
    print(d2.text(out))
    path = db_path().parent / "orion_d2.json"
    path.write_text(json.dumps(out, ensure_ascii=False, sort_keys=True, default=str), encoding="utf-8")
    print(f"bitti {time.time() - t0:.0f} sn · ayrintili sonuc: {path}")
    if out["counts"]["label_mismatch"]:
        print("UYARI: TP %20 tekrari etiketle uyusmadi; kayda yazilmaz.")
        return 1
    if not a.kaydet:
        print("Kayda yazilmadi (--kaydet yok).")
        return 0
    for eid in d2.FAMILY:
        r = out["results"][eid]
        if reg.get(eid)["status"] == "RESEARCHING":
            reg.set_status(eid, "TESTING", "D2 motoru", actor="motor")
        reg.add_result(eid, r)
        st, why = r["decision"]
        reg.set_status(eid, st, why, actor="motor")
        print(f"{eid}: kayda yazildi -> {st}")
    return 0


def r3_cmd(conn, a) -> int:
    from .lab import r3
    t0 = time.time()
    if a.egitim:
        col = r3.collect(conn, a.likidite * 1e6, progress=lambda m: print(m, flush=True))
        train = [r for r in col["recs"] if r["split"] == "egitim"]
        c = {k: v for k, v in col["counts"].items() if k != "examples"}
        print(f"sayilar: {c}")
        for eid, s in r3.select(train).items():
            print(eid, "egitim ortalamalari", {k: round(v, 4) for k, v in s["train_means"].items()}, "-> secilen", s["param"])
        print("PBO:", r3.pbo(train))
        print(f"egitim n={len(train)} · {time.time() - t0:.0f} sn · dogrulamaya bakilmadi")
        return 0
    reg = Registry(REGISTRY)
    for eid in r3.FAMILY:
        if reg.get(eid)["status"] not in ("RESEARCHING", "TESTING"):
            raise SystemExit(f"{eid} {reg.get(eid)['status']}: R3 zaten kayitli; yeniden calistirma veri butcesini bozar")
    out = r3.run(conn, a.likidite * 1e6, a.mc, progress=lambda m: print(m, flush=True))
    print(r3.text(out))
    path = db_path().parent / "orion_r3.json"
    path.write_text(json.dumps(out, ensure_ascii=False, sort_keys=True, default=str), encoding="utf-8")
    print(f"bitti {time.time() - t0:.0f} sn · ayrintili sonuc: {path}")
    if not a.kaydet:
        print("Kayda yazilmadi (--kaydet yok).")
        return 0
    for eid in r3.FAMILY:
        r = out["results"][eid]
        if reg.get(eid)["status"] == "RESEARCHING":
            reg.set_status(eid, "TESTING", "R3 motoru", actor="motor")
        reg.add_result(eid, r)
        st, why = r["decision"]
        reg.set_status(eid, st, why, actor="motor")
        print(f"{eid}: kayda yazildi -> {st}")
    return 0


def yol_cmd(conn, a) -> int:
    from .lab import paths as PT
    t0 = time.time()
    if a.ozet:
        print(PT.summary_text(PT.summary(conn)))
        return 0
    if not a.kontrol:
        st = PT.build(conn, _coins(a.coin, conn), min_qv=a.likidite * 1e6, full=a.tam,
                      progress=lambda m: print(m, flush=True))
        print(f"yol etiketleri: {st} · {time.time() - t0:.0f} sn")
    c = PT.check(conn)
    print(f"kapi (yoldan cikis = l3 etiketi): {c['checked']} sinyal · FX uyusmayan {c['fx_bad']} · "
          f"ST uyusmayan {c['st_bad']} · yol icinde kapanmamis {c['open']}")
    for ex in c["examples"]:
        print("  ornek:", ex)
    print("KAPI GECTI" if c["fx_bad"] == c["st_bad"] == 0 and c["checked"] else "KAPI KALDI")
    return 0 if c["fx_bad"] == c["st_bad"] == 0 else 1


def portfoy_cmd(conn, a) -> int:
    from .lab import portfolio as P
    t0 = time.time()
    runs = []
    for split in [x.strip() for x in a.bolum.split(",") if x.strip()]:
        for sc in [x.strip() for x in a.sema.split(",") if x.strip()]:
            pol = P.Policy(scheme=sc, start_equity=a.baslangic, min_equity=a.min_bakiye, resume=a.devam,
                           fee_mult=a.komisyon, funding=not a.fundingsiz, min_qv=a.likidite * 1e6)
            print(f"{split} / {sc} ...", flush=True)
            runs.append(P.run(conn, pol, split, reps=a.mc, progress=lambda m: print(m, flush=True)))
    print(P.text(runs))
    out = db_path().parent / "orion_portfoy.json"
    out.write_text(json.dumps(runs, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    print(f"bitti {time.time() - t0:.0f} sn · ayrintili sonuc: {out}")
    if a.kaydet:
        reg = Registry(REGISTRY)
        if reg.get(a.kaydet)["status"] == "RESEARCHING":
            reg.set_status(a.kaydet, "TESTING", "R1 portfoy motoru", actor="motor")
        reg.add_result(a.kaydet, {"kind": "portfoy", "split": ",".join(sorted({r["split"] for r in runs})) +
                                  " (2026 kilitli)", "source": "python -m orion portfoy", "runs": runs,
                                  "label_version": "l3"})
        print(f"{a.kaydet}: referans olcum kayda yazildi")
    return 0


def topla_cmd(conn, a) -> int:
    import fcntl
    from .data import traders
    if a.durum:
        print(traders.status_text(traders.status(conn)))
        return 0
    lock = open(db_path().parent / "orion-topla.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)   # saatlik isler ust uste binmesin
    except OSError:
        print("baska bir toplama calisiyor; cikiliyor")
        return 0
    ex = [e.strip().lower() for e in a.borsa.split(",") if e.strip()]
    bad = [e for e in ex if e not in traders.EXCHANGES]
    if bad:
        print(f"bilinmeyen borsa: {', '.join(bad)}")
        return 2
    t0 = time.time()
    st = traders.collect(conn, _coins(a.coin, conn), ex, progress=lambda m: print(m, flush=True))
    print(f"bitti {time.time() - t0:.0f} sn: {st}")
    print(traders.status_text(traders.status(conn)))
    return 0


def a3_cmd(conn, a) -> int:
    from .lab import a3, followup, t1
    t0 = time.time()
    coins = _coins(a.coin, conn)
    reg = Registry(REGISTRY)
    say = lambda m: print(m, flush=True)  # noqa: E731
    if a.takip:
        mod, name = followup, "takip"
        res = followup.run(conn, coins, reg, min_qv=a.likidite * 1e6, progress=say)
    else:
        mod, name = (t1, "t1") if a.t1 else (a3, "a3")
        res = mod.run(conn, coins, min_qv=a.likidite * 1e6, progress=say)
    print(mod.text(res))
    out = db_path().parent / f"orion_{name}.json"
    out.write_text(json.dumps(res, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    print(f"bitti {time.time() - t0:.0f} sn · ayrintili sonuc: {out}")
    if not a.kaydet:
        for eid in mod.FAMILY:
            if a.takip and reg.get(eid)["holdout"]:
                h = followup.holdout(conn, coins, reg, eid, a.likidite * 1e6)
                print(f"{eid} dokunulmaz test (kayitta acik): {'TUTTU' if h['holdout_ok'] else 'TUTMADI'} "
                      f"{'; '.join(h['holdout_fails'])}")
        print("Kayda yazilmadi (--kaydet yok).")
        return 0
    for eid in mod.FAMILY:
        r = res[eid]
        if reg.get(eid)["status"] == "RESEARCHING":
            reg.set_status(eid, "TESTING", f"{name.upper()} motoru", actor="motor")
        reg.add_result(eid, r)
        st, why = r["decision"]
        if a.takip and st == "PROMISING":
            cov = followup.holdout_coverage(conn, coins, eid, reg, a.likidite * 1e6)
            if not cov["ok"]:
                print(f"{eid}: dogrulama kapisi gecildi ama 2026 sinyallerinin yalnizca {cov['known']}/{cov['n']} "
                      f"tanesinde olcu var (sinir %{followup.MIN_COVERAGE * 100:.0f}). Dokunulmaz test ACILMADI; "
                      f"durum TESTING. Once 2026 metrics'i indirip yeniden calistirin.")
                continue
            # dogrulamada kapi gecildi: dokunulmaz test bir kez acilir, ayni kural 2026'da sinanir
            reg.open_holdout(eid, "dogrulamada A2 kapisi gecildi; takip deneyi 2026 onayi ister")
            h = followup.holdout(conn, coins, reg, eid, a.likidite * 1e6)
            h["checks"] = r["checks"]
            reg.add_result(eid, h)
            st, why = ("PROMISING", "dogrulama + dokunulmaz test tuttu") if h["holdout_ok"] else \
                ("FAILED", "dokunulmaz testte tutmadi: " + "; ".join(h["holdout_fails"]))
            print(f"{eid} dokunulmaz test: {'TUTTU' if h['holdout_ok'] else 'TUTMADI'} {'; '.join(h['holdout_fails'])}")
        if st != "TESTING":
            reg.set_status(eid, st, why, actor="motor")
        print(f"{eid}: kayda yazildi -> {st}")
    return 0


def features_cmd(conn, coins, n_check: int) -> int:
    from .features import behavior as B
    btc = B.load(conn, "BTC")[0] or None
    if btc is None:
        print("UYARI: BTC verisi yok; btc_* olculeri bos kalacak")
    per = {}
    t0 = time.time()
    for i, sym in enumerate(coins, 1):
        rows, fund, oi = B.load(conn, sym)
        if len(rows) < 300:
            continue
        out = B.compute(rows, btc, fund, oi)
        per[sym] = {k: B.summary([d[k] for d in out]) for k in B.NAMES}
        if i % 50 == 0:
            print(f"{i}/{len(coins)} coin...", flush=True)
    print(f"ORION davranis olculeri {B.FEATURE_VERSION}: {len(per)} coin ({len(coins) - len(per)} coin 300 mumdan kisa), "
          f"{time.time() - t0:.0f} sn")
    print(f"{'olcu':<17}{'kapsam med':>11}{'p5 med':>12}{'p50 med':>12}{'p95 med':>12}")
    med = lambda xs: statistics.median(xs) if xs else None  # noqa: E731
    for k in B.NAMES:
        s = [p[k] for p in per.values()]
        cov = med([x["cover_pct"] for x in s])
        vals = [med([x[q] for x in s if q in x]) for q in ("p5", "p50", "p95")]
        fmt = lambda v: "-" if v is None else f"{v:.4g}"  # noqa: E731
        print(f"{k:<17}{fmt(cov):>11}" + "".join(f"{fmt(v):>12}" for v in vals))
    check = (["BTC"] if "BTC" in per else []) + [c for c in sorted(per, key=lambda c: hash_order(c)) if c != "BTC"]
    bad = 0
    for sym in check[:n_check]:
        rows, fund, oi = B.load(conn, sym)
        errs = B.lookahead_check(rows, btc, fund, oi)
        bad += bool(errs)
        print(f"bakis-ileri testi {sym}: " + ("TEMIZ" if not errs else f"HATA {errs[:2]}"))
    out = db_path().parent / f"orion_features_{B.FEATURE_VERSION}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"version": B.FEATURE_VERSION, "coins": per}, ensure_ascii=False))
    print(f"ayrinti: {out}")
    return 1 if bad else 0


def hash_order(sym: str) -> str:
    """Tekrarlanabilir ama alfabetik olmayan ornek secimi."""
    import hashlib
    return hashlib.sha256(sym.encode()).hexdigest()


if __name__ == "__main__":
    sys.exit(main())
