# Mimari ve yol haritası — Kişisel Kripto İşlem Terminali (Android / Termux)

Bu belge, "Personal AI Crypto Trading Terminal" isteğini mevcut botun üzerine
**modül modül** nasıl inşa edeceğimizi tanımlar. İlke: her modül çalışır, test
edilmiş ve Termux uyumlu teslim edilir; sahte işlev, sahte veri yok.

## 0. Ortam incelemesi (ilk adım)

```bash
bash termux/doctor.sh
```

Telefonun Android sürümü, işlemci/RAM/depolama, Termux kaynağı, Python ve paket
durumu, **Termux deposunda hazır derlenmiş paketler**, borsa/Telegram/veri
servislerine erişim, saat kayması ve panel portu raporlanır. Hiçbir şey kurmaz,
anahtar yazdırmaz. Bağımlılık kararları bu rapora göre verilir (aşağıda).

## 1. Hedef modül yapısı ve mevcut karşılıkları

| İstenen modül | Bugünkü karşılığı | Durum |
|---|---|---|
| `config/` | `bot/config.py` (`.env`, tip/aralık doğrulama) | ✅ |
| `logs/` | `data/logs/bot.log` (dönen log, gizli bilgi maskeleme) | ✅ |
| `database/` | `bot/storage.py` (SQLite WAL: işlemler, durum, OI, sinyaller) | ✅ |
| `exchange_connectors/` | `bot/exchanges.py` (Binance/OKX/Bybit ccxt fabrikası), `execution.LiveBroker` | ✅ |
| `market_data/` | `exchanges.MarketData` (spot+perp, funding, OI, mum önbelleği), `bot/coins.py` (Top30, meme) | ✅ · emir defteri ❌ |
| `indicators/` | `bot/indicators.py` (EMA, RSI, ATR, ADX, MACD, Bollinger, Stoch RSI, Donchian, Supertrend — TA-Lib/TradingView ile birebir doğrulanmış) | ✅ · VWAP, hacim profili, destek/direnç ❌ |
| `ai_engine/` | `bot/strategy.py` (sinyal + giriş/stop/hedef + kanıt listesi) | 🟡 LONG/SHORT/**WAIT** değerlendirmesi, çoklu zaman dilimi ❌ |
| `scanner/` | `engine.run_cycle` + `/analiz` özeti | 🟡 hacim patlaması, kırılım, likidite süpürmesi, funding/OI anomalisi, izleme listesi ❌ |
| `risk_manager/` | `bot/risk.py` (boyutlama, likidasyon, günlük kayıp, seri kayıp, min bakiye) | ✅ · acil durdurma düğmesi ❌ |
| `paper_trading/` | `execution.PaperBroker` (1 dk mumlarla SL/TP) | ✅ |
| `trading_engine/` | `bot/engine.py` + `engine_cycle/trades/commands/upkeep.py` (zamanlayıcı, tarama, onay akışı, stop bekçisi, uzlaştırma) | ✅ |
| `dashboard/` | — | ❌ (en büyük eksik) |

Kod bugün tek paket (`bot/`) içinde. M1'de istenen klasör yapısına taşınacak;
eski içe aktarmalar geçiş sürecinde çalışmaya devam edecek, tüm testler her adımda geçecek.

## 2. Bağımlılık stratejisi (mobil donanım için)

| Paket | Durum | Karar |
|---|---|---|
| ccxt, requests, cryptography | Kurulu | Değişmez |
| numpy / pandas | PyPI'da Android için hazır paket yok → pip telefonda **derler** (30+ dk, sık başarısız) | Yalnızca `doctor.sh` Termux deposunda hazır paket gösterirse kullanılır. İndikatörler zaten saf Python ve doğrulanmış; pandas zorunlu değil |
| FastAPI | Saf Python, ama **pydantic-core** (Rust) gerektirir | Termux'ta `python-pydantic-core` hazırsa FastAPI; değilse aynı ASGI temeli olan **Starlette + Uvicorn** (ikisi de saf Python, derleme yok). Panelin özellikleri aynı kalır |
| Teknik analiz kütüphanesi | `ta` numpy/pandas ister; `pandas-ta` numba ister (Termux'ta yok) | Kendi doğrulanmış indikatörlerimiz kullanılır |
| Grafik | TradingView **Lightweight Charts** (Apache-2.0, tek küçük JS dosyası) | Dosya projeye gömülür (CDN gerekmez, çevrimdışı açılır) |

## 3. Mobil panel tasarımı (M2–M3)

- Telefonda `http://127.0.0.1:8000` — **yalnızca telefonun kendisinden** erişilir
  (Wi-Fi'daki başka cihazlar erişemez). Ek olarak tek kullanımlık giriş anahtarı.
- Koyu terminal teması; sekmeler: Piyasa · Grafik · Analiz · Sinyaller · Portföy ·
  Geçmiş · Risk · Sistem.
- Her veri **zaman damgalı** ve kaynağı yazılı; gerçek veri / hesaplanan indikatör /
  model tahmini ayrı renklerle gösterilir. Veri alınamazsa boş bırakılır, asla uydurulmaz.
- Panel botla aynı süreçte çalışır (ekstra RAM/pil yok), veriyi bot zaten topluyor.

## 4. Güvenlik

- API anahtarları **şifreli** saklanacak (cryptography/Fernet, scrypt ile paroladan
  türetilmiş anahtar). Bot şifreli anahtarlarla **kilitli** başlar (yalnızca paper);
  canlı işlem için parola panelden/Telegram'dan girilir, bellekte tutulur, diske yazılmaz.
- Anahtar izinleri: okuma + işlem; **çekim kapalı**. Elle onay (mevcut "Aç/Geç") korunur.
- **Acil durdurma**: tek düğmeyle yeni işlemleri durdur, bekleyen onayları iptal et,
  isteğe bağlı tüm pozisyonları kapat.

## 5. "AI" ne demek (dürüst tanım)

Analiz motoru **ölçülebilir kurallar ve istatistiklerle** çalışır: her LONG/SHORT/WAIT
kararı, kanıt listesi (hangi koşul sağlandı/sağlanmadı), giriş bölgesi, geçersizlik
seviyesi, stop, hedef ve R:R ile gelir; güven puanı geçmiş testteki isabetten türetilir.
Dil modeli (LLM) ile özet isteğe bağlı eklenebilir, ama sinyal kararını vermez —
canlı veri uydurma riskini önlemek için.

## 6. Modül sırası

| # | Modül | Teslim |
|---|---|---|
| M0 | Ortam incelemesi | `termux/doctor.sh` ✅ |
| M1 | Klasör yapısı + `python main.py` | `main.py` ✅, taşıma doctor raporundan sonra |
| M2 | Mobil panel v1 (salt okuma): sistem durumu, fiyatlar, sinyaller, pozisyonlar, geçmiş, risk | ✅ |
| M3 | Etkileşimli mum grafikleri + indikatör katmanları | ✅ |
| M4 | Akıllı tarayıcı: hacim patlaması, kırılım, dönüş, likidite süpürmesi, funding/OI anomalisi; aralık ve izleme listesi ayarı | ✅ |
| M5 | Analiz motoru: EMA 20/50/100/200, VWAP, hacim profili, destek/direnç, piyasa yapısı, çoklu zaman dilimi → LONG/SHORT/WAIT | |
| M6 | Panelden elle onay, acil durdurma, şifreli anahtarlar | ✅ |
| M7 | Canlı işlem — yalnızca paper ve risk kontrolleri doğrulandıktan sonra | |

Her modülde: kurulum, test etme yolu, hata yönetimi ve kaynak tüketimi notu verilir.
