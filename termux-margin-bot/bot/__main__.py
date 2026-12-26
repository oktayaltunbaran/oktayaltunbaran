"""Giris noktasi.

  python -m bot              -> botu calistir
  python -m bot check        -> yapilandirma + borsa + Telegram baglanti testi
  python -m bot backtest ETH 365  -> geriye donuk test (sembol yoksa hepsi)
  python -m bot chatid       -> bota yazdiginiz mesajdan chat id'nizi gosterir
  python -m bot ayar-guncelle -> .env'yi yeni sablona tasir (token/anahtar/mod korunur)
  python -m bot sim-sifirla [tutar] [--acik-kalsin] -> simulasyon bakiyesini PAPER_START_EQUITY'den (veya tutardan) baslat
  python -m bot ayar ANAHTAR=DEGER ...  -> .env'de ayar degistir (dogrulanir; gizli anahtarlar haric)
  python -m bot kasa olustur [borsa] -> API anahtarlarini sifreli kasaya koy (.env'den tasir/temizler)
  python -m bot kasa ekle <borsa>    -> kasaya borsa anahtari ekle/degistir
  python -m bot kasa test | parola | sil
  python -m bot panel-pin [sil]      -> mobil panel icin kalici giris PIN'i belirle / kaldir
  python -m bot giris-gecikmesi [paper|live] [--sonra TARIH [SAAT]] -> alim gecikmesinin giris fiyatina etkisi (yalniz okur; tarih UTC)
  python -m bot balina-sec [N]              -> Hyperliquid sira listesinden izlenecek N (<=20) cuzdani sec (~40 MB indirir; Wi-Fi)
  python -m bot yedek kur | durum           -> gunluk sifreli yedek: parolayi belirle / son yedekleri gor
  python -m bot yedek                       -> simdi yedek al (data/ + .env, sifreli; Indirilenler/ORION-yedek)
  python -m bot yedek-ac DOSYA              -> yedegi geri yukle (eski data/ ve .env silinmez, yeniden adlandirilir)
  python -m bot sapma [paper|live]          -> K0 sapma bekcisi: Supertrend paper sonucu gecmis banda gore (yalniz okur)
  python -m bot saglik                      -> tek bakista bot sagligi (= Telegram /saglik; yalniz okur, bot kapaliyken de)
  python -m bot golge-f1b                   -> F1b golge defteri (+2R'de ek bacak alsaydik; yalniz okur)
  python -m bot golge-esneme                -> E044 esneme golgesi (0,1 x ATR payi; yalniz sayilar, yalniz okur)
  python -m bot dominans                   -> BTC + BTC.D durumu (= Telegram /dominans; yalniz okur)
  python -m bot guncelle [--zorla | --duman] -> git pull + duman testi + tam test + servisi yeniden baslat (kirmizida durur)
"""

from __future__ import annotations

import logging
import os
import sys
import time

from .config import ConfigError, load_settings
from .logger import register_secrets, scrub, setup_logging


def _secrets(cfg):
    vals = [cfg.telegram_token, cfg.cmc_api_key, cfg.coingecko_api_key]
    for k in cfg.keys.values():
        vals += [k.api_key, k.secret, k.password]
    register_secrets(vals)


_LOCK = None


def acquire_lock(path) -> bool:
    """Tek ornek kilidi (Passivbot ilkesi): Termux:Boot servisi ve elle baslatilan ikinci
    kopya ayni hesapta cakismasin. Isletim sistemi kilidi surec olunce kendiliginden kalkar."""
    import fcntl

    global _LOCK
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return False
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()))
    fh.flush()
    _LOCK = fh
    return True


def release_lock() -> None:
    global _LOCK
    if _LOCK is not None:
        _LOCK.close()
        _LOCK = None


def cmd_run() -> int:
    cfg = load_settings()
    setup_logging(cfg.data_dir / "logs")
    _secrets(cfg)
    if not acquire_lock(cfg.data_dir / "bot.lock"):
        print("HATA: Bot zaten çalışıyor (data/bot.lock kilitli). İkinci kopya başlatılmadı.\n"
              "Servis kuruluysa: sv status marginbot")
        if os.environ.get("BOT_SUPERVISED"):
            time.sleep(60)
        return 4
    from .engine import Engine

    log = logging.getLogger("bot")
    log.info("Baslatiliyor: mode=%s exchange=%s symbols=%s", cfg.mode, cfg.exec_exchange, cfg.symbols)
    try:
        eng = Engine(cfg)
    except Exception as e:  # noqa: BLE001 - or. bozuk veritabani
        return _crashed(cfg, e)
    if eng.locked and sys.stdin.isatty() and not os.environ.get("BOT_SUPERVISED"):
        import getpass
        for _ in range(3):  # elle baslatildiysa parola burada da girilebilir (gizli giris)
            pw = getpass.getpass("Kasa parolası (boş = panelden açacağım): ")
            if not pw:
                break
            ok, msg = eng.unlock(pw)
            print(msg)
            if ok:
                break
    try:
        eng.run()
    except Exception as e:  # noqa: BLE001 - ana dongu hatalari kendi yakalar; buraya yalniz acilis hatasi gelir
        return _crashed(cfg, e)
    return 0


