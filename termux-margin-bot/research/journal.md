# Araştırma defteri (research/journal.md)

Her ajan turu buraya kısa bir giriş ekler; sayılar yalnız deney kaydından (`orion/experiments/registry.jsonl`) ve
motor çıktısından gelir. Ayrıntılı tarih `docs/orion/ROADMAP.md`. Tablo: `research/experiments.csv`.
Kâr garantisi yoktur; geçmiş veride geçen bir kural kanıt değil, ön elemedir.

## Başlangıç durumu (26.12.2026, deney kaydında 45 deney: E000–E044)

- **Şampiyon** (telefonda paper, 23.12.2026'dan beri): botun gerçek Supertrend modu (`RISK_MODE=risk`, ST 10/3 +
  EMA200, 2s, stop > `MAX_SL_PCT` sinyal açılmaz), 27 pozisyon, 10.000 $, işlem başı risk 21 $.
  Arşiv ölçümü 2021–2025 likit evren: 2.871 işlem, +0,107R/işlem; funding −0,006R/işlem. Kanıt için ≈ 1.700 işlem gerek.
- **Odak:** E010 alanı (kalabalığa karşı), en iyi E013 PROMISING (2026 GA sıfırı kapsıyor). Takip E032 ileriye dönük
  gölge, karar en erken Ağu 2027 → bu alanda yeni deney açılamaz.
- **Sonuç bekleyen (TESTING):** E000, E016, E024, E030, E032, E036, E040, E044 (çoğu telefon/ileriye dönük veri bekliyor).
- **Aktif aday:** yok (`research/candidates/` boş).

## BTC dominans çalışmasının verileri (ayrı oturum "BTC dominans bot stratejisi"ndan aktarıldı)

Kullanıcı 24.12.2026: "Trade yaparken BTC dominansına da dikkat etmeli … promptu kendin yaz ve uygula". Görev metni
`docs/orion/DOMINANS_PROMPT.md`, sonuç ROADMAP §51.

**Ölçü (vekil):** Gerçek BTC.D geçmişi arşivde yok. Vekil = BTC 24s getirisi − hacim ağırlıklı likit altcoin sepetinin
(≥ 20M$) 24s getirisi. Bantlar önceden sabit: BTC ±%1, dominans ±0,5 puan. Vekilde stablecoin payı yok (gerçek BTC.D'de
var; piyasa düşerken fark eder, R4 yorumunu etkiler).

**Matris (kullanıcının):** R1 BTC↑ D↑ = BTC sürüklüyor → long · R2 BTC yatay/↑ D↓ = altlara akış → long ·
R3 BTC↓ D↑ = savunma → short · R4 BTC↓ D↓ = geniş satış → short · R0 belirsiz → filtre yok.

**B1 — yalnız eğitim (2021-01..2024-06), botun gerçek ST modu, 2.415 sinyal, ortalama R:**

| Durum | long n / R | short n / R |
|---|---|---|
| R1 BTC↑ D↑ | 170 / −0,100 | 61 / −0,148 |
| R2 BTC yatay/↑ D↓ | 538 / **+0,161** | 85 / +0,082 |
| R3 BTC↓ D↑ | 10 / +0,586 | 262 / −0,012 |
| R4 BTC↓ D↓ | 16 / −0,017 | 80 / +0,090 |
| R0 belirsiz | 296 / +0,017 | 897 / +0,204 |

**B2 — doğrulama (2024-07..2025-12, görülmüş veri), Holm ailesi:**

| Deney | Tutulan | Doğrulama farkı (GA %95) | Holm p | Portföy 27 poz / 10.000 $ (MC medyan) | Durum |
|---|---|---|---|---|---|
| E041 matris | 537 / 616 | +0,022R [−0,025, +0,072] | 0,45 | 11.899 → 11.955 $ | **FAILED** |
| E042 alt odaklı | 503 / 616 | +0,010R [−0,054, +0,078] | 0,45 | 11.899 → 11.798 $ | **FAILED** |

