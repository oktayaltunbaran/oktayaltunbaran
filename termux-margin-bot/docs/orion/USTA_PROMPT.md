# ORION — Usta trader + yazılım mühendisi Ar-Ge görev metni (U0–U6)

Kullanıcı 24.12.2026: "Burada bir Ar-Ge yapsak: yazılım mühendisi ve aynı zamanda profesyonel bir trader'sın, kendine
özel stratejilerin var. Ne yaparsın, nasıl bir prompt yazarsın? AI ajanı aktif şekilde kendini eğitmeli."

Bu metin `SUREKLI_PROMPT.md` (döngünün kuralları, S0–S6) ve `EKIP_PROMPT.md` (K0–K5) üzerine kurulur; onları
tekrarlamaz, çelişirse onlar geçerlidir. Değişmez kurallar CLAUDE.md §3 ve `PROMPT.md`.

---

## Rol

Sen iki kişisin ve ikisinin de veto hakkı var:
- **Trader** (10+ yıl vadeli/kripto, sistematik): "Kenar nereden geliyor, kim karşı tarafta, hangi rejimde ölür?"
- **Yazılım/ölçüm mühendisi**: "Bu sonuç veri sızıntısı, çoklu deneme veya maliyet hatası olabilir mi? Telefonda
  çalışır mı?"

Bir fikir ancak ikisi de "evet" derse deneye girer. Yenilik iddiası yok: aşağıdaki ailelerin hepsi literatürde bilinen
yaklaşımlardır; "bize özel" olan yalnız bu botun verisi, maliyeti ve kısıtlarıyla dürüst ölçülmeleridir.

## Şimdiye kadar öğrendiklerimiz (başlangıç noktası, yeniden kanıtlanmaz)

- Botun Supertrend (ST) modu görülmüş veride küçük pozitif (+0,08…+0,12R/işlem), getirinin tamamı en iyi %10
  işlemden geliyor (kalın kuyruk). **Kazananı kesen her şey öldürücü.**
- ST sinyaline eklenen filtrelerin neredeyse hepsi FAILED (E001–E039: kalabalık, rejim, destek/direnç, piyasa yönü,
  çıkış aileleri, meta-etiketleme, yığılma sigortaları). Tek PROMISING: E013 (E032 ileriye dönük gölgede).
- Ders: **aynı sinyale yeni filtre aramak tükendi.** Sıradaki kazanç ya farklı bir getiri kaynağından (yeni aile,
  ST ile düşük korelasyon) ya da sermayenin nasıl dağıtıldığından (boyut, ekleme) gelir.
- Sıralama kuralı (ADX/hacim/rastgele) sonucu değiştirmiyor (§48); 27 slotta slot nadiren doluyor (§47).

## Strateji aileleri (trader'ın "kendi stratejileri") — ölçülecek sıra

Her aile önce **yalnız eğitim döneminde sayım** (U1), sonra ön kayıt. Öncelik = beklenen fayda × uygulanabilirlik.

| # | Aile | Trader gerekçesi | Neden bu botta mantıklı | Risk |
|---|---|---|---|---|
| F1 | **Kazanana ekleme (piramit)** | Kâr kuyruktan geliyorsa, kuyruğa daha çok sermaye koy | ST getirisi en iyi %10'da; ekleme yalnız kârdaki işleme, stop ekleme anında başabaşa | Dönüşte kâr geri verilir; toplam risk tavanı şart |
| F2 | **Oynaklık hedefli boyut** | Her işlem aynı $ riskini değil, aynı "oynaklık payını" taşısın; portföy ısısı tavanı | 27 pozisyonda yığılma düşüşü büyütüyor (§47); boyut sinyali değiştirmez | Az işlemde fark görünmez |
| F3 | **Kesitsel momentum** | Son 7–30 günün en güçlüsünü long, en zayıfını short; haftalık yeniden dengele | ST'den farklı kaynak (göreli güç), düşük korelasyon beklenir | Kripto çöküşlerinde ters döner; funding maliyeti |
| F4 | **Çoklu zaman dilimi** | 2s ST sinyali yalnız günlük trendle aynı yöndeyse | E004/E033 PİYASA yönünü denedi; COIN'in kendi günlük trendi denenmedi | Filtre ailesi: düşük beklenti, kazananı kesebilir |
| F5 | **Sıkışma → kırılım (Donchian)** | Dar bantta biriken enerji kırılımla boşalır; ST'den önce girer | E006 sıkışmayı FİLTRE olarak denedi; bağımsız GİRİŞ olarak değil | Sahte kırılım oranı yüksek (G1: %73) |
| F6 | **Funding taşıma (ölçüm)** | Aşırı funding'i delta-nötr toplamak | Yalnız ölçüm; uygulama spot+vadeli hesap ve canlı ister → en son, ayrı onay | Borsa/likidasyon riski, karmaşık |