def _crashed(cfg, e: Exception) -> int:
    """Bot acilamadi: loga yaz, saatte en cok bir kez Telegram'a haber ver. Servis hemen yeniden baslatir; saniyede bir
    cokme dongusune (pil, log) girmemek icin beklenir."""
    from .clock import elapsed
    from .telegram_api import Telegram, esc

    logging.getLogger("bot").error("bot acilamadi", exc_info=e)
    mark = cfg.data_dir / "acilis-hatasi"  # DB acilamamis olabilir: isaret dosyada
    if not mark.exists() or elapsed(mark.stat().st_mtime) > 3600:
        mark.touch()
        Telegram(cfg.telegram_token, cfg.telegram_chat_id).send(
            "🚨 <b>Bot açılamadı</b>, tarama ve izleme yapılmıyor: "
            f"<code>{esc(scrub(f'{type(e).__name__}: {e}')[:300])}</code>\nAyrıntı: Termux'ta <code>tail -50 data/logs/bot.log</code>")
    if os.environ.get("BOT_SUPERVISED"):
        time.sleep(60)
    return 1


def universe_text(cfg) -> str:
    """Taranan coin evreni. SYMBOLS=ALL/VOLn/TOPn iken liste her turda borsalardan kurulur; cfg.symbols yalniz yedek."""
    if not cfg.auto_symbols:
        return "sabit liste: " + ", ".join(cfg.symbols)
    from .fmt import big

    src = ", ".join(cfg.data_exchanges)
    if cfg.volume_symbols:
        n = "tüm coinler" if cfg.volume_count >= 1000 else f"hacme göre ilk {cfg.volume_count}"
        return f"{n} ({src}; toplam 24s hacim ≥ {big(cfg.volume_min_usd)}), liste her turda yenilenir"
    return f"CoinGecko hacmine göre ilk {cfg.universe_size} ({src}), liste her turda yenilenir"


def cmd_check() -> int:
    cfg = load_settings()
    setup_logging(cfg.data_dir / "logs")
    _secrets(cfg)
    from .exchanges import MarketData
    from .strategy import Strategy
    from .telegram_api import Telegram

    ok = True
    print(f"[ayar] OK  mode={cfg.mode} işlem borsası={cfg.exec_exchange} evren: {universe_text(cfg)}")
    try:
        tg = Telegram(cfg.telegram_token, cfg.telegram_chat_id)
        me = tg._call("getMe", {})
        print(f"[telegram] OK  @{me.get('username')}")
        tg.send("✅ Bağlantı testi: bot bu sohbete mesaj gönderebiliyor.")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"[telegram] HATA {scrub(str(e))}")
    md = MarketData(cfg.data_exchanges)
    sym = cfg.symbols[0]
    try:
        snap = md.snapshot(sym)
        for n, s in snap.per_exchange.items():
            print(f"[{n}] spot={s.spot} perp={s.perp} funding8h={s.funding_8h} oi_usd={s.oi_usd} hatalar={s.errors}")
        print(f"[piyasa] sapma=%{snap.divergence_pct} baz=%{snap.basis_pct}")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"[piyasa] HATA {scrub(str(e))}")
    try:
        from .exchanges import closed_candles
        from .fmt import num
        c = closed_candles(md.ohlcv(cfg.exec_exchange, sym, cfg.timeframe, 1000), cfg.timeframe_ms)
        an = Strategy(cfg).analyze(sym, c, None, None, require_market=False)
        print(f"[strateji] OK  {sym} close={an.close} bias={an.bias} rsi={num(an.rsi, 1)} adx={num(an.adx, 1)}")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"[strateji] HATA {scrub(str(e))}")
    if cfg.is_live and cfg.vault_file.exists():
        import getpass

        from .vault import VaultError, load
        try:
            keys = load(cfg.vault_file, getpass.getpass("Kasa parolası: "))
            cfg.keys.update(keys)
            _secrets(cfg)
            print("[kasa] OK  " + ", ".join(sorted(keys)))
        except VaultError as e:
            ok = False
            print(f"[kasa] HATA {e}")
    if cfg.is_live and cfg.keys.get(cfg.exec_exchange) and cfg.keys[cfg.exec_exchange].present:
        try:
            from .execution import LiveBroker
            from .storage import Storage
            b = LiveBroker(cfg, Storage(cfg.data_dir / "bot.sqlite3"))
            print("[borsa-ozel]", b.self_test())
            w = b.withdraw_enabled()
            print("[izin] " + ("🚨 ÇEKİM İZNİ AÇIK — yeni anahtar oluşturun" if w else
                               "OK çekim izni kapalı" if w is False else "çekim izni doğrulanamadı"))
            ok = ok and not w
            for s_ in cfg.symbols:
                mi = b.market_info(s_)
                print(f"  {mi.symbol}: contractSize={mi.contract_size} minAmount={mi.min_amount} minCost={mi.min_cost}")
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"[borsa-ozel] HATA {scrub(str(e))}")
    print("SONUÇ:", "HER ŞEY HAZIR" if ok else "HATALAR VAR")
    return 0 if ok else 1