**Aynı aile (piyasa yönü) önceki sonuçlar:** E004 BTC rejimine ters alt sinyali −0,010R · E033 BTC EMA200 eğimi
−0,073R [−0,129, −0,022] (hizalı sinyaller daha KÖTÜ) · E034 piyasa genişliği −0,004R · E035 BTC 24s yönü +0,009R.
Hepsi FAILED. Ders: **piyasa/BTC yönüne göre süzmek** bu stratejide sinyal başına anlamlı kazanç getirmedi.

**Bot tarafı (B3):** `bot/dominance.py` her 2s turda vekili + gerçek BTC.D'yi (CoinGecko) ölçüp `kv dom:hist` ve
`signals` (`BTC.D`/`dom`) tablosuna yazar → ileriye dönük veri birikiyor. `DOM_FILTER` telefonda 25.12.2026 07:19'da
`matris` yapıldı, aynı gün kullanıcı kapattı ("Dominans filtresi kapandı") → şu an `kapali`. 25.12.2026 13:14 ekranında
durum R1 (BTC +%4,4, alt sepeti +%0,8, BTC.D 54,6). Telefondaki `dom:hist` kayıtları buluta gelmiyor → **veri yok**;
ileriye dönük değerlendirme ancak telefon DB'si okunabilirse.

**Açık soru (kayıtlı değil, yalnız ipucu):** B1'de en iyi hücreler R2 long (+0,161) ve R0 short (+0,204). Bunlar
eğitimde görüldü; yeni bir kural için ancak yeni kimlikle ön kayıt + ileriye dönük gölge uygun olur (ODAK.md: görülmüş
veriden yeni eşik seçmek yasak).

## Turlar

### 26.12.2026 — Tur 1
- Altyapı: `research/` (bu defter, `AGENT.md`, `candidates/`), `python -m orion defter` (CSV kayıttan türetilir),
  `reports/research/`, `reports/paper/`.
- Paper sapması: telefon sonuçları buluta gelmiyor → **veri yok**; sapma adımı atlandı (engel AGENT.md §3).
- Odak: E010 alanında E032 bekliyor → yeni takip açılamaz; genel plana dönüldü.
- **Seçilen hipotez E045 (F4, çoklu zaman dilimi):** 2s ST sinyali yalnız coinin KENDİ günlük Supertrend(10,3)
  yönüyle aynıysa tutulur.
  - Neden bu: USTA planında denenmemiş ve ucuz aile. Piyasa yönü (E004/E033–E035) ve dominans (E041/E042) denendi,
    coinin kendi üst zaman dilimi trendi hiç denenmedi.
  - Ekonomik neden: üst zaman dilimi trendiyle aynı yöndeki kırılımlar daha uzun sürebilir (trend takibinin büyük
    kazananları uzun trendlerden gelir; ST getirisinin tamamı en iyi %10 işlemden).
  - Parametre seçimi yok: gösterge ve 10/3 botun kendi ayarı.
  - Risk: E033'te piyasa trendine hizalanmak sonucu KÖTÜLEŞTİRDİ; aynısı coin düzeyinde de olabilir; filtre büyük
    kazananı kesebilir.
- Ön kayıt sonuç görülmeden yazıldı ve commit'lendi. Sonuç: aşağıda (motor çıktısı).
- **Sonuç E045 — FAILED (aşama 1, motor kararı):** eğitimde 2.415 sinyalin 1.580'i hizalı; fark −0,013R
  [−0,092, +0,059], p 0,72, KF artışı −0,034. Doğrulama açılmadı (veri bütçesi korundu), 2026 kapalı.
  Eğitim sinyal sayısı dominans B1 tablosuyla (2.415) aynı → yeniden indirilen arşiv önceki ölçümleri tutarlı üretiyor.
- Ders: üst zaman dilimi yönüyle süzmek (piyasa: E033/E035, dominans: E041/E042, coin: E045) bu stratejide
  kazanç vermiyor. Bu "filtre" damarı tükenmiş sayılmalı; sonraki turlar giriş/çıkış mekaniğine (F5) ya da
  ileriye dönük gölgelere yönelmeli.

