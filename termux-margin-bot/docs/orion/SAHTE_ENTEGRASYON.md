# Sahte kırılım tahmini — bot entegrasyon tasarımı (S4 gölge, S5 paper ayarı)

Kaynak: `docs/orion/SAHTE_PROMPT.md` (S2b). **Yalnız tasarım.** E046 aşama 2 kapısı geçmeden ve kullanıcı onay
vermeden bot kodu yazılmaz. Satır numaraları 26.12.2026 kodundandır.

## 1. Hangi coinler, hangi veri, hangi bütçe

- **İzlenen coinler:** G2'nin silahlı tetik listesi, yani `views.armed_symbols(analyses, cfg, n)` (`bot/views.py:70`).
  Bu fonksiyon EMA200 şartı tamam olan, tahmini stopu ≤ `MAX_SL_PCT` ve tetiğe en yakın n coini verir.
  - Aynı liste `_fast_first`'te kullanılıyor (`bot/engine_cycle.py:313-320`). n = `FAST_ENTRY_N` (telefonda 70).
  - Liste her 2s turdan sonra `engine.live["analyses"]`'ten yenilenir.
  - Model yalnız Binance arşiviyle eğitildi. Bu yüzden venue'su Binance olmayan coinler izlenmez, sayıları kaydedilir.
  - BTCUSDT ölçü x9 için her zaman izlenir.