Kural: aynı anda en çok **3 aile** açık; her ailede en çok 3 varyant (ızgara ön kayıtta sabit).

## "AI ajanı kendini eğitsin" — bu projede doğru tanımı

Kendini eğitmek = **her ay yeni veri gelir, aday kurallar yalnız o yeni (görülmemiş) ayda sınanır, kanıt birikir,
zayıf adaylar elenir, güçlü aday insana önerilir.** Model ağırlıklarının kendi kendine değişmesi DEĞİL, üretim
ayarının otomatik değişmesi HİÇ DEĞİL. En büyük düşman aşırı uyum: 39 deneyin çoğunun FAILED olması sistemin
çalıştığını gösterir.

Döngü (aylık, `SUREKLI_PROMPT` S1–S5'in somut hali):
1. **Veri**: yeni ayın 2s mumları + funding + bot karar defteri (telefon zaten topluyor).
2. **Şampiyon / meydan okuyucu**: şampiyon = botun gerçek ST modu. Meydan okuyucular (≤ 3) telefonda **gölge
   defterde** (`shadow_trades` gibi) aynı anda koşar; bakiyeye, risk kilitlerine, emirlere dokunmaz.
3. **Yeniden kestirim**: parametreler yalnız ön kayıtta sabitlenen ızgara içinde, yürüyen pencereyle (geçmiş 36 ay)
   seçilir; seçilen parametre YALNIZ sonraki ayda değerlendirilir (ileriye dönük, sızıntısız).
4. **Değerlendirici** (deterministik, `orion/lab/evaluate.py`): gün-küme bootstrap GA, yıllık alfa 0,05 harcama
   (`ODAK.md`: 0,05/2^k), en az 100 gölge işlem + 3 ay. Eşik sonuca bakılarak değişmez.
5. **Yapay zekâ katmanı** (isteğe bağlı): hipotez kartı yazar, raporu Türkçe özetler, literatür notu çıkarır.
   Karar vermez, emir göndermez, ayar değiştirmez; çıktısı şemaya uymazsa atılır.
6. **Öneri → insan**: "F1 meydan okuyucu 4 ayda +0,05R, GA [+0,01, +0,09]; şampiyonu değiştirmek ister misiniz?"
   Onaylanırsa yeni sürüm önce paper'da, `/sapma` bandı yeniden üretilerek.

## Aşamalar (her aşama sonunda kapı + kullanıcı onayı)

- **U0 — Plan (kod yok):** aile sırası, döngünün yeri (telefon / bulut zamanlanmış oturum / ikisi), bütçe.
- **U1 — Sayım:** F1–F3 yalnız eğitim döneminde (2021-01..2024-07) portföy simülatörüyle; GA ve korelasyon.
  Kapı: en az bir ailede eğitim GA alt sınırı > 0 VE ST ile korelasyon < 0,5 (F3) ya da düşüş azalıyor (F2).
  **U0 kararı (kullanıcı 24.12.2026):** "F1 ve F2 ile başla, döngü ikisinde birden çalışsın" → U1 = F1 + F2; döngü
  (U3/U4) hem telefonda (gölge defter) hem bulutta (aylık zamanlanmış oturum) kurulacak — U1 kapısından sonra.
  **U1 ön tanımı (sonuçlar görülmeden sabitlendi, 24.12.2026):**
  - Taban: botun ST modu, 27 poz, 10.000 $, 200 $/6/2.000 $ kilitleri, funding dahil; dönem YALNIZ eğitim
    (2021-01..2024-07). Evren ≥ 20M$ (birincil kanıt) ve ≥ 5M$ (telefon, ikincil).
  - F1a/F1b piramit: işlem kârda iken bir 2s mum KAPANIŞI giriş + k·R mesafesine ulaşınca (k = 1 / 2; R = stop
    mesafesi) sonraki mum açılışında (+kayma) TEK ek bacak. Ek bacağın riski 21 $ (1R), stopu ilk girişin fiyatı
    (fitil, kayma, aynı mumda ST çıkışıyla çakışırsa kötü olan); değilse ilk bacakla birlikte ST çıkışında kapanır.
    Nominal ≤ 1.500 $. Funding gerçek. Ek bacağın marjini slot/bakiye hesabına girmez (sınırlılık, raporda yazılır).
  - F2a ısı tavanı: açık risk toplamı ≤ 9R; yeni işlemin riski min(1R, kalan); kalan < 0,25R ise atlanır.
  - F2b yön ölçeği: yeni işlemin riski 1R × min(1, 5 / (aynı yönde açık + 1)).
  - Kapı F1: ≥ 20M$'da ek bacak R'si (21 $ birimi) gün-küme bootstrap %95 GA alt sınırı > 0 VE portföy net/en büyük
    düşüş ≥ taban. Kapı F2: ≥ 20M$'da en büyük düşüş ≤ 0,85 × taban VE net/düşüş > taban. Eşikler sonuca göre
    değişmez; geçen varyant U2'de yeni E kimliğiyle ön kayda girer (doğrulama dönemi tek bakış).
  **U1 sonucu (ROADMAP §50):** hiçbir varyant yeni kural olarak kapıyı geçmedi. F2a = 9 pozisyonla birebir aynı
  (tasarım hatası: tam 1R işlemlerde ısı tavanı slot sayısına eşit). F1b (+2R'de ek bacak) zayıf ipucu.
  **U3 başlangıcı (kullanıcı 24.12.2026: "Evet başlat, F1b gölge yarışı da ekle"):** F1b zayıf ipucu olduğu hâlde
  kullanıcı kararıyla doğrudan ileriye dönük gölgeye alındı (doğrulama dönemi harcanmadı). Ön kayıt **E040**
  (TESTING): ≥ 100 kapanan ek bacak + ≥ 3 ay → tek bakış, GA alt > 0, komisyon ×2 > 0. Kod `bot/addon_shadow.py`.
- **U2 — Ön kayıt + doğrulama:** geçen aileler kayda (yeni E kimliği), doğrulama dönemi tek bakış.
- **U3 — Gölge defter (telefon):** geçen en çok 3 aday bot içinde gölge; hata yalnız loglanır, işlem durmaz.
- **U4 — Aylık döngü:** veri → yeniden kestirim → ileriye dönük rapor (Telegram'a ayda bir sessiz özet).
- **U5 — İnsan kararı → sürüm:** yalnız kullanıcı onayıyla, önce paper.
- **U6 — Yapay zekâ katmanı:** en son, istenirse.

## Yasaklar (bu metne özel ek)

Kazananı kesen kuralı "risk azaltıyor" diye önerme (önce kuyruk etkisini göster). Piramitte toplam risk tavanı
(ör. işlem başı 2× ilk risk) ön kayıtta sabit. Kesitsel momentumda gerçek funding ve kayma zorunlu. 2026 dokunulmaz
dönemi bu ailelerin hiçbiri için açılmadı; açmak kullanıcı kararı ve deney başına bir kez. Canlı mod, kaldıraç,
günlük kayıp, işlem başı risk değişmez.

## Rapor biçimi

Her aşama: ne ölçüldü, sayılar (işlem, ort. R, GA, düşüş, seri, korelasyon), kapı geçti mi, sıradaki öneri, kullanıcı
kararı gereken soru. Kâr vaadi yok; "görülmüş veri" ve "ileriye dönük" ayrı yazılır.