### 26.12.2026 — Ek sayım T1 (kullanıcı isteği, ekran görüntüsüyle)
- Soru: 2s mum içinde tetiğe gelinince 1 dk mum tetiğin ötesinde kapanır kapanmaz piyasa emriyle girmek daha iyi mi?
- Sayım (görülmüş 2021–2025, ≥ 20M$, 11.397 tetik dokunuşu): taban +412,4R, 1 dk teyitli giriş +172,5R;
  fark/olay GA [−0,030, −0,011] (eğitim ve doğrulama ayrı ayrı da negatif) → kapı geçmedi, bot değişmedi.
- Neden: 1 dk kapanış teyitlerinin büyük çoğunluğu 2s kapanışta geri dönüyor (sahte kırılım); 1 dk şartı sahtelerin
  yalnız %18'ini eliyor. Teyitli işlemlerde erken giriş +294R kazandırıyor ama sahteler −534R kaybettiriyor.
- Kayıt defterine deney yazılmadı (sayım; G1/M1 gibi). ROADMAP §54.

### 26.12.2026 — E046 sahte kırılım tahmini (ekip çalışması)
- Kullanıcı isteği: "sahte kırılımları nasıl anlarız ve sisteme entegre ederiz". Ekip: veri mühendisi, kantitatif
  araştırmacı, baş mühendis, denetçi, yazılım mühendisi. Denetçi koşudan önce bir etiket sızıntısı (x7) yakaladı; düzeltildi.
- Sonuç: model sahte kırılımı kısmen tanıyor (AUC 0,72) ama erken giriş kazancı yok: H − A GA [−0,010, +0,003] → FAILED,
  doğrulama açılmadı. Neden: tutacağı belli olan kırılımlar zaten tetiğin çok ötesinde ve geç; erken girmenin primi küçük.
- Sahteyi ele veren işaretler (eğitim): geniş stop mesafesi, mum içinde zaten çok koşmuş fiyat (yorgun kırılım);
  tetiği belirgin aşan ve mumun sonuna yakın kırılım daha sık tutuyor. Kırılım dakikası hacmi, ADX ve BTC katkısız.
- Toplam deney 47 (E000–E046). Aktif aday yok. Mainnet kapıları: hiçbiri geçilmedi.

### 26.12.2026 — Maliyet dökümü + E047 F3 kesitsel momentum
- Telefon ölçümü: hızlı giriş sonrası gecikme ortanca 54 sn (önce 11,5 dk); gecikme artık kaldıraç değil.
- Maliyet dökümü (sayım): komisyon+kayma+funding brütün ≈ %29'u; komisyon kademesi işlem başı +0,004R. Simülasyonda ST
  dönüş çıkışı kaymasız (≈ 0,006R iyimser) — bulgu, kod değişmedi.
- E047 F3: momentum long/short haftalık −0,147% (GA ∋ 0), düşüş %57 → FAILED. Short bacak kaybettiriyor.
- 48 deney; aday yok. Mainnet kapıları: hiçbiri geçilmedi.

### 26.12.2026 — E048 iki yönlü tetik (K1 ST süzgeçsiz, K2 kanal kırılımı)
- Kullanıcı ME'nin "tetiğe gelip" alınmadığını sordu: panel tetiği bir sonraki (short) işlemin seviyesi; long büyük olasılıkla
  EMA200 süzgecinde (dönüş EMA200 altında) ya da %6 stop sınırında elendi. Telefon teşhis betiği `~/me.py` verildi (sonuç görülmedi).
- E048 eğitim: K1 −0,021R (GA ∋ 0, portföy 10.868 $ < ST 12.043 $); K2 −0,148R (GA < 0, portföy 1.969 $) → FAILED.
- 49 deney; aday yok. Mainnet kapıları: hiçbiri geçilmedi.