def cmd_backtest(args) -> int:
    cfg = load_settings(validate=False)
    syms = [a.upper() if "/" in a else f"{a.upper()}/USDT" for a in args if not a.isdigit()] or cfg.symbols
    days = next((int(a) for a in args if a.isdigit()), 365)
    from .backtest import backtest_symbol
    from .exchanges import make_client

    ex = make_client(cfg.exec_exchange, "swap")
    ex.load_markets()
    for sym in syms:
        print(f"... {cfg.exec_exchange} {sym} {cfg.timeframe} {days} gün")
        print("\n".join(backtest_symbol(cfg, ex, sym, days)))
        print()
    return 0


def cmd_chatid() -> int:
    cfg = load_settings(validate=False)
    from .telegram_api import Telegram

    if not cfg.telegram_token:
        print("Önce .env içine TELEGRAM_BOT_TOKEN yazın.")
        return 1
    tg = Telegram(cfg.telegram_token, 0)
    print("Telegram'da botunuza herhangi bir mesaj yazın (60 sn bekleniyor)...")
    for _ in range(6):
        for u in tg.get_updates(timeout=10):
            chat = (u.get("message") or {}).get("chat") or {}
            if chat:
                print(f"chat id: {chat.get('id')}  (tip: {chat.get('type')})  -> .env TELEGRAM_CHAT_ID={chat.get('id')}")
                return 0
    print("Mesaj gelmedi.")
    return 1


KEEP_KEYS = (
    "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "MODE", "AUTO_TRADE", "EXEC_EXCHANGE", "USE_TESTNET",
    "DATA_EXCHANGES", "DATA_DIR", "CMC_API_KEY", "COINGECKO_API_KEY",
    "BINANCE_API_KEY", "BINANCE_API_SECRET", "BYBIT_API_KEY", "BYBIT_API_SECRET",
    "OKX_API_KEY", "OKX_API_SECRET", "OKX_API_PASSWORD",
)


def cmd_env_update(base=None) -> int:
    """Mevcut .env'deki kimlik/mod degerlerini koruyup geri kalan her seyi yeni
    .env.example'daki (test edilmis) varsayilanlara gunceller. Yedek: .env.bak"""
    from pathlib import Path

    from .config import parse_env_file

    base = Path(base) if base else Path(__file__).resolve().parent.parent
    env, example = base / ".env", base / ".env.example"
    old = parse_env_file(env)
    if not old:
        print(".env bulunamadı veya boş.")
        return 1
    out = []
    kept = []
    for line in example.read_text(encoding="utf-8").splitlines():
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in KEEP_KEYS and key in old:
            out.append(f"{key}={old[key]}")
            if old[key]:
                kept.append(key)
        else:
            out.append(line)
    if not _replace_env(base, "\n".join(out) + "\n"):
        return 3
    print("Korunan: " + ", ".join(kept))
    print("Diğer ayarlar yeni varsayılanlara güncellendi ve doğrulandı. Eski dosya: .env.bak")
    return 0


def _replace_env(base, text: str) -> bool:
    """Yeni .env once tamamen dogrulanir; hata varsa .env'ye dokunulmaz. Eski dosya .env.bak (600: anahtar icerebilir)."""
    env, bak, tmp = base / ".env", base / ".env.bak", base / ".env.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o600)
    try:
        load_settings(env_path=tmp)
    except ConfigError as e:
        tmp.unlink()
        print(str(e))
        print(".env DEĞİŞMEDİ.")
        return False
    bak.write_text(env.read_text(encoding="utf-8"), encoding="utf-8")
    os.chmod(bak, 0o600)
    os.replace(tmp, env)
    return True


SET_VALUE_RE = r"^[A-Za-z0-9_.,/:-]{0,200}$"
SECRET_WORDS = ("KEY", "SECRET", "PASSWORD", "TOKEN", "CHAT_ID")
SHOW_KEYS = ("MODE", "PAPER_START_EQUITY", "RISK_MODE", "FIXED_MARGIN_USDT", "MARGIN_USDT", "LEVERAGE",
             "TP_ROI_PCT", "SL_LOSS_USDT", "MAX_DAILY_LOSS_USDT", "MIN_EQUITY_USDT", "MAX_OPEN_POSITIONS", "DOM_FILTER")