- **Veri:** 1 dk mum: açılış, kapanış, hacim, taker alış hacmi.
  - ccxt `fetch_ohlcv` (`bot/exchanges.py:395`) taker alanını atar; kullanılamaz.
  - **Tercih: WebSocket `<sembol>@kline_1m` birleşik akışı.** Mesajda kapanış bayrağı `x`, hacim `v`, taker alış `V`
    var. Borsaya REST ağırlığı harcamaz.
  - İstemci için panelin saf stdlib WebSocket'i yeniden kullanılır (`dashboard/ws.py:68-77`). Adres biçimi için
    örnek `live.BINANCE_WS_URLS` (`dashboard/live.py:37`).
  - Bağlantı başına akış sınırı (≈ 200) 71 akışla yeterli. Liste değişince (2s'de bir) yeniden abone olunur.
  - **Yedek: REST.** ccxt'nin ham `GET /fapi/v1/klines` ucu (`limit` ≤ 2 → ağırlık 1). Ham dizinin 9. alanı taker
    alış hacmidir; arşiv CSV'siyle aynı düzen (`orion/data/archive.py:164`).
- **Bütçe (yedek REST'te):**
  - 71 coin × dakikada 1 istek ≈ **71 ağırlık/dk**.
  - Panelin kendi tavanı ≤ 150/dk (`tests/test_live.py:102-109`); bot turu ise aynı IP'yi paylaşır.
  - Toplam Binance sınırı (2.400/dk) altında kalır, ama tur sırasındaki ön çekimle (`exchanges.py:297`, 4 kanal)
    üst üste binerse sıçrama olur. Bu nedenle REST yedeği tur sürerken dakikada en çok 1 tur atar ve sayaç tutar.

## 2. Telefon ve iş parçacığı modeli

- **Ayrı bir daemon iş parçacığı** (`breakout`), **kendi bağlantısıyla** çalışır. Bu, CLAUDE.md kuralına uyar:
  panel/yan iş parçacığından botun ccxt istemcilerine istek gitmez. Örnek: LiveFeed'in kendi istemcileri.
- **Yazma tek yerden:** iş parçacığı DB'ye yazmaz. Olayları `queue.Queue`'ya koyar; ana döngü boşaltıp yazar.
  Kuyruk modeli `panel_notices` gibidir (`bot/engine.py:115`, `drain_panel_notices` `engine.py:311`).
  Böylece SQLite tek yazıcı kalır ve tur sırasında da kayıp olmaz.
- **Ağ kopması:** artan bekleme, sessizlik bekçisi (`WS_SILENT` örneği). Kaçan dakikalar "kapsam dışı" sayılır,
  sonradan uydurulmaz.
- **Kapsam ölçüsü:** izlenen coin-dakika / beklenen, hazırlık raporunda gösterilir.
- **Pil:** akış yalnız paper + risk modunda ve en az bir silahlı coin varken açık. Kapanışta `stop()` çağrılır.
  Yer: `engine.py:317-319` çevresi, scanner/dashboard durdurulurken.

## 3. Gölge tablo `breakout_shadow` (S4: işlem ve risk DEĞİŞMEZ)

- **Kurulum:** `engine.py:89-110` gölge kurulumlarının yanına, aynı try/except kalıbıyla.
  Koşul `enabled_for(cfg)` = `not cfg.is_live` + supertrend + risk modu (`bot/tol_shadow.py:48` örneği).
- **Satır** (PK `symbol, bar_ts`; 1 dk teyit anında bir kez yazılır, sonra yalnız sonuç alanları dolar):
  `symbol, bar_ts (2s mum açılışı), side, trigger, stop (plan.sl), minute (k), conf_ts, close_k, entry_px (k+1 açılışı),
   x1..x9, model_ver, p, theta, decision (erken|bekle), confirmed (2s kapanışta NULL→0/1), bot_trade_id, created`.
- **Ölçüler:** `orion/features/breakout.py` ile BİREBİR. Bot o fonksiyonu tembel içe aktarır; örnek
  `bot/level_shadow.py:87-88` (`from orion.features import levels`). İki ayrı kopya yok.
- **2s bağlam** (önceki mumun ATR/ADX'i, önceki 2s hacim, 30 mum ortalaması) botun mum önbelleğinden alınır,
  ağ isteği atılmaz. Kaynak `addon_shadow.cache_source` (`engine.py:93`).
- **Model:** sürümlü JSON `bot/breakout_model.json`. İçinde katsayılar, ortalama/sapma, θ, E046 kimliği ve
  `orion` commit'i olur. Orion çıktısıdır; elle düzenlenmez. Sürüm her satıra yazılır.
- **Sonuç:** 2s turdan sonra yazılır. Turun sinyali aynı coin ve yönde varsa `confirmed=1`, yoksa 0.
  Kanca yeri `_tol_tick` gibi tur sonu (`bot/engine_cycle.py:311`, `_tol_tick` `:450`).
- **Hata işlemi asla etkilemez:** her çağrı try/except, yalnız `log.warning` (`_tol_tick` `engine_cycle.py:450-458` kalıbı).

## 4. Değerlendirme (tek bakış)

- **Hazırlık:** ≥ 30 "erken" kararlı olay + ≥ 28 gün (SAHTE_PROMPT S4). Başlangıç `kv breakout_shadow:start`.
- **Ara rapor getiri GÖSTERMEZ.** Yalnız olay sayısı, kapsam, gün. Örnek `tol_shadow.summary` (`bot/tol_shadow.py:165`).
- **Komutlar:**
  - `python main.py golge-sahte`: `golge-esneme` gibi, `bot/__main__.py:886`.
  - Haftalık rapor `weekly_extra` (`engine.py:105-110`).
- **Karar komutu:** `python -m orion e046 --karar --bot-db …`.
  - Çıkışlar Binance arşivinden, E032/E044 gibi; R'yi motor hesaplar, botun kendi tahmini değil.
  - H − A farkı ön kayıttaki ölçüyle hesaplanır.

## 5. S5 paper ayarı (yalnız gölge geçerse ve kullanıcı açıkça isterse)

- **Ad:** `EARLY_ENTRY=false` (varsayılan). Kalıp `FAST_ENTRY` gibi: `bot/config.py:117`, `_known_keys` `:433`,
  `.env.example`.
- **Canlıda kesin kapalı:** `st_tol_atr` gibi `0 if self.is_live` (`config.py:236-240`) + `Settings.validate`
  (`config.py:250`). Ayrıca `_fast_first`'teki `c.is_live` koruması (`engine_cycle.py:317`).
- **Giriş yolu:**
  - Shadow iş parçacığı karar verir, ama emri **ana döngü** açar: kuyruk → `_open_candidates` → `execute`
    (`bot/engine_trades.py:97`).
  - Slot, risk kilitleri ve aynı coinde açık pozisyon kontrolü (`engine_trades.py:101-109`) aynı kalır.
  - Stop = `plan.sl`. `meta.early=1`, `meta.signal_close=None`.
- **2s kapanış:**
  - Teyit varsa işlem normal ST yönetimine devam eder.
  - Aynı coinin tur sinyali `skipped_open_position` olarak kaydedilir; yeni kod gerekiyorsa `views._OUTCOMES` +
    `fmt.ACTION_TEXT`'e eklenir.
  - Teyit yoksa piyasadan kapatılır. Yeni çıkış nedeni `fmt.EXIT_TEXT`'e eklenir.
- **K0 sapma bekçisi:** referansı (`bot/drift_ref.json`) H yoluyla yeniden üretilir; yoksa bekçi yanlış alarm verir.

## 6. Gerekli testler

1. Ölçü eşitliği: bot tarafı ölçüler = `orion.features.breakout` (aynı girdi, aynı çıktı).
2. Model JSON yükleme + sürüm uyuşmazlığında gölge kapalı.
3. Canlıda kapalı: `is_live` iken thread açılmaz, `EARLY_ENTRY` validate hatası.
4. Bütçe: REST yedeği 71 coinde dakikada ≤ 75 ağırlık (`test_live` kalıbı).
5. Hata yalıtımı: gölge istisna atınca tur ve işlemler aynı.
6. Tek yazıcı: iş parçacığı DB'ye yazmıyor.
7. Kapsam: kopan akışta eksik dakika sayılıyor, uydurulmuyor.
8. **Altın kayıt** (`tests/test_golden.py`): S4 gölge davranışı DEĞİŞTİRMEMELİ, kayıt aynı kalmalı.
   S5 açıkken yeni senaryo eklenir; mevcut 9 senaryo değişmemeli (`EARLY_ENTRY` varsayılan kapalı).
9. S5: sahte kırılımda 2s kapanışta çıkış; teyitte çift işlem yok; stop = `plan.sl`; slot doluyken erken giriş yok.

## 7. Riskler ve açık sorular

- **Risk 1 — eğitim/canlı uyuşmazlığı.** Model Binance arşiv mumlarıyla eğitildi. Canlı WS mumu, telefondaki
  gecikme ve OKX/Bybit venue'lu coinler farklıdır. Ölçü eşitliği testi şart; venue dışı coinler dışarıda.
- **Risk 2 — kapsam yanlılığı.** Telefon uyurken ya da WS koparken kaçan olaylar rastgele değil (oynak anlar).
  Gölge sonucu iyimser çıkabilir. Kapsam < %90 ise tek bakış ertelenir.
- **Risk 3 — S5 işlem akışını değiştirir.** Sahte kırılımda girilen işlem slot ve risk kilidi kullanır (27 slot,
  seri kilidi 6); erken çıkışlar seri kaybı kilidini tetikleyebilir. Altın kayıt ve K0 referansı yenilenmeli.
- **Açık soru — WS mi REST mi:** tek bağlantı, pil, OKX'te veri yok.
- **Açık soru — tetik bandı:** listeye yalnız tetiğe yakın coinler mi (fiyat/tetik ≤ X ATR), hepsi mi?
- **Açık soru — S5'te çıkış:** sahte kırılımda kapanış beklemek mi, 1 dk geri dönüşte çıkmak mı? İkincisi yeni bir
  deney olur.
- Canlıya geçiş bu tasarımın konusu değildir.
