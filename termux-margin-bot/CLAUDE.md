# CLAUDE.md — termux-margin-bot

Kullanıcı Türkçe yazar; yanıtlar Türkçe. Repo: `oktayaltunbaran/oktayaltunbaran`, klasör
`termux-margin-bot/`. Yalnızca `claude/telegram-margin-long-short-bot-w7fh3f` dalına push;
istenmedikçe PR açma. Ayrıntı: `README.md`, `ARCHITECTURE.md`, `SECURITY.md`.

## 1. Proje özeti

- Android telefonda **Termux** içinde çalışan kişisel kripto **margin long/short** botu.
- Arayüz: **Telegram** komutları + aynı süreçte çalışan mobil panel (**PWA**, `dashboard/`).
- Veri: **Binance, OKX ve Bybit** vadeli (USDT perpetual) + spot; ccxt (senkron), SQLite (WAL).
- Varsayılan mod **paper** (simülasyon); canlı mod `MODE=live` + şifreli kasa ister.
- Paketler:
  - `bot/`: motor, strateji, risk, emir, kasa, demo hesap, çoklu borsa evreni.
  - `scanner/`: akıllı tarayıcı + bulgu karnesi.
  - `dashboard/`: panel API + statik PWA.
  - `termux/`: kurulum/servis betikleri.

## 2. Strateji ve risk şeması

Kaynak: `bot/config.py` (`Settings`) = `.env.example`. Telefondaki `.env` bunları
`python main.py ayar ANAHTAR=DEGER` ile ezer.