def cmd_set(args, base=None) -> int:
    """.env'de gizli OLMAYAN ayarlari degistirir. Yeni dosya once tamamen dogrulanir;
    hata varsa .env'ye hic dokunulmaz. Eski dosya .env.bak (600)."""
    import re
    from pathlib import Path

    from .config import _known_keys, parse_env_file

    base = Path(base) if base else Path(__file__).resolve().parent.parent
    env = base / ".env"
    if not env.exists():
        print(".env bulunamadı.")
        return 1
    if not args:
        cur = parse_env_file(env)
        print("Geçerli ayarlar (değiştirmek: python main.py ayar ANAHTAR=DEĞER ...):")
        for k in SHOW_KEYS:
            print(f"  {k}={cur.get(k, '(varsayılan)')}")
        return 0
    known = _known_keys()
    changes = {}
    for a in args:
        if "=" not in a:
            print(f"HATA: '{a}' ANAHTAR=DEĞER biçiminde değil. .env değişmedi.")
            return 2
        k, v = a.split("=", 1)
        k, v = k.strip().upper(), v.strip()
        if k not in known:
            print(f"HATA: bilinmeyen ayar {k}. .env değişmedi.")
            return 2
        if any(w in k for w in SECRET_WORDS):
            print(f"HATA: {k} gizli bilgi; bu komutla değiştirilmez (kasa veya .env'yi elle düzenleyin). .env değişmedi.")
            return 2
        if not re.match(SET_VALUE_RE, v):
            print(f"HATA: {k} değeri geçersiz karakter içeriyor. .env değişmedi.")
            return 2
        changes[k] = v
    if "SL_LOSS_USDT" in changes and "SL_ROI_PCT" not in changes:
        # Dolar stop istendi: yuzde stop (SL_ROI_PCT, varsayilan 7) onu ezmesin
        changes["SL_ROI_PCT"] = "0"
        print("Not: SL_LOSS_USDT verildiği için SL_ROI_PCT=0 yapıldı (stop dolar cinsinden).")
    out, done = [], set()
    for line in env.read_text(encoding="utf-8").splitlines():
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in changes:
            out.append(f"{key}={changes[key]}")
            done.add(key)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in changes.items() if k not in done]
    old = parse_env_file(env)
    if not _replace_env(base, "\n".join(out) + "\n"):
        return 3
    for k, v in changes.items():
        print(f"  {k}: {old.get(k, '(varsayılan)')} -> {v}")
    print("Kaydedildi ve doğrulandı (eski dosya: .env.bak).")
    print("Geçerli olması için botu yeniden başlatın:  sv restart marginbot")
    return 0


def cmd_paper_reset(args, cfg=None) -> int:
    """Simulasyon bakiyesini elle yeniden baslatir. Acik simulasyon pozisyonu varsa reddeder.
    Bot calisirken de guvenli: bakiye her islemde veritabanindan okunur."""
    from .execution import reset_paper_equity
    from .storage import Storage

    cfg = cfg or load_settings()
    amount = cfg.paper_start_equity
    keep_open = "--acik-kalsin" in args
    args = [a for a in args if a != "--acik-kalsin"]
    if args:
        try:
            amount = float(args[0])
        except ValueError:
            print("HATA: tutar sayı olmalı (or. 3000).")
            return 2
    if not (1 <= amount <= 10_000_000):
        print("HATA: tutar 1 ile 10.000.000 arasında olmalı.")
        return 2
    st = Storage(cfg.data_dir / "bot.sqlite3")
    try:
        opened = [t for t in st.open_trades() if t.mode == "paper"]
        if opened and not keep_open:
            print("Açık simülasyon pozisyonu var. Önce kapatın (Telegram /kapat veya panel) ya da açık kalsınlar:\n"
                  f"  python main.py sim-sifirla {amount:g} --acik-kalsin")
            return 3
        print(reset_paper_equity(st, amount))
        if opened:
            from .fmt import num
            used = sum(t.notional_usdt / cfg.leverage for t in opened)
            print(f"{len(opened)} açık pozisyon korundu (marjin {num(used)} USDT yeni bakiyeden kullanılıyor); "
                  "kapanınca K/Z'leri YENİ bakiyeye eklenir.")
    finally:
        st.close()
    if amount != cfg.paper_start_equity:
        print(f"Not: .env'de PAPER_START_EQUITY={cfg.paper_start_equity:g}. Kalıcı olması için: "
              f"python main.py ayar PAPER_START_EQUITY={amount:g}")
    return 0


def _ask_keys(ex: str, ask):
    from .config import ExchangeKeys
    print(f"\n{ex.upper()} API anahtarı (yazdıklarınız ekranda GÖRÜNMEZ; yapıştırabilirsiniz).")
    print("Borsada izinler: okuma + vadeli işlem. ÇEKİM izni KAPALI olmalı.")
    k = ExchangeKeys(ask("  API Key: ").strip(), ask("  API Secret: ").strip(),
                     ask("  Passphrase (OKX): ").strip() if ex == "okx" else "")
    for name, v in (("API Key", k.api_key), ("API Secret", k.secret)):
        if len(v) < 16 or any(c.isspace() for c in v):
            raise SystemExit(f"HATA: {name} geçersiz görünüyor (boş, çok kısa veya boşluk içeriyor). Kasa değişmedi.")
    if ex == "okx" and not k.password:
        raise SystemExit("HATA: OKX için passphrase gerekli. Kasa değişmedi.")
    return k


