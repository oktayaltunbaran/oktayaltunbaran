# Termux Margin Long/Short Bot

Binance, OKX ve Bybit'in **spot + vadeli (perpetual)** verilerini birlikte okuyan,
**2 saatlik** grafikte sinyal üreten, **izole marjin / 5x kaldıraç / 30 USDT** sermaye
için tasarlanmış, tamamen **telefonda (Android + Termux)** çalışan Telegram botu.

> ⚠️ **Risk uyarısı.** Kaldıraçlı işlem sermayenin tamamını kaybettirebilir. Bu yazılım
> kâr garantisi vermez; bir karar destek ve emir otomasyonu aracıdır. Varsayılan mod
> `paper`'dır (simülasyon). Gerçek parayla başlamadan önce aşağıdaki
> [Kademeli geçiş planını](#kademeli-geçiş-planı) uygulayın. Bulunduğunuz ülkedeki
> mevzuata (Türkiye'de SPK/kripto varlık düzenlemeleri) ve borsanın bölge
> kısıtlamalarına uymak sizin sorumluluğunuzdadır.

---

## İçindekiler

1. [Mimari](#mimari)
2. [Strateji](#strateji)
3. [Risk matematiği (30 USDT, 5x)](#risk-matematiği-30-usdt-5x)
4. [Güvenlik tasarımı](#güvenlik-tasarımı)
5. [Kurulum (Termux)](#kurulum-termux)
6. [Telegram ve borsa API ayarları](#telegram-ve-borsa-api-ayarları)
7. [Arka planda kesintisiz çalıştırma](#arka-planda-kesintisiz-çalıştırma)
8. [Telegram komutları](#telegram-komutları)
9. [Kademeli geçiş planı](#kademeli-geçiş-planı)
10. [Backtest](#backtest)
11. [Doğrulama ve testler](#doğrulama-ve-testler)
12. [Sorun giderme](#sorun-giderme)
13. [Bilinen sınırlamalar](#bilinen-sınırlamalar)

---

## Mimari

```
                 ┌──────────────────────── Android telefon / Termux ────────────────────────┐
                 │                                                                          │
 Binance ─┐      │  exchanges.py         strategy.py          risk.py          execution.py │
 OKX     ─┼─REST─┼─► MarketData ──────►  2s trend+pullback ─► boyutlama ─────►  Paper/Live   │──REST──► Borsa (emir,
 Bybit   ─┘      │  spot+perp+funding    + türev filtresi     + koruma         Broker        │          SL/TP sunucuda)
                 │  +OI (3 borsa)              │                  │                │        │
                 │                             ▼                  ▼                ▼        │
                 │                       engine.py (tek iş parçacıklı olay döngüsü)         │
                 │                        ├─ zamanlayıcı: her 2s mum kapanışı + 20 sn       │
                 │                        ├─ pozisyon izleme: 30 sn                         │
                 │                        └─ Telegram long-polling: 5 sn                    │
                 │                             │                    │                       │
                 │                       storage.py (SQLite/WAL)   telegram_api.py ◄────────┼──► Telegram (siz)
                 │                                                                          │
                 │  runit (termux-services): çökerse yeniden başlat · Termux:Boot: açılışta │
                 └──────────────────────────────────────────────────────────────────────────┘
```

| Dosya | Görev |
|---|---|
| `bot/config.py` | `.env` okuma, tip/aralık doğrulaması (örn. stop'un likidasyondan önce gelmesi) |
| `bot/indicators.py` | Saf Python EMA/RSI/ATR/ADX — **TA-Lib ile ~1e-14 hassasiyette birebir** |
| `bot/exchanges.py` | ccxt istemci fabrikası, 3 borsadan spot/perp fiyat, funding, açık pozisyon (OI) |
| `bot/strategy.py` | Sinyal kuralları, türev/çapraz-borsa filtreleri, SL/TP |
| `bot/risk.py` | Risk bazlı pozisyon boyutu, likidasyon kontrolü, günlük/seri kayıp korumaları |
| `bot/execution.py` | `PaperBroker` (simülasyon) ve `LiveBroker` (gerçek emir) |
| `bot/engine.py` | Kurulum, ortak durum ve ana döngü (zamanlayıcı); aşağıdaki dört dosya aynı `Engine` nesnesinin parçasıdır |
| `bot/engine_cycle.py` | Tarama turu: coin evreni, analiz, sinyal seçimi, tur içi izleme |
| `bot/engine_trades.py` | İşlem yaşam döngüsü: açma, izleme, stop taşıma, breakeven, kapatma, onay, uzlaştırma |
| `bot/engine_commands.py` | Telegram komutları ve panel komut kuyruğu |
| `bot/engine_upkeep.py` | Kasa, günlük yedek, haftalık rapor, günlük özet |
| `bot/storage.py` | SQLite: işlemler, durum, OI geçmişi, sinyal günlüğü |
| `bot/telegram_api.py` | Bağımlılıksız Telegram istemcisi (long-polling, flood/429 yönetimi) |
| `bot/backtest.py` | Kötümser varsayımlı geriye dönük test |
| `termux/*.sh` | Kurulum, servis, açılışta başlatma, güncelleme |

**Neden bu tercihler?**

- **numpy/pandas yok.** Termux'ta bu paketlerin derlenmesi uzun sürer ve sık kırılır.
  2 saatlik grafikte 1000 mum × 3 sembol için saf Python yeterince hızlıdır.
- **ccxt `--no-deps`, yalnızca senkron API.** Async bağımlılıklar (aiohttp, yarl) C
  derlemesi ister. `cryptography` ise Termux deposundan hazır derlenmiş gelir.
- **Tek iş parçacığı.** Yarış durumu (race condition) yok, davranış deterministik, pil dostu.
- **Long-polling.** Webhook/açık port gerekmez; mobil ağ ve NAT arkasında sorunsuz.
- **SQLite WAL.** Android süreci aniden öldürse bile veri bozulmaz.

---

## Strateji

Analiz **yalnızca kapanmış mumlarda** yapılır (canlı mum atılır → "repaint" yok).
Her 2 saatlik kapanıştan 20 sn sonra (UTC 00:00, 02:00, …) çalışır.

### Nasıl seçildi

Binance USDT-M **10 coin × 4 yıl** (Kasım 2022 – Kasım 2026, coin başına 17.772 adet
2s mum, `data.binance.vision` arşivi) üzerinde 6 giriş × 5 çıkış şeması karşılaştırıldı.
Girişler: pullback (eski), Supertrend, Donchian+hacim kırılımı, MACD, 6'lı konfluens
(Supertrend+MACD+EMA50/200+günlük trend+ADX). Çıkışlar: sabit 2R/3R, kısmi kâr +
iz süren stop, ATR iz süren stop, Supertrend dönüşü. Tasarım yalnızca
**2022-11 – 2025-06** verisiyle yapıldı; **2025-07 – 2026-11** dönemine kurallar
dondurulana kadar bakılmadı (görülmemiş veri, tek seferlik doğrulama).

| Strateji (komisyon + kayma dahil) | Tasarım dönemi | **Görülmemiş dönem** |
|---|---|---|
| Eski: pullback, 2R hedef, breakeven | −0.12R/işlem, KF 0.78, 0/10 coin kârlı | −0.08R, KF 0.85 |
| **Yeni: Supertrend + EMA200, ST dönüşünde çıkış** | +0.20R, KF 1.51, 8/10 | **+0.24R, KF 1.67, 9/10** |

R = stopta riske edilen tutar; KF = kâr faktörü. Botun kendi backtest motoru aynı
veride araştırma düzeneğiyle aynı işlemleri üretir (işlem sayıları birebir).
İndikatörler TradingView/TA-Lib ile doğrulandı (Supertrend, Pine kodunun
çevirisiyle 3 coinde sıfır fark; MACD/Bollinger ~1e-12).

**Testte işe yaramadığı görülen, bu yüzden EKLENMEYENLER:** günlük trend filtresi,
ADX filtresi, kısmi kâr alma, MACD ile birleştirme, sabit 2R/3R hedef, stopu tam
Supertrend çizgisine koymak (fitillerde gereksiz çıkış). "Daha çok indikatör daha
iyi" değildir; burada her ek filtre sonucu düşürdü.

### Giriş / çıkış şeması (`STRATEGY=supertrend`)

| Adım | Kural |
|---|---|
| **Giriş** | Supertrend(10, 3) yön **değiştirdiği** 2s mumun kapanışında, fiyat EMA200 ile aynı taraftaysa (long: üstünde). Piyasa emri. |
| **Stop** | Borsada (sunucu tarafında): Supertrend çizgisi ∓ 1 ATR. %0.4–%6 aralığı dışındaysa işlem yok. |
| **Stop takibi** | Her 2s kapanışta stop, yeni Supertrend çizgisi ∓ 1 ATR'ye taşınır — **yalnızca lehte**. |
| **Çıkış** | 2s mum Supertrend'in ters tarafında kapanınca piyasa emriyle. Sabit hedef yok: kazanan koşar. |
| **Yeniden giriş** | Pozisyonun kapandığı mumda aynı coinde yeni giriş yok (ters yöne anında dönme test edilmedi). |
| **Filtreler** | Funding (±%0.05/8s), borsalar arası sapma, spot-perp bazı, en az 2 borsa doğrulaması. |

İsabet oranı ~%34'tür: işlemlerin çoğu küçük kayıpla kapanır, kâr az sayıda büyük
trendden gelir. 3–5 kayıp serisi **normaldir**.

`/analiz` her coin için "sonraki işlem tetiği"ni gösterir. Örneğin Supertrend şu an
aşağıysa: 2s mum çizginin üstünde kapanırsa LONG, tahmini stop ve çıkış kuralıyla.

Eski strateji `STRATEGY=pullback` ile seçilebilir (yalnızca karşılaştırma için).

---

## Risk matematiği (30 USDT, 5x)

Bot kaldıracı **risk değil, tavan** olarak kullanır:

```
nominal = RISK_PER_TRADE / (SL% + 2 × komisyon + kayma)
nominal = min(nominal, MARGIN_USDT × LEVERAGE = 150 USDT, serbest bakiye × 5)
```

**Örnek** — XRP sinyali, stop %4.0 uzakta, risk 1.0 USDT:

| Kalem | Değer |
|---|---|
| Maliyet oranı | 4.0 + 2×0.06 + 0.05 = %4.17 |
| Nominal | 1.0 / 0.0417 = **24 USDT** |
| Kullanılan marjin | 24 / 5 = **4.8 USDT** (izole) → 3 pozisyon ≈ 15 USDT |
| Stopta kayıp | ≈ **1.00 USDT** (sermayenin %3.3'ü) |
| Tahmini likidasyon | girişten **%19.5 uzakta** (stop %4'te) |

Supertrend stopları genişçe olduğu için (%2–6) nominaller küçüktür; 5x kaldıraç
yalnızca marjini serbest bırakarak **3 pozisyonu aynı anda** taşımayı sağlar.

### Portföy simülasyonu (4 yıl, 30 USDT başlangıç, Binance asgari tutarları ile)

| Kurulum | 4 yıl: bitiş · maks. düşüş | Görülmemiş 1.4 yıl: bitiş · maks. düşüş |
|---|---|---|
| BTC/ETH/SOL, risk 1.5, tek pozisyon | 98.9 · %27 | 56.1 · %11 |
| 10 coin, risk 1.5, tek pozisyon | **18.6 — 19 işlemde 20 USDT korumasına takıldı** | 79.7 · %12 |
| 10 coin, risk 1.0, tek pozisyon | 92.5 · %33 | 64.4 · %11 |
| **9 coin, risk 1.0, maks. 3 pozisyon (varsayılan)** | **133.0 · %25** | **83.7 · %19** |

Sonuçlar: (1) risk 1.5 USDT, erken bir kayıp serisinde hesabı bitirebiliyor
(yol bağımlılığı). (2) BTC bu sermayede hiç işlem göremiyor: Binance asgari
pozisyonu 100 USDT, 1 USDT riskle ~%4 stopta pozisyon ~25 USDT. (3) Simülasyonda
funding ödemeleri yoktur; günlük/seri kayıp korumaları uygulanmamıştır.
**Geçmiş performans geleceği garanti etmez** — %19–25'lik düşüşler beklenmelidir.

Korumalar:

- Günlük zarar 3 USDT'ye ulaşınca UTC 00:00'a kadar yeni işlem yok.
- Üst üste 6 kayıpta bot kendini duraklatır (`/devam`).
- Bakiye 20 USDT altına düşerse işlem açılmaz.
- Aynı anda en fazla 3 pozisyon, aynı coinde tek pozisyon.
- `MAX_SL_PCT`, 5x'teki likidasyon mesafesinin %70'inden büyükse bot **başlamaz**.

> **Borsa asgari tutarları:** Bot, sembolün asgari nominal/miktar değerini borsadan
> okur. Hesaplanan nominal bunun altında kalırsa sinyal "risk kuralı" gerekçesiyle
> **reddedilir**, asla riski aşacak şekilde büyütülmez.

---

## İşlem şeması: 300$ × 5x, +%20 / −%7 ROI (`RISK_MODE=fixed`, varsayılan)

Kullanıcının seçtiği şema kodun varsayılanıdır (`.env.example` ile aynı):

| | Kural |
|---|---|
| Coin evreni | `SYMBOLS=VOL100`: Binance+OKX+Bybit USDT vadeli çiftlerinden toplam hacmi en yüksek 100 (≥ 20M$) |
| Giriş | Supertrend(10,3) dönüşü + EMA200 yönü (yukarıdaki strateji) |
| Pozisyon | **300 USDT marjin × 5x = 1500 USDT**, en fazla **9** açık pozisyon |
| Hedef (TP) | Net kâr marjinin **%20**'si (≈ 60 USDT; komisyon+kayma dahil) |
| Stop (SL) | Net zarar marjinin **%7**'si (≈ 21 USDT; borsada stop-market) |
| Simülasyon | Başlangıç bakiyesi **3000 USDT**; günlük kayıp sınırı 200$ |

Önceki varsayılan (30$ × 5x, %25 hedef, 2.5$ stop, 1 pozisyon, TOP30, 30$ bakiye) `ayar`
komutuyla hâlâ kurulabilir. Telefondaki `.env` her zaman kod varsayılanını ezer.

**Tutarı değiştirmek** (`ayar` komutu; yeni değerler kaydedilmeden önce doğrulanır, hatalıysa
`.env`'ye dokunulmaz, borsa anahtarı/token bu komutla değiştirilemez). Örnek: 3000$ simülasyon
bakiyesi, işlem başına 300 USDT marjin × 5x = 1500 USDT, oranlar 30$ şemasıyla aynı
(stop net 25$ ≈ fiyat %1.5, hedef net ≥ 75$ ≈ fiyat %5.2):

```
python main.py ayar PAPER_START_EQUITY=3000 FIXED_MARGIN_USDT=300 MARGIN_USDT=300 SL_LOSS_USDT=25 MAX_DAILY_LOSS_USDT=50 MIN_EQUITY_USDT=2000
sv restart marginbot
```

**Hacimli tüm vadeli çiftlerde %20 kâr / %7 zarar (marjine göre), 9 pozisyon:**

```
python main.py ayar SYMBOLS=VOL100 TP_ROI_PCT=20 SL_ROI_PCT=7 MAX_OPEN_POSITIONS=9 MAX_DAILY_LOSS_USDT=200
sv restart marginbot
```

`SYMBOLS=VOL100`: borsadaki USDT vadeli çiftlerden 24 saatlik hacmi en yüksek 100 tanesi
(20M$ altı ve stabil coinler elenir, liste 30 dk'da bir yenilenir; EMA200 için yeterli geçmişi
olmayan yeni coinler sessizce atlanır). Stop borsada **stop-market** emridir: tetiklenince
piyasa fiyatından kapanır (telefon kapalıyken de çalışır).

**Çoklu borsa evreni (Binance + OKX + Bybit):** liste üç borsanın USDT vadeli çiftlerinin
birleşimidir. `1000PEPE` ile `PEPE` gibi çarpanlı adlar tek coin sayılır; hacim üç borsanın
toplamıdır. Her coin için veri ve simülasyon **bir borsadan** alınır: `EXCHANGE` borsasında
varsa oradan, yoksa en hacimli borsadan (panelde rozet olarak görünür). Bir borsa yanıt
vermezse diğerleriyle devam edilir. Tüm vadeli coinler için:

```
python main.py ayar SYMBOLS=ALL VOLUME_MIN_USD=5000000 MIN_PRICE_SOURCES=1
sv restart marginbot
```

`MIN_PRICE_SOURCES` (1–3, varsayılan 2): sinyal için fiyatı doğrulayan borsa sayısı; tek
borsada listeli coinlerin engellenmemesi için 1 gerekir (doğrulama zayıflar). **Canlı modda**
yalnızca `EXCHANGE` borsasında listeli coinler işlenir (emir o borsaya gider). Akıllı tarayıcı
şimdilik yalnızca Binance verisini kullanır. Düşük hacimli coinlerde kayma ve manipülasyon
riski yüksektir; ilk döngü yüzlerce coinde birkaç dakika sürebilir.

> ⚠️ **Geriye dönük test (25 hacimli coin, 2024–2025, 2 saatlik, 300$ × 5x, komisyon+kayma dahil):**
> %20/%7 şeması 2637 işlemde isabet %23.4, kâr faktörü 0.88, işlem başına **−0.09R**
> (≈ −5.000$; 2024: −0.04R, 2025: −0.14R). Aynı girişlerle Supertrend iz süren çıkış
> (`RISK_MODE=risk`): 534 işlem, isabet %34.5, kâr faktörü 1.39, **+0.15R** (her iki yıl da
> pozitif). Kullanıcı kararıyla uygulanabilir; **simülasyonda izleyin**.

300$ marjinde stop 2.5$ **kalamaz**: 1500$'lık pozisyonun gidiş-dönüş komisyon+kaymasi
tek başına ≈ 2.55$ eder; komut bunu reddeder. `PAPER_START_EQUITY` değişince simülasyon
bakiyesi yeni değerden yeniden başlar (açık simülasyon pozisyonu varken dokunulmaz; pozisyon
kapanınca otomatik uygulanır). Elle yeniden başlatmak için: `python main.py sim-sifirla`
(veya `python main.py sim-sifirla 3000`; açık simülasyon pozisyonu varsa reddeder, `--acik-kalsin` ile pozisyonlar
korunarak yenilenir).

> ⚠️ **Bu şema 4 yıllık testte zarar etti:** aynı Supertrend girişleriyle işlem başına
> **−0.09R**, kâr faktörü 0.89 (tasarım ve görülmemiş dönemde aynı). 2 saatlik grafikte
> %1.5'lik stop normal fiyat gürültüsünün içinde kalıyor; işlemlerin ~%74'ü hedefe
> ulaşmadan stop oluyor. Kullanıcı kararıyla varsayılan yapıldı; **paper modda izleyin**.
> `RISK_MODE=risk` test edilen kârlı şemaya (Supertrend iz süren stop) döner.

## Coin evreni: Top 30 ve meme coin güvenliği

- **`SYMBOLS=TOP30`**: işlem listesi 24 saatlik hacme göre ilk 30 coin; stabil coinler
  (kategori + "fiyat ≈ 1$" kontrolü), tokenize altın/emtia ve wrapped tokenlar çıkarılır.
  Borsada USDT vadelisi olanlar alınır (`1000PEPE` gibi çarpanlı adlar otomatik
  eşleşir), **"Riskli" etiketli meme coinlerde işlem açılmaz**. Liste 6 saatte bir yenilenir.
- **Kaynak**: `CMC_API_KEY` varsa CoinMarketCap (ücretsiz Basic anahtar, tek istekte
  hacim + etiket + ağ), yoksa anahtarsız CoinGecko. `COINGECKO_API_KEY` (ücretsiz Demo) hızlandırır.
- **Meme güvenlik taraması** (arka planda, hacim sırasıyla, 60 dk'da bir tazelenir):
  GoPlus (EVM ağları + Solana), RugCheck (Solana), DexScreener (likidite, havuz yaşı).

| Etiket | Ne zaman |
|---|---|
| 🔴 **Riskli** | Honeypot / satılamıyor · vergi > %10 · kaynak kod doğrulanmamış · sahibi bakiyeleri değiştirebilir veya mint edebilir (sahiplik bırakılmamışsa) · Solana'da mint/freeze yetkisi açık · ilk 10 cüzdan > %50 (büyük borsada listeliyse > %80) · DEX likiditesi < 100K$ (yalnızca DEX'teyse) |
| 🟡 **Orta derece** | Küçük vergi · yükseltilebilir (proxy) kontrat · sahibi transferi durdurabilir · ilk 10 cüzdan %30–50 · LP kilitli değil · likidite 100K–1M$ · 30 günden genç · RugCheck "danger" uyarısı |
| 🟢 **Güvenli** | Yukarıdakilerin hiçbiri yok (ör. sahipliği bırakılmış, dağılımı makul, likit) |
| ⚪ **Taranıyor** | Veri henüz yok; ağ bilinmiyorsa **asla "güvenli" sayılmaz** |

İlk 10 cüzdan payı borsa, yakım ve kilitli cüzdanlar hariç hesaplanır. Etiket
**kontrat ve dağılım riskini** ölçer; fiyat riskini ölçmez — meme coinler aşırı oynaktır.
Kendi ağındaki coinler (ör. DOGE) akıllı kontrat içermediği için kontrat riski taşımaz.

## Akıllı tarayıcı

Arka planda (ayrı iş parçacığı, kendi anahtarsız borsa bağlantısı) varsayılan olarak
**15 dakikada bir**, 1 saatlik **kapanmış** mumlarla borsadaki tüm USDT vadeli
çiftlerini tarar. Telefon dostu akış:

1. **Tek istekle** tüm çiftlerin 24s özeti ve tek istekle tüm funding oranları.
   24s hacmi 10M$ altındakiler elenir, en hacimli 150 çift + izleme listesi taranır.
2. Çift başına mumlar önbellekten (taramada ~1 küçük istek). Dedektörler çift başına
   ~0.6 ms sürer.
3. Bulgu çıkan en güçlü 15 çift için 24 saatlik açık pozisyon (OI) geçmişi.

| Dedektör | Kural (kanıt olarak ölçülen değerler gösterilir) |
|---|---|
| Olağandışı hacim | Son mum hacmi ≥ son 50 mumun medyanının 3 katı |
| Güçlü momentum | 6 mumda ≥ 3 ATR hareket ve ADX ≥ 25 |
| Kırılım | 48 mumun zirvesi/dibi kapanışla geçildi, hacim ≥ 1.5× |
| Trend dönüşü | Supertrend(10,3) yön değiştirdi |
| Aşırı alım / satım | RSI(14) ≥ 75 / ≤ 25 |
| Olası likidite süpürmesi | Fitil 48 mumun zirvesini/dibini deldi, kapanış geri içeride, fitil ≥ mumun %50'si |
| Volatilite genişlemesi | Bollinger sıkışmasından ≥ 1.8× genişleme veya ATR 20 mumda ≥ 2× |
| Olası birikim | 20 mum sıkışma + yatay fiyat (≤ 4 ATR) + net pozitif OBV |
| Anormal funding | 8s eşdeğeri ≥ ±%0.05 (pozitif uç = long kalabalık → düşüş yönlü risk) |
| OI değişimi | 24 saatte ≥ ±%20 (fiyatla aynı yönde mi yorumu) |

Eşikler 10 coinin 4 yıllık 2s verisinde kalibre edildi: her dedektör mumların
yaklaşık %0.4–5.5'inde tetikleniyor (hiçbiri "her mumda" değil).
Skor = dedektör ağırlığı × güç; yön = yükseliş/düşüş skorlarının dengesi.

- **Telegram**: `/tara` en güçlü 10 bulgu, `/tara yenile` hemen yeni tarama. Skoru
  `SCAN_ALERT_MIN_SCORE` (5) üstü yeni bulgular sessiz uyarı olarak gelir (aynı mum
  için tekrar gönderilmez).
- **Panel → Araştırma**: bulgu türü, yön, skor ve hacim filtreleri; satıra dokununca
  kanıtlar; "Grafikte aç".
- **Bulgu karnesi** (`/karne`, Panel → Araştırma → Bulgu karnesi): her bulgu kaydedilir, **4 ve 24 saat
  sonra** fiyatın o yöne gidip gitmediği ölçülür. Ek istek yok (taramanın toplu fiyat
  listesi kullanılır). Örneği şişirmemek için aynı coin + aynı yön 4 saatte bir sayılır;
  bot kapalı olduğu için zamanında ölçülemeyen kayıt "kaçırıldı" sayılır, istatistiğe
  girmez. Rapor: doğru yön %, işlem maliyetini (≈ %0.17) aşan %, net ortalama, aynı
  pencerede BTC'nin aynı yönlü hareketi (piyasa kıyası), skor kademeleri. 30 örnekten az
  grup "az örnek" ile işaretlenir.
- **Şema deneyi** (`/karne` ikinci bölüm, Panel → Araştırma → Şema deneyi; yalnızca paper ve
  `RISK_MODE=fixed`): gerçek paper işlemler sizin şemanızla (+%20 / −%7 ROI) açılır; **aynı
  sinyallerde** Supertrend'in kendi çıkışı (iz süren stop + 2s yön dönüşü) bakiyeye dokunmayan
  **gölge** işlemlerle izlenir. Gölge: işlem başı risk = gerçek şemanın stopu (21$), nominal ≤
  300$ × 5x, en fazla 9 açık, coin başına bir; stop 1 dk mumlarla (fitil + kayma), komisyon iki
  bacakta, funding yok (backtest ile aynı kurallar). Rapor: işlem sayısı, kazanma %, net K/Z,
  kâr faktörü, en büyük düşüş, en uzun kayıp serisi, açık işlem. Gölge hata verse de gerçek
  işlem etkilenmez; canlı modda kapalıdır. Bot ilk açıldığında deney başlar (`shadow_start_ms`).
- **R5 gölge testi (E024)**: ikinci, bağımsız bir gölge defter (`book=st_real`) botun **gerçek
  Supertrend modunu** izler. Stopu `MAX_SL_PCT`'yi (%6) aşan sinyal gerçek ST modunda hiç oluşmadığı
  için bu defter onları yok sayar. Kendi 9 slotu ve 3.000$ gölge bakiyesi vardır; ilk defterle
  birbirini etkilemez. Kural önceden yazılı (`docs/orion/ROADMAP.md` §24), tek bakışlık:
  - İlk kez 30 kapanan gölge işlem ve 28 gün dolunca fark = gölge net − gerçek paper net hesaplanır.
  - Fark ≤ 0 ise aday düşer; > 0 ise karar sizindir, ayar değişmez.
  - 180 günde 30 işlem olmazsa yetersiz örnek.
  - Durum `/karne`, panel ⚖️ kartı ve `python -m orion golge [--kaydet]` (botun veritabanını salt
    okunur açar) ile görülür.

> Tarayıcı bulguları **işlem sinyali değildir**; botun işlem kararı yalnızca test edilmiş
> stratejiden gelir. "Olası" etiketli dedektörler örüntü hipotezidir; bu dedektörlerin
> getiri üzerindeki etkisi henüz geriye dönük test edilmedi.


## ORION araştırma katmanı (deneysel, emir göndermez)

Görev tanımı `docs/orion/PROMPT.md`, yol haritası `docs/orion/ROADMAP.md`, araştırma ajanı planı
`docs/orion/AGENT_PLAN.md`. ORION botun yerine geçmez; ölçer ve önerir, risk motorunu ve kasayı
aşamaz. Durum: **Faz 1–3 + A1 tamam** (veri, doğrulama, davranış ölçüleri, sinyal hafızası, walk-forward + istatistik).

```bash
python -m orion veri-indir                     # TÜM kripto USDT-M vadeliler (listeden çıkmışlar dahil), 2s mum + funding, 2021+
python -m orion veri-indir --coin CEKIRDEK     # yalnızca 25 çekirdek coin (~60 MB, birkaç dk)
python -m orion veri-indir --metrics 2026-10   # + OI / long-short oranları (günlük dosya; uzun tarih = çok indirme)
python -m orion kalite                         # eksik mum, sıçrama, geçersiz satır, eski/bitmiş veri raporu
python -m orion ozellik                        # 14 davranış ölçüsünün dağılımı + bakış-ileri testi
python -m orion etiketle [--tam]               # sinyal hafızası (+ gerçek funding); varsayılan yalnız yeni kısım
python -m orion taban [--fundingsiz]           # E000: sizin şema vs Supertrend, funding dahil, bölüm + %95 güven aralığı
python -m orion rapor E000                     # 12 başlıklı deney raporu (sayılar motordan)
python -m orion durum E001 TESTING             # durum değiştir; PROMISING ve sonrası motor kapısından geçer
python -m orion yorum E001 sonraki "metin"     # rapora insan yorumu
python -m orion a3 [--t1|--takip] [--kaydet]   # A3 (E001-E006) / T1 (E010-E012) / takip (E013-E015, 2026 onayı zorunlu)
python -m orion topla [--coin CEKIRDEK] [--borsa binance,okx,bybit]   # T2: trader oranlarını topla (saatlik)
python -m orion topla --durum                  # kaç gün veri birikti, toplayıcı duruyor mu
python -m orion portfoy [--sema fx,st] [--mc 500] [--min-bakiye 2000] [--komisyon 2] [--likidite 5]
                                               # R1: 9 pozisyon + kilitlerle bakiye, düşüş, alt sınıra inme olasılığı
python -m orion yol [--kontrol] [--ozet]       # R2: mum mum fiyat yolu + MFE/MAE; özet yalnız eğitim dönemi
python -m orion r3 [--egitim] [--kaydet]       # R3: çıkış aileleri E017–E021 (seçim eğitimde, karar doğrulamada)
python -m orion r4 [--egitim] [--kaydet]       # R4: meta-etiketleme E022–E023 (L2 lojistik, yalnız eğitimde kurulur)
python -m orion golge [--kaydet]               # R5: gerçek ST modu gölgesi vs gerçek paper (E024, salt okunur, tek bakış)
python -m orion deneyler [E001]                # deney kaydı (silinmez)
```

- Veri `data/orion.sqlite3`'e yazılır (botun veritabanından ayrı).
- Kaynaklar yalnızca: `data.binance.vision` (+ dizin listesi), sözleşme sınıfı için
  `fapi.binance.com/fapi/v1/exchangeInfo` ve T2 için aşağıdaki herkese açık istatistik adresleri.
- Hisse, ETF, emtia ve endeks sözleşmeleri araştırmaya girmez.
- Listeden çıkmış coinler bilerek dahildir. Yalnızca bugün yaşayan coinlerle test sonuçları
  olduğundan iyi gösterir.
- Aylık arşivde eksik kalan günler aynı kaynağın günlük dosyalarından tamamlanır; orada da yoksa
  boşluk raporlanır, doldurulmaz.
- Tüm coinler için indirme kaldığı yerden devam eder. Telefonda uzun sürer: önce şarja takın,
  `termux-wake-lock` açın.

### ORION trader verisi toplayıcısı (T2)

- Binance, OKX ve Bybit'in herkese açık long/short oranlarını saatlik olarak `trader_ratios` tablosuna ekler.
  - Anahtar gerekmez, emir göndermez, botu etkilemez.
- Neden ileriye toplama: bu borsalar yalnızca kısa geçmiş veriyor (Binance REST son 30 gün).
  - Deneye girmesi için en az 6 ay birikmesi gerekir.
- Adresler izin listesinde. Liderlik tablosu kazınmaz.
- Telefonda saatlik zamanlama:

```bash
pkg install cronie termux-services        # bir kez; sonra Termux'u kapatıp açın
sv-enable crond
crontab -e                                # şu satırı ekleyin (yolu kendi klasörünüze göre):
# 7 * * * * bash ~/oktayaltunbaran/termux-margin-bot/termux/orion-topla.sh
python -m orion topla --durum             # birikim; 3 saatten eski veri "durmuş olabilir" uyarısı verir
tail data/logs/orion-topla.log
```

- Kilit dosyası iki toplamanın üst üste binmesini engeller.
- Telefon kapalı kalırsa bir sonraki çalışmada borsanın verdiği kadar geriye doldurulur.
  - Binance 500 saat, OKX 100 saat, Bybit 500 saat geri verir.
- Panelde gösterim henüz yok (**Yakında**). Şimdilik `topla --durum` kullanın.

## Mobil panel

Bot çalışırken telefonun tarayıcısında açılan koyu temalı terminal. **Ek kurulum
gerektirmez** (Python'un yerleşik web sunucusu; Termux'ta derleme yok).

1. Bot çalışırken Telegram'da **`/panel`** yazın.
2. Gelen `http://127.0.0.1:8000/?t=...` bağlantısını telefonun tarayıcısında açın
   (anahtar çereze alınır, adres çubuğundan silinir; sonraki açılışlarda
   `http://127.0.0.1:8000` yeterli). Ana ekrana kısayol ekleyebilirsiniz.

**Hyperliquid ve balina takibi (Piyasa sekmesi, yalnız bilgi):** Hyperliquid'in herkese açık verisi
(`api.hyperliquid.xyz`, anahtar yok): tüm coinlerin açık pozisyonu ve funding'i (8 saat eşdeğeri), Binance/Bybit/
Hyperliquid tahmini funding farkı ve izlenen cüzdanların açık pozisyonları. Sekme açıkken dakikada bir okunur; botun
kararlarına ve risk motoruna girmez. İzlenecek cüzdanları Termux'ta bir kez seçin (sıra listesi ~40 MB, Wi-Fi önerilir;
satır satır okunur, son 30 günde en çok kazanan aktif 20 hesap):

```bash
python main.py balina-sec       # data/hl_whales.json; istediğinizde yeniden çalıştırıp listeyi tazeleyin
```

**Kalıcı giriş (PIN):** Telegram bağlantısı çoğu telefonda Telegram'ın kendi tarayıcısında açılır; giriş
orada kalır ve ana ekrandaki uygulama tekrar şifre ister. Bunun yerine Termux'ta bir kez:

```bash
python main.py panel-pin        # 6-8 rakam, ekranda görünmez; kaldırmak: python main.py panel-pin sil
```

Sonra uygulamayı açın, kilit ekranında PIN'i girin; cihaz 1 yıl hatırlanır (yalnız tarayıcı verisi silinirse
tekrar sorar). PIN yalnızca Termux'tan belirlenir; diskte tuzlu scrypt karması (`data/panel_pin.json`, 0600).
5 hatalı denemeden sonra artan bekleme (en fazla 1 saat, yeniden başlatma sıfırlamaz); başarılı girişte ve
3/5/10/20 hatada Telegram bildirimi.

### Uygulama olarak kurma (PWA)

Panel, telefona **kurulabilir bir uygulama**dır: ana ekranda kendi simgesiyle,
tarayıcı çubuğu olmadan tam ekran açılır. Chrome'da paneli açıp **⋮ → "Uygulamayı
yükle"** (veya Ayarlar → Uygulama).
Güncellemeler `python main.py guncelle` ile gelir; APK derlemek gerekmez.

- Simgeye uzun basınca kısayollar çıkar: Açık işlemler, Neden işlem yok?, Sağlık (hiçbiri işlem yapmaz).
- Uygulama kabuğu telefonda önbellektedir: bot kapalıyken de açılır, **"Bota ulaşılamıyor"** yazar, son veri
  saatini ve yapılacak adımı gösterir; ekrandaki eski sayılar soluklaşır.
- Bot güncellenince üstte **"Yeni sürüm hazır · Yenile"** çıkar.
- Bildirimler Telegram'dan gelir; panel bildirim göndermez.
- Piyasa/hesap verisi (`/api/`) **asla önbellekten gösterilmez**.
- Android geri tuşu coin ekranından önceki sekmeye döner.

| Sekme | İçerik |
|---|---|
| Ana Sayfa | Bakiye ve K/Z eğrisi, yapılacak tek iş kartı, stopa en yakın 3 işlem, **Neden yeni işlem yok?** (`/neden` ile aynı), sıradaki 3 aday, piyasa satırı |
| Piyasa | Üstte sabit **arama**, yana kayan süzgeçler (Tümü, Favori, Botun coinleri, Tarayıcı, Top 30, Meme), sıralama; ilk 30 satır, sonra "Daha fazla". Yükselen/düşen, funding, açık pozisyon, Hyperliquid ve balina kartları katlı. Coine dokununca **coin ekranı**: ekranın yarısı grafik, açılıp kapanan göstergeler, açık işlemin giriş ve stop çizgisi, analiz |
| Araştırma | Onay bekleyen sinyaller (yalnız varsa), giriş seviyeleri, botun son analizleri, akıllı tarayıcı, bulgu karnesi, **gölge testler** (yalnız gün ve işlem ilerlemesi; ara getiri gösterilmez), sinyal günlüğü |
| 💼 İşlemler | **Açık:** net K/Z, R, stopa uzaklık çubuğu, sıralama, **Tümünü kapat**; satıra dokununca işlem ayrıntısı (grafik, stop çalışırsa sonuç, zaman çizelgesi, **İşlemi kapat**). **Geçmiş:** gün gün, süzgeçli. **Performans:** net, kâr faktörü, düşüş, ortalama R, sapma bekçisi, portföy, risk izleme. **Demo:** sanal hesap |
| Ayarlar | **Kontrol merkezi** (acil durdurma veri gelmese de görünür), sağlık, yedek, uygulama, API anahtar kasası, **Botun ayarları** (salt okunur, Türkçe açıklamalı; çakışan ayar uyarı olur), Gelişmiş (sistem, hatalar, eşitlik, hız) |

Likidasyon verisi borsalarca yalnızca WebSocket akışıyla yayınlandığı için panelde
şimdilik açıkça "VERİ YOK" gösterilir (uydurulmaz). Her veri bloğunda türü ve zamanı yazar: **GERÇEK** (borsa/servis verisi),
**HESAPLANAN** (indikatör/istatistik), **TAHMİN** (plan seviyeleri),
**SİMÜLASYON** (paper işlemler). Veri alınamazsa alan boş kalır, uydurulmaz.

**Güvenlik:** yalnızca `127.0.0.1`'e bağlanır (Wi-Fi'daki cihazlar erişemez);
telefondaki diğer uygulamalara karşı erişim anahtarı (`data/dashboard_token`, 0600);
DNS rebinding'e karşı Host kontrolü; katı CSP (yalnızca kendi betikleri); dış
kaynaklı metinler (coin adları) asla HTML olarak işlenmez.

### Panelden işlem: elle onay ve acil durdurma

Panel düğmeleri Telegram düğmeleriyle **aynı kod yolunu** kullanır: risk kontrolleri,
pozisyon boyutu, borsada stop emri ve Telegram bildirimi aynen uygulanır. İşlem
panelin iş parçacığında değil, botun ana döngüsünde (en geç ~3 sn içinde) yürütülür;
böylece Telegram ile aynı anda basılan düğmeler çakışmaz.

| İşlem | Onay |
|---|---|
| ✅ Pozisyonu aç / ❌ Geç | Onay penceresi (canlı modda kırmızı "GERÇEK PARA" uyarısı) |
| Kapat (tek pozisyon) | Onay penceresi |
| Tümünü kapat | **KAPAT** yazmak zorunlu |
| Duraklat / Devam, Oto işlem aç/kapat | Onay penceresi |
| 🚨 ACİL DURDURMA | Yeni işlemleri durdurur, oto işlemi kapatır, bekleyen onayları iptal eder. "Tüm açık pozisyonları da kapat" işaretliyse **KAPAT** yazmak zorunlu ve pozisyonlar piyasa fiyatından kapatılır; işaretsizse pozisyonlar borsadaki stoplarla korunmaya devam eder. Telegram'a 🚨 bildirimi gider. Sürdürmek için `/devam` veya panelde ▶ Devam. |

Her panel işlemi Telegram'a "🖥 Panel işlemi" olarak bildirilir ve veritabanına
(`panel:approve`, `panel:emergency` …) denetim kaydı olarak yazılır. Yapay zekâ veya
tarayıcı bulguları hiçbir zaman kendiliğinden işlem açamaz; işlem yalnızca sizin
onayınızla (veya açıkça açtığınız oto işlem moduyla) açılır.

**İşlem uç noktasının korumaları** (`POST /api/action`): yalnızca çerezle kimlik
(adres çubuğundaki anahtar işlem için kabul edilmez), Host + Origin kontrolü, CSRF
anahtarı (oturum anahtarından HMAC ile türetilir), yalnızca JSON, ≤ 2 KB gövde,
sabit işlem/argüman izin listesi (biçim doğrulaması), tek kullanımlık nonce (çift
basma/tekrar oynatma engeli), dakikada en fazla 20 işlem.

### 🎮 Demo hesap (yalnızca simülasyon modu)

Botun simülasyonundan **ayrı**, sizin elle işlem açıp kapattığınız sanal hesap
(başlangıç 3000 USDT). Canlı modda (`MODE=live`) tamamen kapanır.

- **İşlem açma:** bir coine dokunun → coin ekranında **🎮 Demo işlem**: LONG/SHORT, marjin,
  kaldıraç (1–20x), isteğe bağlı stop/hedef → onay. Piyasa fiyatından, aleyhte kayma ve
  taker komisyonuyla açılır; borsaya emir gitmez.
- **İşlemler → Demo:** varlık, kullanılabilir bakiye, anlık K/Z (5 sn'de bir
  güncellenir; şimdi kapatılsa alınacak net tutar), gerçekleşen ve yatırılana göre toplam
  K/Z, açık pozisyonlar (ROI %, likidasyon fiyatı ve uzaklığı), **Kapat**, işlem geçmişi.
- **➕ Bakiye ekle:** likidasyondan sonra (veya istediğinizde) sanal USDT ekler. Toplam K/Z
  yatırılan tutara göre hesaplanır, yani bakiye eklemek zararı gizlemez.
- **İzleme (10 sn):** 1 dakikalık mumların en yüksek/en düşük değerleriyle; aynı mumda hem
  zarar hem hedef varsa kötümser (zarar). Öncelik: likidasyon > stop > hedef. Likidasyonda
  kayıp marjinle sınırlıdır (izole). Stop/hedef/likidasyon Telegram'a bildirilir.
- Likidasyon fiyatı bakım marjı oranıyla (MMR) tahmin edilir; borsanın kademeli MMR ve
  likidasyon ücreti nedeniyle gerçek değer biraz farklı olabilir.

## Güvenlik tasarımı

**Emir yürütme (`LiveBroker`):**

1. Tek yönlü (one-way/net) pozisyon modu, **izole** marjin, sabit kaldıraç ayarlanır.
2. Girişten sonra pozisyon borsadan okunur; **gerçek** giriş fiyatı, miktar,
   likidasyon fiyatı ve marjin modu doğrulanır. Marjin modu izole değilse veya
   likidasyon stop'a çok yakınsa pozisyon **anında kapatılır**.
3. Stop-loss **borsada (sunucu tarafında)**, `reduceOnly`, **mark fiyatla** tetiklenen
   emir olarak durur. Telefon kapansa, internet kesilse, Termux öldürülse bile çalışır.
4. Stop-loss 3 denemede konamazsa pozisyon **derhal kapatılır**; korumasız pozisyon kalmaz.
5. Stop taşırken önce **yeni** stop konur, sonra eskisi iptal edilir (arada korumasız an yok).
6. **Kapanış kanıtla kabul edilir.** Borsa pozisyon listesini bir an yanlışlıkla boş gönderirse işlem kapanmış
   sayılmaz. Stop ve hedef emirleri ancak pozisyon listede yoksa **ve** kapanış kaydı (dolumlar) görüldüyse silinir.
   Kayıt yoksa işlem açık kalır, 2 dakika sonra uyarı gelir. `/kapat` liste boşken de kapatma emrini gönderir; kayıt
   hiç bulunamazsa işlem tahmini fiyatla kapanır, stop borsada bırakılır ve mesajda bu yazılır.
7. **Sizin işleminize dokunmaz.** Botun işlemi kapandıktan sonra aynı coinde kendi işleminizi açarsanız bot ona stop
   koymaz, onu kapatmaz, emirlerinizi silmez. Pozisyonun kimin olduğuna görünüşüne göre değil dolum kaydına göre karar
   verir; kayıt okunamıyorsa emir göndermeden bekler ve uyarır. İşlemi bitince yalnız kendi koyduğu emirleri siler.
   Botun **açık** işlemine elle ekleme ya da azaltma yaparsanız pozisyon botun işlemi sayılmaya devam eder.
8. **Geciken çıkış yeniden denenir.** Supertrend çıkışı ya da stop taşıma ağ hatasına, geç gelen muma veya yarım kalan
   tura denk gelirse sonraki 2 saatlik mum beklenmez: her izlemede (30 sn) aynı mum ve aynı kuralla yeniden denenir
   (simülasyonda da). Borsadaki stop bu sırada yerinde durur.
9. Borsada botun bilmediği pozisyon varsa uyarı verir ve o sembolde işlem açmaz
   (kilit, pozisyon kapanınca kalkar; tek boş okumayla kalkmaz).
10. **Stop bekçisi**: her 60 sn borsadaki SL/TP emirleri kontrol edilir; silinmişse yeniden
    kurulur, kurulamazsa pozisyon kapatılır. Emir listesi okunamazsa hiçbir şey yapılmaz
    ("eksik veri = emir yok" varsayılmaz).
11. **Güvenli tarafta açılış**: borsa ile uzlaştırma başarılı olmadan yeni işlem açılmaz
    (15 dk'da bir tekrarlanır).
12. **Belirsiz giriş**: giriş emrinde ağ hatası olursa emir körü körüne tekrar gönderilmez;
    pozisyon borsada aranır, bulunursa stop konur.
13. **Tek kopya kilidi** (`data/bot.lock`): aynı anda ikinci bot çalışamaz.
14. API anahtarı reddedilirse ayrı uyarı; her gün "💓 Bot çalışıyor" mesajı (gelmezse bot durmuştur).

**Sinyal onayı:** Varsayılan olarak her sinyal Telegram'da `✅ Pozisyonu aç / ❌ Geç`
düğmesiyle gelir (15 dk geçerli). Onay anında fiyat sinyalden 0.5R'den fazla
uzaklaşmışsa işlem açılmaz. Bot yeniden başlarken birikmiş eski düğme basışlarını yok sayar.

**Erişim:** Yalnızca `TELEGRAM_CHAT_ID`'den gelen mesaj/düğmeler işlenir. Botu grup
yerine **özel sohbette** kullanın.

**Anahtarlar:** `.env` dosyası `chmod 600`, git dışı. Log'larda token ve API
anahtarları maskelenir. **Para çekme (withdraw) iznini asla açmayın.**

Borsaya giden **gerçek HTTP istekleri** test edildi (`tests/test_ccxt_wire.py`):

| Borsa | Stop-loss isteği |
|---|---|
| Binance | `POST /fapi/v1/algoOrder` · `type=STOP_MARKET` · `reduceOnly=true` · `workingType=MARK_PRICE` |
| Bybit | `POST /v5/order/create` · `triggerDirection` (long: 2, short: 1) · `triggerBy=MarkPrice` · `reduceOnly` |
| OKX | `POST /api/v5/trade/order-algo` · `ordType=conditional` · `slOrdPx=-1` · `slTriggerPxType=mark` · `tdMode=isolated` |

---

## Kurulum (Termux)

### 1. Uygulamalar

- **Termux** ve **Termux:Boot** — ikisini de **aynı kaynaktan** kurun
  (F-Droid veya Termux'un GitHub sürümleri). Farklı kaynaklardan kurulan eklentiler
  imza uyuşmazlığı nedeniyle çalışmaz.
- Termux:Boot'u kurduktan sonra **bir kez açın** (Android açılış iznini böylece alır).

### 2. Kodu indirin ve kurun

```bash
pkg update -y && pkg install -y git
git clone -b claude/telegram-margin-long-short-bot-w7fh3f \
    https://github.com/oktayaltunbaran/oktayaltunbaran.git
cd oktayaltunbaran/termux-margin-bot
bash termux/install.sh
```

> Depo özel (private) ise `git clone` GitHub kullanıcı adı ve bir
> **Personal Access Token** ister (şifre kabul edilmez).

`install.sh` şunları yapar: sistem paketleri (`python`, `python-cryptography`,
`termux-services`), `.venv` sanal ortamı, `ccxt==4.5.93` (`--no-deps`), `.env`
şablonu (`chmod 600`) ve testler.

### 3. Yapılandırma

```bash
nano .env                         # TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
.venv/bin/python -m bot chatid    # chat id'nizi bilmiyorsanız
.venv/bin/python -m bot check     # Telegram + 3 borsa + strateji bağlantı testi
bash termux/run.sh                # ön planda deneme (Ctrl+C ile durdur)
```

---

## Telegram ve borsa API ayarları

### Telegram

1. Telegram'da **@BotFather** → `/newbot` → isim verin → **token**'ı `.env`'ye yazın.
2. Kendi botunuza `/start` yazın.
3. `.venv/bin/python -m bot chatid` → çıkan sayıyı `TELEGRAM_CHAT_ID`'ye yazın.

### Borsa API anahtarı (yalnızca `MODE=live`)

Genel kural: **Okuma + Vadeli işlem (Futures/Contract trade)** izni. **Çekim izni asla.**
Mobil IP adresi sürekli değiştiği için IP kısıtlaması çoğu zaman uygulanamaz; bu
yüzden izinleri minimumda tutmak kritik. Borsalar IP bağlanmamış anahtarların
geçerlilik süresini veya izinlerini sınırlayabilir — süre dolarsa anahtarı yenileyin.

| Borsa | Notlar |
|---|---|
| **Binance** | USDⓈ-M Futures hesabını açın. API Management → "Enable Futures". `.env`: `BINANCE_API_KEY/SECRET` |
| **Bybit** | Unified Trading hesabı → API → System-generated → *Contract: Orders & Positions*. **Not:** Unified hesapta izole marjin **hesap düzeyinde** bir ayardır; bot `ISOLATED_MARGIN`'e geçmeyi dener. Hesapta cross modda başka pozisyon varsa geçiş başarısız olur ve `REQUIRE_ISOLATED=true` olduğu için bot işlemi açıp hemen kapatır — böyle bir durumda hesabı elle izole moda alın. |
| **OKX** | Hesap modu vadeli işleme izin vermeli ("Spot and futures" veya üstü). API → *Trade* izni + **passphrase** (kasa sorar). Bot pozisyon modunu "net"e almayı dener; açık pozisyon varken bu ayar değişmez, bot o durumda long/short modunu algılayıp ona göre emir gönderir. |

### Şifreli anahtar kasası (önerilen)

Anahtarları `.env`'ye düz metin yazmak yerine şifreli kasaya koyun:

```bash
python main.py kasa olustur        # anahtarları gizli girişle sorar, parola belirlersiniz
```

- Dosya: `data/credentials.enc` (izin 600). **AES-256-GCM** ile şifrelenir; anahtar,
  parolanızdan **scrypt** (N=2¹⁵, r=8) ile türetilir. Dosyada tek bayt değişirse veya
  şifreleme parametreleri zayıflatılırsa kasa açılmaz.
- `.env`'de anahtar varsa taşımayı önerir. Her iki durumda da `.env` ve `.env.bak`
  içindeki düz metin anahtar satırları **boşaltılır**. En güvenlisi borsada yeni anahtar
  oluşturup kasaya elle girmektir (eski anahtar diskte iz bırakmış olabilir).
- **Canlı modda bot kilitli açılır.** Telefon yeniden başlayınca Telegram'a
  "🔒 Kasa KİLİTLİ" gelir. Panel → ⚙️ Sistem → **API anahtar kasası** bölümünden
  parolayı girersiniz. Kilitliyken yeni işlem, stop bekçisi ve uzlaştırma çalışmaz;
  açık pozisyonların stopları borsada durur. Termux'ta elle `python main.py`
  çalıştırırsanız parola orada da sorulur.
- Kilit açılırken borsaya bağlanılır ve anahtarın **çekim izni** sorgulanır
  (Binance `apiRestrictions`, Bybit `query-api`, OKX `account/config`). Çekim izni
  açıksa kasa **açılmaz**.
- Parola diske, loga, Telegram'a ve denetim kaydına yazılmaz. 3 hatalı denemeden
  sonra bekleme süresi uygulanır (30 sn, sonra her hatada iki katı, en çok 1 saat).
  **Parolayı asla Telegram'a yazmayın.**
- Parolayı unutursanız kasa açılamaz: borsada yeni anahtar oluşturup kasayı yeniden
  kurarsınız (`kasa sil` → `kasa olustur`).
- Sınır: çözülen anahtarlar çalışan botun belleğindedir; telefona root erişimi olan
  biri bunları okuyabilir. Kasa, diskteki dosyanın (yedek, kopya, kayıp telefon) çalınmasına karşı korur.

| Komut | İşlev |
|---|---|
| `python main.py kasa olustur [borsa]` | Kasa oluştur (borsa yoksa `EXEC_EXCHANGE`) |
| `python main.py kasa ekle okx` | Başka borsa anahtarı ekle/değiştir |
| `python main.py kasa test` | Parolayı ve kasadaki anahtarları (maskeli) göster |
| `python main.py kasa parola` | Parolayı değiştir |
| `python main.py kasa sil` | Kasayı sil (`SIL` yazarak onay) |

**Demo hesap:** `USE_TESTNET=true` → Binance/Bybit "Demo Trading", OKX "Demo Trading"
anahtarlarıyla çalışır (demo anahtarlarını ilgili borsanın demo panelinden oluşturun).

---

## Arka planda kesintisiz çalıştırma

```bash
bash termux/service-install.sh
# termux-services yeni kurulduysa: Termux'u bildirimden "Exit" ile kapatıp açın, sonra:
sv-enable marginbot && sv up marginbot
```

| İşlem | Komut |
|---|---|
| Durum | `sv status marginbot` |
| Durdur / başlat | `sv down marginbot` / `sv up marginbot` |
| Yeniden başlat | `sv -w 30 restart marginbot` (süren bir ağ isteği bitene kadar 30 sn bekler; `timeout` yazarsa `sv status marginbot` ile süreç numarasının değiştiğini kontrol edin) |
| Canlı log | `tail -f $PREFIX/var/log/sv/marginbot/current` |
| Ayrıntılı log | `tail -f data/logs/bot.log` |
| `.env`'yi yeni sürüm ayarlarına taşı | `.venv/bin/python -m bot ayar-guncelle` (token, anahtar, mod korunur; yedek `.env.bak`) |
| Güncelle | `bash termux/update.sh` ya da `python main.py guncelle` (git pull → ~15 sn duman testi → tam test → yeniden başlat; kırmızıda durur, eski kod çalışır; son satır `GUNCELLEME TAMAM/DURDU`; `--zorla`, `--duman`) |
| Sağlık | `python main.py saglik` (= Telegram `/saglik`; bot kapalıyken de okur) |
| BTC + BTC.D | `python main.py dominans` (= Telegram `/dominans`; filtre `ayar DOM_FILTER=kapali\|matris\|alt`, yalnız paper) |
| F1b gölge yarış | `python main.py golge-f1b` (E040; hazırlık dolana kadar yalnız sayılar) |

- **Servis bekçisi** (`WATCHDOG_MIN`, varsayılan 20 dk; 0 = kapalı): bot bu süre ilerleme göstermezse servis altında
  kendini kapatır, runit yeniden başlatır. Bot 15 dk'dan uzun kapalı kaldıysa açılışta Telegram'a
  "🔁 Bot yeniden başladı · X kapalıydı · kaçırılan 2s mum N" yazar.
- **runit** botu çökerse otomatik yeniden başlatır. Hatalı `.env`'de saniyede bir
  yeniden başlama döngüsüne girmemek için 60 sn bekler.
- **Termux:Boot** telefon açılınca `termux-wake-lock` alır ve servisleri başlatır.

### Günlük şifreli yedek (telefon bozulursa)

İşlem geçmişi, paper bakiye, ayarlar (`.env`), kasa ve panel PIN'i yalnız telefonda durur; kod GitHub'da.

```bash
termux-setup-storage                 # bir kez: Indirilenler klasorune erisim
python main.py yedek kur             # yedek parolasi belirle + ilk yedek
python main.py yedek durum           # son yedekler
python main.py yedek prova           # en yeni yedeği geçici klasörde açıp denetler; kayıtlara dokunmaz
```

- Bot her UTC gününde bir kez `Indirilenler/ORION-yedek/orion-yedek-TARIH.orionbak` yazar (son 7 tutulur), Telegram'a
  sessiz bildirim gönderir. Dosyaları arada bir **Google Drive'a yükleyin** (telefonda kalan yedek telefonla gider).
- İçerik: `data/` (SQLite dosyaları çalışırken tutarlı anlık kopya; loglar hariç) + `.env`.
- Şifreleme açık anahtarlı: yedek parolasından türeyen X25519 anahtarı + AES-256-GCM. Telefonda yalnız açık anahtar
  durur; bot yedeği **alabilir ama açamaz**. Yedeği yalnız parola açar; **parolayı unutursanız yedek açılmaz**.
  Parolayı kâğıda yazın, sohbete/Telegram'a yazmayın.
- Geri yükleme (yeni telefonda kurulumdan sonra, bot durmuşken):
  `python main.py yedek-ac ~/storage/downloads/orion-yedek-TARIH.orionbak` → eski `data/` ve `.env` silinmez,
  `data.eski-…` / `.env.eski-…` olarak saklanır; sonra `sv up marginbot`.

### Android ayarları (çok önemli)

Android, arka plandaki uygulamaları agresif biçimde öldürür:

1. **Ayarlar → Uygulamalar → Termux → Pil → Kısıtlamasız** (Unrestricted / "Optimize etme").
2. Termux bildiriminde **"Acquire wakelock"** görünmeli (servis bunu otomatik alır).
3. Üretici pil yöneticileri (Xiaomi/MIUI, Samsung, Huawei vb.): Termux'u
   "otomatik başlatma" ve "uyutulmayacak uygulamalar" listesine ekleyin.
4. **Android 12+ "phantom process killer"**: Android 14+ cihazlarda
   *Geliştirici seçenekleri → "Alt süreç kısıtlamalarını devre dışı bırak"*.
   Daha eski sürümlerde bilgisayardan ADB ile:
   `adb shell "settings put global settings_enable_monitor_phantom_procs false"`
5. Telefonu mümkünse şarjda ve Wi-Fi'da tutun. Unutmayın: telefon kapansa bile
   **stop-loss borsada** durur; yalnızca breakeven, zaman stopu ve yeni sinyaller durur.

---

## Telegram komutları

| Komut | Açıklama |
|---|---|
| `/durum` | Mod, bakiye, açık pozisyon, risk korumaları, sonraki analiz zamanı |
| `/analiz` | Tüm coinler tek mesajda: fiyat, trend yönü, **sonraki işlemin tetik seviyesi** (işlem açmaz) |
| `/analiz ETH` | Tek coin ayrıntısı: kontroller ✅/▫️, 3 borsanın spot/perp/funding tablosu, **giriş / stop / çıkış şeması** |
| `/tara` · `/tara yenile` | Akıllı tarayıcının en güçlü bulguları · hemen yeni tarama |
| `/karne` | Tarayıcı bulgularının 4 ve 24 saat sonraki gerçek sonucu + şema deneyi (sizin şema vs gölge Supertrend) |
| `/panel` | Mobil panel bağlantısı |
| `/top30` | 24s hacme göre en büyük 30 coin (stabil coin/altın/wrapped hariç): hacim, değişim, borsadaki vadeli karşılığı ve işlemde olup olmadığı |
| `/meme` | En hacimli 30 meme coin: **ağ** (Solana, Ethereum, Base…) ve **güvenlik etiketi** 🟢 Güvenli / 🟡 Orta derece / 🔴 Riskli |
| `/meme PEPE` | Tek meme coin: kontrat adresi, holder sayısı, ilk 10 cüzdan payı, DEX likiditesi, yaş ve etiketin gerekçeleri |
| `/backtest [ETH] [gün]` | Geçmiş veride test (varsayılan: tüm semboller, 365 gün; 30–1095). Borsanın gerçek asgari tutarlarıyla; isabet, kâr faktörü, maks. düşüş, long/short ayrımı, son işlemlerin giriş→çıkış fiyatları |
| `/pozisyon` | Açık pozisyon, stop/hedef/likidasyon, net K/Z ve R, stop çalışırsa sonuç, toplam |
| `/kapat` | Her açık pozisyon için ayrı tuş (anlık K/Z ile) + "Tümünü kapat"; 60 sn geçerli, her tuş tek kullanımlık, tarama sürerken de hemen çalışır; sonuç her zaman tek özet mesajı ("3/3 kapatıldı · net …", kapanmayanlar nedeniyle) |
| `/rapor` | Son 7 gün ve tüm zamanlar: isabet, net K/Z, kâr faktörü, maks. düşüş, ortalama R |
| `/dominans` | BTC 24s + BTC.D durumu (R1 BTC sürüklüyor / R2 altlara akış / R3 savunma / R4 geniş satış), vekil ve gerçek BTC.D (CoinGecko), filtre ayarı. Geçmiş testte filtre anlamlı fark yaratmadı (E041/E042, ROADMAP §51) |
| `/neden` | Neden yeni işlem yok? Son mum / 24 saat / 7 gün: taranan → sinyal → elenen (nedeniyle) → açılan (panel Ana Sayfa ile aynı hesap) |
| `/saglik` | Tek mesajda bot sağlığı: yaşam işareti, son tur, kilitler, sapma, hızlı giriş, son yedek; en altta ✅ iyi / ⚠️ dikkat |
| `/haftalik` | Son 7 günün özeti (her UTC Pazartesi kendiliğinden, sessiz): işlem, kazanan %, net $/R, en büyük düşüş, önceki haftaya fark, sapma, yedek hatırlatması, F1b gölge sayıları |
| `/dur` / `/devam` | Yeni işlemleri duraklat / sürdür (`/devam` seri kayıp sayacını sıfırlar) |
| `/oto ac` / `/oto kapat` | Otomatik işlem (onaysız) aç/kapat |
| `/ayarlar` | Geçerli ayarlar |

Mod (`paper`/`live`) ve borsa değişikliği **bilerek** Telegram'dan yapılamaz:
`.env` düzenlenip servis yeniden başlatılmalıdır.

---

## Kademeli geçiş planı

| Aşama | Ayar | Süre | Geçiş kriteri |
|---|---|---|---|
| 1. Paper | `MODE=paper`, `AUTO_TRADE=false` | 2–4 hafta | ≥ 20 işlem, kurallar anlaşıldı, `/rapor` makul |
| 2. Demo | `MODE=live`, `USE_TESTNET=true` | 1–2 hafta | Emirler, SL/TP, breakeven borsa panelinde doğru görünüyor |
| 3. Canlı (onaylı) | `MODE=live`, `USE_TESTNET=false`, `AUTO_TRADE=false` | 2+ hafta | Her sinyali siz onaylıyorsunuz |
| 4. Canlı (otomatik) | `/oto ac` | — | Yalnızca 3. aşama sonuçlarından memnunsanız |

Canlı aşamalardan önce anahtarları kasaya koyun (`python main.py kasa olustur`). Her aşamada önce `python main.py check` çalıştırın (kasa varsa parola sorar ve çekim iznini denetler).

---

## Backtest

Telegram'dan: `/backtest` (tüm semboller, 365 gün) veya `/backtest ETH 730`.
Termux'tan:

```bash
.venv/bin/python -m bot backtest ETH 365
.venv/bin/python -m bot backtest          # tüm semboller
```

Rapor nasıl okunur:

| Satır | Anlamı | Kabaca iyi |
|---|---|---|
| Kar fakt. | Toplam kazanç / toplam kayıp | > 1.3 |
| Isabet | Kazanan işlem oranı (2R hedefte %35–45 normaldir) | > %35 |
| Maks. dusus | Zirveden en büyük sermaye düşüşü | < %25 |
| Acilamayan sinyal | Borsa asgari tutarı riskinize göre yüksek (örn. BTC) | düşük |
| Al-tut | Aynı dönemde sadece fiyat değişimi (karşılaştırma için) | — |

Tek bir sembol/dönemde iyi görünen sonuç yeterli değildir: en az 3 sembol ve
1–2 yıl test edin, sonuçlar tutarlıysa paper modda gerçek zamanlı doğrulayın.

Varsayımlar **bilerek kötümser**: giriş sinyalden sonraki mumun açılışından + kayma;
aynı mumda hem SL hem TP'ye değildiyse SL sayılır; breakeven bir sonraki mumdan
geçerli; her iki bacakta komisyon. Funding/OI/baz filtreleri geçmiş veride
uygulanmaz (canlı bot daha seçicidir). Funding ödemeleri dahil değildir.

> Backtest sonucu gelecek performansın garantisi değildir. Parametreleri tek bir
> backtest'e göre "optimize etmek" aşırı uyuma (overfitting) yol açar.

---

## Doğrulama ve testler

```bash
.venv/bin/python -m unittest discover -s tests -t . -v
```

1297 test (ağ gerektirmez):

| Test | Kapsam |
|---|---|
| `test_indicators` | EMA/RSI/ATR/ADX bilinen değerler ve uç durumlar (geliştirmede TA-Lib ile 5 rastgele seride ≤ 2e-14 fark) |
| `test_config` | `.env` ayrıştırma, likidasyon/stop tutarlılığı, hatalı değerler |
| `test_risk` | Riskin aşılmaması, 150 USDT tavanı, bakiye tavanı, OKX kontrat büyüklüğü, asgari tutar reddi |
| `test_strategy` | Long/short sinyali, funding/sapma/eksik borsa blokları, canlı mumun atılması |
| `test_execution` | LiveBroker: emir sırası, SL başarısızsa acil kapatma, cross marjin reddi, likidasyon kontrolü, stop taşıma sırası, yetim emir temizliği |
| `test_late_entry` | Canlı giriş belirsizliği: pozisyon geç görünürse, ağ koparsa veya bot emirden hemen sonra kapanırsa stop konur ve işlem kaydedilir; ikinci emir gönderilmez; kullanıcının kendi pozisyonuna dokunulmaz |
| `test_empty_position` | Boş pozisyon listesi: borsa açık pozisyonu göstermezse stop silinmez, işlem açık kalır, uyarı gelir; kapanış yalnız dolum kaydıyla (gecikmeli, kısmi, bir haftadan eski, likidasyon; önceki işlemin kaydı sayılmaz); /kapat emri gerçekten gönderilir; rastgele arıza dizileri; gerçek ccxt sınıflarıyla istek biçimi, okuma ve hata kodları; liste boş gelse de kullanıcının pozisyonunun üstüne giriş yapılmaz |
| `test_own_position` | Kullanıcının kendi işlemi: botun işlemi kapandıktan sonra aynı coinde açılan pozisyona (ters, aynı yön, birebir aynısı) emir gönderilmez, stopu silinmez; dolumlar okunamıyor ya da görüneni açıklamıyorsa beklenir ve haber verilir; botun işlemine ekleme/azaltma onu botun olmaktan çıkarmaz; bot yalnız kendi emirlerini siler, yanıtı kaybolan stoplar birikmez; OKX çift yönlü hesap; rastgele işlem dizileri |
| `test_exit_retry` | Geciken çıkış: ağ hatası, geç gelen mum, yarım kalan tur, kilitli kasa ya da tarama listesinden düşen coin yüzünden yapılamayan Supertrend çıkışı ve stop taşıma aynı mumda yeniden denenir; önce tur bakar, ağ yokken izleme başına tek deneme, her şey yapıldıysa ek istek yok; arızalar sonucu değiştirmez, yalnız geciktirir |
| `test_close` | /kapat: pozisyon bazında tuşlar + tümünü kapat, tek kullanımlık onay, süre basıştan, analiz turu sırasında hemen işlenir, mod filtresi, kısmi hatada özet (kısıtlamaya takılmaz), panel aynı fonksiyon; canlıda kapatma sonrası borsada pozisyon sıfır mı kontrolü (`test_execution`) |
| `test_panel_pin` | Panel PIN'i: zayıf PIN reddi, diskte yalnız karma (0600), yeniden başlatmada geçerli, 5 hatadan sonra artan bekleme (doğru PIN de reddedilir, yeniden başlatma sıfırlamaz), POST /login: Host/Origin/gövde kontrolü, 1 yıllık HttpOnly çerez, Telegram bildirimi; `panel-pin` komutu (eşleşmeyen/zayıf PIN reddi, silme) |
| `test_parity` | Telegram = panel = veritabanı: Türkçe sayı biçimi Python (`bot/fmt.py`) ve panel JS (`dashboard/static/fmt.js`) 400+ değerde birebir aynı; `/pozisyon` metnindeki her sayı = panel API; evrenden düşen coinde fiyat; mod süzgeci; `/rapor` = panel istatistiği (1000 sınırı yok); risk sayacı = risk motoru; ayar metni; kayıpsız kâr faktörü; canlı bakiye zamanı |
| `test_panel_ui` | Panel arayüzü (P5): tüm kontroller ≥ 44 px dokunma alanı, acil durdurma onay kutusu etiketinin tamamı dokunulabilir, Portföy'de botun pozisyonları demo hesaptan önce, veri yaşı ("12 sn önce", 2 dk'dan eskiyse sarı), ayarlarda tekrar eden etiket yok |
| `test_panel_diag` | Eşitlik bekçisi (P6): Telegram kod yolu = panel API (9 sayı), farkı yakalar, salt okunur; JS hata günlüğü: anahtar/token/e-posta ayıklanır, çerez + Origin + CSRF + boyut + ayrı hız sınırı (işlem bütçesini yemez) |
| `test_retarget` | TP ayarı değişince açık pozisyonların hedefi: yeni işlemle aynı formül, ayar aynıysa dokunulmaz (eski işlemlerde çıkarımla), iz süren/başka mod/risk modu hariç, simülasyonda geriye dönük kâr yok, canlıda önce yeni hedef emri sonra eskisinin iptali, fiyat geçmişse stop bekçisi kârı alır, hata olursa eski hedef kalır, yanıtı kaybolan hedef emri sonradan silinir |
| `test_live` | Canlı akış (H1): Binance/Bybit/OKX ham uç ayrıştırma (teslimli/USDT dışı atlanır), abone yokken borsaya istek yok, ağırlık bütçesi ≤ 150/dk, bayat fiyat gösterilmez, hata sonrası son iyi değer yaşıyla, pozisyon K/Z = Telegram formülü, eksik fiyat uydurulmaz, DB imzası, fiyat listesi ccxt'siz, `/api/stream` kimlik/izleme listesi/4 bağlantı sınırı/Server-Timing; ilk açılış: akış yokken fiyat isteği akışı kısa süre başlatır (ccxt yok), piyasa özeti blokları paralel + eski veri hemen (tazeleme arka planda), hiç verisi olmayan blok "yükleniyor" (uydurma yok, tek uçuş) |
| `test_entry_delay` | Alım gecikmesi ölçümü (`python main.py giris-gecikmesi`): sinyal mumu kapanışı → giriş süresi, fiyat etkisi long/short yönü, paper simüle kaymanın ayrılması, gecikme grupları, sinyal fiyatı yoksa uydurmadan atlama, veritabanı salt okunur, `--sonra TARIH [SAAT]` (UTC) ile yalnız o andan sonra açılan işlemler |
| `test_prefetch` | Paralel mum ön-çekimi: kanal başına ayrı ccxt istemcisi (botunki kullanılmaz), en fazla 4 kanal, ön-çekilen mum istek atmadan okunur (tek kullanım), artımlı istekte küçük limit (Binance ağırlığı 1), hata → eski sıralı yol, iptal; motor: sıralı yolla aynı kararlar, beklerken panel kapatma işlenir |
| `test_orion_levels` | ORION D1 destek/direnç ölçüleri (s1): pivot ancak 3 mum sonra bilinir, rastgele yürüyüşlerde bakış-ileri yok, gelecek mumlar değeri değiştirmez, elle hesaplanmış long/short ayna örneği, eksik geçmiş/ATR uydurulmaz, açık alan sınırı; D1 yalnız eğitimi ve sonuçsuz sütunları okur; D2 eleme yönü ön kayıtla aynı, birincil şema TP %10, kapı seviye ölçülerini tanır; D3 engel fiyatı room ile tutarlı ve geleceğe bakmaz, hedef kuralları (tampon, başabaş, E029 yedeği), hedef verilmeyen tekrar = replay_fx; E031 kuralı E027 eşiğiyle birebir, aşama 1 kayıtlı değilken 2026 açılmaz |
| `test_level_shadow` | ORION D4 (E030) destek yakınlığı gölgesi: ölçü = ORION tanımı, tahmin bir kez yazılır (ölçü yoksa boş), aylık eşik yalnız önceki aydan ve değişmez, bozuk gölge gerçek işlemi durdurmaz, sabit şema dışında kapalı, rapor salt okunur + tek bakış |
| `test_orion_focus` | Odak motoru: kanıt seviyesi yalnız motor kaydından, zayıf ipucu odak sayılmaz, alan = parent kökü, çapa = ilk bulunan, takip bütçesi + alfa harcama + üst üste iki düşüşte durma, gerçek kayda hiç yazmaz |
| `test_orion_e032` | E032 (E013 ileriye dönük gölge): pencere ön kayıttan sonra ve sabit, kural E013'ün aynısı, hazır olmadan sonuca bakılmaz ve kayda yazılmaz, tek bakış, ön kayıtlı karar kuralları |
| `test_orion_market` | Y1 piyasa yönü ölçüleri: bakış-ileri yok (sızıntı yakalanır), 30 günlük likidite kuralı, genişlik sayımı, doğal sabit eşikler, hizalı/ters, E004 tekrarı yok, iki yönlü mum betimlemesi |
| `test_orion_e036` | E036 2026 şema karşılaştırması: ön kayıt zorunlu, kapsam < %95 ise 2026 açılmaz, beş ön kayıtlı koşul, geçse de TESTING (bot ayarı değişmez), ikinci bakış reddedilir |
| `test_drift` | K0 sapma bekçisi: yalnız risk modunda açılmış işlemler, son N işlem tek karşılaştırma, bant altı/üstü, bildirim yalnız 'alt'a giriş/çıkışta bir kez, referans yoksa sessiz, bekçi hatası kapanışı engellemez, gönderilen referans geçerli |
| `test_orion_k1` | K1 atlama kaydı: kayıt simülasyon sonucunu değiştirmez, her sinyalin tam bir kaderi (alındı/açık/aynı mum/slot/seri/red), tek başına R ve en iyi %10 payı, gün-küme güven aralığı |
| `test_orion_k2` | K2 yığılma sayımı: mum doluluğu [giriş, çıkış), girişte aynı yön sayısı, eş sonuç oranı vs bağımsızlık beklentisi, kapanış gününe göre günlük K/Z |
| `test_orion_k2mc` | K2 sigorta kuralları E037–E039: kurallar kapalıyken sonuç aynı, aynı yön / net yön / mum başına giriş sınırı doğru sinyali atlar (slot harcamaz), RED slot harcar, ön kayıtlı beş koşul, kayıt defteri akışı |
| `test_orion_k3` | K3 kazanma oranı haritası: ilk dokunuş indeksleri (long/short), aynı mumda TP+SL = SL, ücretler, 30 gün sonu piyasa kapanışı |
| `test_ws` | WebSocket (H2): RFC 6455 el sıkışma anahtarı, çerçeve uzunlukları/maske, ping→pong, parçalı + 64 KiB üstü mesaj, zaman aşımında kısmi çerçeve korunur, doğrulanamayan el sıkışma/maskeli sunucu çerçevesi/1 MiB üstü reddedilir; akış: yayın canlıyken REST fiyat ucu yok, ilk adres olmazsa ikincisi, koparsa REST yedeği, abone yokken bağlantı yok, veri getirmeyen (sessiz) bağlantıda sıradaki adres |
| `test_ccxt_wire` | ccxt'nin her borsaya ürettiği **gerçek HTTP isteği** (endpoint + parametreler; SL/TP'de botun emir numarası, OKX çift yönlü hesap) |
| `test_engine` | Uçtan uca: sinyal → onay → pozisyon → TP/SL/BE/zaman stopu → K/Z; yetkisiz sohbet; tekrar basma; seri kayıp koruması; bayat sinyal |
| `test_supertrend` | Supertrend sinyali/planı, iz süren stopun yalnızca lehte taşınması, dönüşte çıkış, aynı mumda yeniden girişin engellenmesi, 3 pozisyon limiti, Pine referansıyla birebir Supertrend |
| `test_phase0` | Stop bekçisi (silinen stop yeniden kurulur / kurulamazsa kapatılır / liste okunamazsa dokunulmaz), belirsiz giriş, uzlaştırma kilidi, tek kopya kilidi, ısınma (1000 mum = tam geçmiş) |
| `test_fixed_mode` | 30$×5x şema: net zarar tam 2.5$, net kâr ≥ %25 ROI, bakiye tavanı |
| `test_coins` | Gerçek GoPlus/RugCheck/DexScreener/CoinGecko yanıtlarıyla güvenlik sınıflandırması, stabil coin ayıklama, ağ bilgisi, 1000PEPE eşleştirme ve fiyat ölçekleme, arka plan döngüsü ve hız limiti |
| `test_scanner` | Tarayıcı: her dedektör sentetik örüntüsüyle, sessiz seride yanlış alarm olmaması, hacim filtresi, izleme listesi, hatalı çiftte devam, kapanmamış mumun atılması, OI değişimi, uyarı tekrar engeli, iş parçacığı başlat/durdur, panel ve Telegram |
| `test_panel_actions` | Panelden işlem: çerezsiz/URL anahtarlı/yanlış Origin/CSRF'siz/yanlış içerik türü/büyük gövde/bilinmeyen işlem/hatalı argüman/tekrar nonce/hız limiti reddi; onay → pozisyon (aynı kod yolu, denetim kaydı, Telegram bildirimi), geç, süresi dolmuş onay, kapat, tümünü kapat, acil durdurma (pozisyonlu/pozisyonsuz), duraklat/devam |
| `test_vault` | Kasa: şifreleme/çözme, dosya izni 600, düz metin sızmaması, yanlış parola, kurcalama ve parametre zayıflatma tespiti, zayıf parola reddi, deneme freni, `.env` temizliği, CLI akışları (oluştur/taşı/test/parola/ekle/sil), kilitli canlı mod, panelden kilit açma (parola denetim kaydına ve Telegram'a girmez), çekim izinli anahtarın reddi, borsa hatasında kilitli kalma |
| `test_scorecard` | Bulgu karnesi: kayıt, 4 saatlik tekrar engeli, zamanında/geç ölçüm (geç = kaçırıldı, istatistiğe girmez), yönlü getiri, BTC kıyası, skor kademeleri, karışık yön, eski kayıt temizliği, tarama entegrasyonu, `/karne` ve panel uç noktası |
| `test_shadow` | Şema deneyi: gölge giriş (aynı 21$ risk, 1500$ tavan, kayma), coin başına bir + 9 sınırı, iz süren stop yalnızca lehte, ST dönüşünde kapanış ve aynı mumda ters giriş yok, 1 dk mumlarla SL / iz-stop, ağ hatası yutulur, boş marjin yoksa giriş yok, yan yana rapor (düşüş, kayıp serisi, az örnek), gölge hatası gerçek işlemi durdurmaz, canlıda kapalı, `/karne` ve panel uç noktası; R5 gerçek ST modu defteri (stop > %6 yok sayılır, defterler slot/bakiye/stop yönetiminde bağımsız, eski tabloya `book` sütunu eklenir, iki defter motorda birlikte çalışır ve biri bozulsa diğeri ve gerçek işlem sürer, tek bakış durdurma kuralı, `orion golge` salt okunur okur ve bir kez kaydeder) |
| `test_orion_data` | ORION Faz 2: mum/funding/metrics ayrıştırma (başlık, tekrar, sırasız, mikro saniye), metrics 2s kovaya indirgeme (kapanışta bilinen son OI), zip ve alan adı korumaları, dosya planı, kaldığı yerden devam + yakın tarihli eksik dosyayı yeniden deneme, günlük dosyayla boşluk onarımı, kalite raporu (boşluk, sıçrama, geçersiz OHLC, taker > hacim, eski veri), yalnızca eklenebilir deney kaydı (durum geçişleri, gerekçe zorunluluğu, dokunulmaz testi bir kez açma) |
| `test_orion_features` | ORION Faz 3: arşiv listesi sayfalama ve süzme (vadeli/USDC hariç, listeden çıkmışlar dahil), sözleşme sınıfı (Binance önce, sonra elle liste, 451 engelinde güvenli geri dönüş), yalnızca var olan dosyaları planlama, izinli adresler, 14 davranış ölçüsünün değerleri, geçersiz veride boş değer, eski funding kullanılmaz, yüzdelik yalnızca geçmişten, bakış-ileri testi temiz ve sızdıran ölçüyü yakalıyor |
| `test_orion_labels` | ORION A1: sinyal etiketleri gerçek ETH verisinde (`fixtures/eth_2h_2023.json.gz`) bot backtest'iyle birebir aynı (iki şema), hafıza backtest'in atladığı sinyalleri de tutar, giriş bir sonraki mumda, yeniden kurulum tekrarlanabilir; funding işareti/kapsamı (bilinmeyen = NULL), kısmi etiketleme = tam etiketleme, eski l1 veritabanı yükseltmesi; istatistik (özet, blok bootstrap, permütasyon, Holm); trader ölçüleri (f2) değerleri, sızdıran hesabın yakalanması, metrics sonradan inince yeniden etiketleme; walk-forward bölümleri, dokunulmaz test kilidi, arındırma + ambargo |
| `test_orion_gate` | ORION A2: öz değerlendirme kapısı (gerçek etki 6 kontrolden geçer; rastgele filtre, eksik kalite/sızıntı testi, bilinmeyen ölçü, dokunulmaz veri, komisyon ×2, küçük örneklem geçemez), takip deneyinde 2026 onayı zorunlu ve raporda görünür, oynaklık eşiği yalnız eğitimden, durum modeli (PROMISING motor kapısı, gölge/paper atlanamaz, onay yalnız insan, son durum değişmez), ajan yorumunda rakam yasak, 12 başlıklı rapor, komisyonun net K/Z'den geri çözülmesi |
| `test_orion_a3` | ORION A3/T1: eşikler yalnız eğitimden, hizalı ölçüler, hatalı mum yalnız onu kullanan sinyali düşürür, E006 örnekleme (boşluk, likidite, 2026 kilidi), işaret çevirme testi, Holm + motor kararı, gerçek ETH verisiyle uçtan uca, T1 ön kaydı, takip deneyleri (Holm ailesi, birincil şemanın raporda yazılması, 2026 ölçüsü eksikse dokunulmaz testin açılmaması) |
| `test_orion_meta` | ORION R4: doğrusal sistem çözümü, L2 lojistik katsayıları geri bulur ve büyük λ küçültür, AUC/Brier/kalibrasyon, ölçülerin yöne hizalanması, ön işleme yalnız eğitimden (medyan, kırpma), ileriye yürüyen doğrulama geleceği görmez, CSCV, kayma ×2 maliyeti, kapı meta sonucunda ek koşulları ister, gerçek etiketlerde yükleme, rapor çıkış ve meta sonuçlarını okunur yazar (ham JSON yok) |
| `test_orion_exits` | ORION R3: beş çıkış ailesi (sabit hedef, kısmi kâr, ATR iz, başabaş, zaman) mum kuralları; aynı mumda stop önce; stop taşıma sonraki mumdan; taban çıkışı = l3 etiketi ve bakış-ileri testi gerçek yolda; funding bacak başına; PBO (baskın yapılandırma 0, gürültü yüksek); eşitlikte orta değer seçimi; bootstrap p; kapı çıkış sonucunda PBO/portföy koşullarını ister; portföy çok bacaklı çıkışı küçültmede doğru hesaplar |
| `test_orion_paths` | ORION R2: yol etiketlerinden yeniden oynatılan çıkışlar l3 etiketleriyle birebir aynı (iki şema), bozuk yol yakalanır (negatif kontrol), artımlı hesap yalnız veri bitimiyle kesilen yolları uzatır, yol uzunluğu ve MFE/MAE doğru, bakış-ileri testi (sonraki mumlar bozulunca önceki yol değişmez) |
| `test_orion_portfolio` | ORION R1: portföy simülatörü tek pozisyonda gerçek ETH verisinde bot backtest'iyle birebir aynı (iki şema, düşük bakiyede küçülen boyut ve yeni stoplar), Supertrend modunda stratejinin engellediği sinyaller aday değil, 9 slot + ADX sırası, aynı coin / kapanış mumu kuralı, günlük kayıp, seri kilidi ve `/devam` politikaları, en düşük bakiye, reddedilen sinyalin slotu, funding, düşüş eğrisi, gün-blok Monte Carlo (aynı gün birlikte, tekrarlanabilir) |
| `test_orion_traders` | ORION T2: Binance/OKX/Bybit yanıt ayrıştırma (resmî örnek biçimleri), güvenilmez değerlerin atılması (NaN, negatif, uç, gelecek tarih), borsada olmayan coin ≠ geçici hata, yalnız izinli herkese açık adresler (emir uçları asla), 429'da bekleyip yeniden deneme, tekrar yazmama, toplayıcı durunca uyarı |
| `test_settings_cli` | `ayar` komutu: 3000$/300$ şeması, stop komisyondan küçükse red ve `.env`'ye dokunmama, gizli anahtar/geçersiz değer reddi, dosya izni 600; simülasyon bakiyesinin yeniden başlaması (açık pozisyonda dokunmama, eski kurulum) |
| `test_demo` | Demo hesap: giriş/çıkış matematiği (kayma, iki komisyon), short, geçersiz girişlerin reddi (bakiyeye dokunmadan), fitille likidasyon (kayıp = marjin), açılış dakikası öncesi mumun yok sayılması, aynı mumda stop+hedef → stop, bakiye ekleme, 10 pozisyon sınırı, canlı modda kapalı, kalıcılık, panel uç noktası ve argüman kuralları |
| `test_volume_universe` | `SYMBOLS=VOL100` (hacme göre vadeli çiftler: stabil coin, USDT dışı, düşük hacim ve riskli meme elenir, 30 dk önbellek), `SL_ROI_PCT` (marjine göre stop → 300$'da 21$), 9 pozisyon sınırı, `ayar` komutuyla kurulum |
| `test_venues` | Binance+OKX+Bybit birleşimi (çarpanlı ad tek coin, toplam hacim, borsa seçimi, canlıda yalnızca işlem borsası), bir borsa düşünce devam, önbellek, mum/simülasyon doğru borsadan, `SYMBOLS=ALL`, `MIN_PRICE_SOURCES` |
| `test_defaults` | Kod varsayılanı = kullanıcı şeması (VOL100, 300$ × 5x, +%20/−%7 ROI, 9 pozisyon, 3000$), `.env.example` ile aynı, dolar stop tek başına çalışır, TOP/sabit liste hacim modunu kapatır |
| `test_smoke` | Duman testi: tüm Telegram komutları gerçek cevap veriyor; PWA'nın 5 sekmesinin kullandığı tüm `/api/` uçları gerçek HTTP sunucusundan veri dönüyor; kullanıcı şemasıyla paper döngüsü (sinyal → 1500$ pozisyon → TP +60$) hatasız |
| `test_stability` | Ayarlar sekmesi borsa yenilemesini beklemez (<1 sn), aynı veri için tek istek, panel 15 sn'de isteği iptal edip hatayı yazar; bozuk/uzun HTML mesajlar Telegram'da kaybolmaz (düz metne düşer, satırdan bölünür); kapatma isteği (TERM) yüzlerce coinlik turu beklemeden bir sonraki coinde durdurur, kapanırken işlem açılmaz, bulunan sinyal yeniden başlatmada kaybolmaz |
| `test_dashboard` | Panel: anahtar zorunluluğu, çerez girişi, DNS rebinding engeli, dizin dışına çıkma engeli, güvenlik başlıkları, tüm uç noktaların veri doğruluğu (K/Z, isabet, kâr faktörü, VWAP) |
| `test_data_backtest` | 1000 mumluk sayfalı veri çekimi, snapshot matematiği, backtest muhasebesi ve canlı analizle tutarlılık |

> ccxt sürümünü yükseltmeden önce `test_ccxt_wire` mutlaka çalıştırılmalıdır
> (borsalar emir uç noktalarını değiştirebilir — örn. Binance koşullu emirleri algo
> servisine taşıdı).

---

## Sorun giderme

| Belirti | Çözüm |
|---|---|
| `ModuleNotFoundError: cryptography` | `pkg install python-cryptography`; `.venv`'i `--system-site-packages` ile yeniden oluşturun: `rm -rf .venv && bash termux/install.sh` |
| Termux Python sürümü yükseldi, bot açılmıyor | `rm -rf .venv && bash termux/install.sh` |
| `sv: command not found` | `pkg install termux-services`, Termux'u tamamen kapatıp açın |
| Bot birkaç saat sonra duruyor | [Android ayarları](#android-ayarları-çok-önemli) bölümü |
| `Timestamp for this request is outside of the recvWindow` | Telefonda otomatik saat/saat dilimini açın (bot ayrıca sunucu saat farkını hesaplar) |
| Bir borsa sürekli `NetworkError` | Bölge kısıtı olabilir: `.env` → `DATA_EXCHANGES`'tan çıkarın (en az 2 borsa kalmalı) |
| "risk kuralı nedeniyle reddedildi: Nominal … < borsa min" | Sembolün asgari nominali risk limitinize göre yüksek; sembolü çıkarın veya riski bilinçli artırın |
| Telegram'a mesaj gelmiyor | `python -m bot check`; token/chat id; bota önce `/start` yazın |

---

## Bilinen sınırlamalar

- **Strateji araştırması Binance'in herkese açık arşiv verisiyle yapıldı**
  (`data.binance.vision`); geliştirme ortamından borsa API'lerine (emir) erişim
  yoktu. Emir istekleri ccxt'nin HTTP katmanı yakalanarak doğrulandı. İlk canlı
  kullanımda mutlaka `python -m bot check` ve demo hesap aşamasını uygulayın.
- Araştırmadaki 10 coin bugün hâlâ listelenen büyük coinlerdir (hayatta kalma
  yanlılığı); kripto coinleri birbiriyle güçlü korelasyonludur — 3 pozisyon
  çoğu zaman aynı yönde riske girer.
- Backtest ve simülasyonlarda funding ödemeleri yoktur; Supertrend işlemleri
  ortalama 1–3 gün tutulduğundan gerçek sonuç biraz daha düşük olabilir.
- Canlı K/Z, `FEE_RATE` ile **tahmini** komisyon içerir; funding ödemeleri dahil
  değildir. Kesin rakam için borsa geçmişine bakın.
- Paper modda funding ödenmez, emir defteri derinliği modellenmez.
- Funding aralığını bildirmeyen borsalarda 8 saat varsayılır.
- Aynı anda tek pozisyon; kısmi kâr alma yok (bilinçli sadelik).
- Breakeven, zaman stopu ve eksik TP'nin yeniden denenmesi botun çalışıyor olmasını
  gerektirir; stop-loss ise her durumda borsadadır.