| Ayar | Koddaki varsayılan | Telefonda (son bilinen) |
|---|---|---|
| Strateji | `supertrend` (ST 10/3, EMA200 yönü), 2h | aynı |
| Coin evreni | `SYMBOLS=VOL100` (3 borsa, toplam hacim ≥ 20M$) | `ALL`, ≥ 5M$ |
| Veri borsaları | binance, bybit, okx; işlem: binance | aynı |
| Fiyat doğrulama | `MIN_PRICE_SOURCES=2` | `1` |
| Risk modu / kaldıraç | `fixed`, 5x (izinli 1..20, izole) | **`risk` (Supertrend çıkışı)** 23.12.2026'dan beri, 5x |
| İşlem başı marjin / risk | `FIXED_MARGIN_USDT=300`; `MARGIN_USDT=30`, `RISK_PER_TRADE_USDT=1` | `MARGIN_USDT=300`, `RISK_PER_TRADE_USDT=21` (stop ≈ 21$; nominal ≤ 1.500$) |
| TP / SL | `TP_ROI_PCT=20` / `SL_ROI_PCT=7` (≈60$ / ≈21$ net) | `risk` modunda kullanılmaz (`.env`'de TP 10 / SL 7 duruyor; yalnız 23.12 öncesi açılan sabit işlemler bu hedefle kapanır) |
| Max pozisyon | `MAX_OPEN_POSITIONS=9` (paper 1..30, canlı 1..10) | **27** (24.12.2026 22:41 ekran görüntüsünde `ayar` doğrulandı, 22:44 `sv restart`) |
| Paper bakiye | `PAPER_START_EQUITY=3000` | **10.000** (`sim-sifirla 10000` çalıştı) |
| Günlük kayıp / seri / min bakiye | 200$ / 6 / 20$ | 200$ / 6 / 2000$ |
| Oto işlem | `AUTO_TRADE=false` (onaylı) | açık |

- **Şema değişikliği (kullanıcı kararı 23.12.2026, E036 sonrası, ROADMAP §38):** paper'da Supertrend moduna geçildi:
  `ayar RISK_MODE=risk RISK_PER_TRADE_USDT=21 MARGIN_USDT=300` + `sv restart`. Kullanıcı çalıştırdığını bildirdi; çıktı
  sohbette görülmedi; 23.12.2026 17:48'de `/sapma` yanıtıyla doğrulandı (risk modu dışında komut "yalnız Supertrend" derdi). Ayarlar `orion.lab.labels.schemes()[1]` (araştırmanın ST şeması) ile
  birebir aynı (geçici `.env` ile test edildi). Stop > `MAX_SL_PCT` (6) sinyaller açılmaz → çok daha seyrek işlem.
  Geçişten önce açılan işlemler kendi sabit TP/SL'siyle kapanır (`meta.risk_mode=fixed`). `bot/shadow.py` ve
  `bot/level_shadow.py` yalnız sabit şemada çalışır: E024/E030 gölge kayıtları durdu; E024'ün sorusunu artık gerçek
  paper işlemleri yanıtlar. Kanıt yalnız likit coinlerde (≥ 20M$); telefon evreni ≥ 5M$. Kâr garantisi yok.
- `SL_LOSS_USDT` (dolar stop) yalnız `SL_ROI_PCT=0` iken geçerli; `ayar SL_LOSS_USDT=…` bunu otomatik yapar.
- **Hedef güncelleme** (kullanıcı kararı 22.12.2026): `TP_ROI_PCT` değişip bot yeniden başlayınca açık pozisyonların
  hedefi de güncellenir (`Engine.retarget_open_tps`, uzlaştırmadan sonra; formül `risk.fixed_tp_frac` = yeni işlem).
  Yalnız sabit şema + bu mod + tp > 0. Açılıştaki ayar `meta.tp_roi_pct`, geçmiş `meta.tp_history`. Paper: yeni hedef
  yalnız değişiklik dakikasından sonraki mumlara (`tp_prev`/`tp_since_ms`). Canlı: önce yeni TP emri, sonra eskisini
  iptal; fiyat geçmişse stop bekçisi kârı alır. Stop ve miktar değişmez. SL için böyle bir güncelleme yok.
- Testler eski 30$/%25/2.5$ şemasını `tests/helpers.settings()` içinde sabitler; yeni
  varsayılanlar `tests/test_defaults.py`'de.
- TP/SL **net** hesaplanır (komisyon %0.06 tek yön + kayma %0.05 dahil).
- Canlıda SL borsada **stop-market** (reduceOnly).
- Paper'da SL/TP 1 dk mumlarla kontrol edilir; aynı mumda ikisi de vurulursa kötümser sonuç alınır.
- `SYMBOLS` biçimleri:
  - `ALL`: üç borsanın birleşimi.
  - `VOLn` (n 10..1000): hacme göre ilk n.
  - `TOPn`: CoinGecko hacmine göre ilk n.
  - Virgüllü liste: sabit coinler.
- Coin evreni (`bot/venues.py`):
  - Coin işlem borsasında varsa veri ve simülasyon oradan, yoksa en hacimli borsadan.
  - Canlıda yalnız işlem borsasındaki coinler.
- Geriye dönük test (25 coin, 2h, ücret+kayma, funding yok):
  - 2024–2025: %20/%7 şeması **−0.09R**; `RISK_MODE=risk` (iz süren stop) **+0.15R**.
  - 21.12.2024–20.12.2026, 9 poz: %20/%7 **−1.884$** (KF 0.95, en uzun kayıp serisi 47,
    bakiye kısıtıyla 12.2025'te ~286$'a iner); Supertrend **+1.719$** (KF 1.35, düşüş 546$).
  - Kullanıcı kendi şemasını bilerek seçti; bunu gizleme, kâr vaat etme.
  - 22.12.2026: kullanıcı önce TP %20'de kalsın dedi (%10 ölçüldü, ROADMAP §25: işlem başı daha kötü), sonra
    telefonda `ayar TP_ROI_PCT=10` çalıştırıldı ve bot %10 ile yeniden başladı (R5 başlangıcından birkaç dk sonra,
    R5'te kapanan işlem yokken). Arada bir kez 20'ye çekildi, ama o süreç hiç yeniden başlamadı; kullanıcı
    "%10'da kalsın" dedi ve 21:07'de `.env` TP_ROI_PCT=10 doğrulandı. **TP %10**; E024 tabanı TP %10. Hisse tabanlı kontratlar (EWY, SAMSUNG vb.) bot evreninde kalır; ORION ölçümleri
    yalnız kripto, bu işlemler için kanıt yok.
- **Şema deneyi** (`bot/shadow.py`, yalnızca paper + `RISK_MODE=fixed`):
  - Gerçek paper işlem kullanıcı şemasıyla; aynı sinyalde Supertrend çıkışı **gölge** işlem
    (`shadow_trades` tablosu) olarak izlenir, bakiyeye/risk kilitlerine/emirlere dokunmaz.
  - Gölge: risk = `SL_LOSS_USDT`, nominal ≤ marjin × kaldıraç, en fazla `MAX_OPEN_POSITIONS`.
  - Rapor: `/karne` ikinci bölüm + panel Tarayıcı sekmesi ⚖️ kartı (`/api/experiment`).
  - Gölge hatası `_shadow_call` ile yalnızca loglanır; gerçek işlem asla durmaz.
  - İki bağımsız defter (`shadow_trades.book`): `st` = tüm sinyallerde ST çıkışı; `st_real` = botun gerçek
    ST modu (stop > `MAX_SL_PCT` sinyal yok sayılır), ORION R5 / E024. Kural tek bakış (ROADMAP §24):
    ≥ 30 kapanan + ≥ 28 gün → fark ≤ 0 düşer, > 0 karar kullanıcının. `python -m orion golge` salt okunur.

## 2b. ORION araştırma katmanı (`orion/`)

- Önce `docs/orion/PROMPT.md` (görev + kararlar) ve `docs/orion/ROADMAP.md` (faz durumu) okunur.
- ORION emir göndermez, risk motorunu/kasayı aşamaz; yalnızca ölçer ve önerir. Fazlar atlanmaz.
- Veri `data/orion.sqlite3`; `python -m orion veri-indir | kalite | ozellik | etiketle | taban | deneyler | rapor | durum | yorum`.
- Evren: arşivdeki tüm kripto USDT-M (listeden çıkmışlar dahil, hisse/emtia hariç); `CEKIRDEK` = 25 coin.
- Ölçüler (`orion/features/behavior.py`) yalnızca mum kapanışında bilinen veriden; her yeni ölçü
  `lookahead_check` testinden geçmeli.
- Deney kaydı `orion/experiments/registry.jsonl` yalnızca eklenebilir: elle düzenlenmez, silinmez.
  Dokunulmaz test (2026) deney başına bir kez açılır.
- Sinyal hafızası (`orion/lab/labels.py`) çıkışları `bot/backtest.py` ile birebir aynı olmalı
  (`tests/test_orion_labels.py`); backtest değişirse etiket sürümü (`LABEL_VERSION`) artırılır.
- Etiket sürümü `l5` (26.12.2026, §57: ST dönüş çıkışı kaymalı). Etiket `l2`: gerçek funding ayrı sütunda (`*_funding`, bilinmiyorsa NULL → raporda dışarıda, sayılır).
  `etiketle` varsayılan kısmi (yalnız yeni kısım); kısmi = tam eşitliği testte. Şüphede `etiketle --tam`.
- Bölümler `orion/lab/walkforward.py`'de sabit; 2026 (dokunulmaz) raporlara kilitli.
- Durum modeli: RESEARCHING → TESTING → FAILED/REJECTED/PROMISING → SHADOW_TESTING → PAPER_TRADING →
  APPROVED_FOR_HUMAN_REVIEW (yalnız insan; üretime geçiş değil). Hipotez sonucuna 6 kontrol zorunlu,
  kontrolleri yalnız `orion/lab/evaluate.py` hesaplar; eşikleri sonuca bakıp değiştirme.
- Destek/direnç Ar-Ge (kullanıcı 23.12.2026): `docs/orion/SR_PROMPT.md` (D0–D4, her aşama onayla). D1 tamam:
  `orion/features/levels.py` (s1: ext/room/sup ATR cinsinden), `python -m orion seviye` (bakış-ileri testi + yalnız
  eğitim dağılımı). D2 (`orion/lab/d2.py`, `python -m orion d2`) E025–E027 hepsi FAILED (ROADMAP §27): E027 destek
  yakınlığı anlamlı ama şema yine zararda; yeniden çalıştırma kayıtlı deneyde reddedilir. D3 (`orion/lab/d3.py`, `python -m orion d3`)
  E028–E029 (hedef = öndeki direnç) FAILED, TP %10'dan kötü (§29). `Sig.tp_px` fiyata bağlı hedef (yeniden boyutlamada korunur).
- D4 / E030 (kullanıcı 23.12.2026, ROADMAP §30): `bot/level_shadow.py` yalnız paper + sabit şemada her taze sinyalde
  `sup_atr` (tanım `orion/features/levels.py`, bot onu tembel içe aktarır) ve E027 tahminini `level_shadow`'a bir kez
  yazar; aylık eşik `level_cuts` (o aydan önceki ≥ 300 sinyalin üst üçte biri, yoksa önceki ay, ilk ay D1 +1,6197),
  yazılan eşik değişmez. İşlem ASLA engellenmez; hata yalnız loglanır. Rapor `python -m orion d4 [--kaydet]` salt
  okunur, tek bakış (≥ 30 TUT kapanan + ≥ 28 gün). Bot ayarı/strateji asla otomatik değişmez.
- E031 (kullanıcı 23.12.2026, ROADMAP §31–32): E027 kuralı botun gerçek ST modunda; `orion/lab/e031.py`,
  `python -m orion e031 [--kaydet] [--dokunulmaz]`. Aşama 1 (doğrulama, görülmüş) geçti; eğitimde etki yoktu (+0,003R).
  2026 kullanıcı onayıyla açıldı (§33): fark −0,062R → **FAILED**; 2026 bu deney için harcandı (yeniden açılamaz).
- **Odak kuralı** (kullanıcı 23.12.2026: "kazanç bulunca o alana odaklan"): `docs/orion/ODAK.md`, `orion/lab/focus.py`,
  `python -m orion odak` (salt okunur öneri). Her araştırma oturumu odak çıktısının ilk önerisiyle başlar. Kanıt
  seviyesi yalnız motor kaydından: 2 = PROMISING, 3 = ileriye dönük gölge; zayıf ipucu (FAILED ama CI > 0) odak
  DEĞİL. Alan başına ≤ 3 takip, alfa 0,05/2^k, üst üste 2 düşüş odağı bitirir; ön kayıt + kullanıcı onayı atlanmaz.
- E032 (kullanıcı 23.12.2026, ROADMAP §34): odak kuralının ilk takibi, E013'ün ileriye dönük gölgesi. `orion/lab/e032.py`,
  `python -m orion e032 [--karar]`. Pencere 24.12.2026–01.07.2027, Binance arşivi (aynı tanım; bot değişmedi). Ara çıktı
  getiri göstermez; karar hazırlık tamamken (en erken Ağu 2027) TEK bakış. Pencere kuralı/eşiği değiştirilmez.
- Piyasa yönü Ar-Ge (kullanıcı 23.12.2026: "yukarıda long, aşağıda short"): `docs/orion/YON_PROMPT.md` (Y0–Y4, her aşama
  onayla), ölçüler `orion/features/market.py` (m1: genişlik, BTC 24s getiri, BTC EMA200 eğimi), `orion/lab/yon.py`,
  `python -m orion yon [--egitim] [--kaydet]`. E004 (BTC ST yönü) zaten FAILED, tekrar edilmez. E033–E035 ön kayıtlı
  (§35); Y1 eğitimde çift yönlü anlar = tek yönlü (−0,147R). Y2 (§36): E033–E035 hepsi FAILED; BTC EMA200'e
  hizalı sinyaller daha KÖTÜ (zayıf ipucu, kural değil). 2026 açılmadı (FX için temiz).
- E036 (kullanıcı 23.12.2026, ROADMAP §37–38): 2026 şema karşılaştırması `orion/lab/e036.py`, `python -m orion e036`;
  2026 açıldı (tek bakış, yeniden açılamaz). Kullanıcı şeması TP %10: −0,205R [−0,270, −0,143], portföy 1.999$ (alt
  sınır), MC %100 alt sınır; botun gerçek ST modu: 3.754$, MC %18 alt sınır, +0,065R (CI sıfırı kapsar, E031'de
  görülmüş). 5 koşul tuttu → TESTING, karar kullanıcının; bot ayarı değişmedi. `d2.collect(need_st=False)`: ST'de
  RED olan sinyaller (~%31) FX tarafında kalır; varsayılan eski davranış (D2/D3/Y2 bu %31'i dışarıda ölçtü).
- Trader verisi + kendini geliştirme görev metni: `docs/orion/TRADER_PROMPT.md` (T1–T5; liderlik tablosu kazıma yok).
- Ar-Ge görev metni: `docs/orion/ARGE_PROMPT.md` (R1–R5, her aşama onayla). R1 portföy simülatörü
  `orion/lab/portfolio.py` (`python -m orion portfoy`): tek pozisyonda `bot/backtest.py` ile birebir eşit
  (testli); motor kuralları değişirse simülatör de güncellenmeli.
- R2 yol etiketleri `orion/lab/paths.py` (`python -m orion yol`, sürüm `l4`): yoldan çıkış = l3 etiketi (kapı,
  testli). `yol --ozet` yalnız eğitim dönemini gösterir; doğrulamayı R3 ön kaydından önce açma.
- R3 çıkış aileleri `orion/lab/exits.py` + `orion/lab/r3.py` (`python -m orion r3`): E017–E021 kayıtlı,
  hepsi FAILED; yeniden çalıştırma kayıtlı deneyde reddedilir (veri bütçesi). Portföy `Sig.legs` çok bacaklı çıkış.
- R4 meta-etiketleme `orion/lab/meta.py` (`python -m orion r4`): E022–E023 FAILED. Trader/OI ölçüleri eğitimde
  %95 boş; modele girmez. FX şeması için 2026 hâlâ açılmadı (temiz).
- Dikkat: sinyal hafızasının `st_*` etiketleri = sabit şemanın sinyallerine Supertrend çıkışı. Botun gerçek
  ST modunda strateji stop > `MAX_SL_PCT` sinyalleri engeller (sinyallerin ~%90'ı); simülatör bunu uygular.
- Durum: Faz 1–3 + A1 + A2 + A3 + T1 + T2 (toplayıcı telefonda saatlik) tamam. A3/T1 hepsi FAILED (§14). Takip E013–E015 (§16): E013 (E010 filtresi + Supertrend çıkışı) PROMISING, 2026 tuttu ama güven aralığı sıfırı kapsıyor; gölge test yalnız insan onayıyla. E014/E015 FAILED. R1 + E016 (§17–18), R2 (§19), R3 (§20–21: E017–E021 hepsi FAILED), R4 (§22–23: E022–E023 FAILED) tamam, R5 (§24: E024 gölge, telefonda veri bekliyor) başladı: sizin şema telefon ayarlarıyla Monte Carlo yollarının %100'ünde 2000$ sınırına iner; botun gerçek ST modu pozitif ama görülmüş veride. Tüm coin E000 sonucu `ROADMAP.md` bölüm 11. Ajan planı `docs/orion/AGENT_PLAN.md` (A2–A6, her aşama onayla).

- **Ekip görev metni** (kullanıcı 23.12.2026: "trader + yazılımcı ekibi olsan ne yapardın"): `docs/EKIP_PROMPT.md`
  (K0–K5, her aşama onayla; beş rol: trader, risk, yürütme, yazılım, denetçi). Temel bulgular: ST getirisinin tamamı
  en iyi %10 işlemden (büyük kazananı kaçırmak ölümcül); ≈ 1.700 işlem olmadan paper kârı kanıtlayamaz, yalnız
  bozulmayı yakalar; 2s mumların %11'inde ≥ 3 eşzamanlı ST sinyali (yığılma). Sıra: K0 sapma bekçisi → K1 kilitlerin
  kaçırdığı kazananlar → K2 yığılma → K3 yürütme/evren → K4 ileriye dönük altyapı → K5 canlı listesi (yalnız istenirse).
- K0 sapma bekçisi tamam (23.12.2026): referans `bot/drift_ref.json` (`python -m orion k0 --yaz`, ORION portföy
  simülatörü, ST modu telefon ayarları, gerçek sıra, kayan N işlemlik pencereler). `bot/drift.py` yalnız
  `RISK_MODE=risk` iken, `meta.risk_mode=risk` kapanan işlemlerde son N işlemi bantla karşılaştırır; `Engine.finalize`
  sonunda try/except ile çağrılır (işlemi asla etkilemez), "alt" durumuna giriş/çıkışta bir kez bildirir
  (`meta` anahtarı `drift:state`). `/sapma` (hızlı komut) ve `python main.py sapma` salt okunur. Ayar/strateji değiştirmez.
  Strateji/simülatör ayarı değişirse referans yeniden üretilmeli.
- K1 tamam (23.12.2026, ROADMAP §39): `python -m orion k1` (sayım, 2021–2025, 2026 kullanılmaz). `Policy.log_skips`
  her sinyalin kaderini `Result.skips`/`taken`'a yazar (sonuç değişmez). Kilitler kazananı kesmiyor; seri kilidi
  koruyor; günlük limit/alt sınır hiç devreye girmedi; atlamaların %36'sı 9 slot sınırından → K2. Karşı-olgusal deney
  açılmadı. Güven aralıklarında gün-küme bootstrap kullan (aynı gün sinyalleri bağımsız değil).
- K2 ölçümü tamam (23.12.2026, ROADMAP §40): `python -m orion k2` (sayım, 2021–2025). Yığılma yaygın (%40 mumda ≥ 5
  aynı yön), eş sonuç beklenenin 2,3 katı, en kötü %5 günün %82'si yığılmalı; ortalama R kalabalıkta bozulmuyor.
  E037–E039 (aynı yön ≤ 5 / net ≤ 5 / mum başına ≤ 3; `orion/lab/k2mc.py`, `python -m orion k2mc`, eşli gün-blok MC,
  ROADMAP §41–42) üçü de FAILED; E037 MC'de kuyruğu kısalttı ama gerçek sırada tutmadı (zayıf ipucu, kural değil).
  Simülatörde `Policy.max_same_side/max_net/max_new_per_bar` (0 = kapalı). Taban ST modu MC'de %14 alt sınıra iniyor.
- K3 (23.12.2026, ROADMAP §43): `python -m orion k3`. 5–20M$ bandı ST modunda ≥ 20M$'a benzer (+0,095R, GA ∋ 0).
  **Kullanıcı hedefi: "9 işlemden 7–8'i başarılı"** (kazanma oranı). Veri: yakın TP / uzak SL ile %78–90 kazanma
  mümkün ama %75 üstü her TP/SL hücresi zararda (iyimser sınırda bile); ST modu %34 kazanıp kârlı. Kazanma oranı ile
  kârlılığı karıştırma; kullanıcıya bu ödünleşimi açıkça göster.
- **Sürekli Ar-Ge döngüsü** (kullanıcı 23.12.2026: "AI ajanı arka planda backtestlerle sürekli kendini geliştirmeli"):
  `docs/orion/SUREKLI_PROMPT.md` (S0–S6, her aşama onayla; K4'ün ayrıntısı). Kanıt yalnız yeni (görülmemiş) aylardan,
  ön kayıt + tek bakış + yıllık alfa 0,05; geçmiş veri yalnız hipotez üretir. Döngü bot ayarını asla değiştirmez,
  öneri insana gider. Yer (telefon / bulut zamanlanmış oturum) ve bütçe kullanıcı kararı (S0).
  Kullanıcı 23.12.2026: "Mevcut halde kalsın" → döngü kurulmadı (yalnız belge); S0 kullanıcı isteyince başlar.
- Tetikten giriş (kullanıcı 24.12.2026: "tetik fiyatından limit emir girmeli, makas çok"): `docs/orion/TETIK_PROMPT.md`
  (G0–G4, her aşama onayla), `python -m orion tetik` (G1 sayım, ROADMAP §44). Tetiğe mum içinde dokunuşların %73'ü sahte
  kırılım; stop-giriş (B) tabanı +412R → +81R'ye düşürür, geri-test limiti (C) +327R ve en iyi %10'un 83/305'ini kaçırır.
  Bot kuralı DEĞİŞMEDİ. Panel "Tetik" = bir sonraki işlemin seviyesi (trend yukarıyken SHORT tetiği), açık pozisyonun
  girişi değil.
  G2 hızlı giriş kuruldu (kullanıcı 24.12.2026: "hızlı girişi paper modda kur"): `FAST_ENTRY=true` (varsayılan false,
  YALNIZ paper; `cfg.is_live` iken kapalı), `FAST_ENTRY_N` (40, 5..200). `Engine._fast_first` son taramada tetiği hazır
  coinleri (`views.armed_symbols` = panel Takip kartı kuralı, fiyata en yakın N) tur başına alır (mumları da önce
  çekilir); bu grup bitince `_open_candidates` sinyallerini hemen açar (grup içinde ADX sırası, slot/kilit aynı), kalan
  sinyaller tur sonunda. Strateji kuralı aynı; değişen: hazır coinlerin sinyali sonradan çıkan daha yüksek ADX'li
  sinyale slot bırakmaz. Yeniden başlatma sonrası ilk turda tarama olmadığı için hızlı geçiş yok. Ölçü:
  `giris-gecikmesi paper --sonra <açılış tarihi>`.
  Kullanıcı 24.12.2026: "Güncelledim, hızlı girişi açtım" (telefon çıktısı sohbette görülmedi; doğrulama: log'da
  "hizli giris:" satırı, `grep FAST_ENTRY .env`).
  Telefon ölçümü 26.12.2026 17:52 (`giris-gecikmesi paper --sonra 2026-12-24`, ekran görüntüsü): 9 işlem (3 kapanmış),
  gecikme ortanca **54 sn** (en uzun 64 sn; önce 11,5 dk), fiyat etkisi toplam −1,50 $ (ort. −%0,04, ≈ −0,008R/işlem;
  önce ≈ −0,037R), 6/9 aleyhte, simüle kayma −2,04 $. Gecikme sorunu büyük ölçüde kapandı; n küçük. Kapanan 3 işlem
  −7,25 $ (yorum için çok az).
- Tetikte 1 dk teyit (kullanıcı 26.12.2026: "2 saatlikte tetiğe gelince hemen 1 dakikalık mumda teyit alıp market
  buy atmalı"): `docs/orion/TETIK1DK_PROMPT.md` (T0–T4), `python -m orion tetik1dk` (ROADMAP §54). Taban +412,4R; 1 dk
  kapanış teyidiyle piyasa girişi +172,5R, GA [−0,030, −0,011]: 1 dk şartı sahte kırılımların yalnız %18'ini eler.
  Kapı geçmedi; bot kuralı DEĞİŞMEDİ. Paper ayarı (T3) yalnız kullanıcı kanıta rağmen açıkça isterse.
- Sahte kırılım tahmini E046 (kullanıcı 26.12.2026: "sahte kırılımları nasıl anlarız, ekibini aktif kullan"):
  `docs/orion/SAHTE_PROMPT.md`, `orion/data/minute.py` (1 dk hacim+taker önbelleği `k1mx`), `orion/features/breakout.py`
  (x1–x9, `plan_sl` = mumdan önce bilinen stop; `e["stop"]` ölçüde KULLANILMAZ), `orion/lab/sahte.py`, `python -m orion sahte`.
  AUC 0,72 ama H − A GA [−0,010, +0,003] → FAILED (ROADMAP §55). Bot değişmedi; gölge tasarımı `SAHTE_ENTEGRASYON.md`.
- Maliyet dökümü + F3 (kullanıcı 26.12.2026: "kazancı artırmak için ne deneyebiliriz" → "ikisini de yap"; ROADMAP §56):
  `python -m orion maliyet` (sayım): maliyet brütün ≈ %29'u, komisyon düşürmek kaldıraç değil (%0,05 → +0,004R).
  `bot/backtest.py` ST dönüş çıkışında kayma yoktu (paper/canlıda var) → simülasyon ≈ 0,006R/işlem iyimserdi; §57'de düzeltildi.
  E047 F3 kesitsel momentum (`orion/lab/f3.py`, `python -m orion f3`): haftalık −0,147%, GA ∋ 0, düşüş %57 → FAILED.
- İki yönlü tetik E048 (kullanıcı 26.12.2026, ME grafiği: "tetiğin altına inerse short, üstüne çıkarsa long; promtu yaz, ekibinle uygula"):
  `docs/orion/KANAL_PROMPT.md`, `orion/lab/kanal.py` (K1 ST iki yönlü EMA200 süzgeçsiz, K2 84 mum kanal stop-giriş),
  `orion/lab/kanal_run.py`, `python -m orion kanal --kaydet` (ROADMAP §58). Eğitim ≥ 20M$: K1 −0,021R, portföy 10.868 $ < ST
  12.043 $; K2 −0,148R GA < 0, portföy 1.969 $ → **FAILED**. Bot değişmedi; tasarım `KANAL_ENTEGRASYON.md` uygulanmadı.
  "Tetiğe geldi ama girmedi" sorusunda: panel tetiği bir sonraki işlemin seviyesi; long EMA200 süzgecinde ya da %6 stopta
  elenir. EMA200 elemesi `blocks`'a YAZILMAZ (yalnız `checks[1]=False`); teşhis için `checks`'e bak (`~/me.py` betiği).
- Kayma düzeltmesi (kullanıcı 26.12.2026: "simülasyondaki kayma hatasını düzelt"; ROADMAP §57): piyasa emriyle kapanan
  her simüle çıkış (ST dönüşü, zaman) artık kaymalı = paper `close_position`: `bot/backtest.py`, `orion/lab/labels.py`
  (**LABEL_VERSION l5**, `etiketle --tam` 283 sn), `paths.replay_st`, `exits.run_exit`; limit TP kaymasız kalır. Yeni bir
  piyasa-emri çıkışı eklersen kayma uygula (`tests/test_supertrend` regresyon testi). ST modu ≥ 20M$: eğitim +0,110 → +0,105R,
  doğrulama +0,156 → +0,149R. Altın kayıtta yalnız `tol_shadow` (E044 simüle) çıkışları değişti. `bot/drift_ref.json`
  YENİDEN ÜRETİLMEDİ: eski referans 2026 aylarını içeriyor, bulut kopyasında 2026 yok/okunmaz (≈ 0,006R/işlem iyimser,
  bandın genişliği yanında küçük); yeniden üretim 2026 verisi olan ortamda kullanıcı onayıyla
  `k0 --yaz --pozisyon 27 --bakiye 10000`. E032/E044/E040 kayıtlarına yöntem notu eklendi. Kullanıcı "Gönder" →
  telefon dalına 8358984 gönderildi (26.12.2026); kullanıcı: "Güncelledim, testler geçti" (çıktı sohbette görülmedi).
- 1 dk dönüş teyidi (kullanıcı 24.12.2026: "1 dk mumda düşüş, ikincide sert dönüşte girse kazanç ne olur"):
  `docs/orion/DAKIKA_PROMPT.md` (M0–M3), `python -m orion dakika [--onbellek data/orion_1m.sqlite3]` (M1 sayım, ROADMAP
  §46; 1 dk mumları Binance günlük arşivinden yalnız sinyal günleri). Çekirdek 25 coin 2021–2025: taban +235,5R; yutan
  dönüş +207,9R, 60 dk yedekli +214,6R, gövde ×2 +184,4R; GA'lar sıfırın altında. Desen %99 oluşuyor (seçici değil),
  fiyat yalnız ~%39'unda daha iyi. Ön kayıt önerilmedi, bot değişmedi. `tetik.events` teyitli olaylara
  entry/entry_ts/stop/exit/exit_ts ekler.
- Giriş gecikmesi telefon ölçümü (23.12.2026, 41 işlem): ortanca 11,5 dk, fiyat etkisi −31,48$ (≈ −0,037R/işlem,
  ST'nin simüle +0,12R'sinin ~üçte biri; anlamlı değil, aykırı değerli). Telefon K0 sürümünde (612 test). Paralel
  ön-çekim sonrası tur süresi ("Son analiz") ve yeni işlemlerin gecikmesi henüz doğrulanmadı.

- Çoklu paper testi (kullanıcı 24.12.2026: "bakiye 10.000 $, 9 yerine 27 işlem, 300 $ 5x"): `docs/orion/COKLU_PROMPT.md`,
  ROADMAP §47. Paper'da `MAX_OPEN_POSITIONS` ≤ 30, canlıda ≤ 10 (`Settings.validate`). `sim-sifirla TUTAR --acik-kalsin`
  açık paper pozisyonlarını korur. K0 referansı (`bot/drift_ref.json`) artık 27 poz + 10.000 $; `drift.ref_mismatch`:
  bot başka pozisyon sayısıyla çalışırsa bekçi sessiz, `/sapma` ve `python main.py sapma` uyarır. Simülasyon: 27 poz
  daha çok işlem (≈ 1,5–1,8×), işlem başı R düşük, düşüş ~1,5–1,8× (tablo COKLU_PROMPT). Günlük 200 $ / seri 6 /
  min 2.000 $ değişmedi (kullanıcının kararı). Telefonda uygulandı (24.12.2026 ekran görüntüsü).

- Giriş önceliği (kullanıcı 24.12.2026: "hızlı giriş grubunu 70 yapalım, en hacimli olanlara öncelik"): ROADMAP §48.
  `ENTRY_PRIORITY=adx|hacim` (varsayılan adx). hacim: hızlı grup seçimi yine tetiğe yakınlık, sırası ve
  `_open_candidates` sırası `Engine._volumes()` (venues 24s toplam hacim). Simülasyonda sıra kuralı fark yaratmadı
  (gürültü; rastgele sıra bile bir hücrede en iyi). Telefonda 24.12.2026 22:44 `FAST_ENTRY_N=70 ENTRY_PRIORITY=hacim` kaydedildi + `sv restart` (pid 32160).

- Usta Ar-Ge (kullanıcı 24.12.2026: "profesyonel trader + yazılım mühendisi olsan ne yaparsın; AI ajanı aktif kendini
  eğitmeli"): `docs/orion/USTA_PROMPT.md` (U0–U6), ROADMAP §49. Filtre arama tükendi → yeni aileler F1 piramit,
  F2 oynaklık hedefli boyut, F3 kesitsel momentum (+F4–F6). Kendini eğitme = aylık şampiyon/meydan okuyucu gölge +
  ızgara içi yeniden kestirim + yalnız görülmemiş ayda karar; ayar asla otomatik değişmez.
  U0 (kullanıcı 24.12.2026): "F1 ve F2 ile başla, döngü ikisinde birden" (telefon gölge + bulut aylık). U1 tamam
  (`python -m orion usta`, ROADMAP §50): kapıyı geçen yeni kural yok; F2a ısı ≤ 9R = 9 pozisyonla birebir (tasarım
  hatası, kayıtlı); F1b (+2R ek bacak) zayıf ipucu, GA alt −0,007. Döngü kurulmadı (aday yok); sıradaki adım kullanıcıda.

- Yapay zekâ yazılım ekibi (kullanıcı 24.12.2026: "20 yazılım işçisi alsan, her birine ayrı görev versen ne yapardın"):
  `docs/AJAN_EKIBI_PROMPT.md` — ortak anayasa + 20 rol kartı (dosya sahipliği), bilet → Denetçi → Baş mühendis
  birleştirme akışı, ilk sprint (8 ajan) S1–S7: `/saglik`, tek komut güncelleme, servis bekçisi, haftalık rapor, F1b
  gölge, hızlı duman testi, panel "bugün ne yapmalıyım".
  **Sprint 1 yapıldı** (kullanıcı 24.12.2026: "Evet başlat, F1b gölge yarışı da ekle"): 5 ajan ayrı worktree'de, baş
  mühendis (bu oturum) squash ile birleştirip çakışmaları çözdü, 790 test. S1 `/saglik` + `/api/health` +
  `python main.py saglik` (`views.health`, `health_from_storage`); S2/S6 `bot/updater.py` (`python main.py guncelle`,
  `update.sh` ince sarmalayıcı, `tests/smoke_list.txt` duman testi ~4,5 sn burada); S3 `bot/watchdog.py` (meta
  `alive_ms` ≤ 60 sn'de bir, `WATCHDOG_MIN` 20, yalnız `BOT_SUPERVISED` altında `os._exit(1)`, açılışta > 15 dk
  kapalıysa bildirim); S4 `weekly_tick` (meta `weekly:last`, UTC Pazartesi, `/haftalik`, `views.weekly_report`;
  seri kilidi sayımı güvenilir kaynak olmadığı için yok); S5 `bot/addon_shadow.py` (tablo `addon_shadow`, E040 ön
  kayıtlı, `Engine.weekly_extra` ile haftalık rapora bağlı; özet hazırlık (100 kapanan + 90 gün) dolana kadar getiri
  GÖSTERMEZ — ajan sürümü gösteriyordu, baş mühendis düzeltti). S7 (panel kartı) yapılmadı. Telefonda 24.12.2026
  23:29 `update.sh` (eski akış): 790 test OK (90 sn), servis yeniden başladı (pid 21013); `/saglik` henüz görülmedi.

- BTC + BTC.D matrisi (kullanıcı 24.12.2026: "BTC dominansına dikkat etmeli … promptu kendin yaz ve uygula, bana sormana
  gerek yok"; matris: R1 BTC↑D↑ BTC sürükler, R2 BTC yatay/↑ D↓ altlara akış, R3 BTC↓ D↑ savunma, R4 BTC↓ D↓ geniş
  satış): `docs/orion/DOMINANS_PROMPT.md`, ROADMAP §51. Gerçek BTC.D geçmişi yok → vekil `orion/features/dominance.py`
  (BTC 24s − hacim ağırlıklı likit alt sepeti; bant BTC ±%1, D ±0,5). E041 (matris) / E042 (R1'de alt long da ele)
  ön kayıtlı, ikisi de **FAILED** (E041 +0,022R, GA ∋ 0). Bot: `bot/dominance.py` her tur vekili mum önbelleğinden +
  gerçek BTC.D'yi CoinGecko `/global`'den (yalnız `run()` içinde, testler ağa çıkmaz) ölçer, `kv dom:state`/`dom:hist`
  + `signals` (`BTC.D`/`dom`) yazar; `/dominans`, `python main.py dominans`. `DOM_FILTER=kapali|matris|alt`
  (varsayılan kapalı, yalnız paper; açıkken hızlı giriş tur sonunu bekler). Canlı vekil = araştırma tanımı (eşitlik
  testi). Filtreyi açmak kullanıcının komutu. Telefonda 25.12.2026 07:09: `guncelle` (yeni akış) 3a584ee'yi çekti
  (duman 7 sn, tam 790 test 82 sn, GUNCELLEME TAMAM, pid 23555) — 9d91b61 henüz gelmemişti; ardından `ayar
  DOM_FILTER=matris` "bilinmeyen ayar" (doğru: o kodda yoktu; ama 9d91b61'de de `_known_keys` eksikti → düzeltildi,
  `.env.example`'daki her anahtarı kontrol eden genel test eklendi). 25.12.2026 07:19: `guncelle` 1d2d37a (810 test
  OK, 77 sn, pid 30717), `ayar DOM_FILTER=matris` kaydedildi + `sv restart` (pid 31311) → filtre telefonda açıktı (aynı gün kullanıcı kapattı, bkz. M1).
  `check`: Telegram + binance/bybit/okx hepsi OK. Kullanıcı gece 12 saat işlem yokken hacim sıralamasını iptal etmek
  istedi; arşivde ST modunda 12 saatlik pencerelerin %63'ü sinyalsiz (≥ 5M$), sıralama sinyal engellemez — kullanıcıya
  `ayar ENTRY_PRIORITY=adx` komutu verildi; kullanıcı 25.12.2026: "Hacim sıralamasını iptal etmeyelim" →
  `ENTRY_PRIORITY=hacim` kalıyor. `check` ilk satırı ALL evreninde yedek
  10 coinlik listeyi gösteriyordu → `universe_text` ile düzeltildi.

- Esneme payı (kullanıcı 25.12.2026: "tetiğe yakın %1'lik esneme payı olmalı, 0.10 cent ile işleme giremeyebiliyor";
  önce "bot tetiğe yakın coinlere bakmıyor, sürekli taramalı" — mum içi giriş G1'de zararlı, açıklandı):
  `docs/orion/ESNEME_PROMPT.md`, ROADMAP §52, `python -m orion esneme`. E043 (%1, giriş+çıkış aynı gösterge) ön kayıtlı,
  **FAILED**: doğrulama +125R → −1.356R. Farkın çoğu donmuş/çöken coinlerden; çekirdek 25 coinde %0,1/%0,3 hafif artı
  (GA ∋ 0), %1 eksi. Kod: `indicators.supertrend(tol)`, `Settings.st_tol_pct` (yalnız araştırma, `.env`'den
  ayarlanamaz, canlıda 0), plan tetiği payla kayar. Bot davranışı değişmedi.
  Kullanıcı 25.12.2026: "Gölge testini kur" → **E044** (ROADMAP §53): pay 0,1 × ATR (`Settings.st_tol_atr`, yalnız
  gölge), `bot/tol_shadow.py` her tur sonu mum önbelleğinden iki sistem (taban/esneme) backtest, tablo `tol_shadow`,
  başlangıç `kv tol_shadow:start`. `python main.py golge-esneme` + haftalık rapor yalnız sayı. Karar ≥ 180 gün + ≥ 300
  esneme işlemi: `python -m orion e044 --karar --bot-db …` (tek bakış). Gerçek işlemlere dokunmaz.
  Telefonda 25.12.2026 12:47: `guncelle` 1d2d37a → 2d56284 (duman 143 test 7,7 sn, tam 826 test OK 83 sn, pid 14477),
  `golge-esneme`: taban 0 / esneme 0, hazırlık 0/180 gün, 0/300 → gölge başladı. Tur süresine etkisi henüz görülmedi.
  25.12.2026 13:14 (son 36 saat): 294 coin tarandı, 3 sinyal, 3 açıldı, `skipped_dominance` yok; `panel:close_all` 1 ve
  `paper_reset` 2 kullanıcının kendisi ("kapatmayı ben yaptım"). `dominans`: R1 (BTC +%4,4, alt sepeti +%0,8, BTC.D
  54,6). Kullanıcı: "sıfırlamadan bırakıyorum" → paper birikimi bundan sonra kesintisiz (sapma bekçisi için önemli).

- **Yönetici promptu** (kullanıcı 25.12.2026: "kodları tek tek incele, işçileri işe almış gibi davran, en mükemmel promptu yaz"):
  `docs/YONETICI_PROMPT.md` (7 uzman, denetim bulguları B1–B5 / U1–U12 / M1–M5, ekran tasarımları, Faz 0–6). Fazların tamamı bitti.
  **Faz 0 bitti** (kullanıcı 25.12.2026: "Evet başlat faz 0"; `tests/test_faz0.py`, sahte borsa; testnette denenmedi):
  B1/B2 `LiveBroker._flatten`: kapat → pozisyonun kapandığını oku → ancak o zaman SL/TP emirlerini sil; hata metni
  dönerse "kapandı" denmez, stop durur. Kapatılamayan giriş `UnprotectedPosition` ile kaydedilir (`meta.must_close`),
  izleme her turda yeniden dener, uyarı en sık 10 dk'da bir. B3 paper `meta.sl_moves`: taşınan stop yalnız sonraki 1 dk
  mumlara. B4 onay penceresi geçmiş kaydı tutar (`state.modalPop`), geri tuşu = Vazgeç; kabuk `shell-v21`. B5
  `Storage.prune_signals` (heartbeat ile günde bir): yalnız sinyalsiz `analyzed` satırları 90 gün; diğerleri kalıcı.
  **Faz 1 bitti** (kullanıcı 25.12.2026: "Faz 1'e başla"; `tests/test_faz1.py`, kabuk `shell-v22`, telefonda güncellendi, testler geçti: kullanıcı 25.12.2026):
  `style.css` tek katman: renk/yazı/boşluk yalnız `:root`'ta, aynı seçici iki kez yazılmaz, JS'te renk yok (`cssVar`,
  `chartTheme`). Simge `icon("ad")` + index.html `<symbol id="i-ad">`; panelde emoji yok (Telegram metni `noEmoji`).
  Ekrandaki saat Türkiye (`fmt.ts_str` = `TRF.ts`), UTC yalnız `utc_str`/`TRF.utc`; hesap ve gün sınırı UTC kalır.
  Büyük tutar `fmt.big` = `TRF.big` (bin/milyon/milyar yazılı). Yeni `log_signal` kodu → `fmt.ACTION_TEXT`, yeni çıkış nedeni →
  `fmt.EXIT_TEXT` (yoksa test düşer). Uzun açıklama `<p class="hint help">` → başlıkta "?" penceresi. Geçmiş yığını: Ana
  Sayfa → bir sekme → coin → pencere (`switchTab` geçmişi yönetir, `showTab` yalnız çizer; kayıtlarda `nav: 1`).
  **Faz 2 bitti** (kullanıcı 25.12.2026: "Faz 2'ye başla"; `tests/test_faz2.py`, kabuk `shell-v23`, telefonda güncellendi, testler geçti: kullanıcı 25.12.2026):
  Ana Sayfa = bakiye → `views.todo` (sabit öncelikli tek iş kartı) → stopa en yakın 3 işlem (`stop_dist_pct`) →
  `views.why_no_trade` hunisi (panel `/api/why` = Telegram `/neden`) → 3 aday → piyasa satırı. `/api/home` = sağlık +
  yapılacak + dominans; ikisi de ağ isteği atmaz. Elenen HER sinyal `signals`'a yazılır (`skipped_unreconciled/blocked/guard`,
  `open_failed`; karar değişmedi): yeni bir eleme yeri eklersen `log_signal` yaz ve kodu `views._OUTCOMES` + `fmt.ACTION_TEXT`'e
  ekle. Eski sürümün kayıtsız elemeleri "nedeni kaydedilmemiş" görünür. Takip listesinin tamamı Tarayıcı'da, trend/hareketliler
  Piyasalar'da, logo + "Yakında" kartı Ayarlar → Hakkında'da. Üst şeritteki nokta sağlık penceresini açar.
  **Faz 3 bitti** (kullanıcı 25.12.2026: "Faz 3'e başla"; `tests/test_faz3.py`, kabuk `shell-v24`, telefonda yüklendi: ekran görüntüsü 25.12.2026 15:02):
  Portföy sekmesinin adı İşlemler (adres `#portfolio` aynı), dört bölme (`showSec`: open/history/perf/demo; yalnız açık olan
  yüklenir). Satır/ayrıntı sayıları `views.position_rows` (`r_net`, `stop_net`, `liq_dist_pct`), toplam `views.open_summary`;
  R = tutar / `risk_usdt` (`views.r_mult`). Ayrıntı sayfası `#trade` = `/api/trade?id=`, coin sayfası gibi `DETAIL` kümesinde
  (işlem → coin üst üste durabilir). Stop taşıması `meta.stops` = [zaman, eski, yeni] (yalnız kayıt; `meta.sl_moves` paper
  kontrolünün kendi verisi, silinir); eskiden taşınmışsa `stops_missing`, saat uydurulmaz. Geçmiş `/api/trades`
  (`views.closed_page`, 50'lik sayfa); gün = botun günü (UTC). "kapandı" yalnız kayıttan yazılır, istek sürerken
  "Kapatılıyor…". Canlı değer yazarken `POS_LIVE` listesine ekle (alan başına tek arama; 27 pozisyon için).
  Telefon 25.12.2026 (7 gün hunisi): 136 sinyal, 50 açıldı, 49 geniş stop, 84 mumun 41'i taranmamış (son 24 saat henüz
  bilinmiyor). "24 saat düğmesi bir şey çıkarmıyor" → güncellemeden sonra "çalışıyor" (kullanıcı 25.12.2026); beklerken "Yükleniyor…", eksik mum yoksa
  "eksik tarama yok" yazılır (`shell-v25`).
  **Faz 4 bitti** (kullanıcı 25.12.2026: "Faz 4'e başla"; `tests/test_faz4.py`, telefonda henüz görülmedi). Motor 5 dosya: `engine.py`
  (kurulum, durum, `run`) + `engine_cycle` / `engine_trades` / `engine_commands` / `engine_upkeep` mixin'leri; aynı `Engine`
  nesnesi, durum yalnız `Engine.__init__`'te. Testte saat/log yamalarken metodun durduğu modülü yamala (`bot.engine_upkeep.now_ms`).
  **Altın kayıt** `tests/test_golden.py` + `tests/golden/engine.json` (9 senaryo: paper, onaylı, canlı ×3 sahte borsa, ana döngü;
  bölünmeden önceki motorla üretildi): düşerse davranış değişmiştir; bilerek değiştiyse `python -m tests.test_golden --yaz` + nedeni
  commit mesajına. M2: `monitor_tick` ana döngüde ve turun içinde (coin aralarında, mum beklerken; canlıda açılışlar arasında);
  hatası turu düşürmez. Turda kapanan coine aynı mumda giriş yok (`skipped_just_closed`). Paper `close_position` önce son 1 dk
  mumlarında stop/hedef çalışmış mı bakar; çalıştıysa sonuç odur (`_why`). CI: `.github/workflows/testler.yml` (repo kökünde).
  Ölçüm: ST modu 2021–2025 likit 2.871 işlem +0,107R, funding −0,006R/işlem; kanıt için ≈ 1.700 işlem (2025 hızıyla ~3 yıl).
  E044'ün gücü zayıf (6 ayda ancak ≈ 3,5R/ay fark görülür, taban ≈ 5R/ay). M1 kararı: kullanıcı 25.12.2026 "Dominans
  filtresi kapandı" → `DOM_FILTER=kapali` (telefon çıktısı sohbette görülmedi), hızlı giriş artık grup bitince açar. M3 kararı: kullanıcı 25.12.2026 "Sınır koyma" → açık risk tavanı YOK (27 × 21 $ ≈ 567 $ bilinerek kabul edildi); yeniden önerme.
  **Faz 5 bitti** (kullanıcı 25.12.2026: "Faz 5'e başla"; `tests/test_faz5.py`, kabuk `shell-v26`, telefonda güncellendi, testler geçti: kullanıcı 25.12.2026):
  menü Ana Sayfa · İşlemler · Piyasa · Araştırma · Ayarlar (adresler `#portfolio/#markets/#scanner` aynı). Piyasa tek liste
  (`MK_SRC`, 30'ar satır `cut`/`moreBtn`), katlı kartlar `details.card.sec`: verisi yalnız açıkken istenir (`isOpen`). Yenileme
  hatasında `failed(ids, e)` + `loaded(ids)`: eldeki veri silinmez. Coin sayfası: `blankCoin` (eski coinin mumu yeni adın altında
  durmaz), göstergeler `INDS` (telefonda saklanır), açık işlem çizgileri `candles.open`. Gölge testler `views.shadow_tests`: yalnız
  gün/işlem sayısı, getiri ASLA. Ayarlar `views.active_settings` (salt okunur; yeni ayar çakışması `conflicts`'a). Acil durdurma HTML'de
  sabit. Kısayollar `LINKS` (#why, #health; işlem yaptırmaz). `sw.js` VERSION değişince `app.js` `APP_SHELL` de değişir (testli).
  **Faz 6 bitti** (kullanıcı 25.12.2026: "Faz 6'ya başla"; `tests/test_faz6.py`, kabuk `shell-v27`, telefonda güncellendi, testler geçti, `yedek prova` çalıştı: kullanıcı 25.12.2026):
  Kullanıcıya görünen metin (Telegram, Termux'ta `main.py`, panel) Türkçe harfle; komut adları, kodlar, DB ve `.env` değerleri, log
  satırları, `termux/*.sh` ve `orion/` çıktıları ASCII kalır. Sunucu metni panelde anahtar olabilir (`SC_NAMES`, `EX_NAMES`; testli).
  Tıklanan `div` → `el()` kendisi düğme yapar (`asButton`, Enter/boşluk); pencerede arka plan `inert`, odak pencereye gider, onay
  düğmesine DEĞİL. Grafik ekseni `priceStep` (coinin fiyatına göre basamak). `python main.py yedek prova [DOSYA]` = `backup.rehearse`:
  geçici klasörde açar, bütünlük + satır sayısı, data/ ve .env'ye dokunmaz. Altın kayıt yalnız metin harfleri için yeniden üretildi.
  Hız ölçümü (bulut, işlemci 6× yavaş, 27 poz/300 coin): açılış ~0,4 sn, sekme geçişi < 40 ms, coin sayfasında en uzun iş 323 ms;
  5.000 kapanmış işlemle `/api/home` ~80 ms. Darboğaz bulunmadı, hız için kod değişmedi; telefonda ölçülmedi.
  **Belirsiz canlı giriş** (kullanıcı 25.12.2026: "canlı emir kodundaki açığı düzelt"; `tests/test_late_entry.py`, sahte borsa;
  testnette denenmedi): emir gönderilmeden ÖNCE `kv live:entries`'e yazılır (cid → sinyal bilgisi), işlem kaydedilince silinir. Pozisyon
  ~8 sn'de görünmezse, yanıt belirsizse (`LiveBroker._rejected` = yalnız açık ret) ya da bot o anda kapanırsa `resolve_entries`
  her izlemede ve açılışta bakar: çıkarsa stop + kayıt, `ENTRY_SETTLE_SEC` (120) sonra borsa "yok" derse silinir; okuma hatası
  "yok" sayılmaz. İkinci giriş emri ASLA gönderilmez; bekleyen emir yer ve coin tutar. Kullanıcının kendi pozisyonuna dokunulmaz.
  **Boş pozisyon listesi** (kullanıcı 25.12.2026: "ikinci açığı da düzelt"; `tests/test_empty_position.py`, sahte borsa; testnette
  denenmedi): boş liste "kapandı" DEĞİLDİR. Kapanış = üç okumada da yok + `LiveBroker._closing` kesin (girişten sonraki kapatma
  dolumları pozisyonun tamamını karşılıyor ve borsada görüneni açıklıyor); SL/TP yalnız o zaman silinir. Kapanışa yeni bir yol
  eklersen aynı kanıta dayandır. Kanıt yoksa işlem açık kalır (`meta.missing_ts`), 120 sn sonra ve en sık 10 dk'da bir uyarı.
  `/kapat` liste boşken de reduceOnly emri gönderir; kayıt hiç yoksa 120 sn sonra tahmini fiyatla kapatır (`meta.exit_estimated`)
  ama stopu borsada BIRAKIR. `meta.pos_ts` = girişin borsa saatiyle anı (önceki işlemin dolumu kanıt sayılmasın). Dolmuş ama
  görünmeyen giriş, kapanış kaydı görülmeden unutulmaz (toplam 1 gün bakıldıktan sonra vazgeçilir; telefon kapalıyken geçen süre
  sayılmaz, `_give_up`). Altın kayıt yalnız canlı senaryolarda değişti (sahte borsanın dolum saati sabitti; `pos_ts` alanı
  eklendi). Bilinmiyor: OKX dolum geçmişi ne kadar gecikir.
  **Geciken çıkış + kullanıcının kendi işlemi** (kullanıcı 25.12.2026: "bu iki açığı da düzelt"; `tests/test_exit_retry.py`,
  `tests/test_own_position.py`, sahte borsa; testnette denenmedi). `manage_due` her izlemenin sonunda, turda yönetilemeyen
  Supertrend işlemlerini (emir/mum hatası, geç mum, yarım kalan ya da kasa kilitliyken atlanan tur, tarama listesinden düşen
  coin) aynı mum ve kuralla yeniden dener; önce tur bakar (`_tour_bar`, `_tour_left`), hatada izleme başına tek deneme.
  Simülasyonu da etkiler; gölge deneylerin kuralı değişmedi (E040, düşen coinlerde artık taze mum görür).
  Canlıda pozisyonun kimin olduğuna yalnız `LiveBroker._whose` karar verir: dolumlar (`_replay`/`_covered`) hem işlemin
  bittiğini hem borsada görüneni (`_fits`) açıklamalı. Açıklamıyorsa emir yok + uyarı; 10 dk sürerse değişmiş pozisyonda kayda
  uyulur, değişmemiş pozisyon botun sayılır. "Aynı görünüyor" yetmez: emirden önce (`ask`), botun emri listede yoksa (`_gone`),
  pozisyon arada görünmediyse / 5 dk bakılamadıysa / kapatma emrinin sonucu belirsizse (`_known`) dolumlar yeniden sorulur;
  okunamıyorsa emir gönderilmez (tek istisna: hiç değişmemiş, hiç kaybolmamış pozisyonun silinmiş stopu yeniden konur). `/kapat`
  görünen pozisyonu kapatır. Emir gönderen ya da kapanış kabul eden yeni yol eklersen önce `_whose`.
  İşlem bitince yalnız botun emirleri silinir (`_ours`: numara `mb` + 16 hane; Binance clientAlgoId, Bybit orderLinkId, OKX
  algoClOrdId; yanıtı kaybolan `meta.lost_ids`, silinemeyen `kv live:leftover`). Başka koruma emirleri yalnız yeni girişten önce,
  coin boşken (`_clear_coin`; o sırada pozisyon görünürse giriş yapılmaz). Dolu gelen dolum sayfası bölünüp yeniden sorulur
  (`_my_trades`); OKX çift yönlü hesap (`hedged`) yeniden başlatmada borsadan okunur. Altın kayıt yalnız canlı senaryolarda
  değişti (SL/TP'de botun numarası; yanıtı kaybolan stop denemesi artık siliniyor).

## 2c. Mobil panel Ar-Ge

- Görev metni `docs/PANEL_ARGE_PROMPT.md` (v2: P0–P6, her aşama onayla; P1 = Telegram /kapat düzeltmesi): panel = Telegram, tek hesap,
  tek DB kaynağı; bir kez giriş. Güvenlik katmanları (127.0.0.1, çerez, CSRF, Origin, nonce) gevşetilmez.
- P1 tamam: `/kapat` menüsü (pozisyon başına tuş + tümü), `Engine.close_many` / `close_trade` / `_close_one` tek yol
  (Telegram, panel, acil durdurma). `/kapat` ve `close:` tuşları `QUICK_COMMANDS` gibi tur sırasında hemen işlenir.
  Canlıda kapatma sonrası pozisyon borsada hâlâ açıksa `ExecutionError` (işlem açık kalır).
- Panelden kapatma (kullanıcı 23.12.2026: "Kapat dediğimde anında market sell yapmalı"): `Engine.URGENT_PANEL_ACTIONS`
  (close, close_all, emergency, pause, auto_off, reject) tur sırasında her coin arasında `process_urgent_commands` ile
  hemen işlenir; işlem açan/kasa komutları `_held_commands`'da sırayla tur sonunu bekler. Canlıda kapatma zaten
  reduceOnly piyasa emri; gecikme yalnız kuyruktaydı. Yeni panel komutu eklerken aciliyetini bu kümede belirle.
- Alım gecikmesi (kullanıcı 23.12.2026: "zararın çoğu bundan mı"): sinyaller turun SONUNDA ADX sırasıyla açılır;
  bunu değiştirmek strateji kararıdır (kullanıcının). Ölçüm: `python main.py giris-gecikmesi [paper|live]`
  (`bot/entry_delay.py`, salt okunur; `meta.signal_close` → giriş). Telefonda 36 işlem: ortanca 11,5 dk, fiyat
  etkisi −24,43 $ (işlem başı ≈ −0,68 $), net K/Z −14,17 $.
  `--sonra TARIH [SAAT]` (kullanıcı 23.12.2026: "yeni işlemleri ayrı göreyim"): tarih UTC (botun her yerdeki saati),
  açılış zamanına göre süzer, sınırı Türkiye saatiyle de yazar. Biçimler `entry_delay.SINCE_FORMATS`.
- Paralel tarama (kullanıcı onayı 23.12.2026): `MarketData.prefetch` turun mumlarını 4 kanalla (`PREFETCH_WORKERS`,
  kanal başına ayrı ccxt istemcisi, piyasa listesi kopyalanır) sırayla önceden çeker; `run_cycle` her coinde
  `_wait_prefetch` ile bekler (beklerken `poll_quick` + `process_urgent_commands`). Karar, sıra, DB yazımı ana iş
  parçacığında aynen; ADX seçimi ve tur sonunda açma değişmedi. Artımlı istek küçük limitle (Binance ağırlığı 1).
  Hedef: tur ~11 dk → ~2–3 dk (telefonda Ayarlar → Sistem "Son analiz (N sn)" ile doğrulanacak).
  Telefonda 23.12.2026 16:00 UTC turu 442 sn (yeniden başlatma sonrası ilk tur: mum önbelleği bellekte, soğuk).
  Analiz CPU'su coin başına ~2 ms (önemsiz); kalan süre ağ. `poll_quick` her coinde Telegram'a soruyordu (seri,
  hatada 3 sn bekleme) → `Engine.QUICK_POLL_SEC` (1,5 sn) kısıtlaması. Gerçek ölçü yeniden başlatmadan sonraki 2. tur.
- Ana sayfa "🎯 Takip: giriş seviyeleri" (kullanıcı 23.12.2026: "takibe aldığı coinlerin giriş seviyelerini canlı
  görmek istiyorum"): `DashboardAPI.watch` (`/api/watch`, salt okunur, istek atmaz) botun son taramasındaki
  `plan.trigger` (bir sonraki ST tetiği) içinden yalnız tetiği kalanları (EMA200 tamam, tahmini stop ≤ `MAX_SL_PCT`;
  stop formülü strateji ile aynı) fiyata en yakın `WATCH_N` (8) verir. İstemci bu coinleri SSE izleme listesine ekler,
  çizgi yalnız ekran açıkken gelen gerçek fiyatlar (`WATCH_PTS`, geçmiş uydurulmaz), kesikli çizgi tetik; 60 sn'de bir
  yenilenir. Tetik mum içinde kayabilir (yaklaşık) — kartta yazıyor.
- Hyperliquid (kullanıcı 23.12.2026: "Hyperliquid'in bütün verilerini incele, en çok yarayacakları ekle"; "kendin seç"):
  `dashboard/hyperliquid.py` (salt okunur, anahtar yok) + `/api/hyperliquid` (overview gibi `_block_bg`, yalnız
  Piyasalar sekmesi açıkken): `metaAndAssetCtxs` (funding SAATLİK → ×8, OI = adet × mark), `predictedFundings`
  (Bin/HL/Bybit, aralığa göre 8s'e normalize), `clearinghouseState` (izlenen cüzdanlar). Balina listesi yalnız Termux
  `python main.py balina-sec [N≤20]` ile (sıra listesi ~40 MB, `iter_leaderboard` akış halinde, ~15 MB bellek),
  `data/hl_whales.json`; seçim aylık K/Z'ye göre (hesap değerine göre en büyük 12 hesabın hiçbirinde vadeli pozisyon
  yoktu). Ana sayfa 🐋 düğmesi artık gerçek. Bot kararına/riskine GİRMEZ; sinyal olarak kullanmak ön kayıtlı deney ister.
  Hyperliquid'de işlem (cüzdan anahtarı) önerilmedi/yapılmadı. Bulut ortamına api/stats-data.hyperliquid.xyz eklendi.
  Balina kartı sadeleştirme (kullanıcı 24.12.2026: "cüzdan karmaşık görünüyor, Ar-Ge yap"): önce tek cümle özet +
  "Ağırlık: LONG/SHORT" + genel long/short çubuğu (`whale_summary` `long_usd/short_usd/long_share`), sonra ilk 5 coin
  (yüzde etiketli çubuk, hesap sayıları), kalan coinler ve hesaplar `<details class="fold">` içinde katlı. Hesaplar
  "Hesap #N" (N = 30 gün K/Z sırası, `rank`), pozisyonsuzlar yalnız sayılır. Tutarlar `usdShort` (bin/milyon/milyar
  yazılı; uygulamadaki "B $" = bin milyar sanılıyordu — diğer kartlarda `fmtVol` değişmedi).
- Anlık K/Z (kullanıcı 24.12.2026: "anlık kar zarar farklı fiyat farklı görünüyor"): `views.position_rows` artık
  `upnl` (brüt, giriş fiyatına göre) yanında `upnl_net` (`views.close_now` = paper kapanış formülü: çıkışa kayma + iki
  bacak komisyon) ve `roi_pct`/`roi_net_pct` (marjin = nominal / kaldıraç) verir; Telegram `/pozisyon`, panel ilk yükleme
  ve SSE aynı fonksiyon. Not: paper girişi zaten +%0,05 kaymalı (`PaperBroker.open_position`), giriş tetik değil tur
  sonundaki son fiyat.
- P2 tamam (kullanıcı seçimi: kendi PIN'i): `dashboard/pin.py` + `POST /login`; PIN yalnız Termux'tan
  (`python main.py panel-pin [sil]`), `data/panel_pin.json` tuzlu scrypt. Panelden/Telegram'dan PIN değiştirme yok.
  Bildirimler panel iş parçacığından `Engine.panel_notices` kuyruğuyla ana döngüde gönderilir.
- Görünüm (kullanıcı isteği 22.12.2026): ana sayfa üst görseli `dashboard/static/img/orion-hero.jpg`, uygulama içi
  arka plan `img/orion-bg.jpg` (kullanıcının kendi tasarımı). Tasarımdaki örnek rakamlar/"AI Insight Live"/Whale
  Tracker gösterilmez: yalnız gerçek veri, olmayan özellik "Yakında" (`tests/test_stability.TestOrionTheme`).
- P3 tamam: `docs/PANEL_PARITY.md` (Telegram × panel × DB, farklar F1–F8).
- P4 tamam: gösterilen sayılar `bot/views.py` (stats, loss_streak, day_pnl, position_rows, scheme_text) ile tek yerde
  hesaplanır; risk motoru da aynı fonksiyonu kullanır. **Sayı biçimi Türkçe** (kullanıcı kararı): `bot/fmt.py` ile
  `dashboard/static/fmt.js` birebir aynı kural; birini değiştirirsen ötekini de değiştir (`tests/test_parity.py`).
  Panelde `toFixed`/`toLocaleString` ile gösterim yapma; `TRF.*` kullan (SVG koordinatı ve sunucuya giden değer hariç).
- P5 tamam (kullanıcı P6'ya geçti): her kontrol ≥ 44 px (`--tap`, `tests/test_panel_ui.py`); kart başlığındaki zaman `TRF.age`
  ("12 sn önce", 5 sn'de bir yenilenir, 2 dk'dan eski sarı). Portföy sırası: açık pozisyonlar, portföy, risk,
  performans, geçmiş, en sonda demo hesap. Yeni kontrol eklerken 44 px kuralına uy.
- Ana ekran simgesi ve adı (kullanıcı isteği 22.12.2026): `icons/*.png` kullanıcının ORION görselinin logosundan
  (yörünge + mumlar + PROJECT ORION), manifest adı ve kısa adı "ORION" (kullanıcı: "Terminal" değil), sayfa ve kilit ekranı başlığı ORION. Simge değişirse sw sürümü artar.
- P6 tamam: Ayarlar → "🩺 Telegram ile aynı mı?" (`DashboardAPI.diag`, `Storage.reader` ile Telegram'ın sorgu yolu ×
  panel API; yeni gösterilen sayı eklenirse buraya da ekle). Panel JS hataları `POST /api/clientlog`
  (`server.scrub` ile ayıklanır, bellekte son 30 + bot logu). Panel Ar-Ge v2 (P1–P6) bitti; P0 kullanıcı atladı.

## 2d. Panel hız Ar-Ge (`docs/PANEL_HIZ_PROMPT.md`)

- H0 + H1 tamam (22.12.2026, kullanıcı: "ultra hızlı, anlık"): `dashboard/live.py` LiveFeed yalnız `/api/stream`
  abonesi varken (ekran açık) kendi ccxt istemcileriyle ham fiyat uçlarını okur (Binance ticker/price 2 sn, 24 saat
  % 30 sn; Bybit/OKX yalnız gerekiyorsa 4 sn). İstemci EventSource; arka planda akış kapanır. Pozisyon K/Z akışta da
  `views.position_rows` formülü. Fiyat yoksa None (uydurulmaz). `prices()` akış tazeyse ccxt'ye gitmez.
- Bütçe kuralı: panel Binance'e ≤ ~150 ağırlık/dk (IP botla ortak); yeni yoklama eklerken `test_live` bütçe testini güncelle.
- H2 tamam (23.12.2026, kullanıcı: "H2'ye geç"): `dashboard/ws.py` saf stdlib WebSocket istemcisi; ana borsa Binance
  iken `!miniTicker@arr` yayını (adres listesi `live.BINANCE_WS_URLS`, ilki olmazsa ikincisi). Yayın canlıyken
  (son mesaj ≤ 5 sn) REST fiyat ucu çağrılmaz, 60 sn'de bir 24 saat ucuyla tam liste; koparsa REST yedeği, artan
  bekleme. SSE yayın canlıyken 1 sn, değilse 2 sn. Testlerde `LiveFeed(..., ws_urls=())` ver (ağa çıkmasın).
  Telefonda doğrulandı (23.12.2026: WebSocket canlı, 776 coin).
  Sessizlik bekçisi (23.12.2026, telefonda "bağlandı · 0 mesaj" görüldü, REST 2 sn yedeğine düşmüştü): bağlantı
  `WS_SILENT` (15 sn) veri getirmezse koparılır; hiç veri gelmediyse sıradaki adres denenir.
- İlk açılış (23.12.2026, telefonda portföy 2,75 sn, özet 9,8 sn ölçüldü): `prices()` akış kapalıysa `feed.lease(30)` +
  `wait_fresh` (≤ `FEED_WAIT` 3 sn, sonra eski ccxt yolu). `overview()` blokları `_block_bg` ile paralel ve tek uçuş;
  eski veri hemen döner (yaşı/BAYAT rozeti), hiç verisi olmayan blok `OVERVIEW_WAIT` (1,5 sn) sonra `loading` döner,
  istemci 2 sn sonra en çok 5 kez yeniden ister. Hareketliler akış tazeyse akıştan (borsaya istek yok).
- `perps()` (Piyasalar, telefonda 7 sn ölçüldü): `feed.lease(60, data_exchanges)` ile üç borsa da okunur,
  `feed.tickers(v)` ccxt biçiminde `venues.build`'e girer; biri ≤ 3 sn'de tazelenmezse eski ccxt yolu.

## 3. Değişmez kurallar

- **Canlı modda demo hesap kapalı** (`cfg.is_live` → demo uçları devre dışı).
- **API anahtarları yalnız şifreli kasada**:
  - `data/credentials.enc`, scrypt + AES-256-GCM.
  - Parola diske, loga ve Telegram'a yazılmaz.
  - Anahtar, parola veya token sohbete/Telegram'a yazılmaz, koda gömülmez, commit'lenmez.
- **Çekim (withdraw) izni yok**: kilit açılırken izin sorgulanır; çekim izni olan anahtar reddedilir.
- **Panel yalnız `127.0.0.1`**:
  - Erişim anahtarı → HttpOnly çerez.
  - POST istekleri Origin + CSRF + nonce + hız sınırı ile korunur.
  - Dış ağa açma.
- **Yapay zekâ önerisi asla doğrudan işlem açamaz**:
  - Deterministik doğrulama + bağımsız risk motorundan geçer.
  - Elle onay ve acil durdurma her zaman çalışır.
- **Sahte veri ve sahte buton yok**:
  - Veri yoksa boş bırakılır, uydurulmaz.
  - Simülasyon / gerçek / tahmin etiketlenir; eski veri canlı gibi gösterilmez.
  - Çalışmayan kontrol "Yakında" diye işaretlenir.
- Paper ve risk kontrolleri doğrulanmadan canlıya geçilmez. Garanti kâr vaadi yok.
- Başka markaların logosu veya marka kimliği kopyalanmaz.

## 3b. Günlük şifreli yedek (kullanıcı 24.12.2026: "telefon çökerse verilerime nasıl ulaşacağım"; "otomatik günlük yedeği ekle")

- `bot/backup.py`: `data/` (SQLite tutarlı anlık kopya, loglar/-wal hariç) + `.env` → zip → açık anahtarlı şifreleme
  (scrypt → X25519, HKDF, AES-256-GCM parçalı). Diskte yalnız açık anahtar: bot yedeği ALIR ama AÇAMAZ.
- Komutlar: `python main.py yedek kur | durum | prova`, `yedek` (şimdi), `yedek-ac DOSYA` (eski data/.env yeniden adlandırılır).
- `Engine.backup_tick` (ana döngü) UTC günde bir kez, yalnız `backup_key.json` varsa, ayrı iş parçacığında; sonuç
  sessiz Telegram bildirimi; hata işlemi etkilemez, ertesi gün yeniden denenir. Klasör `~/storage/downloads/ORION-yedek`
  (`termux-setup-storage` gerekir), yoksa `proje/yedek/` (gitignore). Son 7 tutulur. Drive'a yüklemek kullanıcıda.
- Kullanıcı 24.12.2026 elle `tar` yedeğini denedi; komutlar `termux-setup-storage` sorusuyla karıştı, `sv down`
  çalıştı — `sv up` ve tar'ın çalıştığı doğrulanmadı (kullanıcıya kontrol söylendi).
- `yedek kur` telefonda kuruldu: 24.12.2026 `update.sh` testinde `data/backup_key.json` var olduğu için
  `test_backup.TestCli` düştü (test anahtar YOK sanıyordu; artık yalnız dokunulmadığını kontrol eder).
  Düzeltme sonrası kullanıcı 24.12.2026: "Güncelledim, testler geçti" (telefon b5045e2, 692 test; çıktı görülmedi).

## 4. Çalıştırma ve test (Termux, `termux-margin-bot/` içinde)

```bash
# Kurulum (paketler, .venv, ccxt --no-deps, .env şablonu chmod 600, testler)
bash termux/install.sh
bash termux/doctor.sh                      # ortam/erişim raporu (bir şey kurmaz)
nano .env                                  # TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
.venv/bin/python -m bot check              # Telegram + 3 borsa bağlantı testi
bash termux/run.sh                         # ön planda deneme (Ctrl+C)

# Arka plan servisi (runit + Termux:Boot)
bash termux/service-install.sh && sv-enable marginbot && sv up marginbot
sv -w 30 restart marginbot | sv status marginbot   # TERM turu bir sonraki coinde durdurur
tail -f data/logs/bot.log

# Ayar / güncelleme
python main.py ayar ANAHTAR=DEGER          # doğrular, .env.bak alır; sonra sv restart
python main.py sim-sifirla [3000]          # paper bakiyeyi sıfırla
python main.py kasa olustur                # şifreli anahtar kasası
python main.py panel-pin                   # panel için kalıcı giriş PIN'i (sil: panel-pin sil)
bash termux/update.sh                      # git pull + testler

# Testler (ağ gerektirmez); hızlı duman testi: tests.test_smoke
.venv/bin/python -m unittest discover -s tests -t . -q
.venv/bin/python -m unittest tests.test_smoke tests.test_stability -v
```

## 5. Çalışma kuralları

- **Her düzeltmeye test ekle**:
  - Hatayı yeniden üreten test önce kırmızı, sonra yeşil olmalı.
  - Test yeri `tests/test_<modül>.py`; sahte borsa/Telegram için `tests/helpers.py`.
- **İşin sonunda tüm testleri çalıştır.** Sonucu dürüstçe raporla; kırmızı testi gizleme veya atlama.
- Statik kontroller:
  - `pyflakes bot dashboard scanner orion tests` temiz kalmalı.
  - Güvenlik değişikliğinde `bandit -r bot dashboard scanner orion`.
- `README.md` ve `SECURITY.md` içindeki test sayısını güncel tut.
- **Kapsam dışı değişiklik yapma**: istenmeyen yeniden düzenleme, ayar varsayılanı değişikliği
  veya yeni bağımlılık ekleme.
- Bağımlılık kuralları:
  - Termux'ta derleme gerektiren paketlerden kaçın (numpy/pandas yok).
  - Saf Python veya stdlib tercih et.
- **Emin olmadığında sor**: strateji, risk, canlı mod ve güvenlik kararları kullanıcınındır.
- Telefon açısından düşün:
  - Pil, ağ kopması, yüzlerce coinde istek sayısı.
  - Panel iş parçacığından botun ccxt istemcilerine ağ isteği atılmaz.
- Commit mesajına model adı yazılmaz. Kullanıcının e-postası paylaşılmaz.