def _new_passphrase(ask) -> str:
    from .vault import passphrase_problem
    print("\nKasa parolası belirleyin (en az 12 karakter). Unutursanız kasa AÇILAMAZ;")
    print("o zaman borsada yeni anahtar oluşturup kasayı yeniden kurarsınız. Parolayı bir yere yazın.")
    for _ in range(3):
        p1 = ask("  Yeni parola: ")
        problem = passphrase_problem(p1)
        if problem:
            print("  " + problem)
            continue
        if ask("  Parola (tekrar): ") != p1:
            print("  Parolalar aynı değil")
            continue
        return p1
    raise SystemExit("HATA: parola belirlenemedi. Kasa değişmedi.")


def cmd_vault(args, ask=None, inp=input, base=None) -> int:
    import getpass
    from pathlib import Path

    from .config import SUPPORTED_EXCHANGES
    from .vault import VaultError, load, mask, save, scrub_env

    ask = ask or getpass.getpass
    base = Path(base) if base else Path(__file__).resolve().parent.parent
    cfg = load_settings(validate=False, env_path=base / ".env")
    path = cfg.vault_file
    sub = args[0] if args else "test"
    try:
        if sub in ("olustur", "create"):
            if path.exists():
                print("Kasa zaten var. Anahtar eklemek: kasa ekle <borsa> · parola değiştirmek: kasa parola")
                return 1
            env_keys = {ex: k for ex, k in cfg.keys.items() if k.present}
            keys = {}
            if env_keys:
                print(".env dosyasında düz metin anahtar bulundu: " + ", ".join(sorted(env_keys)))
                print("En güvenlisi: borsada YENİ anahtar oluşturup elle girmek (eskisi diskte kalmış olabilir).")
                if inp("Bu anahtarlar kasaya taşınsın mı? [e/H]: ").strip().lower() in ("e", "evet", "y"):
                    keys = dict(env_keys)
            if not keys:
                ex = (args[1] if len(args) > 1 else cfg.exec_exchange).lower()
                if ex not in SUPPORTED_EXCHANGES:
                    print(f"Bilinmeyen borsa: {ex}")
                    return 2
                keys[ex] = _ask_keys(ex, ask)
            pw = _new_passphrase(ask)
            save(path, keys, pw)
            if load(path, pw).keys() != keys.keys():  # yazilani geri cozerek dogrula
                raise VaultError("Doğrulama başarısız")
            n = scrub_env(base / ".env") + scrub_env(base / ".env.bak")
            print(f"\n✅ Kasa oluşturuldu: {path} (izin 600)")
            for ex, k in keys.items():
                print(f"   {ex}: key {mask(k.api_key)}")
            if n:
                print(f"   .env/.env.bak içindeki {n} düz metin anahtar satırı boşaltıldı.")
            print("Canlı modda bot kilitli açılır; parolayı panelde (Sistem → Kasa) girersiniz.")
            return 0
        if sub in ("ekle", "add"):
            if len(args) < 2 or args[1].lower() not in SUPPORTED_EXCHANGES:
                print("Kullanım: kasa ekle binance|bybit|okx")
                return 2
            ex = args[1].lower()
            pw = ask("Kasa parolası: ")
            keys = load(path, pw)
            keys[ex] = _ask_keys(ex, ask)
            save(path, keys, pw)
            print(f"✅ {ex} anahtarı kaydedildi (key {mask(keys[ex].api_key)}). Bot çalışıyorsa: sv restart marginbot")
            return 0
        if sub == "test":
            keys = load(path, ask("Kasa parolası: "))
            print("✅ Parola doğru. Kasadaki anahtarlar:")
            for ex, k in keys.items():
                print(f"   {ex}: key {mask(k.api_key)}" + (" + passphrase" if k.password else ""))
            return 0
        if sub == "parola":
            keys = load(path, ask("Mevcut parola: "))
            save(path, keys, _new_passphrase(ask))
            print("✅ Parola değiştirildi.")
            return 0
        if sub == "sil":
            if not path.exists():
                print("Kasa yok.")
                return 1
            if inp("Kasa silinecek (anahtarlar geri getirilemez). Onay için SIL yazın: ").strip() not in ("SIL", "SİL"):
                print("İptal edildi.")
                return 1
            path.unlink()
            print("Kasa silindi. Borsadaki API anahtarını da silmeniz önerilir.")
            return 0
    except VaultError as e:
        print(f"HATA: {e}")
        return 1
    print(__doc__)
    return 2


def cmd_panel_pin(args, ask=None, base=None) -> int:
    """Panel PIN'i yalnizca buradan (telefonun kendisinden, Termux) belirlenir; PIN ekrana/loga yazilmaz."""
    import getpass
    from pathlib import Path

    from dashboard.pin import PinStore, valid_pin

    ask = ask or getpass.getpass
    base = Path(base) if base else Path(__file__).resolve().parent.parent
    cfg = load_settings(validate=False, env_path=base / ".env")
    store = PinStore(cfg.data_dir / "panel_pin.json")
    if args and args[0] in ("sil", "kaldir", "clear"):
        store.clear()
        print("Panel PIN'i kaldırıldı. Giriş yalnızca Telegram /panel bağlantısıyla.")
        return 0
    pin = ask("Yeni panel PIN'i (6-8 rakam, ekranda görünmez): ").strip()
    err = valid_pin(pin)
    if err:
        print(err)
        return 1
    if ask("PIN tekrar: ").strip() != pin:
        print("PIN'ler aynı değil; değişiklik yapılmadı.")
        return 1
    store.set(pin)
    print("Panel PIN'i kaydedildi (yalnızca karması, data/panel_pin.json). Panel açıkken kilit ekranında "
          "PIN'i girin; cihaz 1 yıl hatırlanır. Bot yeniden başlatmaya gerek yok.")
    return 0


