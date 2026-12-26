# ORION — Araştırma yol haritası, mimari ve ilk hipotezler (Faz 1)

Durum: **Faz 1, 2, 3 ve A1 tamam (22.12.2026; tüm coin sonucu bölüm 11).** Ajan planı: `AGENT_PLAN.md`. Kararlar `PROMPT.md` sonunda. Deney kaydı:
`orion/experiments/registry.jsonl` (`python -m orion deneyler`).
Canlı işlem yok; Faz 13'e kadar yalnızca geçmiş veri + paper.

## 0. İlkeler

1. **Önce kanıt, sonra kod:** her fikir bir deney kaydıyla başlar (hipotez, sıfır hipotezi,
   ölçüt, taban çizgisi, veri bölümü, başarısızlık kriteri) ve sonuç ne olursa olsun kayıtta kalır.
2. **Yenilik iddiası yok:** "yeni" denmeden önce aşağıdaki literatür taraması yapılır.
   Bu belgedeki kaynaklar bilinen temel çalışmalardır; tarama henüz tamamlanmadı.
3. **Telefon gerçeği:** Termux'ta numpy/pandas yok (CLAUDE.md).
   - Telefonda çalışan her şey saf Python olur.
   - Ağır model eğitimi (gradient boosting, HMM taraması) isteğe bağlı olarak bilgisayarda
     veya bulut oturumunda yapılır. Telefona yalnızca küçük, sürümlü parametre dosyası gider
     (ör. lojistik regresyon katsayıları, eşikler).
4. **Mevcut bot korunur:** `bot/` (risk motoru, kasa, emir, paper, panel) çalışan ve test edilmiş
   yürütme katmanıdır. ORION onun yerine geçmez; **araştırma ve karar destek** katmanı olarak
   yanına eklenir. ORION'un çıktısı yalnızca "filtre/olasılık/NO TRADE" önerisidir. Risk motorunu
   aşamaz, emir gönderemez.

## 1. Mevcut varlıklar (sıfırdan başlamıyoruz)

| ORION ihtiyacı | Bugün var olan | Durum |
|---|---|---|
| Piyasa verisi + çapraz borsa kontrolü | `bot/exchanges.py`, `bot/venues.py` (Binance/OKX/Bybit) | ✅ |
| Geçmiş veri | `data.binance.vision` arşivi (aşağıda doğrulandı) | ✅ |
| Backtest (ücret+kayma, kötümser) | `bot/backtest.py` | ✅ walk-forward ❌ |
| İleriye dönük ölçüm | `scanner/scorecard.py` (bulgu karnesi, 4s/24s) | ✅ |
| Gölge değerlendirme | `bot/shadow.py` (şema deneyi) | ✅ |
| Risk motoru, acil durdurma, kasa | `bot/risk.py`, `bot/vault.py`, panel | ✅ |
| Deney kaydı | — | ❌ (Faz 1 sonunda) |
| Rejim, davranış özellikleri, hafıza, olasılık kalibrasyonu | — | ❌ |

**Taban çizgisi sonuçları (deney kaydına E0 olarak girecek):** 25 coin, 2h, 21.12.2024–20.12.2026,
ücret + kayma dahil, funding hariç.

| Şema | İşlem | Kazanma | Net | Kâr faktörü | Düşüş |
|---|---|---|---|---|---|
| Kullanıcı şeması +%20 / −%7 ROI | 2.472 | %24,8 | −1.884$ | 0,95 | 4.638$ |
| Supertrend iz süren stop | 640 | %33,6 | +1.719$ | 1,35 | 546$ |

## 2. Veri envanteri (21.12.2026'da elle doğrulandı)

| Veri | Kaynak | Geçmiş | Not |
|---|---|---|---|
| OHLCV + **taker alım hacmi** | `futures/um/.../klines` | 2020+ | Agresif alım/satım için temel kaynak; kline'ın 10. sütunu |
| OI, top trader L/S, **taker L/S oranı** (5 dk) | `futures/um/daily/metrics` | ≥ 2021-06 | Satırlar **zamana göre sırasız** gelir; sıralama + tekrar kontrolü şart |
| Emir defteri derinliği (±%1..5 seviyeleri) | `futures/um/daily/bookDepth` | ≥ 2023-06 | ~35 bin satır/gün/coin; yalnız seçili coinler |
| Funding | `futures/um/monthly/fundingRate` | 2020+ | |
| Premium index (baz) | `premiumIndexKlines` | 2020+ | |
| Tekil işlemler | `aggTrades` | 2020+ | BTC için **~680 MB/ay**; telefonda yok, yalnız örneklem/bilgisayarda |
| Likidasyonlar | `liquidationSnapshot` | **yok (404)** | Güvenilir ücretsiz geçmiş yok; uydurulmaz, özellik olarak kullanılmaz |
| En iyi alış/satış (bookTicker) | — | **yok (404)** | Spread geçmişi yok |
| OKX/Bybit geçmişi | API (sayfalı) | kısıtlı | Çapraz borsa hipotezleri canlı kayıtla ileriye dönük toplanır |

Veri kalitesi kuralları:
- Her seri için eksik mum, tekrar, sırasız zaman, sıfır hacim, aşırı sıçrama (> 8σ) ve borsalar
  arası fiyat sapması raporlanır.
- Eksik veri doldurulmaz; o pencere "veri yok" olarak işaretlenir ve dışlanır.

## 3. Bilimsel yöntem (her deney için zorunlu)

- **Bölümleme (kronolojik, sabit):**
  - Eğitim: 2021-01 → 2024-06.
  - Doğrulama: 2024-07 → 2025-12, walk-forward, 3 aylık kayan pencereler.
  - **Dokunulmaz test:** 2026-01 → 2026-12. Bir kez, yalnızca son aday için açılır; açıldığı
    tarih kayda yazılır.
- **Etiketleme:** işlemler gerçek çıkış kurallarıyla (TP/SL/ST-dönüş) simüle edilir; "üçlü
  bariyer" tarzı etiket (López de Prado, 2018). Özellik yalnızca sinyal mumunun **kapanışına
  kadar** bilinen veriden. Bunu otomatik bakış-ileri (look-ahead) testi doğrular.
- **Sızıntı önleme:** örtüşen işlemler için arındırma + ambargo (purged / embargoed CV).
- **İstatistik:**
  - Ortalama R için blok bootstrap %95 güven aralığı.
  - Filtre etkisi için permütasyon testi (rastgele aynı oranda eleme ile kıyas).
  - Çoklu test düzeltmesi Holm; deflated Sharpe (Bailey & López de Prado, 2014).
  - Veri gözetleme için White Reality Check / Hansen SPA.
- **Zorunlu taban çizgileri:**
  - B0: BTC al-tut.
  - B1: Supertrend iz süren stop.
  - B2: kullanıcı şeması.
  - **B3: aynı çıkış kurallarıyla rastgele giriş** (filtrelerin şanstan iyi olup olmadığını ölçer).
- **Başarı tanımı (önceden):**
  - Doğrulamada ortalama R artışı, bootstrap alt sınırı > 0.
  - Kâr faktörü artışı ≥ 0,10.
  - İşlem sayısı ≥ 100.
  - En az 2 farklı rejimde aynı yönde etki.
  - Biri tutmazsa "kanıt yetersiz" yazılır; ret de sonuçtur.
- **Olasılık ölçütleri:** Brier skoru, log loss, beklenen kalibrasyon hatası (ECE), güvenilirlik
  diyagramı. Kıyas: "klimatoloji" yani sabit taban oranı. Bunu geçemeyen model kullanılmaz.

## 4. İlk hipotezler (öncelik sırasıyla)

Her biri **mevcut Supertrend sinyallerine filtre** olarak test edilir; yeni giriş üretmez.
Bu, en düşük riskli ve ölçülebilir yoldur. "Başarısız fırsat tespiti" (Hedef 3) tam olarak budur.

| # | Hipotez (H1) | Sıfır hipotezi (H0) | Ölçülebilir değişken | Veri |
|---|---|---|---|---|
| **H1** | Kırılım mumunda **taker alım payı düşük** olan (zayıf katılım) sinyaller daha sık başarısız olur | Taker payı tercilleri arasında ortalama R farkı yok | Sinyal mumundaki taker alım hacmi / toplam hacim; yön ile hizalı | klines (2020+) |
| **H2** | **Düşük göreli hacimli** kırılımlar başarısız kırılımdır | Hacim z-skoru ile R ilişkisizdir | Hacim / son 50 mum medyanı | klines |
| **H3** | **Aşırı funding + artan OI** aynı yöndeki sinyalleri zayıflatır (kalabalık işlem) | Funding/OI dilimleri arasında fark yok | Funding yüzdelik dilimi (coin bazında, yalnız geçmişten), 24s OI değişimi | fundingRate, metrics (2021-06+) |
| **H4** | **BTC rejimine ters** alt coin sinyalleri daha kötüdür | BTC ST yönüyle uyumlu/uyumsuz sinyallerde R aynı | Sinyal anında BTC 2h Supertrend yönü + EMA200 eğimi | klines |
| **H5** | **Rejim kapısı** (trend/yatay ayrımı) Supertrend'in yatay piyasadaki kayıplarını azaltır | Kapılı ve kapısız örneklem dışı R aynı | Kaufman verimlilik oranı, ADX, gerçekleşen oynaklık yüzdeliği; önce kural, sonra 2–3 durumlu HMM | klines |
| **H6** | **Oynaklık sıkışması** sonrası hareket büyüklüğü artar (yönsüz) | Sıkışma sonrası mutlak getiri dağılımı farksız | Bollinger genişliği / ATR yüzdeliği; sonraki 12 mumun mutlak getirisi | klines |
| **H7** | Kalibre edilmiş **"önce TP mi, önce SL mi"** olasılığı (lojistik regresyon, H1–H6 özellikleri) Brier'de taban oranı yener; p < başa baş olanları reddetmek beklenen R'yi artırır | Model Brier ≥ klimatoloji | Brier, ECE, eşik altı reddedilenlerin gerçek R'si | yukarıdakilerin hepsi |
| **H8** | **Piyasa hafızası:** özellik uzayında en yakın k geçmiş durumun sonucu taban orandan daha iyi tahmin eder | kNN olasılığı Brier'de klimatolojiyi geçemez | Standartlaştırılmış özellik vektörü, k = 50; DTW ancak bu geçerse | yukarıdakiler |
| **H9** | **Emir defteri dengesizliği** (±%1 bid/ask derinlik oranı) kısa vadeli devamı öngörür | Dengesizlik dilimleri arasında fark yok | bookDepth −1/+1 notional oranı | bookDepth (2023-06+, seçili coinler) |

Not: Kullanıcının +%20 / −%7 ROI şemasında başa baş kazanma oranı kabaca **%26–27**. H7, bu eşiğin
altındaki sinyalleri NO TRADE ile elemenin işe yarayıp yaramadığını doğrudan ölçer.

## 5. Literatür (taranacak / doğrulanacak başlangıç listesi)

| Konu | Başlangıç kaynakları |
|---|---|
| Rejim modelleri | Hamilton (1989) Markov rejim değişimi; Adams & MacKay (2007) Bayesçi çevrimiçi değişim noktası; Killick vd. (2012) PELT; Page (1954) CUSUM |
| Mikro yapı / akış | Kyle (1985); Easley, López de Prado & O'Hara (2012) VPIN; Cont, Kukanov & Stoikov (2014) emir akışı dengesizliği |
| Momentum / trend | Moskowitz, Ooi & Pedersen (2012) zaman serisi momentumu; Liu & Tsyvinski (2021) kripto getiri faktörleri |
| Geçerlilik / aşırı uyum | López de Prado (2018) *Advances in Financial ML* (üçlü bariyer, purged CV); Bailey & López de Prado (2014) deflated Sharpe; White (2000) Reality Check; Hansen (2005) SPA; Harvey, Liu & Zhu (2016) çoklu test |
| Kalibrasyon | Brier (1950); Zadrozny & Elkan (2002) izotonik; Guo vd. (2017) modern kalibrasyon |
| Benzerlik / drift | Sakoe & Chiba (1978) DTW; Gama vd. (2014) kavram kayması taraması |

Faz 1 çıktısı:
- Her hipotez için "bilinen mi, kriptoda test edilmiş mi, sonuç ne" notu.
- Yenilik iddiası yalnızca bu tarama sonrasında ve gerekçeli.

## 6. Teknik mimari

ORION, mevcut deponun içinde ayrı bir paket olarak yer alır (öneri; onay bekliyor).

```
termux-margin-bot/
  bot/            (mevcut) yürütme, risk, kasa, paper, Telegram  ← ORION buna yalnızca öneri verir
  scanner/        (mevcut) tarayıcı + bulgu karnesi
  dashboard/      (mevcut) PWA; ORION ekranları buraya sekme/kart olarak eklenir
  orion/
    data/         arşiv indirici, kalite raporu, sütunlu yerel önbellek (sqlite)
    features/     davranış özellikleri (H1–H6, H9); her özellik: tanım + birim + bakış-ileri testi
    regime/       kural tabanlı rejim → (onaylanırsa) saf Python HMM / CUSUM
    memory/       olay veritabanı + kNN benzerlik (H8)
    prob/         lojistik regresyon (saf Python), kalibrasyon, Brier/ECE
    agents/       deterministik analistler (çekimser kalabilir) + şüpheci denetçi
    lab/          deney kaydı, walk-forward koşucusu, istatistik testleri, rapor
    experiments/  her deney: hypothesis.md + config.json + results.json (silinmez)
  tests/
```

- **Ajanlar:** her "ajan" aynı veriyle bağımsız çalışan, puan + kanıt listesi + çekimser kalma
  hakkı olan **deterministik** bir modüldür.
  - Karar motoru çoğunluk oyu kullanmaz. Ajan çıktılarını özellik olarak alan kalibre bir model
    (H7) kullanır.
  - Şüpheci denetçi çelişen kanıtı (ör. kırılım + düşük taker payı + aşırı funding) listeler.
  - LLM (Claude API) yalnızca açıklama yazar. Karar vermez, risk motorunu aşamaz
    (mevcut V3 kuralı).
- **Sürekli öğrenme:** yeni model önce `bot/shadow.py` benzeri gölge modda çalışır, sonra
  eskisiyle örneklem dışında kıyaslanır. Sürümlü parametre dosyası tutulur, geri alma tek
  komuttur. Canlıya otomatik dağıtım **yok**.
- **Arayüz:** mevcut PWA'ya eklenir.
  - Yeni ekranlar: Deney Geçmişi, Rejim, Piyasa Hafızası, "neden?" açıklama paneli.
  - Mevcut sunucu (stdlib, 127.0.0.1) korunur. FastAPI'ye geçiş yalnızca Termux'ta
    `pydantic-core` hazır paket olarak varsa değerlendirilir.
- **Güvenlik:** mevcut önlemler aynen (kasa, çekim izni yok, CSRF, 127.0.0.1).
  - Ek: veri indiricide yalnız izin listesindeki alan adı.
  - İndirilen arşivler ayrı dizine açılır.
  - Gitleaks / pip-audit her fazda.

## 7. Faz planı (atlanmadan, sırayla)