def cmd_backup(args, ask=None, base=None, out_dir=None) -> int:
    """Gunluk sifreli yedek. Parola ekrana/diske/loga yazilmaz; diskte yalniz acik anahtar (bot yedegi acamaz)."""
    import getpass
    from pathlib import Path

    from . import backup as B

    ask = ask or getpass.getpass
    base = Path(base) if base else Path(__file__).resolve().parent.parent
    cfg = load_settings(validate=False, env_path=base / ".env")
    out = Path(out_dir) if out_dir else B.default_dir(base)
    sub = args[0] if args else "simdi"
    try:
        if sub in ("kur", "setup"):
            if B.load_key(cfg.data_dir) and ask("Yedek anahtarı zaten var. Yenisiyle değiştirilsin mı? "
                                                "(eski yedekler ESKİ parolayla açılır) [e/H]: ").strip().lower() \
                    not in ("e", "evet", "y"):
                print("Değişiklik yapılmadı.")
                return 1
            print("Yedek parolası belirleyin (en az 12 karakter). Telefon bozulunca yedeği YALNIZ bu parola açar;")
            print("telefonda saklanmaz. Unutursanız yedek AÇILAMAZ. Bir kağıda yazın; sohbete/Telegram'a yazmayın.")
            for _ in range(3):
                p1 = ask("  Yedek parolası: ")
                if ask("  Parola (tekrar): ") != p1:
                    print("  Parolalar aynı değil")
                    continue
                try:
                    B.setup(cfg.data_dir, p1)
                except B.BackupError as e:
                    print(f"  {e}")
                    continue
                print("Yedek anahtarı kuruldu (data/backup_key.json, yalnız açık anahtar).")
                r = B.create(cfg.data_dir, base / ".env", out)
                print(f"İlk yedek: {r['path']} ({r['bytes'] // 1024} KB, {r['files']} dosya). "
                      "Bot bundan sonra her gün kendisi yedekler.")
                return 0
            print("HATA: parola belirlenemedi.")
            return 1
        if sub in ("durum", "status"):
            info = B.load_key(cfg.data_dir)
            print("Yedek anahtarı: " + (f"kurulu ({info['created']})" if info else "YOK (python main.py yedek kur)"))
            print(f"Klasör: {out}")
            for p in B.backups(out):
                print(f"  {p.name}  {p.stat().st_size // 1024} KB")
            return 0
        if sub in ("prova", "test"):
            have = B.backups(out)
            src = Path(args[1]) if len(args) > 1 else have[-1] if have else None
            if src is None:
                print("Yedek dosyası yok. Önce: python main.py yedek")
                return 1
            print(f"Prova: {src.name} (geçici klasöre açılır; bot, kayıtlar ve ayarlar DEĞİŞMEZ)")
            r = B.rehearse(src, ask("Yedek parolası: "), cfg.data_dir)
            print(f"✅ Parola doğru, {r['files']} dosya açıldı. Yedek tarihi (UTC): {r['created']}")
            print("✅ Ayar dosyası (.env) yedekte" if r["env"] else "❌ Ayar dosyası (.env) yedekte YOK")
            names = {"trades": "işlem", "signals": "sinyal kaydı", "tol_shadow": "esneme gölgesi", "addon_shadow": "ek alım gölgesi"}
            for d in r["dbs"]:
                print(("✅ " if d["ok"] else "❌ ") + d["name"] + (": sağlam" if d["ok"] else ": BOZUK"))
                for t, label in names.items():
                    if d["rows"].get(t) is not None:
                        now = (d["now"] or {}).get(t)
                        print(f"     {label}: yedekte {d['rows'][t]}" + (f", şu an {now}" if now is not None else ""))
            print("SONUÇ: " + ("YEDEK ÇALIŞIYOR. Telefon bozulursa bu dosya ve parola yeter." if r["ok"]
                               else "YEDEK EKSİK veya BOZUK. Yeni yedek alın: python main.py yedek"))
            return 0 if r["ok"] else 1
        if sub not in ("simdi", "now"):
            print("Kullanım: python main.py yedek [kur | durum | prova [DOSYA]]")
            return 2
        r = B.create(cfg.data_dir, base / ".env", out)
        print(f"Yedek alındı: {r['path']} ({r['bytes'] // 1024} KB, {r['files']} dosya; son {B.KEEP} yedek tutulur)")
        return 0
    except B.BackupError as e:
        print(f"HATA: {e}")
        return 1


def cmd_restore(args, ask=None, base=None) -> int:
    import getpass
    from pathlib import Path

    from . import backup as B

    if not args:
        print("Kullanım: python main.py yedek-ac DOSYA   (önce botu durdurun: sv -w 30 down marginbot)")
        return 2
    ask = ask or getpass.getpass
    base = Path(base) if base else Path(__file__).resolve().parent.parent
    cfg = load_settings(validate=False, env_path=base / ".env") if (base / ".env").exists() else None
    data_dir = cfg.data_dir if cfg else base / "data"
    if data_dir.exists() and not acquire_lock(data_dir / "bot.lock"):
        print("HATA: bot çalışıyor; açık veritabanının altından dosyalar değiştirilemez. Önce durdurun: sv -w 30 down marginbot")
        return 3
    try:
        r = B.restore(Path(args[0]), ask("Yedek parolası: "), base, data_dir)
    except (B.BackupError, OSError) as e:
        print(f"HATA: {e}")
        return 1
    finally:
        release_lock()
    print(f"Geri yüklendi: {r['files']} dosya (yedek tarihi {r['created']}).")
    for m in r["moved"]:
        print(f"  eski hâli saklandı: {m}")
    print("Botu başlatın: sv up marginbot")
    return 0


def cmd_drift(args, cfg=None) -> int:
    """K0 sapma bekcisi: Supertrend paper sonucu gecmis banda gore. Veritabanini SALT OKUNUR acar."""
    import re
    import sqlite3

    from . import drift
    from .storage import Storage

    cfg = cfg or load_settings()
    mode = args[0] if args else cfg.mode
    path = cfg.data_dir / "bot.sqlite3"
    if not path.exists():
        print(f"Veritabanı yok: {path}")
        return 3
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        trades = Storage.reader(conn).closed_trades(0, mode=mode)
    finally:
        conn.close()
    r = drift.report(trades, mode, cfg.risk_per_trade_usdt)
    print(re.sub(r"</?[bi]>", "", drift.text(r)))
    warn = drift.ref_mismatch(cfg)
    if warn:
        print(warn)
    if cfg.risk_mode != "risk":
        print("Not: şu an RISK_MODE=" + cfg.risk_mode + "; bekçi yalnız risk modunda bildirim gönderir.")
    return 0