| Faz | Çıktı | Bitti sayılır |
|---|---|---|
| **1** Literatür + mimari | Bu belge + hipotez başına literatür notu + deney kaydı şeması + E0/E1 kayıtları | Kullanıcı onayı |
| **2** Veri + doğrulama | `orion/data`: klines (taker), metrics, funding indirici + kalite raporu; 25 coin, 2021–2026 | Her seri için eksik/tekrar/sırasız raporu; testler |
| **3** Özellikler | H1–H4, H6 özellikleri + bakış-ileri testi | Her özellik için birim testi + dağılım raporu |
| **4** Rejim | Kural tabanlı rejim (H5); stabilite ölçüsü (rejim başına ort. süre, geçiş sıklığı) | Walk-forward sonucu kayıtta |
| **5** Başarısız fırsat | H1–H4 filtre deneyleri (B0–B3'e karşı) | Her deney için kabul/ret + güven aralığı |
| 6 Piyasa hafızası | H8 | Brier vs klimatoloji |
| 7 Ajanlar | Deterministik analistler + şüpheci | Ajan başına geçmiş isabet tablosu |
| 8 Uyarlanabilir strateji | Rejime göre strateji seçimi (yalnız doğrulanmış stratejiler arasından) | Örneklem dışı kıyas |
| 9 Olasılık | H7 kalibrasyon | Brier/ECE + güvenilirlik diyagramı |
| 10 Panel | ORION ekranları | Duman testleri |
| 11 Backtest + paper | Kabul edilen filtreler gölge modda 4+ hafta | Gölge vs mevcut kıyas |
| 12 Güvenlik denetimi | Bandit, Semgrep, pip-audit, Gitleaks, panel sızma testi | Raporda 0 açık bulgu |
| 13 Kontrollü canlı | Yalnız kullanıcı onayıyla, küçük tutar | Ayrı karar |

Faz 2 kaynak tahmini:
- Telefonda klines + metrics + funding (25 coin × 6 yıl) sıkıştırılmış SQLite'ta kabaca birkaç yüz MB.
- `aggTrades` ve `bookDepth` telefona indirilmez.

## 8. Kararlar (önceki açık sorular)

1. Yer: `termux-margin-bot/orion/` alt paketi; veri `data/orion.sqlite3`.
2. Hesap: telefonda saf Python. Ağır yöntemler gerektiği fazda önce saf Python ile denenir;
   dışarıda eğitim yalnızca kullanıcı onayıyla.
3. Evren: ~~sabit 25 coin~~ → tüm kripto USDT-M sözleşmeler, listeden çıkmışlar dahil
   (kullanıcı isteği). Ayrıntı `PROMPT.md`. Botun canlı evreni değişmez.

## 9. Faz 2 sonucu (gerçek veriyle, 21.12.2026)

- 25 coin, 2021-01 → 2026-12-20:
  - 2s mum + funding, 4.050 dosya, 0 hata.
  - 494 dosya "yok": coinin listelenmesinden önceki aylar, beklenen durum.
  - Veritabanı ~62 MB.
- **Bulgu 1:** Binance'in aylık mum dosyalarında 2022-02-26..28 ve 2022-04-01..02 eksik
  (SOL, XRP, LTC, TRX, NEAR, FIL; coin başına 60 mum). Aynı günlerin günlük dosyaları tam.
  `repair_gaps` bu boşlukları günlük dosyalarla kapattı (360 mum). Sonuç: 25 coinde eksik mum 0.
- **Bulgu 2:** INJ 2023-09-20 12:00 mumunda taker alım hacmi > toplam hacim (kaynak tutarsızlığı).
  - Rapor: SORUNLU.
  - E001'de (taker payı) bu mum dışlanacak.
- **Bulgu 3:** metrics dosyalarında satırlar zamana göre sırasız (BTC'de 81 günde 2.531 satır).
  - Ayrıştırıcı sıralayıp tekilleştiriyor.
  - 2s kovaya indirgeme sonrası kapsam %100, kova başına 24 ölçüm.
- **Sıçrama işareti:**
  - Ölçüt: 8 × robust σ.
  - Hata değil, inceleme işareti. 2025-10-10 çöküşü gibi gerçek olaylar burada görünür.
  - Düşük oynaklıklı coinlerde (TRX, BNB) sayı yüksek; yalnızca bilgi amaçlı.
- **Dokunulmaz test uyarısı:** E000 taban çizgisi (2024-12..2026-12) 2026'yı da kapsadı.
  - Kullanıcı şeması ile Supertrend'in 2026 sonucu artık "taze" sayılmaz.
  - E001+ filtreleri için 2026 hâlâ dokunulmaz.
- Sıradaki: **Faz 3**, davranış özellikleri (E001–E004, E006 değişkenleri) + bakış-ileri testi.

## 10. Faz 3 sonucu (21.12.2026)

- `orion/features/behavior.py`, sürüm `f1`, 14 ölçü. Tanımlar dosyanın başında.
- Her ölçü yalnızca mumun **kapanışında** bilinen veriden hesaplanır.
- `lookahead_check`: kesim noktasından sonraki mumları, BTC'yi, funding'i ve OI'yi bozar;
  geçmiş değerlerden biri değişirse hata verir.
- Kasıtlı sızdıran sahte ölçüyü yakaladığı testle doğrulandı.
- Ölçüler saklanmaz, istendiğinde hesaplanır (yer tasarrufu); coin başına ~2 sn.
- Bilinen sınırlar:
  - EMA/ADX/Supertrend serinin başından tohumlanır. Botun canlıdaki ~500 mumluk penceresinden
    küçük farklar olabilir; Faz 5'te karşılaştırılacak.
  - OI ölçüsü yalnızca metrics indirilen dönemde dolu.

## 11. A1 sonuçları: tüm coinler (22.12.2026, telefonda)

- **Veri:** 52.826 dosya, 4,5 saat; 586 dosya arşivde yok (uydurulmadı); 3.456 mum günlük dosyalardan onarıldı.
- **Etiketleme:** 682 coin, 84.562 sinyal.
- **E000** (likidite ≥ 20M$, funding henüz yok):

  | Bölüm | Sinyal | Sizin şema | Supertrend | Fark ST − sizin |
  |---|---|---|---|---|
  | Eğitim | 15.218 | −0.091R [−0.153, −0.027] | +0.042R [−0.002, +0.091] | +0.133R [+0.076, +0.190] |
  | Doğrulama | 9.333 | −0.054R [−0.141, +0.030] | +0.061R [+0.003, +0.123] | +0.115R [+0.031, +0.206] |

- 25 çekirdek coin iyimserdi: Supertrend eğitimde +0.128R çıkmıştı, tüm coinlerde +0.042R.
- **Funding dahil (l2, telefonda tam etiketleme 332 sn).** Funding verisi olmayan 78 sinyal dışarıda:

  | Bölüm | Sizin şema | Supertrend | Fark ST − sizin | Funding payı (sizin / ST) |
  |---|---|---|---|---|
  | Eğitim | −0.092R [−0.149, −0.030] | +0.036R [−0.011, +0.085] | +0.128R [+0.070, +0.185] | −0.002 / −0.007R |
  | Doğrulama | −0.058R [−0.145, +0.026] | +0.057R [−0.001, +0.119] | +0.115R [+0.030, +0.205] | −0.003 / −0.004R |

  Sonuç:
  - Fark sağlam.
  - Sizin şema eğitimde anlamlı zararda.
  - Supertrend'in kendi kazancı küçük; güven aralığı sıfırı kapsıyor, kanıtlanmış avantaj değil.

### Etiket sürümü l2

- **Funding:** Her işlemin açık kaldığı süredeki gerçek funding ödemeleri yöne göre eklendi.
  - Funding'i bilinmeyen işlem raporda dışarıda bırakılır ve sayısı gösterilir.
  - `taban --fundingsiz`, l1 sonucunu birebir üretir.
- **25 çekirdek coinde funding etkisi küçük:**
  - Supertrend eğitimde −0.013R, sizin şema −0.004R.
  - Önceki tahminim ("ST'yi belirgin azaltır") yanlıştı. ST daha uzun tutuyor ama nominali küçük
    (21$ / stop mesafesi); sizin şemada nominal 1.500$.
- **Hız:**
  - Standart sapma hesabı stdlib'in kesirli hesabından float'a alındı; ölçüler birebir aynı.
  - BTC ölçüleri bir kez hesaplanıyor.
  - Kısmi güncelleme yalnızca son etiketlenen mumdan ve son 90 günde bekleyen işlemlerden itibaren
    hesaplıyor; sonucu tam hesapla aynı (göreli fark < 1e-11).
  - 25 coinde tam hesap 57 → 18 sn; bir günlük güncelleme 21 → 2,6 sn.
- **RED:** Risk motorunun reddettiği sinyaller "RED" olarak işaretlenir.
  - 25 coinde 954 sinyal, hepsi ST şemasında: nominal sınırı aşıyor.
  - Önceden açık işlem sanılıyordu; raporlarda zaten dışarıdaydı.

## 12. A3 ön kaydı (22.12.2026, tüm coin sonuçlarından ÖNCE)

Kurallar `orion/lab/a3.py`'de sabit. Bu bölüm sonuçlar görülmeden commit edildi.

- **Ortak:**
  - Evren: tüm kripto coinler, sinyal anında likidite ≥ 20M$.
  - Etiket l2, funding dahil.
  - Eşikler yalnızca eğitimden; karar doğrulamadan. 2026 kilitli.
- **Birincil ölçü:** sizin şema (FX). Supertrend ikincil, karara girmez.
- **Filtreler:**
  - E001: yönle hizalı taker payı < eğitim alt %33 → ele.
  - E002: rel_volume < eğitim alt %33 → ele.
  - E004: BTC Supertrend yönüne ters → ele.
  - Kapı: 6 kontrol + KF artışı ≥ 0.10. Taban kontrolü Holm sonrası p < 0.05 ister.
- **E006 (davranış):**
  - Sıkışma: bbw_pct ≤ 10.
  - Ölçü: 12 mum sonraki mutlak log getiri, coin içi oran.
  - Test: coinler üzerinde işaret çevirme permütasyonu, Holm sonrası p < 0.01.
  - İşlem kuralı değildir; PROMISING olamaz.
- **Aile:** E001, E002, E004, E006 tek Holm ailesi.
- **Veri kontrolü mum düzeyinde:**
  - Geçersiz mum, kalite raporuyla aynı kurallarla belirlenir.
  - Bu mumu ölçü penceresinde (önceki 50 mum) veya işlem süresince kullanan sinyal dışarıda bırakılır ve sayılır.
  - Ilk tasarım coin düzeyindeydi: INJ'deki tek hatalı mum yüzünden INJ'nin tüm sinyalleri
    sorunlu sayılıyordu. 25 çekirdek coinle yapılan ön kontrolde görüldü ve sonuçlara bakılmadan düzeltildi.
- **Şeffaflık:**
  - A2 duman testinde 25 coinde "taker payı ≥ 0.5" filtresi görüldü: +0.015R, p 0.37.
  - A3 ön kontrolünde 25 çekirdek coinde dört deneyin de geçmediği görüldü.
  - Kurallar bu gözlemlerden sonra değiştirilmedi. Tek değişiklik yukarıdaki veri kontrolü düzeltmesi.
- **Yürütme:** Sunucuda; kayda `python -m orion a3 --kaydet` ile yazılır.
  Telefonda aynı komut `--kaydet` olmadan sonuçları yeniden üretir.

## 13. T1 ön kaydı (22.12.2026, trader verisi indirilmeden ÖNCE)

- **Kayıt:** E010–E012 kayda girdi; kurallar `orion/lab/t1.py`'de.
- **Veri:** 25 çekirdek coin, Binance metrics 2021+.
- **Ölçü sürümü f2, etiket l3:** trader ölçüleri eklendi, işlem sonuçları değişmedi.
  - Sızıntı testi var: bir sonraki kovanın verisini kullanan hesap yakalanır.
  - Metrics sonradan inerse coin baştan etiketlenir.
- **Hizalı yüzdelik:**
  - Long için yüzdelik, short için 100 − yüzdelik.
  - Coinin önceki 540 mumuna göre hesaplanır.
- **Filtreler:**
  - E010: hizalı crowd_ls_pct ≥ eğitim %80 → ele.
  - E011: hizalı top_ls_pct < eğitim medyanı → ele.
  - E012: hizalı smart_vs_crowd < 0 → ele.
- **Değerlendirme:**
  - Birincil şema FX.
  - Holm ailesi: E010–E012 (A3'ten ayrı).
  - Kapı: A2.
- **Taslaktan sapma:** TRADER_PROMPT.md taslağı E011 için ham oranı yazıyordu. Coinler arası
  karşılaştırılabilirlik için yüzdelik kullanıldı. Bu karar veri görülmeden alındı.

## 14. A3 ve T1 sonuçları (22.12.2026, sunucu; kayıtta)

- **Kapsam:**
  - A3: 825 coin (listeden çıkmışlar dahil), sinyal anında likidite ≥ 20M$, etiket l3, funding dahil.
  - T1: 25 çekirdek coin; trader verisi arşivde 2021 sonundan itibaren dolu.
- **Doğrulama 2024-07..2025-12, sizin şema (FX); fark = tutulan − hepsi:**

| Deney | Tutulan / hepsi | Fark | Holm p | Rejim | Komisyon ×2 tutulan ort. | Karar |
|---|---|---|---|---|---|---|
| E001 zayıf katılım | 6531 / 9334 | **+0.041R** [+0.010, +0.072] | **0.002** | 4/4 + | −0.103R | FAILED (maliyet, KF +0.05) |
| E002 düşük hacim | 5543 / 9334 | −0.019R [−0.073, +0.035] | 1.000 | 2/4 | −0.162R | FAILED |
| E004 BTC'ye ters | 5572 / 9250 | −0.010R [−0.077, +0.062] | 1.000 | 2/4 | −0.151R | FAILED |
| E006 sıkışma (davranış) | 11327 sıkışma, 443 coin | oran ×0.82 (hipotezin **tersi**) | 1.000 | 0/2 | — | FAILED |
| E010 kalabalığa karşı | 1366 / 1899 | **+0.065R** [+0.012, +0.118] | **0.011** | 4/4 + | −0.080R | FAILED (maliyet, KF +0.085) |
| E011 büyük hesaplar | 992 / 1899 | −0.056R [−0.140, +0.029] | 0.937 | 1/4 | −0.201R | FAILED |
| E012 akıllı − kalabalık | 1212 / 1899 | +0.003R [−0.059, +0.066] | 0.855 | 2/4 | −0.142R | FAILED |

- **Yorum:**
  - E001 ve E010'da gerçek, çoklu teste dayanıklı ve rejimlerde tutarlı bir **kayıp azaltma** etkisi var.
  - Ama sizin şemanızda tutulan sinyaller bile kârlı değil. E010'da başa baş civarında (+0.005R); komisyon ×2'de zarar.
  - Kapı tasarım gereği "kârlı olmayan bir kuralı" PROMISING yapmıyor.
  - E002, E004, E011, E012 desteklenmedi.
  - E006 hipotezin tersini gösterdi: sıkışmadan sonra hareket daha küçük (oynaklık kümelenmesi).
- **Önerilen sonraki deneyler** (yeni ön kayıt gerekir, A3/T1 sonuçları görülerek tasarlandı; bu nedenle dokunulmaz
  testte doğrulanmadan kabul edilmez):
  - E013: E010 filtresi + Supertrend çıkışı.
  - E014: E001 + E010 birlikte.
  - E015: E010 tüm likit coinlerde (metrics genişletmesi).

## 15. E013–E015 ön kaydı (22.12.2026, sonuçlardan ÖNCE)

Bu deneyler A3/T1 sonuçları görülerek önerildi. Bu yüzden daha sıkı bir kural geçerli:
- Doğrulamada A2 kapısı geçilirse dokunulmaz test (2026) **bir kez** açılır.
- Aynı kural orada da tutmalıdır: fark > 0, tutulan ortalama > 0, n ≥ 100.
- Kayıt motoru bunu `holdout_required` alanıyla zorunlu kılar; test edildi.
- Eşikler yeniden hesaplanmaz, önceki deneylerin kayıtlı eşikleri kullanılır: E001 0.5104, E010 64.63.

| Deney | Kural | Şema | Evren |
|---|---|---|---|
| E013 | E010 | Supertrend | 25 çekirdek coin |
| E014 | E001 ve E010 birlikte | FX | 25 çekirdek coin |
| E015 | E010 | FX | Doğrulamada likit sinyali olan 650 coin |

- **Holm ailesi:** E013–E015.
- **E015 verisi:** metrics 2024-05-15..2025-12-31.
  - 2026 yalnızca dokunulmaz test açılırsa indirilir.
- **İndirici iyileştirmesi:** metrics artık yalnızca sözleşmenin yaşadığı aylar için istenir.
  - Önceden listeden çıkmış coinlerde her gün deneniyordu; 25 coinde 12.626 boş istek oluşuyordu.

## 16. E013–E015 sonuçları (22.12.2026)

Veri:
- 650 coinin metrics dosyaları indirildi (2024-05-15..2025-12-31): 223.883 dosya tamam, 10.590 dosya arşivde yok, hata 0. 571 coinde ölçü var.
- 25 çekirdek coinin 2026 metrics'i `core` veritabanından kopyalandı: aynı kaynak, aynı kova kodu.
  - 2025'te üst üste binen 109.525 kova birebir aynı çıktı.
- Etiket l3 (571 coin yeniden etiketlendi, 260 sn).

Doğrulama sonuçları (likidite ≥ 20M$, Holm ailesi E013–E015):

| Deney | Şema | Tutulan / tümü | Tutulan ort | Fark [%95] | Holm p | Karar |
|---|---|---|---|---|---|---|
| E013 | ST | 1366/1899 | +0.136R | +0.068R [+0.026, +0.110] | 0.0015 | kapı geçti → 2026 açıldı |
| E014 | FX | 1023/1899 | −0.002R | +0.058R [−0.027, +0.138] | 0.054 | FAILED (maliyet, taban, KF) |
| E015 | FX | 6522/9334 | −0.002R | +0.056R [+0.024, +0.089] | 0.0015 | FAILED (maliyet ×2'de −0.088R; KF +0.07) |

**E013, dokunulmaz test 2026 (ST, 25 coin):**
- Tutulan: 852/1181, ort +0.079R [−0.064, +0.242], KF 1.24.
- Tüm sinyaller: +0.047R. Fark +0.032R [−0.018, +0.086], permütasyon p = 0.065.
- En uzun kayıp serisi 28; en büyük düşüş 61R.
- Önceden yazılı ölçüt (fark > 0, tutulan ort > 0, n ≥ 100) **tuttu** → durum **PROMISING**.

Dürüst okuma:
- 2026'da yön doğru kaldı ama etki küçüldü. Güven aralıkları sıfırı kapsıyor, yani istatistiksel kesinlik yok.
- Filtrenin asıl katkısı küçük. Kârın çoğu zaten Supertrend çıkışından geliyor: E000'da ST > FX.
- **E015:** Kalabalık filtresinin etkisi tüm likit coinlere genelleşiyor. Ama kullanıcı şemasını (FX) kârlı yapmıyor; sorun çıkış şemasında.
- **E014:** İki kayıp azaltan filtreyi birleştirmek de yetmiyor.

Sonraki adım:
- SHADOW_TESTING yalnızca insan onayıyla. Botun gölge altyapısında gerçek emir olmadan çalışır.
- Gölge testten geçmek için n ≥ 30 işlem, ≥ 28 gün ve fark > 0 gerekir.
- Üretime geçiş değildir.

## 17. R1 portföy simülatörü ve E016 ön kaydı (22.12.2026, sonuçlardan ÖNCE)

Görev metni: `docs/orion/ARGE_PROMPT.md` (kullanıcı onayladı).

**R1 kapısı geçti.** `orion/lab/portfolio.py`, tek pozisyonda gerçek ETH verisinde `bot/backtest.py` ile her işlemde birebir aynı (giriş, çıkış, neden, K/Z, miktar, son bakiye). Sınanan durumlar:
- kullanıcı şeması ve Supertrend, 3000$ ile;
- düşük bakiye: 260$ / 250$, nominal küçülür. FX'te stop/hedef fiyatı değiştiği için yol mumlardan yeniden yürünür.

Motor kurallarının testleri:
- 9 slot, ADX sırası, aynı coin, kapanış mumunda yeniden giriş yok;
- günlük kayıp (UTC), 6'lık seri + `/devam` politikası, en düşük bakiye;
- reddedilen sinyalin slotu boşa gider;
- funding, düşüş eğrisi.

**Bulgu: sinyal hafızasındaki "ST" botun Supertrend modu değil.**
- Strateji, Supertrend modunda stop mesafesi %6'yı (`MAX_SL_PCT`) aşan sinyali engelliyor (`bot/strategy.py:240`). Sabit şemada bu engel yok.
- Sinyal hafızası sinyalleri sabit şemanın stratejisiyle üretiyor. Bu yüzden `st_*` etiketleri = "aynı sinyallere Supertrend çıkışı", gerçek ST botu değil.
- Likidite ≥ 20M$ olan sinyallerde (2026'ya bakılmadan):

  | Bölüm | Stop > %6 (ST botu açmaz) | Stop ≤ %6 |
  |---|---|---|
  | Doğrulama | 8.364 sinyal | 970 sinyal |
  | Eğitim | 12.783 sinyal | 2.415 sinyal |

- **E000/E013'ün etkisi:** Çıkış karşılaştırması olarak geçerliler, ama "bot ST modunda ne yapar" sorusunun cevabı değiller. Kayda ajan yorumu eklendi.
- **Sonuca bakılarak görülen ek gözlem (kanıt değil):** Düşük oynaklıklı sinyallerde FX zararı yaklaşık sıfır, kayıp yüksek oynaklıkta. Bu ancak yeni bir hipotez olarak ön kaydedilip temiz veride sınanabilir.
- Simülatör ST şemasında engellenen sinyalleri aday saymıyor (testli).

**Bilinen fark:** Motor, Supertrend dönüşüyle bir önceki mumun kapanışında kapanan coine bir sonraki mumda girmez (`closed_at` o mumun açılışından sonra). `bot/backtest.py` ise girer. R1 kapısı için simülatör backtest'i izler; etki seyrek.

**E016 (referans ölçüm, hipotez değil):**

| Ayar | Değer |
|---|---|
| Kapsam | Eğitim ve doğrulama ayrı; her biri 3000$ ile başlar. 2026 kilitli |
| Kurallar | Likidite ≥ 20M$, funding dahil |
| Kilitler | En düşük bakiye 2000$ (telefon), günlük 200$, seri 6, seri sonrası ertesi gün devam |
| Monte Carlo | 500 tekrar, 30 günlük gün blokları, tohum 13 |

- **Önceden listelenen duyarlılıklar:** en düşük bakiye 20$ (gerçek iflas), komisyon ×2, likidite 5M$ (telefon evreni), seri sonrası hemen / hiç devam.
- **Veri bütçesi:** Doğrulama dönemi R1 duman testinde (10 tekrar) ön kayıttan önce görüldü. Hipotez seçimi yapılmadı.
- **Bakiye tanımı:** Bakiye gerçekleşen K/Z'dir. Açık pozisyonların kâğıt zararı düşüşe dahil değil, bu yüzden düşüş bir alt sınırdır.

## 18. E016 sonuçları: portföy düzeyinde risk (22.12.2026)

Ayarlar: başlangıç 3000$, en düşük bakiye 2000$, likidite ≥ 20M$, funding dahil. Monte Carlo: 500 tekrar, 30 günlük bloklar.

| Bölüm | Şema | İşlem | Gerçek sıra: bitiş / en büyük düşüş | MC bitiş %5 / %50 / %95 | Zarar olasılığı | Alt sınıra inip durma |
|---|---|---|---|---|---|---|
| Eğitim | Sizin (FX %20/%7) | 88 | 1997$ / 1003$ (3 haftada durdu) | 1871 / 1956 / 1995 | %100 | **%100** |
| Eğitim | ST (botun gerçek modu) | 1030 | 5550$ / 753$ | 1946 / 4975 / 8547 | %21 | %20 |
| Doğrulama | Sizin (FX) | 361 | 1874$ / 2104$ | 1866 / 1956 / 1994 | %100 | **%100** |
| Doğrulama | ST | 603 | 4552$ / 436$ | 3144 / 4462 / 5834 | %4 | %1 |

Duyarlılık (önceden listelendi):

| Değişiklik | Kullanıcı şeması | ST |
|---|---|---|
| En düşük bakiye 20$ | MC medyan bitiş ≈ 21–22$: bakiye neredeyse tamamen eriyor (iki bölümde) | Değişmez |
| Komisyon ×2 | Değişmez (%100 durma) | Medyan 4324 / 4094; zarar olasılığı %30 / %10 |
| Likidite 5M$ | %100 durma | Eğitim zayıflar (medyan 3768, zarar %41), doğrulama güçlenir (medyan 5302) |
| Seri sonrası `hemen` | Değişmez (%100 durma) | Eğitim medyan 4721 / %23 durma; doğrulama 4376 / %1 durma |
| Seri sonrası `yok` | Bot ilk 6'lık seride kalıcı durur (eğitim 19, doğrulama 53 işlem). MC zarar olasılığı %79 | ST de erken durur: eğitim 50, doğrulama 196 işlem |

`yok` satırındaki doğrulama FX +852$ küçük örneklem şansıdır; MC zarar olasılığı %79.

Okuma:
- **Kullanıcı şeması:** Telefondaki ayarlarla bot her iki dönemde ve 500 yolun tamamında 2000$ sınırına inip durur. Sınır kaldırılırsa bakiye neredeyse tamamen erir.
- **Botun gerçek ST modu:** Sinyallerin ~%10'unu açar (stop ≤ %6). İki dönemde de pozitif. Ancak eğitimde yolların %20'sinde sınıra iner; düşüşün %95'lik değeri ~2000$.
- **Bu bir öneri değil.** ST sonuçları görülmüş veride; 2026 ST için kirli. Temiz test yalnızca ileriye doğru gölge (R5).
- Düşüşler alt sınırdır: açık pozisyonların kâğıt zararı dahil değil.
- **Veri bütçesi:** Eğitim ve doğrulama bu ölçümde tekrar kullanıldı (referans, hipotez değil). 2026'ya bakılmadı.

## 19. R2 yol etiketleri (l4) (22.12.2026)

Kod: `orion/lab/paths.py`, `python -m orion yol [--kontrol] [--ozet]`.

Her sinyal için girişten itibaren mum mum şu değerler tutulur (float64, sıkıştırılmış):
- yüksek, düşük, kapanış;
- o mumun kapanışındaki Supertrend stop seviyesi;
- ATR.

Yolun uzunluğu: iki çıkışın sonuncusu + 120 mum (en az 120, en çok 1000). Veri bittiyse yol `veri` olarak işaretlenir ve sonraki çalıştırmada uzatılır.

**Kapı geçti:**
- Gerçek veride (likidite ≥ 20M$, 689 coin) 41.619 sinyalin hepsinde yoldan yeniden oynatılan FX ve ST çıkışları l3 etiketleriyle birebir aynı (zaman, neden, K/Z ≤ 1e-9). Uyuşmayan 0.
- Negatif kontrol: bozulan yolu yakalıyor (testli).
- Bakış-ileri testi: bir mumdan sonraki mumlar bozulunca o muma kadarki yol değişmiyor (testli).

Hesap 56 sn, veritabanına +234 MB.

**MFE/MAE özeti (YALNIZCA eğitim dönemi; doğrulama R3 ön kaydına kadar kapalı):**
- Birim R_st = stratejinin stop mesafesi. 21.526 sinyal.

| Pencere | MFE medyan / %90 | MAE medyan |
|---|---|---|
| FX işlemi süresince | +0.14 / +0.63 | −0.17 |
| ST çıkışına kadar | +0.70 / +2.76 | −0.52 |
| İlk 12 mum | +0.32 / +1.03 | −0.32 |
| İlk 48 mum | +0.65 / +2.15 | −0.62 |
| İlk 120 mum | +1.08 / +3.52 | −1.03 |

- FX'te stopla kapanan 16.891 işlemin yalnızca %3'ü stoptan önce ≥ 0.5 R_st gördü. Sabit %7 ROI stopu (~%1,2 fiyat) normal dalgalanmanın içinde kalıyor.
- R3 tasarımı bu eğitim bilgisini kullanabilir. Doğrulama ve 2026 bakılmadan kalır.

**Veri bütçesi:** Eğitim özeti görüldü. Doğrulamanın yol özetine bakılmadı. 2026 kilitli (ST için zaten kirli).

## 20. R3 çıkış ailesi ön kaydı: E017–E021 (22.12.2026, kod ve sonuçlardan ÖNCE)

Kullanıcı aile listesini onayladı. Görülen veri: yalnızca eğitim dönemi yol özeti (§19). Doğrulamanın yol ve çıkış sonuçlarına bakılmadı.

**Sinyal kümesi (birincil):**
- Botun risk modunda gerçekten açacağı sinyaller: stop ≤ `MAX_SL_PCT` (%6), likidite ≥ 20M$, funding dahil.
- Hatalı mum içeren yol dışarıda (sınır %1).
- Bütün aileler stratejinin stopuyla başlar ve aynı boyutla açılır: 21$ risk, `size_position`.

**Birim ve taban:**
- R = K/Z / 21$.
- Taban B1: aynı sinyallerde botun mevcut Supertrend çıkışı (eşli fark, sinyal başına).
- Referans: kullanıcı şeması (FX), kendi sinyal kümesinde.

**Aileler** (her biri 3 değer; kurallar `bot/backtest.py` gibi):
- Stop fitilde ve kaymayla; hedef limit fiyatında.
- Aynı mumda stop ve hedef birlikte değerse stop sayılır.
- Stop taşıma bir sonraki mumdan geçerli olur.

| Deney | Aile | Parametre |
|---|---|---|
| E017 | Sabit hedef (stop = stratejinin stopu) | hedef 1,5 / 2 / 3 R |
| E018 | Kısmi kâr: yarısı hedefte, kalanı Supertrend kurallarıyla | ilk hedef 1 / 1,5 / 2 R |
| E019 | ATR iz süren stop: en yüksek (short'ta en düşük) − k×ATR, Supertrend dönüş çıkışı yok | k = 2 / 3 / 4 |
| E020 | Başabaş + Supertrend: kapanışta MFE ≥ t R olunca stop giriş + 2×komisyon | t = 0,5 / 1 / 1,5 |
| E021 | Supertrend + zaman stopu: N. mum kapanışında çık | N = 48 / 120 / 240 |

- Yol sonunda hâlâ açık olan işlem son kapanışta "UFUK" çıkışıyla kapanır ve sayılır.
- Veri bitimiyle kesilen yol dışarıda kalır.

**Seçim:**
- Her ailede parametre yalnızca **eğitimde** seçilir: en yüksek ortalama R, eşitlikte orta değer.
- Doğrulamada yalnızca seçilen 5 varyant sınanır. Holm ailesi E017–E021, α = 0.05.

**Aşırı uyum (PBO):**
- CSCV ile hesaplanır: 15 yapılandırma, eğitim zamana göre 10 bloğa bölünür, C(10,5) = 252 bölme.
- **PBO ≥ 0.2 ise hiçbir deney PROMISING olamaz.**

**Kapı (doğrulama, her deney için):**
- veri: hatalı mum payı < %1.
- sızıntı: R2 yol kapısı, uyuşmayan 0, ve aile bakış-ileri testi.
- rejim: n ≥ 30 olan rejimlerde en az 2 pozitif ve pozitifler > negatifler.
- maliyet: komisyon ×2'de fark > 0 ve aile ortalaması > 0.
- örneklem: n ≥ 100.
- taban: eşli farkın %95 blok bootstrap alt sınırı > 0 ve Holm p < 0.05. p, merkezlenmiş blok bootstrap'tan, tek yönlü.
- Ek koşullar:
  - KF artışı ≥ 0.10.
  - PBO < 0.2.
  - **Portföy:** doğrulama Monte Carlo (500 tekrar, 30 günlük bloklar, telefon ayarları) medyan bitişi Supertrend çıkışınınkinden yüksek ve alt sınıra inme olasılığı en fazla +2 puan.

**2026:** Bu deneyde kullanılmaz. Temiz test yalnızca ileriye dönük gölge (R5).

**İkincil (karara girmez):** Aynı aileler tüm likit sinyallerde (stop > %6 dahil), çıkış karşılaştırması olarak.

## 21. R3 sonuçları: E017–E021 (22.12.2026) — hepsi FAILED

Kod: `orion/lab/exits.py` (aileler), `orion/lab/r3.py` (koşucu), `python -m orion r3 [--egitim] [--kaydet]`.

Çalıştırma sırası ön kayıtla aynıydı:
1. Eğitim seçimi ve PBO (`--egitim`, doğrulamaya bakmadan).
2. Doğrulama tek kez açıldı ve doğrudan kayda yazıldı.

**Kontroller:**
- Taban çıkışı l3 etiketiyle birebir aynı (uyuşmayan 0).
- Her çıkış, yol çıkış mumunda kesildiğinde de aynı (bakış-ileri, değişen 0).
- Hatalı mum yüzünden dışarıda 15 sinyal (%0,44); funding'i bilinmeyen 79 sinyal dışarıda.

**Örneklem:** eğitim 2.410, doğrulama 970 sinyal (stop ≤ %6, likidite ≥ 20M$).

**PBO:** 0,115 (252 bölme, 15 yapılandırma; sınır < 0,2). Seçim süreci aşırı uyum göstermedi, ama hiçbir aile tabanı geçmedi.

**Doğrulama:** Taban +0,156R (KF 1,43). Telefon ayarlarıyla Monte Carlo medyan bitişi 4.462$, alt sınıra inme olasılığı %1.

| Deney | Seçilen | Varyant | Eşli fark [%95] | Portföy MC medyan / alt sınır | Karar |
|---|---|---|---|---|---|
| E017 sabit hedef | 3 R | +0,033R | −0,123 [−0,240, −0,012] | 3.082$ / %30 | FAILED |
| E018 kısmi kâr | 2 R | +0,117R | −0,039 [−0,085, +0,000] | 4.173$ / %1 | FAILED |
| E019 ATR iz | k = 4 | +0,161R | +0,005 [−0,091, +0,086] | 4.864$ / %0 | FAILED (taban, KF) |
| E020 başabaş | 0,5 R | +0,123R | −0,033 [−0,082, +0,009] | 4.281$ / %0 | FAILED |
| E021 zaman | 240 mum | +0,156R | 0 (hiç tetiklenmedi) | 4.462$ / %1 | FAILED |

**Yorum:**
- Botun mevcut Supertrend çıkışı test edilen hiçbir aileden anlamlı biçimde kötü değil.
- Sabit hedef (E017) belirgin biçimde kötü: büyük kazançları kesiyor ve portföyde alt sınıra inme olasılığı %1'den %30'a çıkıyor.
- E019'un portföy sonucu biraz iyi görünse de eşli testte kanıt yok (p 0,48). Ona göre ayar değiştirilmemeli.
- Eğitimde E017 ve E020 en iyi görünüyordu, doğrulamada tutmadı. Bu, eğitim döneminde seçimin neden ayrı sınanması gerektiğini gösteriyor.

**İkincil (karara girmez):** Tüm likit sinyallerde (stop > %6 dahil, risk motorunun reddettikleri hariç), doğrulama n = 9.330:
- Taban +0,057R; E017 +0,095R; E019 +0,085R.
- Geniş stoplu sinyallerde sabit hedef daha iyi görünüyor. Ama bot bu sinyalleri risk modunda zaten açmıyor; bu bir çıkış karşılaştırmasıdır, ön kayıtlı bir hipotez değil.

**Düzeltme:**
- Kayıttaki "veri bitimiyle kesilen 10.400" ifadesi yanlış etiketlenmişti. Bunlar ikincil kümede risk motorunun reddettiği (RED) sinyallerin yollarıydı.
- `paths.build_symbol` artık RED çıkışı "kesik" saymıyor (testli). Kümeler yeniden sayıldı, birebir aynı çıktı; sonuç değişmez. Gerçek kesik yol 15 (yalnızca ikincilde).

**Veri bütçesi:** E017–E021 için doğrulama artık kirli. 2026 kullanılmadı.

## 22. R4 meta-etiketleme ön kaydı: E022–E023 (22.12.2026, kod ve sonuçlardan ÖNCE)

**Soru:** Sinyal anında bilinen ölçülerden kurulan bir model "bu işlem kâr eder mi" olasılığını tahmin edip en zayıf %30'u eleyince sonuç iyileşir mi?

| Deney | Sinyal kümesi | Taban | 2026 |
|---|---|---|---|
| E022 | Botun risk modu (stop ≤ %6), Supertrend çıkışı (`st_r`) | aynı kümenin tamamı | Kullanılmaz: ST için görüldü. PROMISING yalnızca gölge adaylığı demektir. |
| E023 | Kullanıcı şeması (%20/%7, `fx_r`), tüm likit sinyaller | aynı kümenin tamamı | Doğrulama kapısı geçilirse **bir kez açılır** (`holdout_check`). Not: 2026 FX toplamı 25 coinde bot backtest'iyle görülmüştü; filtre etkisi görülmedi. |

- Ortak: likidite ≥ 20M$, funding dahil, hatalı mum içeren sinyal dışarıda.
- Holm ailesi E022–E023, α = 0.05.

**Ölçüler** (13 adet; dönüşümler sabit, d = +1 long / −1 short):
- Yöne göre hizalanan (× d): taker_share − 0,5; ema200_slope; btc_st_dir; btc_ema200_slope; funding; funding_pct − 50.
- Yönsüz: ln rel_volume; ln quote_vol_30d; efficiency; adx; rv_pct; bbw_pct.
- Ek: yön d.
- **Kullanılmayanlar:**
  - Trader/OI ölçüleri (top_ls, top_ls_pct, crowd_ls, crowd_ls_pct, smart_vs_crowd, taker_ls, oi_chg_24h): eğitimde %95 boş, doğrulamada dolu. Model bunları eğitimde öğrenemez ve dağılım kayar. Bu, sonuçtan önce ölçü kapsamasına bakılarak verilen bir karardır.
  - st_dir: d ile aynı.

**Ön işleme** (yalnızca eğitimden hesaplanır):
- Boş değer yerine eğitim medyanı.
- Uç değerler %1 / %99'dan kırpılır.
- Standartlaştırma: eğitim ortalaması ve sapması.

**Model:** L2 lojistik regresyon (saf Python, Newton/IRLS).
- Etiket: y = 1 ise R > 0.
- λ ∈ {1, 10, 100}: eğitim 5 ardışık zaman dilimine bölünür, ileriye yürüyen doğrulama (dilim 2–5) log-kayıpla seçilir. Eşitlikte büyük λ.
- Son model tüm eğitimle kurulur.
- **Karar kuralı:** skor ≥ eğitim skorlarının %30'luk dilimi → tut. Oran sabittir, ayarlanmaz.

**Kapı (doğrulama):**
- A2'nin 6 kontrolü, `evaluate_filter` ile:
  - veri;
  - sızıntı: ölçü bakış-ileri testi + model yalnızca eğitim satırlarıyla kurulur (kontrol edilir);
  - rejim;
  - maliyet (komisyon ×2);
  - örneklem;
  - taban (permütasyon p, Holm).
- KF artışı ≥ 0,10.
- Ek koşullar:
  - **Kayma ×2:** fark > 0 ve tutulanların ortalaması > 0. Ek maliyet: girişte ve stop çıkışlarında bir kayma daha (stop/hedef tetikleri aynı kalır, yaklaşık).
  - **PBO < 0,2:** 3 λ, eğitimin ileriye yürüyen tahminleri üzerinde CSCV, 10 blok.
  - **Portföy:** Doğrulama Monte Carlo'su (500 tekrar, telefon ayarları); tutulan sinyallerle medyan bitiş taban kümeden yüksek, alt sınıra inme olasılığı en fazla +2 puan.

**Raporlanır (karara girmez):**
- Kalibrasyon: 5 kutu, tahmin edilen ve gerçekleşen kazanma oranı; Brier skoru ve taban oranın Brier skoru; eğitimde ileriye yürüyen tahminlerle ve doğrulamada.
- AUC.
- Negatif kontrol: eğitim etiketleri karıştırılarak kurulan modelin doğrulama AUC'si (~0,5 beklenir).
- Model katsayıları.

**Veri bütçesi:**
- Doğrulama tek ölçülerle A3'te görülmüştü; bu nedenle E022 kanıt sayılmaz, yalnızca gölge adayı olur.
- E023'ün asıl testi 2026'dır.
- Eksik (R3 için): ARGE standardı kayma ×2'yi de istiyordu, R3 ön kaydı yalnızca komisyon ×2 içeriyordu. R3'te bütün aileler zaten FAILED olduğu için sonucu değiştirmez; R4'ten itibaren eklendi.

## 23. R4 sonuçları: E022–E023 (22.12.2026) — ikisi de FAILED

Kod: `orion/lab/meta.py`, `python -m orion r4 [--egitim] [--kaydet]`.

Çalıştırma sırası ön kayıtla aynıydı:
1. Eğitim (`--egitim`, doğrulamaya bakmadan).
2. Doğrulama tek kez açıldı ve kayda yazıldı.

Bakış-ileri testi temiz; hatalı mum yüzünden dışarıda 5 sinyal; funding'i bilinmeyen 78 sinyal dışarıda.

| | E022 (botun risk modu, ST) | E023 (kullanıcı şeması, FX) |
|---|---|---|
| Eğitim n / seçilen λ | 2.415 / 100 | 15.193 / 100 |
| Eğitim AUC (ileriye yürüyen) | 0,529 | 0,520 |
| Eğitim Brier: model / taban oran | 0,2254 / 0,2234 (kötü) | 0,1810 / 0,1801 (kötü) |
| PBO (sınır < 0,2) | **0,278** | **0,365** |
| Doğrulama AUC / negatif kontrol | 0,563 / 0,563* | 0,517 / 0,491 |
| Doğrulama tutulan | 691/970: +0,143R, hepsi +0,156R | 6.730/9.334: −0,044R, hepsi −0,058R |
| Fark [%95] | −0,013 [−0,098, +0,056] | +0,014 [−0,028, +0,054], Holm p 0,21 |
| Komisyon ×2 / kayma ×2: tutulanların ortalaması | +0,116R / +0,127R, fark negatif | −0,130R / −0,107R |
| Portföy MC medyan / alt sınır | 4.261$ / %0 vs 4.462$ / %1 | 1.956$ / %93 vs 1.949$ / %100 |
| Karar | FAILED | FAILED; 2026 **açılmadı** |

\* E022'nin negatif kontrolü tek tohumla tesadüfen aynı AUC'yi verdi. Sonradan beş tohumla bakıldı: 0,44 – 0,56 aralığı. Bu sonradan yapılan bir tanılamadır, kararı değiştirmez.

**Kalibrasyon (doğrulama, tahmin edilen → gerçekleşen kazanma oranı):**
- E022: 0,27→0,31 | 0,31→0,32 | 0,34→0,30 | 0,36→0,43 | 0,42→0,42.
- E023: 0,18→0,24 | 0,21→0,23 | 0,23→0,25 | 0,25→0,25 | 0,29→0,26.
- Kutular arasında belirgin bir sıralama yok.

**Yorum:**
- Sinyal anındaki fiyat, hacim, oynaklık ve funding ölçüleri, doğrusal modelle birleştirildiğinde de kazanan işlemi ayırt etmiyor. Bu, A3'teki tek ölçülü sonuçlarla tutarlı.
- E023'teki küçük pozitif fark, eski filtrelerdeki gibi kaybı biraz azaltıyor ama şemayı kârlı yapmıyor. Komisyon ya da kayma ×2'de tutulan sinyaller negatif.
- Kullanıcı şeması için 2026 hâlâ temiz.
- Doğrusal olmayan model (ağaç vb.) denemek yeni deney kimliği ister ve aynı doğrulamayı tekrar harcar. Önerilmez.

**Veri bütçesi:** Doğrulama E022–E023 için kullanıldı; 2026 kullanılmadı.

## 24. R5 gölge testi ön kaydı: E024 (22.12.2026, kod ve veriden ÖNCE)

**Soru:** Botun gerçek Supertrend modu, ileriye dönük olarak kullanıcı şemasından daha çok kazandırır mı? Geçmiş veri bu soru için artık temiz değil (§17–23); tek temiz sınav ileriye dönük gölge.

**Aday:** Botun gerçek ST modu (`RISK_MODE=risk` davranışı), ayrı gölge defter `st_real`:
- Aynı sinyaller. Stop yüzdesi (`sl_pct`, kapanışa göre) `MAX_SL_PCT`'yi (%6) aşarsa sinyal yok sayılır; gerçek ST modunda olduğu gibi.
- Risk 21$ (`SL_LOSS_USDT`), nominal ≤ 300 × 5.
- İz süren stop ve Supertrend dönüşüyle çıkış.
- Kendi 9 slotu, kendi 3.000$ gölge bakiyesi.
- Mevcut `st` gölge defteri (tüm sinyaller) aynen sürer; iki defter birbirini etkilemez.

**Taban:** Gerçek paper işlemleri (kullanıcı şeması, telefon ayarları ve kilitleriyle). Pencere: `st_real` başlangıcından sonra açılıp kapanmış işlemler.

**Ölçüt:** fark = net$(`st_real` kapanan) − net$(gerçek paper kapanan), aynı pencerede.

**Durdurma (önceden yazılı, TEK BAKIŞ):**
- Karar, `st_real` kapanan işlem sayısı ≥ 30 **ve** başlangıçtan bu yana ≥ 28 gün koşulunun ilk sağlandığı kontrolde verilir.
- **fark ≤ 0 → aday düşer (FAILED).**
- fark > 0 → sonuç kaydedilir ve karar insana bırakılır. Durum TESTING kalır; ayar değişikliği yoktur.
- 180 günde 30 işleme ulaşılmazsa durur: FAILED ("yetersiz örnek").
- Ek olarak raporlanır (karara girmez): işlem başı R, KF, en büyük düşüş, en uzun kayıp serisi.

**Bilinen farklar** (gölge gerçek ST botunun birebiri değil):
- Funding yok (gerçek paper'da da yok).
- Günlük kayıp, seri ve min bakiye kilitleri gölgede yok; gerçek paper'da var. Gerçek paper kilitle durursa bu, şemanın sonucuna dahildir.
- Sinyaller ADX sırasıyla değil döngü sırasıyla alınır.
- Giriş, sinyal anındaki son fiyattan kaymayla yapılır.

**İstatistik notu:** n = 30 bir **öldürme anahtarıdır, kanıt değildir.** fark > 0 bile olsa güven aralığı geniş olacak; rapor bunu yazar.

**Kayıt:** `python -m orion golge [--bot-db data/bot.sqlite3] [--kaydet]`. Yalnızca okur (salt okunur SQLite). Emir göndermez, ayar değiştirmez.

**Uygulama (22.12.2026):**
- `bot/shadow.py`: `book` sütunu. Eski tabloya otomatik eklenir; eski satırlar `st` defterine geçer.
- `BOOK_REAL = "st_real"` ve `r5_decision`.
- Motorda iki defter. Biri hata verirse öteki ve gerçek işlem sürer.
- `orion/lab/shadow5.py`: salt okunur okuma ve tek bakış kaydı. E024 kayıtta TESTING, sonuç bekleniyor.
- Telefonda başlaması için: `bash termux/update.sh` ve `sv restart marginbot`.

## 25. Kullanıcı sorusu: TP %20 → %10 ROI, SL %7 aynı (22.12.2026, betimsel ölçüm, hipotez değil)

Yöntem:
- Kümeler: yol etiketleri (l4), likidite ≥ 20M$, eğitim 21.526 ve doğrulama 13.478 sinyal (tüm FX sinyalleri). 2026'ya bakılmadı.
- Çıkış: `paths.replay_fx`. %20 hedef l3 etiketleriyle birebir aynı (assert).
- Funding hesaba katılmadı. Ortalama etkisi −0,0015R, iki tarafa da aynı.
- Portföy: telefon ayarları; 300 tekrarlı Monte Carlo.

| | Eğitim %20 | Eğitim %10 | Doğrulama %20 | Doğrulama %10 |
|---|---|---|---|---|
| İşlem başı ortalama | −0,162R | −0,221R | −0,119R | −0,211R |
| Kazanma oranı | %21,5 | %31,6 | %22,6 | %32,0 |
| KF | 0,79 | 0,68 | 0,85 | 0,69 |
| Portföy MC medyan / alt sınıra inme | 1.954$ / %100 | 1.969$ / %100 | 1.959$ / %100 | 1.968$ / %100 |

- %10 hedefte başabaş kazanma oranı ≈ %43 (net ≈ +28$ / −21$). Gerçekleşen ≈ %32.
- %20 hedefte stopla kapanan 27.319 işlemin stoptan önce gördüğü lehte hareket:
  - ≥ %1 fiyat (≈ %5 ROI): %26.
  - ≥ %2 fiyat (≈ %10 ROI): yalnızca %14.
- Sonuç: %10 hedef kazanma oranını artırır ama işlem başı kaybı büyütür. Portföy her iki ayarda da 2000$ alt sınırına iner.

**Not (önceki rakamlar):** A3 ve E023'ün FX kümesi `st_pnl IS NOT NULL` koşulu yüzünden Supertrend boyutu RED olan sinyalleri (eğitimde ~6.300) dışarıda bırakıyordu. Bu sinyaller FX'te daha kötü. Tüm FX sinyallerinde şema daha olumsuz: eğitim −0,162R (E023 kümesinde −0,093R). Filtre deneylerinin "tutulan − hepsi" farkları aynı küme içinde olduğu için kararlar geçerli kalır.

## 26. Destek/direnç Ar-Ge: D1 ölçüleri ve D2 ön kaydı E025–E027 (23.12.2026, sonuçlardan ÖNCE)

Görev metni: `docs/orion/SR_PROMPT.md`. Kullanıcı gözlemi: traderlar Supertrend girişini kırılıma ve desteğe yakın yapıyor, dirence yakın çıkıyor.

**D1 (tamam):**
- Ölçüler `orion/features/levels.py` (s1): `ext_atr`, `room_atr`, `sup_atr` (tanımlar dosyada ve görev metninde).
- Gerçek veride bakış-ileri testi temiz. Eğitimde 21.526 likit sinyal (≥ 20M$); ölçüsüz sinyal 0.
- Yalnız dağılım görüldü, K/Z sütunları okunmadı (`orion/lab/d1.py`, testli).
- Betimsel: long sinyallerin ortancasında öndeki ilk direnç 0,47 ATR, short'ta ilk destek 0,39 ATR uzakta; sinyallerin üçte biri zaten kırılan seviyenin altında/üstünde kapanıyor (ext < 0).

**D2 ön kaydı (kod çalıştırılmadan, eşikler eğitim tercillerinden sabit):**

| Deney | Kural (en kötü üçte biri ELE) | Eşik |
|---|---|---|
| E025 kırılımdan uzak giriş | ext_atr ≥ eğitim üst %33 → ele | +0,46 ATR |
| E026 önü kapalı giriş | room_atr < eğitim alt %33 → ele | +0,24 ATR |
| E027 destekten uzak giriş | sup_atr ≥ eğitim üst %33 → ele | +1,62 ATR |

- Birincil şema: kullanıcının telefondaki şeması (TP %10 / SL %7 ROI), l4 yol tekrarı (`paths.replay_fx`), funding dahil.
- İkincil (karara girmez): Supertrend çıkışı, botun gerçek ST modu (stop ≤ %6).
- Ölçüt: tutulan − hepsi ortalama R farkı, doğrulamada. Holm ailesi E025–E027, α 0,05.
- Başarı: A2'nin 6 kontrolü + KF artışı ≥ 0,10 + komisyon ×2 ve kayma ×2'de fark > 0 **ve tutulanların ortalaması > 0** + portföy Monte Carlo'da alt sınıra inme olasılığı tabandan kötü değil.
- PROMISING yalnız gölge adaylığıdır; bot ayarı değişmez.
- Veri bütçesi: doğrulama başka ölçülerle görüldü (çoklu deneme riski raporda yazılır). 2026 yalnız PROMISING olan deney için, deney başına bir kez ve kullanıcı onayıyla.
- Durum: **çalıştırılmadı.** Doğrulamayı açmak kullanıcı kararı.

## 27. D2 sonuçları E025–E027 (23.12.2026, kullanıcı onayıyla; `python -m orion d2 --kaydet`)

- Kurulum: 24.509 likit sinyal (eğitim 15.182, doğrulama 9.327). Kullanıcı şeması TP %10 / SL %7 ROI, l4 yol tekrarı, funding dahil.
- Kapı: TP %20 tekrarı sinyal hafızası etiketiyle birebir (uyuşmayan 0); portföy simülatörü tek işlemde yol tekrarına eşit.
- Dışarıda: funding'i bilinmeyen 10.465 (taban yükleyicisiyle aynı), hatalı mum 17, yol kesik 15. Eşikler §26'daki eğitim tercilleri (değiştirilmedi).

| Deney | Doğrulama: hepsi → tutulan | Fark %95 | Holm p | Botun ST modu (ikincil) | Karar |
|---|---|---|---|---|---|
| E025 kırılımdan uzak ele | −0,139R → −0,129R | +0,010 [−0,018, +0,037] | 0,18 | +0,035 [−0,026, +0,088] | FAILED |
| E026 önü kapalı ele | −0,139R → −0,151R | −0,012 [−0,030, +0,006] | 0,93 | +0,025 [−0,041, +0,098] | FAILED |
| E027 destekten uzak ele | −0,139R → −0,106R | **+0,033 [+0,011, +0,055]** | **0,0015** | **+0,121 [+0,052, +0,198]** | FAILED |

- E027 eğitimde de aynı yönde (+0,022R, %95 [+0,007, +0,039]): destekten uzak girişler gerçekten daha kötü. Ama kaybı yalnız azaltıyor.
  - Tutulanların ortalaması hâlâ −0,106R; komisyon ×2'de −0,177R. KF artışı 0,047 < 0,10.
  - Portföy Monte Carlo: taban ve tutulan, 2000$ alt sınırına yolların %100'ünde iniyor.
- E025 / E026 etkisiz. "Dirence dayalı giriş kötü" (E026) bu veride görülmedi.
- Sonuç: kullanıcının gözlemindeki **destek yakınlığı** kısmı doğrulandı (istatistiksel olarak), ama TP %10 / SL %7 şemasını kârlı yapmıyor. Önceki giriş filtreleriyle aynı tablo (E001, E010, E015).
- Not (karar değil): botun gerçek ST modunda E027 etkisi daha büyük (+0,121R). Bu ikincil ve görülmüş veride.
  - Sınamak için yeni kimlikle ön kayıt gerekir. ST modu için 2026 da görülmüştü (E013).
  - Temiz kanıt yalnız ileriye dönük gölge (D4) olur. Karar kullanıcının.

## 28. D3 ön kaydı: hedefi dirence bağla E028–E029 (23.12.2026, kullanıcı: "D3'e geç, hedefi dirence bağla"; kod ve sonuçlardan ÖNCE)

**Engel (R):** Sinyal mumunun kapanışında bilinen en yakın engel.
- Long için kapanışın üstündeki en yakın pivot tepe, short için altındaki en yakın pivot dip.
- Tanım ve pencere D1 ile aynı (`levels`, 3+3 pivot, 120 mum). ATR(10) sinyal mumunda ölçülür.

**Değişkenler:**
- Değişken 1 — tampon b: engelin b × ATR önünde çık. Adaylar {0; 0,25; 0,5}, seçim **yalnız eğitimde** yapılır (en yüksek ortalama R; eşitlikte orta aday).
- Değişken 2 — aile:
  - **E028 "hedef = direnç":** TP fiyatı = R − b × ATR (short'ta + b × ATR). Engel %10 hedefinden yakınsa erken, uzaksa geç çıkar.
  - **E029 "direnç önündeyse erken çık":** TP = (%10 hedefi, R − b × ATR) içinden girişe yakın olan. Hedef asla %10'dan uzağa taşınmaz.

**Sabit kurallar (ayarlanmaz):**
- Yedek: pencerede engel yoksa ya da hedef başabaş fiyatını (komisyon iki yön) geçmiyorsa, %10 hedefi kullanılır.
- Stop %7 ROI, giriş ve sinyal kümesi değişmez.
- Hedef limit emir gibi dolar (kayma yok, = bot paper TP). Aynı mumda stop ve hedef birlikteyse stop sayılır (kötümser, botla aynı).

**Kıyas ve veri:**
- Kıyas: aynı sinyallerde eşli fark (varyant R − TP %10 R).
- Şema ve veri: kullanıcının şeması (TP %10 / SL %7 ROI), l4 yol tekrarı, gerçek funding, likidite ≥ 20M$. Sinyal kümesi D2 ile aynı.

**Başarı (R3 standardı):**
- A2'nin 6 kontrolü (Holm E028–E029, α 0,05).
- KF artışı ≥ 0,10.
- Komisyon ×2'de fark > 0 **ve varyant ortalaması > 0**.
- PBO < 0,2 (eğitimde 6 yapılandırma).
- Portföy Monte Carlo: medyan bitiş tabandan yüksek ve alt sınıra inme olasılığı taban + 2 puandan kötü değil.
- PROMISING yalnız gölge adaylığıdır.

**Veri bütçesi:**
- Doğrulama daha önce görüldü (D2 dahil); çoklu deneme riski raporda yazılır.
- 2026 yalnız PROMISING için, deney başına bir kez ve kullanıcı onayıyla açılır.

## 29. D3 sonuçları E028–E029 (23.12.2026; `python -m orion d3 --kaydet`)

- Kurulum: eğitim 15.182, doğrulama 9.326 sinyal (D2 kümesi; 1 sinyal varyant çıkışında funding bilinmediği için düştü).
- Kapı: TP %20 tekrarı = l3 etiketi, taban tekrarı = `replay_fx` (uyuşmayan 0); seviye bakış-ileri testi temiz. Engel yok: 1.838 sinyal.
- **Eğitim (doğrulamadan önce):** her tampon TP %10 tabanından kötü (taban −0,147R).
  - E028: b 0 / 0,25 / 0,5 → −0,209 / −0,178 / −0,162R.
  - E029: b 0 / 0,25 / 0,5 → −0,221 / −0,186 / −0,169R.
  - Kural gereği b = 0,5 seçildi; aday kümesinin ucu, ızgara sonradan genişletilmedi. PBO 0,000.
  - Tampon büyüdükçe hedef daha sık başabaş altına düşüp %10 yedeğine dönüyor (E028 b 0,5'te sinyallerin %91'i). Yani "daha iyi" görünen, dirence bağlamanın azalması.

| Deney | Doğrulama TP %10 → varyant | Eşli fark %95 | KF | Karar |
|---|---|---|---|---|
| E028 hedef = direnç − 0,5 ATR | −0,139R → −0,162R | −0,023 [−0,039, −0,008] | 0,79 → 0,74 | FAILED |
| E029 direnç öndeyse erken çık | −0,139R → −0,171R | −0,032 [−0,044, −0,021] | 0,79 → 0,72 | FAILED |

- İkisi de anlamlı biçimde **kötü**: dirence göre erken çıkmak, kârlı işlemlerin kazancını stoptan kurtardığından fazla kesiyor.
  - Bu şemada kazanan işlem başına kazanç zaten küçük (TP %10 ≈ +1,4R, stop −1R).
- Portföy: hepsi 2000$ alt sınırına yolların %100'ünde iniyor.
- Ders: bu sinyallerde "öndeki pivot direnç" çıkış için de giriş için de (E026) bilgi taşımıyor. Destek yakınlığı (E027) tek tutarlı etki.

## 30. D4 ön kaydı: E030 — E027 kuralının ileriye dönük gölgesi (23.12.2026, kullanıcı: "D4 gölge izlemeyi kur"; veriden ÖNCE)

**Ne:**
- Bot her taze sinyalde, sinyal mumunun kapanışında `sup_atr` (D1 tanımı, `orion/features/levels.py` s1) ölçer.
- O ayın eşiğiyle E027 tahminini yazar: `sup_atr ≥ eşik → ELE`, değilse TUT.
- Tahmin sonuçtan önce yazılır ve değişmez (`level_shadow` tablosu).
- Bot **hiçbir işlemi engellemez**; emirler, risk ve ayarlar aynı kalır. Gölge hatası yalnız loglanır.

**Aylık yeniden kestirim ("sürekli eğitim"):**
- Bir UTC ayın ilk sinyalinde eşik bir kez hesaplanır ve `level_cuts` tablosuna yazılır (değiştirilmez).
- Eşik = o aydan ÖNCE botun kaydettiği tüm sinyallerin `sup_atr` üst üçte bir sınırı (D1 ile aynı hesap). En az 300 sinyal gerekir.
- 300'den az sinyal varsa önceki ayın eşiği kullanılır. İlk ay D1 eğitim eşiği +1,6197.

**Ölçüt:**
- Botun gerçek paper işlemleri (kullanıcının şeması, TP %10 / SL %7 ROI), yalnız gölge başladıktan sonra açılanlar.
- Fark = "TUT" etiketli kapanan işlemlerin ortalama net K/Z'si − tüm kapanan işlemlerin ortalaması ($/işlem).

**Durdurma kuralı (tek bakış, E024 gibi):**
- İlk kez "TUT" kapanan ≥ 30 işlem **ve** ≥ 28 gün sağlandığında karar verilir:
  - Fark ≤ 0 ya da TUT ortalaması ≤ 0 → FAILED.
  - Fark > 0 **ve** TUT ortalaması > 0 → sonuç insana. Ayar değişmez; kuralı bota uygulamak ayrı bir kullanıcı kararıdır.
- 180 günde 30 işlem olmazsa yetersiz örnek → FAILED.

**Bilinen sınırlar (rapora yazılır):**
- Bot evreni ALL ≥ 5M$ (hisse kontratları dahil); ORION ölçümleri kripto ≥ 20M$ idi.
- Örnek küçük: 30 işlem kanıt değil, öldürme anahtarıdır.

## 31. Ön kayıt E031 — E027 kuralı botun gerçek Supertrend modunda (23.12.2026, kullanıcı: "E027'nin Supertrend ön kaydını da yap"; kod ve yeni sonuçtan ÖNCE)

**Neden ve dürüst not:**
- Hipotez D2'nin ikincil sonucundan doğdu: botun ST modunda doğrulama farkı +0,121R, %95 [+0,052, +0,198].
- Yani doğrulama dönemi bu hipotez için **görülmüş** veridir; tek başına karar veremez (E013 kalıbı, `holdout_required=evet`).
- 2026 ST sonuçları E013'te başka bir kuralla (crowd_ls, 25 çekirdek coin) görülmüştü. `sup_atr` kuralı 2026'da hiç sınanmadı. Bu kısmi temizlik raporda yazılır.

**Kural (birebir E027, yeniden kestirim YOK):**
- `sup_atr ≥ +1,6197` (D1 eğitim tercili) → ELE, değilse TUT. Ölçü tanımı `levels` s1.

**Evren ve şema:**
- Likit (≥ 20M$) kripto sinyaller, yalnız botun gerçek ST modunun göreceği sinyaller (stop ≤ `MAX_SL_PCT`).
- Ölçüt: sinyal hafızasının Supertrend çıkışı (`st_r`, funding dahil), hatalı mum dokunan sinyaller dışarıda.

**Aşama 1 — doğrulama (görülmüş, kayda şeffaf yazılır):**
- Motor kapısı: A2'nin 6 kontrolü + KF artışı ≥ 0,10.
- Portföy Monte Carlo (ST modu, telefon ayarları): medyan bitiş tabandan yüksek ve alt sınıra inme olasılığı taban + 2 puandan kötü değil.
- Geçmezse FAILED, 2026 harcanmaz.

**Aşama 2 — dokunulmaz test (2026):**
- Yalnız aşama 1 geçerse açılır; **kullanıcı onayıyla** ve deney başına bir kez.
- Açmadan önce kapsama kontrolü: 2026 sinyallerinin ≥ %95'inde ölçü olmalı.
- Başarı: TUT n ≥ 100 **ve** fark > 0, blok bootstrap %95 alt sınırı > 0 **ve** TUT ortalaması > 0 **ve** komisyon ×2'de TUT ortalaması > 0.

**Aşama 3 — yalnız PROMISING olursa:**
- Gölge: botun `st_real` gölge defteri × `level_shadow` etiketleri, ileriye dönük (≥ 30 TUT kapanan + ≥ 28 gün, tek bakış).
- Bot ayarı ve strateji değişmez. Botu ST moduna almak ya da kuralı uygulamak yalnız kullanıcı kararıdır.

## 32. E031 aşama 1 sonucu (23.12.2026; `python -m orion e031 --kaydet`)

- Evren: 3.385 likit sinyal botun gerçek ST modunda (stop > `MAX_SL_PCT` olan 21.142 sinyal engellendi). Funding'i bilinmeyen 78 ve hatalı mum 5 sinyal dışarıda.
- **Doğrulama** (görülmüş): hepsi +0,156R → tutulan +0,276R.
  - Fark +0,120R, %95 [+0,049, +0,196], permütasyon p 0,001. KF artışı +0,36. Komisyon ×2'de tutulan +0,250R.
  - Portföy MC medyanı 4.487$ → 5.243$. Alt sınıra inme %1 → %1.
  - 6 kontrolün hepsi geçti → durum TESTING (2026 kullanıcı onayı bekliyor).
- **Uyarı — eğitimde etki yok:** hepsi +0,110R → tutulan +0,113R, fark +0,003R, %95 [−0,047, +0,047], p 0,46.
  - Etki yalnız hipotezin çıktığı dönemde görülüyor. Rastlantı ya da rejime bağlı olma riski yüksek. Bu yüzden 2026 testi belirleyici.
- 2026 kapsama (sonuca bakmadan, yalnız ölçü sayımı): 998/998 sinyalde ölçü var. Dokunulmaz test **açılmadı**.

## 33. E031 aşama 2: 2026 dokunulmaz test (23.12.2026, kullanıcı onayıyla, tek bakış) → FAILED

| 2026 (998 sinyal, kapsama %100) | Hepsi | Tutulan (649) | Fark %95 | KF | Komisyon ×2 tutulan |
|---|---|---|---|---|---|
| Botun gerçek ST modu | +0,065R | +0,003R | **−0,062 [−0,133, +0,010]** | 1,17 → 1,01 | −0,028R |

- Etki ters yönde: 2026'da elenen "destekten uzak" sinyaller tutulanlardan iyi (permütasyon p 0,98).
- Üç başarı koşulu da tutmadı. E031 FAILED; 2026 bu deney için harcandı.
- Doğrulamadaki +0,120R çoklu deneme ve döneme özgü bir sonuçtu. Eğitimdeki sıfır etki (§32) bunu önceden işaret ediyordu.
- E030 (D4, kullanıcı şeması TP %10 gölgesi) ayrı ön kayıtlı deneydir. Kendi tek bakış kuralına göre sürer; bu sonuçla durdurulmaz ama raporda birlikte okunmalı.

## 34. E032 ön kaydı: E013 ileriye dönük gölge (23.12.2026, kullanıcı onayıyla, sonuçtan ÖNCE)

Odak kuralının (`docs/orion/ODAK.md`) ilk takibi: alan E010, çapa E013, alfa 0,05. Kod `orion/lab/e032.py`, komut `python -m orion e032`.

- **Kural, şema, evren:** E013'ün birebir aynısı.
  - Hizalı `crowd_ls_pct` < 64,63 (E010 kayıtlı eşiği) → tut.
  - Supertrend çıkışı, 25 çekirdek coin, likidite ≥ 20M$, funding dahil. Eşik yeniden hesaplanmaz.
- **Neden bot değil arşiv:**
  - Telefondaki T2 toplayıcısı oranı saatlik uçtan alıyor. E013'ün ölçüsü ise Binance arşivinin 5 dakikalık oranı (2 saatlik kovanın son ölçümü). İkisi aynı tanım değil.
  - Arşiv aynı tanımı birkaç gün gecikmeyle `data.binance.vision`'a koyuyor. Değerlendirme aynı boru hattıyla sonradan yapılır; ölçü yine yalnız mum kapanışında bilinen veriden gelir.
  - Bot ayarına, işleme, kasaya dokunulmaz. Kod değişikliği yalnız `orion/`.
- **Pencere:** 24.12.2026 00:00 UTC → 01.07.2027 (dahil değil). Ön kayıt anında arşivin son mumu 21.12.2026; pencerede hiç veri yoktu.
- **Hazırlık (sonuca bakmaz):**
  - Arşiv pencere sonunu geçmiş olmalı.
  - Pencere sinyallerinin ≥ %95'i kapanmış ve funding'i belli olmalı. Temmuz funding dosyası Ağustos başında gelir, yani karar en erken Ağustos 2027.
  - ≥ %95'inde ölçü olmalı.
- **Tek bakış:** `python -m orion e032 --karar` hazırlık tamamsa bir kez değerlendirir. Erken bakış yok, uzatma yok. Ara çıktılar getiri göstermez.
- **Başarı:** TUT n ≥ 100, fark > 0, tek yönlü permütasyon p < 0,05, TUT ortalaması > 0, komisyon ×2'de TUT ortalaması > 0.
- **Sonrası:**
  - Geçerse durum TESTING kalır; SHADOW_TESTING / paper kararı kullanıcının.
  - Düşerse FAILED. Odak kuralında bir düşüş sayılır; üst üste ikinci düşüş odağı bitirir.
- **Güç (plan, sonuç değil):** 2026'da fark standart hatası ≈ 0,027R (1.181 sinyal). Pencerede beklenen ≈ 700 sinyal; standart hata ≈ 0,035R.
  - 2026 etkisi (+0,032R) gerçek olsa bile tutma olasılığı düşük (kabaca %20–30).
  - Düşmesi etkinin yokluğunu kanıtlamaz. Tutması ise yeni, temiz bir kanıt olur.
- **Veri bütçesi:** Pencere, ST şeması ve çekirdek coinler için "görülmüş" sayılır.

## 35. Piyasa yönü Ar-Ge: Y0–Y1 + E033–E035 ön kaydı (23.12.2026, sonuçlardan ÖNCE)

Kullanıcı: "Piyasa yukarı giderken long, aşağı giderken short; çift yönlü işlem genelde zarar ettiriyor." Görev metni `docs/orion/YON_PROMPT.md`.

- **Y0:** Fikrin en basit hali E004 (BTC 2s Supertrend yönü) FAILED (doğrulama −0,010R); tekrar edilmez. E032 ön kayıtlı, değişmez.
- **Y1 ölçüleri** (`orion/features/market.py`, m1; yalnız kapanışta bilinen veri, bakış-ileri testi sentetik + gerçek veri):
  - genişlik (likit coinlerin Supertrend'i yukarı olanların payı);
  - BTC 24 saat getirisi;
  - BTC EMA200 eğimi.
- **Ön kayıt** (registry, parent E004; eşikler doğal ve veriden önce sabit):

| Kimlik | Piyasa yönü | Yukarı / aşağı |
|---|---|---|
| E033 | BTC EMA200 eğimi | > 0 / < 0 |
| E034 | Piyasa genişliği | > %50 / < %50 |
| E035 | BTC 24 saat getirisi | > 0 / < 0 |

- **Kural:** Sinyal yönü piyasa yönüyle aynıysa tut, tersse ele.
- **Şemalar:** Birincil kullanıcı şeması TP %10 / SL %7 (D2 boru hattı); ikincil botun gerçek ST modu.
- **Kapı:** A2 altı kontrol + Holm (E033–E035) p < 0,05 + KF artışı ≥ 0,10 + kayma ×2 + portföy alt sınır.
- **2026:** Yalnız geçen deney için, kullanıcı onayıyla, bir kez.
- **Uyarı:** Doğrulama dönemi E004 ve başka ölçülerle görüldü (çoklu deneme riski); karar Holm ile düzeltilir.

**Y1 sonucu (ön kayıttan SONRA, yalnız eğitim 2021-01..2024-06, 15.182 likit sinyal; doğrulama açılmadı):**
- Gerçek veride bakış-ileri testi (10 büyük coin): 0 hata.

| Ölçü | Kapsam | Hizalı pay | TP %10 hizalı / ters | ST (gerçek mod) hizalı / ters |
|---|---|---|---|---|
| BTC EMA200 eğimi | %100 | %59 | −0,187 / −0,089R | +0,083 / +0,150R |
| Genişlik | %99,7 | %66 | −0,124 / −0,187R | +0,109 / +0,122R |
| BTC 24 saat | %100 | %84 | −0,145 / −0,155R | +0,128 / +0,032R |

- **"Çift yönlü" iddiası eğitimde desteklenmedi:** Aynı mumda iki yönlü sinyal çıkan anlar 644 sinyal, ort −0,147R; tek yönlü anlar 14.538 sinyal, ort −0,147R. Fark yok, iki yönlü anlar da nadir (%4).
- **TP %10 şeması her grupta zararda.** Piyasaya hizalı sinyaller de negatif. Yön filtresi tek başına şemayı kâra geçirmiyor görünüyor.
- **Eğitimde en olumlu görünen genişlik (+0,063R hizalı lehine).** BTC eğimi ters yönde, 24 saat getirisi nötr. Kurallar ön kayıtlı olduğu için bu tablo hiçbir eşiği değiştirmez.
- Y2 (doğrulama) kullanıcı onayı bekliyor.

## 36. Y2 sonuçları E033–E035 (23.12.2026, kullanıcı onayıyla; `python -m orion yon --kaydet`) → hepsi FAILED

Doğrulama 2024-07..2025-12, 9.327 likit sinyal, kullanıcı şeması TP %10 / SL %7 (taban −0,139R). Etiket kapısı 0 uyuşmazlık, bakış-ileri 0 hata.

| Deney | Tutulan / hepsi | Tutulan ort | Fark %95 | Holm p | Botun ST modu fark | Karar |
|---|---|---|---|---|---|---|
| E033 BTC EMA200 eğimi | 5.346 / 9.327 | −0,211R | **−0,073 [−0,129, −0,022]** | 1,00 | −0,025 | FAILED |
| E034 Genişlik | 6.117 / 9.318 | −0,142R | −0,004 [−0,044, +0,035] | 1,00 | −0,094 | FAILED |
| E035 BTC 24 saat | 7.607 / 9.327 | −0,130R | +0,009 [−0,016, +0,035] | 0,16 | +0,005 | FAILED |

- Portföy (9 poz, telefon ayarları): Her durumda Monte Carlo yollarının %100'ü 2000$ alt sınırına iniyor; filtre bunu değiştirmiyor.
- **Sonuç:** "Piyasa yönünde işlem" bu üç tanımla kullanıcı şemasını iyileştirmiyor.
  - E004 ile birlikte dört tanım denendi, hiçbiri tutmadı.
  - E034'ün eğitimdeki küçük üstünlüğü (+0,022R) doğrulamada kayboldu.
- **Beklenmeyen bulgu (zayıf ipucu, kural DEĞİL):** BTC uzun trendine hizalı sinyaller hem eğitimde (−0,041R) hem doğrulamada (−0,073R) **daha kötü**.
  - Bu ön kayıtlı hipotezin tersi. Ondan kural türetmek sonuca bakarak eşik seçmek olur.
  - Sınanması istenirse yeni kimlikle ön kayıt yapılmalı. Doğrulama artık görülmüş; temiz test yalnız 2026 (FX için temiz) ya da ileriye dönük gölge olabilir.
- **2026 açılmadı:** Hiçbir deney kapıyı geçmedi. Kullanıcı şeması için 2026 hâlâ temiz.
- **Ortak payda (R1, D2, D3, Y2):** Zarar giriş yönünden değil, büyük olasılıkla TP %10 / SL %7 şemasının kendisinden geliyor. Aynı sinyallerde botun gerçek ST modu pozitif, ama bu sonuç görülmüş veride.

## 37. E036 ön kaydı: 2026 şema karşılaştırması (23.12.2026, kullanıcı: "Şema karşılaştırmasını 2026'da tek seferlik yap")

- **Karşılaştırılanlar:** Kullanıcı şeması (TP %10 / SL %7 ROI) ile botun gerçek Supertrend modu (stop ≤ `MAX_SL_PCT`, ST çıkışı).
- **Ortak koşullar:**
  - Aynı sinyal hafızası (l3 + yol l4), likidite ≥ 20M$, funding dahil.
  - Telefon ayarlarıyla portföy: 9 pozisyon, 3000$ başlangıç, 2000$ alt sınır, günlük 200$, 6 seri.
- **Pencere:** 2026-01-01 → 2026-12-01 (funding Kasım sonuna kadar biliniyor).
- **Ölçüler:**
  - Gerçek sıra bitiş bakiyesi.
  - Monte Carlo (30 günlük blok, 300 tekrar): medyan bitiş ve alt sınıra inme olasılığı.
  - İşlem başı ort R (blok bootstrap %95) ve komisyon ×2.
- **Başarı (ST daha iyi) — beşinin birden tutması gerekir:**
  1. ST gerçek sıra bitişi > kullanıcı şemasınınki.
  2. ST MC medyanı > kullanıcı şemasınınki.
  3. ST alt sınıra inme olasılığı ≤ kullanıcı şemasınınki.
  4. ST işlem başı ort > 0.
  5. Komisyon ×2'de ST işlem başı ort > 0.

  Ayrıca iki tarafta da n ≥ 100 olmalı.
- **Geçerse bile:** Durum TESTING kalır; bot ayarı değişmez, şema seçimi kullanıcının.
- **Dürüstlük notu:**
  - ST modunun 2026 işlem başı sonucu E031'de görüldü (hepsi +0,065R, 998 sinyal).
  - Temiz olan kısımlar: TP %10 tarafı ve portföy karşılaştırması.
- **Açmadan önce bulunan ve düzeltilen boru hattı sorunu (sonuç görülmeden):**
  - `d2.collect`, ST etiketi `RED` olan sinyalleri (ST'de risk motoru reddediyor; doğrulamada da sinyallerin ~%31'i) iki şemadan da çıkarıyordu.
  - Bu yüzden 2026 kapsamı %68 çıktı. Şema karşılaştırmasında bu yanlış olur, çünkü kullanıcı şeması o sinyallerde işlem açar.
  - Yeni parametre `need_st=False` (yalnız E036): FX tarafı kendi açtığı tüm sinyalleri sayar, ST tarafı yalnız açabildiklerini.
  - Varsayılan davranış değişmedi: eğitim + doğrulamada yine 24.509 sinyal, Y2 ile birebir.
  - Kapsam %99,9 (6.192 / 6.200).
- **Önceki çalışmalara yansıması:** D2, D3 ve Y2'deki TP %10 sonuçları bu %31'i dışarıda bırakan aynı alt kümede ölçüldü. Kıyaslar kendi içinde tutarlı, ama "kullanıcı şemasının tamamı" değil.

## 38. E036 sonucu: 2026 şema karşılaştırması (23.12.2026, kullanıcı onayıyla tek bakış) → ön kayıtlı 5 koşul tuttu

| 2026-01..2026-11 (kapsam %99,9) | Kullanıcı şeması TP %10 / SL %7 | Botun gerçek ST modu |
|---|---|---|
| Sinyal / açılan işlem | 6.192 / 409 | 998 / 569 |
| Gerçek sıra bitiş (3000$ başlangıç) | **1.999$** (2000$ alt sınırında durdu) | **3.754$** |
| En büyük düşüş · KF | 1.553$ · 0,82 | 817$ · 1,17 |
| MC medyan [%5, %95] | 1.956$ [1.889, 1.995] | 3.468$ [1.955, 5.365] |
| Alt sınıra inme olasılığı | %100 | %18 |
| İşlem başı ort (%95) | −0,205R [−0,270, −0,143] | +0,065R [−0,096, +0,252] |
| Komisyon ×2 | −0,291R | +0,033R |

- **Kullanıcı şeması (temiz veri):** 2026'da işlem başı anlamlı biçimde zararda. Güven aralığının tamamı sıfırın altında. Portföy her Monte Carlo yolunda 2000$ sınırına iniyor; bu, R1/E016'daki eğitim ve doğrulama bulgusunun temiz veride tekrarı.
- **ST modu:** Beş koşul tuttu. Ancak:
  - İşlem başı güven aralığı sıfırı kapsıyor (kanıt kesin değil).
  - 2026 işlem başı sonucu E031'de görülmüştü.
  - Yolların %18'inde de alt sınıra iniyor; düşüş riski var.
- **Durum:** E036 TESTING (insan kararı). Bot ayarı değişmedi; şema seçimi kullanıcının.
- 2026 bu karşılaştırma için harcandı.

## 39. K1: kilitler büyük kazananları kaçırıyor mu? (23.12.2026, kullanıcı: "Başla"; sayım, karar değil)

`orion/lab/k1.py`, `python -m orion k1` (salt okunur; kayıt defterine yazmaz, deney değil). Botun gerçek ST modu, telefon
ayarları (9 poz, günlük 200$, 6 seri, alt sınır 2000$), 2021-01..2025-12, ≥ 20M$; **2026 kullanılmadı**. Simülatöre
`Policy.log_skips` eklendi (sonucu değiştirmez, testli): her sinyalin kaderi kaydedilir. Sinyalin "tek başına" R'si = etiket
sonucu (+ gerçek funding) / 21$. En iyi %10 eşiği tüm alınabilir sinyallerde ≥ +1,62R; en iyi %10'un toplamı +1.248,6R,
tüm sinyallerin toplamı +414,7R. Güven aralığı gün-küme bootstrap (aynı günün sinyalleri birlikte; bağımsız sayım
aralığı belirgin dar gösteriyordu).

| Kader | n | ort R | %95 GA (gün-küme) | en iyi %10 payı |
|---|---|---|---|---|
| alındı | 1.631 | +0,120 | [+0,017, +0,235] | %9,4 |
| aynı mumda kapanan coin (bot kuralı) | 305 | +0,184 | [−0,029, +0,445] | %7,5 |
| 9 slot dolu | 774 | +0,106 | [−0,074, +0,312] | %12,0 |
| aynı mumda ADX sırasında geride kaldı | 441 | +0,264 | [−0,043, +0,572] | %12,7 |
| 6 kayıp seri kilidi | 254 | −0,139 | [−0,301, +0,027] | %6,3 |

Bulgular:
- **Hipotez (kilitler kazananı kesiyor) desteklenmedi.** Hiçbir kader grubunun ortalaması alınan işlemlerden
  anlamlı farklı değil; en iyi %10 payları %6–13 (tarafsız = %10).
- **Seri kilidi koruyor, kesmiyor:** atladığı sinyaller daha kötü (eğitim −0,226R [−0,407, −0,029], en iyi dilim %4,4);
  doğrulamada nötr (+0,086R, GA sıfırı kapsar). Değiştirme gerekçesi yok.
- **Günlük 200$ ve 2000$ alt sınır bu dönemde hiç devreye girmedi.** 9 × 21$ = 189$ < 200$: günlük limit ancak aynı
  gün yeniden girişlerle dolar. Alt sınıra inilmedi (bitiş 7.105$, en büyük düşüş 753$).
- **Asıl atlama slotlardan:** sinyallerin %36'sı (1.215) 9 pozisyon sınırı yüzünden alınmadı; ortalamaları alınanlarla
  aynı ölçekte (+0,106 / +0,264). ADX'te geride kalanların ortalaması alınanlardan yüksek ama GA geniş: **ADX önceliği
  işe yarıyor diye bir kanıt yok** (zayıf ipucu, kural değil).
- Slot sayısını artırmak bir **risk ayarıdır** (kullanıcının; `MAX_OPEN_POSITIONS` izinli 1..10) ve atlanan sinyaller
  zaten açık olanlarla aynı yönde, aynı anda geliyor (K2 yığılma). Önce K2 ölçülmeli.
- Giriş gecikmesi ölçülemedi (arşivde yalnız 2s mum); telefondaki `giris-gecikmesi` ölçümüyle K3'te.
- Bu döneme defalarca bakıldı ve ST şeması için 2026 harcandı (E031, E036): buradan çıkacak bir kural ancak ön kayıt +
  ileriye dönük gölgeyle sınanabilir. K1 karşı-olgusal deneyleri (seri kilidi yerine düşüş kilidi vb.) gerekçesi
  çıkmadığı için **açılmadı**.

## 40. K2: portföy yığılması (23.12.2026, kullanıcı: "K2'ye başla"; sayım, karar değil)

`orion/lab/k2.py`, `python -m orion k2` (salt okunur, kayıt defterine yazmaz). Botun gerçek ST modu, telefon ayarları,
2021-01..2025-12, ≥ 20M$; **2026 kullanılmadı**. 1.631 işlem, bitiş 7.105$, en büyük düşüş 753$.

- **Yığılma yaygın:** pozisyon açık mumların %39,9'unda aynı yönde ≥ 5 pozisyon (7–9: %22,2).
- **Eş hareket güçlü:** aynı mumda ≥ 3 giriş olan 106 mumun 64'ünde hepsi aynı sonuç; bağımsız olsalardı beklenen 27,4
  (kazanma oranı %34,3). Aynı mumdaki girişler ayrı bahis değil.
- **Kalabalığa giriş ortalamayı bozmuyor:** girişte aynı yön sayısına göre ort R: 1 → +0,148, 2 → +0,027, 3–4 → +0,222,
  5–6 → −0,019, 7–9 → +0,173 (gün-küme GA'lar geniş, düzenli bir eğim yok).
- **Kuyruk yığılmada:** en kötü %5 günün (≤ −58,5$) 34'ünden 28'i ≥ 5 aynı yön gördü (tüm kapanışlı günlerde oran
  391/679 = %58). Yığılmalı günler: ort +1,1$, en kötü %5 −69,0$; sakin günler: ort +12,8$, en kötü %5 −38,4$
  (gün sınıfı o günün en yüksek doluluğuna göre; seçim etkisi olabilir).
- **Kuyruk büyüklüğü:** en kötü gün −139,4$ (≈ 6,6R; günlük 200$ limitinin altında), en kötü ay 2023-04 −408$.
- Yorum: yığılma ortalamayı değil kuyruğu belirliyor; ölçülen kuyruk bu ayarlarda 3.000$ bakiyeye göre ılımlı.
  Aynı yön sınırı kuyruğu kısaltabilir ama K1'e göre atlanacak sinyaller alınanlarla aynı ortalamada → ortalama kâr da
  düşebilir. Kural adayı (aynı yönde en çok N, net yön sınırı, mum başına en çok K giriş) **sınanmadı**; ön kayıt ve
  kullanıcı onayı gerekir. Dönem görülmüş (bu bölüm dahil): değerlendirme ancak 2021–2025 gün-blok MC (görülmüş, betimleyici) +
  ileriye dönük teyit olabilir.

## 41. K2 sigorta kuralları E037–E039 ön kaydı (23.12.2026, kullanıcı: "Üç kuralı ön kayda al ve Monte Carlo ile karşılaştır")

Kayıt: `python -m orion k2mc --on-kayit` (sonuçlar görülmeden önce commit edildi). Kod `orion/lab/k2mc.py`; simülatöre
`Policy.max_same_side` / `max_net` / `max_new_per_bar` (0 = kapalı, kapalıyken sonuç aynı, testli). ADX sırasıyla
yürürken kuralı bozacak sinyal atlanır ve slot harcamaz; RED sinyal motordaki gibi slot harcar, kural sayımına girmez.

| Kimlik | Kural |
|---|---|
| E037 | Aynı yönde en çok 5 açık pozisyon |
| E038 | Net yön: long − short (ve tersi) en çok 5 |
| E039 | Aynı 2s mumda en çok 3 yeni giriş |

- **Taban:** botun gerçek ST modu, telefon ayarları (9 poz, 3.000$, alt sınır 2.000$, günlük 200$, 6 seri), kural yok.
- **Veri:** 2021-01..2025-12, ≥ 20M$, funding dahil. **Görülmüş** (K1/K2 dahil; K2'de yığılmalı günlerin kuyruğu görüldü).
  2026 kullanılmaz (ST için harcandı).
- **Yöntem:** eşli gün-blok Monte Carlo — 300 tekrar, 30 günlük blok, tohum 13; her tekrarda aynı yeniden örneklenmiş
  sinyal dizisi tabana ve üç kurala verilir. Ayrıca gerçek sıra.
- **Başarı (hepsi):**
  1. Gerçek sıra en kötü gün tabandan iyi VE eşli MC medyan en kötü gün farkı > 0.
  2. Aynısı en kötü ay için.
  3. MC alt sınıra inme olasılığı ≤ taban.
  4. Gerçek sıra en büyük düşüş ≤ taban VE eşli MC medyan düşüş farkı ≤ 0.
  5. Eşli MC medyan bitiş farkı ≥ −%10 VE gerçek sıra bitiş ≥ tabanın %90'ı; işlem ≥ 100.
- Günler/aylar kapanış zamanına göre (botun günlük limit sayımı gibi).
- **Karar:** geçen TESTING kalır (görülmüş veri: kanıt değil, ön değerlendirme; teyit yalnız ileriye dönük + kullanıcı
  kararı); kalan FAILED. Birden fazlası geçerse seçim kullanıcının. Bot ayarı değişmez. Tek bakış: kayıt yalnız 300
  tekrarla, sonuç yazılmış deney yeniden çalıştırılmaz.

## 42. E037–E039 sonucu (23.12.2026, tek bakış, `python -m orion k2mc --kaydet`) → üçü de FAILED

Taban (ST modu, telefon ayarları, 2021-01..2025-12, görülmüş): gerçek sıra bitiş 7.105$, düşüş 753$, en kötü gün −139$,
en kötü ay −408$, 1.631 işlem; eşli MC (300) medyan bitiş 6.705$, düşüş %95 1.852$, alt sınıra inme **%14**.

| Deney | Gerçek sıra bitiş / düşüş / en kötü gün / ay | Eşli MC medyan fark (gün / ay / düşüş / bitiş) | Alt sınır | Kalan koşul |
|---|---|---|---|---|
| E037 aynı yön ≤ 5 | 6.083$ / 807$ / −121$ / −228$ | +25$ / +88$ / −246$ / −%7,2 | %6 | gerçek sıra düşüş ve bitiş (−%14,4) |
| E038 net ≤ 5 | 5.837$ / 938$ / −139$ / −487$ | +8$ / +32$ / −125$ / −%3,7 | %11 | gün, ay, düşüş, bitiş |
| E039 mum başına ≤ 3 | 5.564$ / 809$ / −157$ / −425$ | −6$ / −1$ / +41$ / −%14,3 | %22 | beşi de |

- Ön kayıtlı koşullara göre üçü de **FAILED**; eşikler değiştirilmez.
- E039 her ölçüde kötü: ADX sırasında ilk 3'ü almak kuyruğu kısaltmıyor, kârı düşürüyor.
- E037 **zayıf ipucu (kural değil):** MC'de her kuyruk ölçüsü iyileşti (alt sınıra inme %14 → %6), medyan bitiş −%7,2;
  ama gerçek tarihte düşüş arttı ve bitiş %14 düştü. Ön kayıtlı koşulun gerçek sıra kısmı tutmadı. Bu ipucu takip
  edilecekse yeni kimlik + yalnız ileriye dönük veri gerekir; görülmüş dönemde eşik ayarlamak yasak.
- Yan bulgu (taban): telefon ayarlarıyla ST modu 5 yıllık MC yollarının **%14'ünde 2.000$ alt sınırına iniyor**; gerçek
  sıra (7.105$) MC medyanının (6.705$) üstünde, yani tarih ortalamadan şanslı geçmiş.
- Bot ayarı değişmedi. K2 kapandı.

## 43. K3: evren bandı + kazanma oranı haritası (23.12.2026, kullanıcı: "K3'e geç ama … 9 işlemden 7-8'i başarılı oluyorsa bu bot mükemmel demektir"; sayım)

`orion/lab/k3.py`, `python -m orion k3` (salt okunur). 2021-01..2025-12 (görülmüş), 2026 kullanılmadı.

**1) Evren (botun gerçek ST modu, sinyal başına R, gün-küme %95 GA):** ≥ 20M$: n 3.405, +0,122R [+0,014, +0,231],
kazanma %34,1. 5–20M$ (telefonun ek evreni): n 2.694, +0,095R [−0,023, +0,229], kazanma %34,3. Band zarar ettiriyor
diye kanıt yok, kâr ettiriyor diye de yok (GA sıfırı kapsar). Hisse kontratları arşivde yok (ölçülemez).

**2) Kazanma oranı haritası:** sabit şemanın 35.006 sinyali (≥ 20M$), giriş = sinyal hafızası, sabit fiyat TP/SL,
30 gün üst sınır, komisyon %0,06 × 2 + stopta %0,05 kayma. 2s mumda TP ve SL birlikteyse SL (kötümser); iyimser sınır
o mumları kazanç sayar.

| TP fiyat % | SL fiyat % | Kazanma | Net (nominal %) | İyimser sınır (kazanma / net) |
|---|---|---|---|---|
| 0,5 | 3 | %78,7 | −0,377 | %86,4 / −0,103 |
| 0,5 | 6 | %90,4 | −0,248 | %92,1 / −0,138 |
| 1 | 6 | %84,5 | −0,214 | %85,8 / −0,124 |
| 1 | 10 | %90,4 | −0,184 | %90,7 / −0,142 |
| 2 | 10 | %83,1 | −0,152 | %83,4 / −0,116 |
| 4 | 6 | %61,0 | −0,034 | %61,5 / +0,015 |

(Tam ızgara 4 × 4 komut çıktısında.) Bulgular:
- **9'da 7–8 kazanma (%78–89) bu sinyallerle kolayca elde ediliyor**: TP'yi yakın, SL'yi uzak koymak yeter.
- **Ama kazanma oranı %75'i aşan her hücre zararda**, iyimser sınırda bile. Örnek TP %1 / SL %6 (5x'te ROI %5 / %30):
  %84,5 kazanma, işlem başı −0,214% × 1.500$ ≈ −3,2$; bir kayıp ≈ 6 kazancı siler.
- Ters yön: ST modu %34 kazanır ama +0,12R (az ama büyük kazançlar). Kazanma oranı ile kârlılık farklı şeylerdir;
  kazanma oranı tek başına hedef olursa bu sinyallerle zarar garantisine yakın.
- Hiçbir hücre GA'sı sıfırın üstünde değil. Bu bir sabit TP/SL araştırması değil (D3/R3'te FAILED); yalnız kullanıcının
  hedefini veriyle karşılaştırma.
- Giriş gecikmesi ölçülmedi: telefondaki `python main.py giris-gecikmesi paper` çıktısı gerekiyor (kullanıcıdan).

**Giriş gecikmesi (telefon ölçümü, kullanıcı 23.12.2026, `giris-gecikmesi paper`; kullanıcının ekran görüntüsünden):**
- Kapsam: 41 işlem (39 kapanmış); sabit şema ve ST modu işlemleri karışık.
- Gecikme: sinyal mumu kapanışından girişe ortanca 11,5 dk, en uzun 32,7 dk.
- Fiyat etkisi: toplam −31,48$ (ort −%0,06; aleyhte 24/41), ayrıca simüle kayma −30,07$. Kapanmış işlemlerin net K/Z'si −98,40$.
- Gruplar (n küçük, eğim yok):
  - 1–5 dk: n 4, +%0,03;
  - 5–15 dk: n 25, −%0,08;
  - ≥ 15 dk: n 12, −%0,04.
- Etki aykırı değerlerden geliyor: PUMPFUN −%1,80, PUMP −%1,61, KORU −%1,51.
- Yorum:
  - −0,77$/işlem ≈ −0,037R; ST modunun simülasyondaki +0,12R'sinin yaklaşık üçte biri. Simülasyon girişi mum kapanışında varsayar, gecikme ek maliyettir.
  - Kanıt zayıf: 24/41 aleyhte işlem, binom testinde anlamlı değil.
  - Gecikmenin nedeni sinyallerin tur sonunda ADX sırasıyla açılması (strateji kararı, kullanıcının).
  - K1'e göre ADX sırasının yararı kanıtlı değil.
  - Paralel ön-çekim (tur ~11 → ~2–3 dk hedefi) gecikmeyi kendiliğinden kısaltmalı; telefonda "Son analiz (N sn)" ile doğrulanacak.

## 44. G1: tetikten giriş sayımı (24.12.2026, kullanıcı: "işleme tetik fiyatından limit emir girmeli, giriş yukarıda kalıyor"; sayım)

Görev metni `docs/orion/TETIK_PROMPT.md` (G0–G4). Komut `python -m orion tetik` (`orion/lab/tetik.py`, salt okunur).
Görülmüş 2021-03..2025-12, ≥ 20M$ (tüm arşiv, 935 coin), botun ST modu, tek tek (slot yok), piyasa filtresi yok,
hepsi aynı ST çıkış yolu; R net (komisyon %0,06 × 2, kayma %0,05); mum içi sıra bilinmezse stop önce.

| Yol | Toplam R | Not |
|---|---|---|
| A taban (kapanışta teyit, sonraki açılış) | **+412,4** (3.056 işlem, +0,135R/işlem) | botun bugünkü kuralı |
| B stop-giriş (mum içinde T'de gir, teyitsiz kapanışta çık) | +81,4 = teyitli +791,3 + sahte −709,9 | fark/olay GA [−0,040, −0,018] |
| C geri-test limiti (teyitten sonra T'ye limit, ≤ 3 mum) | +327,3 (dolan 2.326/3.056) | fark/olay GA [−0,021, +0,004] |

- Mum içinde tetiğe dokunan 11.397 olayın yalnız **%27'si** kapanışta teyit oldu; **%73'ü sahte kırılım**. Tetikte girmek
  teyitli işlemlerde makası kazanır (+379R) ama sahte kırılımlar bunun tamamını ve fazlasını yer (−710R).
- Makas (tetik → kapanış girişi): ortanca 0,06R (fiyatta %0,29), %90'ı 0,19R (%0,94). Bu makas taban sonucun İÇİNDE;
  geriye dönük testin +0,135R'si zaten kapanıştan giriş varsayar.
- C (kullanıcının "tetikten limit"i, geri dönüşte): en iyi %10 işlemin (305) **83'ünü kaçırır**; bu kazananlar
  1.166R'nin büyük kısmı → C ile 936R. Büyük kazananı kaçırmak ST için ölümcül (K bulgusu) burada da görüldü.
- Sonuç (hipotez, karar değil): ne B ne C tabanı geçiyor; ikisi için ön kayıt önerilmedi. Kaldırılabilir gerçek maliyet
  kapanıştan sonraki **gecikme** (telefonda ortanca 11,5 dk, ≈ −0,037R/işlem) → G2 (hızlı teyit, kural aynı) önerildi,
  kullanıcı onayı bekliyor. Sınırlılık: 2s OHLC (mum içi yol yok), funding/baz filtresi ve 9 slot yok.

## 45. G2 hızlı giriş kuruldu (24.12.2026, kullanıcı: "Evet hızlı girişi paper modda kur")

- `bot/engine.py` `_fast_first` + `_open_candidates`; `bot/views.armed_symbols`; ayar `FAST_ENTRY` (yalnız paper) /
  `FAST_ENTRY_N`. Testler `tests/test_fast_entry.py` (sıra, slot, canlıda kapalı, varsayılan kapalı).
- Strateji/teyit kuralı değişmedi (kapanışta teyit). Tek davranış farkı: hazır gruptaki sinyaller turun geri kalanından
  önce açılır; boş yerden fazla sinyal varsa seçim ADX'e göre değil önce bu gruptan (K1: ADX sırasının yararı kanıtlı değil).
- Beklenen: kapanıştan girişe gecikme (telefonda ortanca 11,5 dk) hazır coinlerde ~kapanış + 20 sn + grubun taranması.
  Doğrulama telefonda `giris-gecikmesi paper --sonra`; ≥ 30 işlemden önce yorum yapılmaz. Kâr iddiası yok.

## 46. M1: 1 dk "düşüş + sert dönüş" teyidiyle giriş (24.12.2026, kullanıcı: "1 dk'lık mumda düşüş, ikincide sert geri dönüş olduğunda işleme girse kazanç ne olur"; sayım)

Görev metni `docs/orion/DAKIKA_PROMPT.md` (M0–M3; yollar sonuçtan önce sabitlendi). Komut `python -m orion dakika`
(`orion/lab/dakika.py`; 1 dk mumlar Binance günlük arşivinden, yalnız sinyal günleri, 1.140 gün, önbellek
`data/orion_1m.sqlite3`). Çekirdek 25 coin, 2021-03..2025-12 (görülmüş), botun ST modu, teyitli 1.160 sinyal, tek tek.

| Yol | Toplam R | Dolan | Fiyat tabandan iyi | Fark/olay GA | En iyi %10'da kaçan |
|---|---|---|---|---|---|
| A taban (kapanışta gir) | **+235,5** | 1.160 | — | — | — |
| M1 yutan (yoksa işlem yok) | +207,9 | 1.150 (ortanca 8. dk) | 451 | [−0,041, −0,010] | 2 |
| M2 yutan+ (yoksa 60. dk) | +214,6 | 1.159 (ortanca 8. dk) | 459 | [−0,031, −0,006] | 0 |
| M3 sert gövde ×2 | +184,4 | 1.104 (ortanca 12. dk) | 450 | [−0,109, +0,002] | 7 |

- Desen neredeyse her sinyalde ilk dakikalarda oluşuyor (tek başına seçici değil, %99 doluyor).
- Ama girişlerin yalnız ~%39'unda fiyat kapanış girişinden iyi; kırılımdan sonra fiyat çoğunlukla yön tarafında
  ilerliyor, beklemek pahalıya alıyor. Üç yol da tabandan kötü; M1/M2 GA tamamen sıfırın altında.
- Kapı (DAKIKA_PROMPT M1): hiçbir yolun GA alt sınırı > 0 değil → ön kayıt önerilmedi; bot değişmedi.
- Sınırlılık: çekirdek 25 coin (tüm evren değil), slot/funding yok, telefondaki gerçek gecikme yok (taban kapanışta).

## 47. Çoklu paper testi: 10.000 $ + 27 pozisyon (24.12.2026, kullanıcı: "9 işlem yerine 27 işlem açabilsin … testi çoklu daha iyi görürüz")

Görev metni `docs/orion/COKLU_PROMPT.md`. Portföy simülatörü (ST modu, 2021-01..2026-01, görülmüş veri): ≥ 20M$ 9 poz
+4.105 $ / +0,120R / düşüş 753 $; 27 poz +4.190 $ / +0,081R / düşüş 1.373 $, seri 35. ≥ 5M$ (telefon evreni) 9 poz
+3.804 $; 27 poz +5.860 $ (3.504 işlem), düşüş 1.527 $, seri 46. Bakiye büyüklüğü sonucu değiştirmez (risk sabit 21 $).
Kod: paper'da `MAX_OPEN_POSITIONS` ≤ 30 (canlı ≤ 10), `sim-sifirla --acik-kalsin`, K0 referansı 27 poz + 10.000 $
(`python -m orion k0 --yaz --pozisyon 27 --bakiye 10000`; 9 poz yeniden üretimi eski referansla birebir: 2.200 işlem,
+0,1047R). Referans/bot pozisyon sayısı uyuşmazsa bekçi sessiz, `/sapma` uyarır. Strateji ve risk ayarı değişmedi.

## 48. Giriş önceliği: ADX yerine hacim (24.12.2026, kullanıcı: "hızlı giriş grubunu 70 yapalım, en hacimli olanlara giriş önceliği versin")

Ölçüm (portföy simülatörü, ST modu, 2021-01..2026-01, görülmüş veri; hacim = 30 gün ortalaması, bot 24s toplamı kullanır):

| Evren | Poz | ADX sırası | Hacim sırası | Rastgele sıra |
|---|---|---|---|---|
| ≥ 5M$ | 9 | +3.804 $ / +0,095R | +4.349 $ / +0,107R | +3.521 $ / +0,087R |
| ≥ 5M$ | 27 | +5.860 $ / +0,080R, düşüş 1.527 | +5.784 $ / +0,079R, düşüş 1.749 | +7.761 $ / +0,106R |
| ≥ 20M$ | 9 | +4.105 $ / +0,120R | +3.537 $ / +0,102R | +3.963 $ / +0,115R |
| ≥ 20M$ | 27 | +4.190 $ / +0,081R | +4.108 $ / +0,079R | +4.313 $ / +0,083R |

Sıra kuralı sonucu sistematik değiştirmiyor (rastgele sıra bile bir hücrede en iyi → gürültü). 27 pozisyonda slot
nadiren dolduğu için sıra az önemli; hacim sırası ≥ 5M$/27'de düşüşü 1.527 → 1.749 $ büyüttü. Kullanıcı kararı
olarak uygulandı: `ENTRY_PRIORITY=adx|hacim` (varsayılan adx). hacim: hızlı grup yine tetiğe en yakın
`FAST_ENTRY_N` coin seçilir, taranma/açılma sırası `venues.rows.total_volume` (ağ isteği yok); tur sonu adayları
hacim, eşitlikte ADX. Strateji sinyali değişmez. `FAST_ENTRY_N=70` yalnız ayar (izinli 5..200).

## 49. Usta trader + mühendis Ar-Ge planı (24.12.2026, kullanıcı: "profesyonel trader ve yazılım mühendisi olsan ne yaparsın; AI ajanı aktif kendini eğitmeli")

Görev metni `docs/orion/USTA_PROMPT.md` (U0–U6, her aşama onayla; SUREKLI/EKIP üzerine). Tespit: ST sinyaline filtre
arama tükendi (E001–E039 neredeyse hepsi FAILED). Sıradaki aday aileler: F1 kazanana ekleme, F2 oynaklık hedefli boyut,
F3 kesitsel momentum, F4 coin'in günlük trendi, F5 sıkışma→kırılım girişi, F6 funding taşıma (yalnız ölçüm).
"Kendini eğitme" = aylık şampiyon/meydan okuyucu gölge defter + ızgara içinde yürüyen yeniden kestirim + yalnız yeni
ayda değerlendirme; üretim ayarı asla otomatik değişmez. Kod yazılmadı; U0 kararı kullanıcıda.

## 50. U1 sonucu: F1 piramit + F2 boyut (24.12.2026, kullanıcı: "Evet F1 ve F2 ile başla, döngü ikisinde birden çalışsın")

`python -m orion usta` (`orion/lab/usta.py`; tanımlar sonuç görülmeden USTA_PROMPT U1'de sabitlendi). Yalnız eğitim
dönemi 2021-01..2024-07, ST modu, 27 poz, 10.000 $, telefon kilitleri, funding dahil. Görülmüş veri, kâr tahmini değil.

| ≥ 20M$ (kapı evreni) | İşlem | Net $ | Ort. R | En büyük düşüş $ | Net/düşüş | Seri | Kapı |
|---|---|---|---|---|---|---|---|
| Taban 27 poz | 1.689 | +2.217 | +0,062 | 1.373 | 1,61 | 33 | — |
| F1a ek bacak +1R | 1.615 | +2.072 | +0,061 | 1.899 | 1,09 | 43 | geçmedi (ek bacak +0,088R, GA [−0,085, +0,281]) |
| F1b ek bacak +2R | 1.685 | +2.557 | +0,072 | 1.529 | 1,67 | 33 | geçmedi (ek bacak +0,157R, GA [−0,007, +0,352]) |
| F2a ısı ≤ 9R | 1.030 | +2.550 | +0,118 | 753 | 3,39 | 23 | geçti* |
| F2b yön 5/(n+1) | 1.690 | +1.412 | +0,040 | 1.232 | 1,15 | 33 | geçmedi |

≥ 5M$ (telefon): taban +2.456 $ / düşüş 1.527 / 1,61; F1b +3.225 $ / 1.761 / 1,83 (ek bacak GA [−0,013, +0,274]);
F2a +1.330 $ / 1.018 / 1,31; F1a ve F2b tabandan kötü.

*F2a tasarım hatası (dürüst kayıt): her açık işlem tam 1R olduğundan kalan ısı hep tam sayı, hiçbir işlem kısmi
boyutlanmadı → F2a = `MAX_OPEN_POSITIONS=9` ile birebir aynı (9 poz koşusu aynı 1.030 işlem / +2.550 $ / 753 $).
Yeni kural değil; kapıyı geçmesi "eğitim döneminde ≥ 20M$'da 9 poz, 27 pozdan iyi" demek, ≥ 5M$'da tersi (§47).
U2'ye aday YOK: F1b en yakın (GA alt sınırı −0,007), kurala göre zayıf ipucu (odak değil). Eşik değiştirilmedi.
Döngü (U3/U4) kapı geçen aday olmadığı için kurulmadı; karar kullanıcıda. Simülatöre `Sig.addon`,
`Policy.size_rule/heat_r/side_k` eklendi (varsayılan kapalı, eski sonuçlar aynı; `tests/test_usta.py`).

## 51. BTC + BTC.D matrisi: E041–E042 (24.12.2026, kullanıcı: "BTC dominansına da dikkat etmeli … promptu kendin yaz ve uygula, bana sormana gerek yok")

Görev metni `docs/orion/DOMINANS_PROMPT.md`. Ölçü `orion/features/dominance.py` (b1 vekil: BTC 24s − hacim ağırlıklı
likit alt sepeti 24s; gerçek BTC.D geçmişi arşivde yok). `python -m orion dominans [--egitim] [--on-kayit] [--kaydet]`.
Ön kayıt eğitim betimlemesinden ÖNCE yazıldı (E041, E042; ebeveyn E035).

**B1 — yalnız eğitim (2021-01..2024-06), botun gerçek ST modu, 2.415 sinyal, ortalama R:**

| Durum | long n / R | short n / R |
|---|---|---|
| R1 BTC ↑ + D ↑ (BTC sürüklüyor) | 170 / −0,100 | 61 / −0,148 |
| R2 BTC yatay/↑ + D ↓ (altlara akış) | 538 / **+0,161** | 85 / +0,082 |
| R3 BTC ↓ + D ↑ (savunma) | 10 / +0,586 | 262 / −0,012 |
| R4 BTC ↓ + D ↓ (geniş satış) | 16 / −0,017 | 80 / +0,090 |
| R0 belirsiz | 296 / +0,017 | 897 / +0,204 |

Okuma: R2 long güçlü, R1'de long zayıf (alt odaklı E042 fikrini destekler), ama R1–R4'teki short'lar zayıf; en iyi
short'lar R0'da (belirsiz durumda). Matrise ters sinyaller az (eğitimde ~%10).

**B2 — doğrulama (2024-07..2025-12; başka deneylerle görülmüş), Holm ailesi E041–E042:**

| Deney | Tutulan / ölçülen | Fark (GA %95) | Holm p | KF artışı | Portföy 27 poz, 10.000 $ (gerçek sıra; MC medyan) | Karar |
|---|---|---|---|---|---|---|
| E041 matris | 537 / 616 | +0,022R [−0,025, +0,072] | 0,45 | +0,05 | 12.078 → 12.130 $; 11.899 → 11.955 $ | **FAILED** |
| E042 alt odaklı | 503 / 616 | +0,010R [−0,054, +0,078] | 0,45 | +0,01 | 12.078 → 12.012 $; 11.899 → 11.798 $ | **FAILED** |

Sonuç: matris işlemleri bozmuyor ama anlamlı iyileştirme de yok (E041 küçük artı, güven aralığı sıfırı kapsıyor;
E035 "BTC 24s yönü" ile aynı tablo). 2026 açılmadı. İlk çalıştırma JSON yazımında (demet anahtar) düştü, kayda hiçbir
şey yazılmadan; yalnız yazım düzeltilip aynı ön kayıtlı kural yeniden çalıştırıldı (deterministik, sonuç aynı).

**B3 — bot (kullanıcı "uygula" dedi):** `bot/dominance.py`, `/dominans`, `python main.py dominans`, `DOM_FILTER`
(`kapali` varsayılan | `matris` | `alt`; yalnız paper). Bot her 2s turda durumu ölçer ve kaydeder (ileriye dönük
veri). Filtreyi açmak kullanıcının tek komutu: `python main.py ayar DOM_FILTER=matris` + `sv -w 30 restart marginbot`.
Kanıt kapıdan geçmediği için varsayılan kapalı; açılırsa geçmişe göre beklenen etki ≈ 0 (işlemlerin ~%8'i elenir).

## 52. Esneme payı E043 (25.12.2026, kullanıcı: "tetiğe yakın %1'lik fiyat esneme payı olmalı, 0.10 cent ile işleme giremeyebiliyor")

Görev metni `docs/orion/ESNEME_PROMPT.md`; `python -m orion esneme [--on-kayit] [--dogrulama --kaydet]`
(`orion/lab/esneme.py`). Ön kayıt sonuçtan önce. Kural: 2s kapanış Supertrend çizgisine %1 yaklaşınca da dönüş
(giriş + çıkış aynı göstergeden). Botun backtest motoru, gerçek ST modu, coin başına tek pozisyon, likit ≥ 20M$.

| Dönem | Taban (pay 0) | Esneme %1 | Fark (aylık blok GA %95) |
|---|---|---|---|
| Eğitim 2021-01..2024-06 | 2.034 işlem, +194,5R, ort +0,096R, kazanan %34 | 5.890 işlem, −320,1R, ort −0,054R, %25 | −514,6R [−857, −216] |
| Doğrulama 2024-07..2025-12 | 820 işlem, +125,0R, ort +0,152R, %35 | 5.683 işlem, −1.356,1R, ort −0,239R, %11 | −1.481,1R [−1.954, −1.034] |

**E043 FAILED** (kayıtta). (Doğrulama koşusunda eğitim satırı 2.052 / +186,7R: dönem sonuna taşan işlemler o koşuda
kapanabildiği için; karar doğrulama satırından.)

Neden (betimleme, kayıt dışı, yalnız eğitim):
- Farkın büyük kısmı fiyatı donmuş / çöküş ve listeden çıkma dönemindeki coinlerden (FTT, SRM, COCOS, ICP, WAVES,
  STRAX, TOMO, TLM: ek 1.097 işlemin 873'ü bu 8 coin): bant daralınca küçük pay bile her mumda dönüş üretir.
- Çekirdek 25 likit coinde: pay %0,1 → fark +13,7R GA [−8, +38]; %0,3 → +33,4R [−65, +122]; %1 → −37,5R [−185, +94].
  Küçük paylar hafif artıda ama anlamlı değil; %1 orada da eksi. Çizgiye çok az kala dönemeyen mum çoğu zaman
  çizginin tuttuğu yerdir (fiyat oradan seker).
- Bu, yeni bir deney için hipotez: küçük, oynaklığa (ATR) göre pay + donmuş coin koruması. Doğrulama dönemi bu aile
  için görüldü; temiz kanıt yalnız ileriye dönük gölge ya da 2026 (ST modu için E031/E036'da açıldı) olmaz → gölge.

Bot: `bot.indicators.supertrend(tol)` + `Strategy` + plan tetiği (`trigger = çizgi × (1 ∓ tol)`) hazır, varsayılan 0;
`Settings.st_tol_pct` `.env`'den ayarlanamaz (FAILED). Bot davranışı değişmedi.

## 53. E044 esneme gölgesi (25.12.2026, kullanıcı: "gölge testini kur")

E043'ün en savunulabilir biçimi ileriye dönük ölçülür (doğrulama dönemi bu aile için görüldü). Ön kayıt veri
oluşmadan (TESTING): pay 0,1 × ATR, donmuş coin koruması (3 × ATR ≥ %1), likit ≥ 20M$; hazırlık ≥ 180 gün ve ≥ 300
esneme işlemi; tek bakış `python -m orion e044 --karar --bot-db <telefon DB kopyası>`. Ayrıntı `ESNEME_PROMPT.md`.
Yaklaşıklıklar (iki sisteme eşit): hacim = mum hacmi × kapanış (OKX vadelide kontrat adedi olabilir); coin son mumda
sınırın yarısından illikitse o tur atlanır; backtest son ~1000 mumda koşar (pencere başı etkisi küçük).

## 54. T1: tetikte 1 dk kapanış teyidiyle piyasa girişi (26.12.2026, kullanıcı: "2 saatlikte tetiğe gelince hemen 1 dakikalık mumda teyit alıp fiyat nereden olursa market buy atmalı"; sayım)

Görev metni `docs/orion/TETIK1DK_PROMPT.md` (T0–T4; yol ve kapı sonuçtan önce commit'lendi). Komut `python -m orion tetik1dk`
(`orion/lab/tetik1dk.py`; 1 dk mumlar Binance günlük arşivinden, 7.227 dokunuş günü, önbellek `data/orion_1m.sqlite3`).
Görülmüş 2021-03..2025-12, ≥ 20M$ (tüm arşiv), botun ST modu, tek tek, R net. G1 sayıları birebir tekrar üretildi.

| | A taban | D 1 dk teyit | B dokunuşta (G1) | D − A fark/olay GA |
|---|---|---|---|---|
| Tümü | **+412,4R** | +172,5R (teyitli +706,3, sahte −533,8) | +81,4R | [−0,030, −0,011] |
| Eğitim | +249,0R | +88,2R | +23,9R | [−0,031, −0,006] |
| Doğrulama | +163,4R | +84,3R | +57,5R | [−0,035, −0,015] |

- 11.397 dokunuşun 8.341'i sahte kırılım. 1 dk kapanış şartı bunların yalnız **1.519'unu** (%18) eler; **6.812** sahte
  kırılımda yine işleme girilir ve 2s kapanışta zararla çıkılır (−533,8R).
- Teyitli işlemlerde D gerçekten kazandırıyor: ortanca **78 dk erken**, fiyat tabandan ortanca %0,21 iyi; teyitli
  toplam +706,3R (A'nın +412,4R'si). En iyi %10'da da D iyi (+1.280,7R / A +1.166,3R).
- Ama sahte kırılımların bedeli bu kazancın tamamını ve fazlasını yiyor. Net: D tabandan −240R kötü; GA eğitimde ve
  doğrulamada tamamen sıfırın altında.
- Kapı geçmedi → ön kayıt/gölge önerilmedi, bot değişmedi. Sınırlılık: slot/funding yok, telefon gecikmesi yok.
- Ek betimleme (kullanıcı 26.12.2026: "sadece teyitli işlemlerde uygulayalım"): 2s teyidi ancak kapanışta bilinir; 1 dk teyit
  anında "teyitli olacak" grup seçilemez (+706,3R bakış-ileri ayrımıdır). 1 dk teyidin geldiği dakikaya göre 2s teyit oranı
  hep %28–39: 1–30. dk %33, 31–60 %30, 61–90 %28, 91–105 %29, 106–115 %33, 116–120 %39; D her dilimde A'dan kötü ya da
  farksız (hiçbir dilimde GA alt > 0 değil). Mumun sonuna yakın girmek de sahte kırılımı ayırmıyor. Kural seçilmedi.
  Teyitli işlemi en hızlı almanın gerçek yolu kapanıştan sonraki gecikmeyi kısaltmak: G2 hızlı giriş (`FAST_ENTRY`, telefonda açık).

## 55. E046 sahte kırılım tahmini (26.12.2026, kullanıcı: "sahte kırılımları nasıl anlarız ve sisteme entegre ederiz, ekibini aktif kullan")

Görev metni `docs/orion/SAHTE_PROMPT.md` (S0–S5). Ekip: veri mühendisi (`orion/data/minute.py`, 1 dk hacim + taker, 8.031 gün),
kantitatif araştırmacı (`orion/features/breakout.py`, x1–x9 + bakış-ileri testi), baş mühendis (`orion/lab/sahte.py`,
`python -m orion sahte`), denetçi (koşu öncesi: x7'nin teyitli olayda kapanış sonrası stoptan hesaplandığını yakaladı →
`tetik.scan` `plan_sl`, düzeltilip yeniden denetlendi, sızıntı 0), yazılım mühendisi (`docs/orion/SAHTE_ENTEGRASYON.md`).
E046 ön kaydı koşudan önce commit'lendi. 11.397 dokunuş, 1 dk verisi eksik 0.

**Aşama 1 — eğitim, kat dışı (2022 / 2023 / 2024-H1):**

| | Değer |
|---|---|
| AUC (2s teyidi tahmini) | **0,72** (katlar 0,74 / 0,72 / 0,73) |
| Erken girilen | 2.182 / 6.761 olası; teyit payı %46,8 (tüm 1 dk teyitlerde %31,0) |
| Toplam R | A +263,8 · H +233,9 |
| H − A fark/olay GA | [−0,010, +0,003] → **FAILED**, doğrulama açılmadı |

Kalibrasyon (p dilimi → gerçek teyit, D − A): 0,09→%4 −29,6R · 0,19→%20 −54,2R · 0,28→%35 −43,3R · 0,41→%47 −20,3R ·
0,70→%48 −13,0R. Erken giriş hiçbir dilimde kazandırmıyor; model üst dilimde aşırı güvenli (0,70 der, %48 tutar).

Katsayılar (yalnız eğitim, standart; artı = teyit olasılığı artar): stop genişliği **−0,71**, mum içi hareket **−0,59**,
tetik aşımı **+0,33**, hacim temposu −0,17, geçen süre +0,14, taker +0,07, BTC +0,04, kırılım dakikası hacmi 0, ADX 0.

Okuma: sahte kırılım kısmen öngörülebilir (geniş stoplu ve mum içinde zaten çok koşmuş kırılımlar daha sık sahte; tetiği
belirgin aşan daha sık tutar). Ama tutacağı tahmin edilen olaylar, erken girişin primi zaten küçük olanlar (tetiğin çok
ötesinde, mumun sonlarında). Tanınabilirlik ile erken giriş kazancı ters yönlü → ekonomik kazanç yok.
Sınırlılık: D'nin teyitli olaylarda mum içi stopu A stopu (T1 tanımı); 16 teyitli işlemin çıkışı 2026 fiyatıyla.
Entegrasyon (S4–S5) yapılmadı; tasarım belgesi gelecekte geçen bir aday için duruyor.

## 56. Maliyet dökümü + E047 F3 kesitsel momentum (26.12.2026, kullanıcı: "kazancı artırmak için ne deneyebiliriz" → "ikisini de yap")

**Maliyet dökümü** (`python -m orion maliyet`, sayım; botun ST modu, 2021–2025, R = 21 $):

| Evren | İşlem | Brüt | Komisyon | Kayma | Funding | Net |
|---|---|---|---|---|---|---|
| ≥ 20M$ | 3.385 | +0,171R | −0,026 (%15) | −0,016 (%9) | −0,006 | **+0,123R** |
| ≥ 5M$ | 6.071 | +0,152R | −0,025 (%16) | −0,015 (%10) | −0,004 | **+0,109R** |

Maliyetler brütün ≈ %29'u. Komisyon %0,06 → %0,05 (Binance VIP0 taker) yalnız +0,004R/işlem, %0,02 (tümü limit, dolum
varsayımıyla) +0,017R: kaldıraç değil. **Bulgu:** `bot/backtest.py` / etiketler ST dönüş çıkışını (mum kapanışında) KAYMASIZ
hesaplıyor; paper (`bot/execution.py` `close_position`) ve canlı piyasa emri kaymalı → simülasyon ≈ 0,006R/işlem iyimser
(düzeltilmiş net ≥ 20M$ +0,118R). Etiket/backtest değiştirilmedi (değişirse `LABEL_VERSION` + K0 referansı yeniden üretilmeli;
kullanıcı kararı). En iyi %10 işlem net toplamın ≈ 3 katı: kalanı zararda (bilinen tablo).

**E047 F3 kesitsel momentum** (`docs/orion/F3_MOMENTUM.md`, `orion/lab/f3.py`, `python -m orion f3`): ön kayıt koşudan önce
commit'lendi; denetçi koşu öncesi çeyrek kapısında fazladan maliyet sayan hatayı yakaladı (düzeltildi, testli). Sızıntı 0.
Eğitim 178 hafta, bacak başı ≈ 23 coin: haftalık net **−0,147%** GA [−0,645%, +0,514%], toplam −26,1%, en büyük düşüş %56,7,
ST korelasyonu +0,04 → **FAILED**, doğrulama açılmadı. Long bacak kazanıyor (+0,46%/hafta) ama short bacak (güçlü düşenleri
short) daha çok kaybediyor (−0,54%): kriptoda 2 haftalık "en zayıflar" toparlanıyor. Betimleme: L = 7 +0,161% (GA ∋ 0),
L = 28 −0,065%; kapı değil, birden çok bakış. Bot değişmedi; 2026 açılmadı.

## 57. Simülasyonda ST dönüş çıkışı kayması düzeltildi (26.12.2026, kullanıcı: "simülasyondaki kayma hatasını düzelt")

§56'daki bulgu: `bot/backtest.py` ve ondan türeyen etiketler, Supertrend dönüşüyle (2s kapanışta piyasa emri) ve süre
dolunca kapanan işlemleri **kaymasız** kapanış fiyatından hesaplıyordu; paper (`bot/execution.py close_position`) ve canlı
piyasa emri kaymalı. Düzeltme (piyasa emriyle her çıkış `kapanış × (1 − yön × %0,05)`; limit TP değişmedi):

- `bot/backtest.py` (ST-DONUS, ZAMAN) · `orion/lab/labels.py` (LABEL_VERSION l3 → **l5**) · `orion/lab/paths.py`
  `replay_st` · `orion/lab/exits.py` (ST-DONUS, ZAMAN) · `orion/lab/maliyet.py` (eksik kayma artık 0).
- Regresyon testi `tests/test_supertrend.TestStBacktest.test_flip_exit_pays_slippage_like_paper` (eski kodda kırmızı,
  yenide yeşil); `test_orion_exits` zaman çıkışı beklentisi güncellendi.
- Etiketler yeniden: `etiketle --tam`, 824 coin, 93.695 sinyal (sayı aynı), 283 sn. Yol tablosu bu bulut kopyasında yok →
  `yol --kontrol` burada çalışmadı (birim testleri yeniden oynatmayı sınıyor).
- Altın kayıt yeniden üretildi; yapısal fark yalnız `paper_dominans/db/tol_shadow` 6 simüle işlemin `exit`/`r` alanı
  (−%0,05). Gerçek emirler, işlemler, mesajlar aynı.

Etki (botun ST modu, 2021–2025, R/işlem):

| | l3 (eski) | l5 (yeni) |
|---|---|---|
| ≥ 20M$ eğitim (2.415) | +0,110 | +0,105 |
| ≥ 20M$ doğrulama (970) | +0,156 | +0,149 |
| ≥ 5M$ eğitim (4.121) | +0,094 | +0,089 |
| ≥ 5M$ doğrulama (1.950) | +0,139 | +0,132 |

Maliyet dökümü (l5, ≥ 20M$ eğitim): komisyon %16, kayma %14 (önce %10), funding; net +0,105R.

**Yapılmayanlar / dikkat:**
- `bot/drift_ref.json` (K0 bandı) YENİDEN ÜRETİLMEDİ: dönemi 2021-01..2026-12 (2026 dahil); bu bulut kopyasında 2026 verisi
  yok ve okunmaz. Yanlılık ≈ 0,006R/işlem (100 işlemde ≈ 0,6R; %5 bant alt sınırı −21,9R) → bekçi pratikte aynı. Yeniden
  üretim 2026 verisi olan ortamda, kullanıcı onayıyla: `python -m orion k0 --yaz --pozisyon 27 --bakiye 10000`.
- Kayıtlı geçmiş deney sonuçları (l3 ile ölçülmüş) değişmez (kayıt yalnız eklenir); yeniden çalıştırılmaz.
- Gölge deneyler: E032 signals tablosundan ölçülür (pencere tamamı yeni tanımla, iki kol eşit); E044 `tol_shadow` bu
  sürümden sonra yazılan işlemlerde kaymalı, öncekiler kaymasız (iki kol eşit; karar raporunda sınırlılık); E040 gerçek
  paper çıkış fiyatını kullanır (etkilenmez). Kayıtlara yöntem notu eklendi.
- Kullanıcı 26.12.2026 "Gönder": telefon dalı `claude/telegram-margin-long-short-bot-w7fh3f` 7432f2e → 8358984 hızlı ileri
  (13 commit; bot tarafında yalnız `bot/backtest.py`). Kullanıcı: "Güncelledim, testler geçti" (çıktı görülmedi).

## 58. E048 iki yönlü tetik (26.12.2026) — FAILED

Kullanıcı (ME grafiği): "Tetik fiyatını geçmiş verilerle önceden belirlemeli bot; tetiğin altına inerse short, üstüne
çıkarsa long." Görev metni `docs/orion/KANAL_PROMPT.md`; kod `orion/lab/kanal.py` (k1), `orion/lab/kanal_run.py`,
`python -m orion kanal --kaydet` (yalnız kayıtlı tek bakış); bot tasarımı `docs/orion/KANAL_ENTEGRASYON.md` (uygulanmadı).
Ekip: kantitatif (üreticiler + bakış-ileri, K1 = st etiketleri 3.912/3.912 eşit), yazılım (tasarım), denetçi (1 engelleyici:
K2 portföy karar anı j+1 yeniden girişini düşürüyordu → düzeltildi + test, yeniden denetim EVET). Bakış-ileri 0 hata.

Eğitim (2021-01..2024-06), ≥ 20M$, 27 poz 10.000 $; taban botun ST modu: portföy 12.043 $ (1.688 işlem, +0,058R).

| Kol | n | ort R | GA %97,5 | portföy bitiş | düşüş |
|---|---|---|---|---|---|
| K1 ST iki yönlü (EMA200 süzgeçsiz) | 2.875 | −0,021 | [−0,134, +0,111] | 10.868 $ | 2.523 $ |
| K1 yalnız EMA200'e ters (betimleme) | 1.318 | −0,057 | [−0,221, +0,164] | — | — |
| K2 7 gün kanal kırılımı (stop-giriş) | 23.373 | −0,148 | [−0,266, −0,029] | 1.969 $ (alt sınır) | 18.199 $ |

≥ 5M$: K1 +0,034R (ters dönüşler +0,084R, GA ∋ 0), portföy 9.747 $; K2 −0,145R, portföy 1.936 $. İki kol da kapıyı geçmedi →
**FAILED**, doğrulama açılmadı, 2026 kapalı. Bot değişmedi.

Okuma: EMA200 süzgeci ME gibi düşüşten dönen coinleri kaçırıyor, ama süzgeçsiz dönüşler ortalamada kazandırmıyor (≥ 20M$).
K2 (önceden belirlenmiş seviyeye stop-giriş) açıkça zararlı: kırılımların çoğu sahte (G1/E046 ile tutarlı), kazanma %19.
Zayıflık (kayıtta): ST çıkışı dönüş mumunda olduğundan "çıkış mumunda giriş yok" kuralı K1'in aynı mumda ters yöne geçişini
engeller; "aynı mumda ters yöne geçiş" ayrı soru, yeni ön kayıt ister. 49 deney; aday yok. Mainnet kapıları: hiçbiri.