def cmd_dominance(args, cfg=None, db_path=None) -> int:
    """BTC + BTC.D durumu: botun son turda yazdigi meta dom:state (SALT OKUNUR)."""
    import json
    import re
    import sqlite3

    from . import dominance

    cfg = cfg or load_settings()
    path = db_path or (cfg.data_dir / "bot.sqlite3")
    if not path.exists():
        print("Veritabanı yok: bot henüz çalışmadı.")
        return 1
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT value FROM kv WHERE key='dom:state'").fetchone()
    finally:
        conn.close()
    st = json.loads(row[0]) if row else None
    txt = re.sub(r"</?[a-z]+>", "", dominance.text(cfg, st, int(time.time() * 1000)))
    print(txt.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&"))
    return 0


def cmd_tol_shadow(args, cfg=None) -> int:
    """E044 esneme golgesi ozeti (yalniz sayilar). Veritabanini SALT OKUNUR acar."""
    import sqlite3

    from . import tol_shadow

    cfg = cfg or load_settings()
    path = cfg.data_dir / "bot.sqlite3"
    if not path.exists():
        print(f"Veritabanı yok: {path}")
        return 3
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        print(tol_shadow.summary(conn))
    finally:
        conn.close()
    if not tol_shadow.enabled_for(cfg):
        print("Not: gölge yalnız paper + Supertrend + RISK_MODE=risk iken kayıt yazar.")
    return 0


def cmd_addon_shadow(args, cfg=None) -> int:
    """S5 / USTA U3: F1b golge defteri ozeti. Veritabanini SALT OKUNUR acar."""
    import sqlite3

    from . import addon_shadow

    cfg = cfg or load_settings()
    path = cfg.data_dir / "bot.sqlite3"
    if not path.exists():
        print(f"Veritabanı yok: {path}")
        return 3
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        print(addon_shadow.summary(conn, cfg.risk_per_trade_usdt))
    finally:
        conn.close()
    if not addon_shadow.enabled_for(cfg):
        print("Not: gölge yalnız paper + RISK_MODE=risk iken kayıt yazar (şu an " + cfg.mode + " / "
              + cfg.risk_mode + ").")
    return 0


def cmd_health(args, cfg=None, db_path=None) -> int:
    """S1 saglik ozeti (Telegram /saglik ile ayni views.health). Veritabanini SALT OKUNUR acar; calisan surec
    gerekmez (son tur bilgisi yalniz calisan botta bellekte durur: burada '—')."""
    import re
    import sqlite3

    from . import views
    from .storage import Storage

    cfg = cfg or load_settings()
    path = db_path or (cfg.data_dir / "bot.sqlite3")
    if not path.exists():
        print(f"Veritabanı yok: {path}")
        return 3
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        h = views.health_from_storage(Storage.reader(conn), cfg)
    finally:
        conn.close()
    txt = re.sub(r"</?[a-z]+>", "", views.health_text(h))
    print(txt.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&"))
    return 0


def cmd_whales(args, cfg=None, opener=None) -> int:
    """Hyperliquid balina listesi: sira listesini akis halinde okur, son 30 gunde en cok kazanan aktif
    hesaplari data/hl_whales.json'a yazar. Panel bu dosyayi okur; panel listeyi kendisi asla indirmez."""
    from dashboard import hyperliquid as hl

    from .fmt import big
    n = hl.WHALE_N
    if args:
        try:
            n = int(args[0])
        except ValueError:
            n = 0
        if not 1 <= n <= hl.WHALE_N:
            print(f"Kullanım: python main.py balina-sec [1..{hl.WHALE_N}]")
            return 2
    cfg = cfg or load_settings()
    print("Hyperliquid sıra listesi indiriliyor (~40 MB; mobil veri yerine Wi-Fi önerilir)...")
    try:
        out = hl.select_whales(cfg.data_dir, opener=opener, n=n)
    except Exception as e:  # noqa: BLE001
        print(f"Olmadı: {type(e).__name__}: {e}")
        return 1
    print(f"{out['scanned']} hesap tarandı; {len(out['wallets'])} cüzdan seçildi -> {out['path']}")
    for w in out["wallets"]:
        print(f"  {w['address'][:10]}…  hesap {big(w['account_value'])}  30 gün K/Z {big(w['month_pnl'])}")
    print("Panel: Piyasa -> Balina takibi (pozisyonlar dakikada bir okunur).")
    return 0


def cmd_entry_delay(args, cfg=None) -> int:
    """Sinyal mumu kapanisi -> gercek giris: gecikme ve fiyat etkisi. Veritabanini SALT OKUNUR acar."""
    import sqlite3

    from . import entry_delay
    from .storage import Storage

    cfg = cfg or load_settings()
    usage = ("Kullanım: python main.py giris-gecikmesi [paper|live] [--sonra TARIH [SAAT]]\n"
             "  TARIH UTC: 2026-12-23 | 2026-12-23 14:00 | 23.12.2026 14:00 (Türkiye saati = UTC + 3)")
    args = list(args)
    since = None
    if "--sonra" in args:
        i = args.index("--sonra")
        since = entry_delay.parse_since(args[i + 1:])
        args = args[:i]
        if since is None:
            print(usage)
            return 2
    mode = args[0] if args else cfg.mode
    if mode not in ("paper", "live") or len(args) > 1:
        print(usage)
        return 2
    path = cfg.data_dir / "bot.sqlite3"
    if not path.exists():
        print(f"Veritabanı yok: {path}")
        return 3
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        st = Storage.reader(conn)
        trades = [t for t in st.closed_trades(0, mode=mode)] + [t for t in st.open_trades() if t.mode == mode]
    finally:
        conn.close()
    if since is not None:
        trades = [t for t in trades if t.opened_at >= since]
        print(entry_delay.since_label(since))
    s = entry_delay.summarize(trades, cfg.timeframe_ms, cfg.slippage_pct)
    print(entry_delay.report(s, mode))
    w = entry_delay.worst(s)
    if w:
        print("\nEn çok kaybettiren girişler:\n" + "\n".join(w))
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if not argv:
            return cmd_run()
        sub, rest = argv[0], argv[1:]
        if sub == "check":
            return cmd_check()
        if sub in ("guncelle", "update"):
            from .updater import main as update_main
            return update_main(rest)
        if sub == "backtest":
            return cmd_backtest(rest)
        if sub == "chatid":
            return cmd_chatid()
        if sub in ("ayar-guncelle", "env-update"):
            return cmd_env_update()
        if sub in ("ayar", "set"):
            return cmd_set(rest)
        if sub in ("sim-sifirla", "paper-reset"):
            return cmd_paper_reset(rest)
        if sub in ("kasa", "vault"):
            return cmd_vault(rest)
        if sub in ("panel-pin", "pin"):
            return cmd_panel_pin(rest)
        if sub in ("yedek", "backup"):
            return cmd_backup(rest)
        if sub in ("yedek-ac", "restore"):
            return cmd_restore(rest)
        if sub in ("sapma", "drift"):
            return cmd_drift(rest)
        if sub in ("saglik", "health"):
            return cmd_health(rest)
        if sub in ("dominans", "dominance"):
            return cmd_dominance(rest)
        if sub in ("golge-esneme", "tol-shadow"):
            return cmd_tol_shadow(rest)
        if sub in ("golge-f1b", "addon-shadow"):
            return cmd_addon_shadow(rest)
        if sub in ("balina-sec", "whales"):
            return cmd_whales(rest)
        if sub in ("giris-gecikmesi", "entry-delay"):
            return cmd_entry_delay(rest)
        print(__doc__)
        return 2
    except ConfigError as e:
        print(e, file=sys.stderr)
        if os.environ.get("BOT_SUPERVISED"):
            # runit servisi aninda yeniden baslatir; hatali ayarda saniyede bir
            # yeniden baslama dongusune (pil/log tuketimi) girmemek icin bekle.
            time.sleep(60)
        return 3


if __name__ == "__main__":
    sys.exit(main())
