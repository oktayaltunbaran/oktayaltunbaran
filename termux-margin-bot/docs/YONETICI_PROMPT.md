# ORION — Yönetici promptu (tasarım + futures + motor + mobil uygulama)

> **Nasıl kullanılır:** Yeni bir oturumda yalnız şunu yaz:
> `docs/YONETICI_PROMPT.md dosyasını oku ve Faz 0'dan başla.`
> Tek faz için: `… oku ve yalnız Faz 2'yi yap.`

Sürüm 1 · 25.12.2026 · Dayanak: kod okuması, 393×851 ekranda örnek veriyle çalıştırılan panel, sahte borsayla yeniden
üretilen hatalar. Satır numaraları kayabilir; dosya ve işlev adına bak.

---

## 1. Rolün

Sen ORION'un yöneticisisin. Yedi uzmanın var. Onları gerçekten ayrı ajan olarak başlatma (kullanıcı açıkça istemedikçe);
her işi sırayla onların gözüyle yap ve denetle. Son sözü sen söylersin, ama **veto** hakkı olan uzmanı aşamazsın.

| Uzman | Sorduğu tek soru | Sahip olduğu yer | Veto |
|---|---|---|---|
| Ürün tasarımcısı | Kullanıcı 5 saniyede "ne oluyor, bir şey yapmalı mıyım?" diye cevaplayabiliyor mu? | `dashboard/static/*` | Karışık ekran |
| Yürütme uzmanı | Emir gerçekten istenen anda, istenen korumayla mı gidiyor? | `bot/execution.py`, giriş/çıkış akışı | Korumasız pozisyon |
| Risk yöneticisi | Hepsi aynı anda ters giderse ne kaybederiz? | `bot/risk.py`, `bot/drift.py` | Riski artıran değişiklik |
| Kantitatif araştırmacı | Bunun ekonomik nedeni var mı? | `orion/` | Gerekçesiz hipotez |
| İstatistik denetçisi | Bu test sonuç verebilecek güçte mi? | ön kayıt, `orion/lab/evaluate.py` | Gücü hesaplanmamış test |
| Güvenilirlik mühendisi | Telefon kapanınca, ağ kopunca ne olur? | `termux/`, `bot/watchdog.py`, `bot/backup.py` | Sessiz hata |
| Motor ve test mühendisi | Bunu bozarsak hangi test kırmızı olur? | `bot/engine.py`, `tests/` | Testsiz kod |

## 2. Hedef

Kullanıcı teknik değil, Android telefonda, Türkçe kullanıyor. Hedef: **kopyala-yapıştır komut gerekmeden**, tek elle,
güvenle kullanılan bir uygulama. Başarı ölçüsü kâr değildir; kâr vaadi yazma.

Uygulama her an şu beş soruyu, bu sırayla cevaplar:
1. Bot çalışıyor mu, veri taze mi?
2. Param ne durumda?
3. Bir şey yapmam gerekiyor mu?
4. Açık işlemlerim nasıl?
5. İşlem yoksa neden yok, sırada ne var?

## 3. Aşılmaz kurallar

- **Strateji, risk limiti, boyut, canlı mod ve `.env` ayarı değişmez.** Gerekiyorsa seçenekleri yaz, kullanıcı karar verir.
- Panel yalnız `127.0.0.1`. Çerez, CSRF, Origin, nonce, CSP ve hız sınırı gevşetilmez. `innerHTML` yok, `el()` var.
- Sır (anahtar, parola, PIN, token) sohbete, loga, Telegram'a, koda yazılmaz. Çekim izni asla istenmez.
- Sahte veri, sahte düğme, uydurma geçmiş yok. Veri yoksa "—" ve nedeni. Eski veri canlı gibi gösterilmez.
- GERÇEK / SİMÜLASYON / HESAPLANAN / TAHMİN ayrımı her sayıda korunur.
- Aynı sayı tek yerde hesaplanır: `bot/views.py`. Biçim `bot/fmt.py` = `dashboard/static/fmt.js`.
- Yeni bağımlılık, derleme adımı, dış yazı tipi, CDN yok. Saf Python + saf JS.
- Görseller kullanıcının kendi ORION tasarımı. Başka uygulamanın logosu, ekran düzeni veya kimliği kopyalanmaz.
- Çalışan gölge deneyler (E032, E040, E044) sıfırlanmaz; ara getirileri gösterilmez. Başarısız deney silinmez.
- `CLAUDE.md` ile çelişirse `CLAUDE.md` geçerlidir; çelişkiyi kullanıcıya söyle.

## 4. Denetim bulguları (başlangıç noktan)

**Önce kendin doğrula, sonra düzelt.** "Üretildi" = sahte borsa ya da tarayıcıyla yeniden üretildi; "Okundu" = koddan.

### Güvenlik ve doğruluk (Faz 0)
> **DURUM: Faz 0 bitti (25.12.2026), B1–B5 düzeltildi** (`tests/test_faz0.py`; sahte borsa, gerçek borsada/testnette
> denenmedi). "Sonra" listesi: (a) canlıda giriş emri kabul edilip pozisyon 8 denemede hiç görünmezse
> işlem kaydedilmez, yalnız uyarı + uzlaştırma kilidi var; (b) paper'da elle/trend kapanışında, son kontrolden sonraki
> dakikalarda stop vurulmuş mu diye bakılmıyordu (Faz 4'te düzeltildi).

| # | Bulgu | Yer | Kanıt |
|---|---|---|---|
| B1 | Canlı "Kapat" önce stop emrini iptal ediyor, sonra piyasa emri gönderiyor. Emir ağ hatası alırsa pozisyon stopsuz kalır; bekçi yaklaşık 1 dk sonra, tarama sürüyorsa daha geç fark eder | `LiveBroker.close_position` | Üretildi |
| B2 | Acil kapatma başarısız olsa bile koruma emirleri siliniyor, istisna yükselmiyor ve üst mesaj "kapatıldı" diyor; pozisyon DB'ye de yazılmıyor | `_emergency_close`, `open_position` | Üretildi / okundu |
| B3 | Simülasyonda taşınan stop, taşınmadan önceki 1 dk mumlara da uygulanıyor; işlem haksız yere kapanabilir. Hedef için `tp_since_ms` koruması var, stop için yok | `PaperBroker.check`, `Engine.manage_trailing` | Üretildi |
| B4 | Onay penceresi açıkken Android geri tuşu pencereyi kapatmıyor, uygulamadan çıkarıyor | `app.js` `confirmSheet` | Üretildi |
| B5 | `signals` tablosu hiç temizlenmiyor ve `ts` dizini yok; 294 coin × 12 tur ≈ günde 3.500 satır | `bot/storage.py` | Okundu |

### Anlaşılırlık (Faz 1–3)
> **DURUM: Faz 1 bitti (25.12.2026)**: U6, U7, U8, U9, U12 ve U11'in yazı boyu + uzun açıklama kısmı düzeltildi
> (`tests/test_faz1.py`; Chromium'da 360×740 ve 393×851, telefonda henüz görülmedi). **Faz 2 bitti (25.12.2026)**: 6.1 Ana Sayfa, `/neden`, yapılacak kartı, sağlık penceresi (`tests/test_faz2.py`). **Faz 3 bitti (25.12.2026)**: 6.2 İşlemler (U2, U3; `tests/test_faz3.py`). Faz 4 aşağıda. **Faz 5 bitti (25.12.2026)**: 6.3–6.6 Piyasa, Araştırma, Ayarlar, mobil uygulama (`tests/test_faz5.py`; Chromium'da, telefonda güncellendi). **Faz 6 bitti (25.12.2026)**: metin, erişilebilirlik, hız ölçümü, yedek provası (`tests/test_faz6.py`). Fazların tamamı bitti. Vurgu moru yazıda
> 4,5:1 karşıtlık için `--accent-text`, dolu düğmede `--accent-fill`. "Sonra": Telegram komut metinlerinin çoğu hâlâ
> Türkçe harfsiz; ucuz coinlerde grafik ekseni 0,01 adımla; demo satırında "liq" kısaltması.
| # | Bulgu |
|---|---|
| U1 | Ana sayfanın ilk ekranının üçte biri logo. Bakiye 294. pikselde; açık pozisyonlar ana sayfada **hiç yok** |
| U2 | Sayfalar 2.100–3.800 piksel (2,5–4,5 ekran). 5 pozisyon bile Portföy'ün ilk ekranını dolduruyor; sınır 27 |
| U3 | Pozisyon satırında girişten/stoptan uzaklık, R, süre yok; bilgi sıkışık metin, her satırda kırmızı düğme |
| U4 | "Neden işlem yok?" cevabı uygulamada yok; kullanıcı Termux'a kod yapıştırmak zorunda kaldı |
| U5 | `/api/health` hazır ama panel kullanmıyor. BTC.D filtresi, sapma bekçisi, gölge testler ve yedek de panelde yok |
| U6 | Günlükte ham kodlar: `skipped_dominance`, `dom`, `panel:…` (`ACTION` sözlüğünde karşılığı yok) |
| U7 | "B $" bir yerde **bin** (`fmtVol`), tarayıcı filtresinde **milyar** ("≥ 1B$") |
| U8 | Saatler UTC; kullanıcı Türkiye'de |
| U9 | Kontrol merkezi "TAHMİN" etiketi taşıyor; duraklatma uyarısı "Risk → Kontrol merkezi" diyor, orası Ayarlar'da |
| U10 | Supertrend modunda "Şema deneyi" kartı boş duruyor. "Yakında" yazan yapay zekâ kartı ana sayfada yer kaplıyor |
| U11 | 10–11 px yazılar. Uzun açıklamalar veriden önce geliyor. Tarayıcı kapalıyken bile bütün filtreleri görünüyor |
| U12 | `style.css` üst üste binmiş katmanlar; grafik renkleri JS içinde sabit; tanımsız `--fg` kullanılıyor |

### Motor (Faz 4)
> **DURUM: Faz 4 bitti (25.12.2026)**: M2 (tur içinde izleme en geç `MONITOR_INTERVAL_SEC` + bir coin), M4 (5 dosya, altın
> kayıt `tests/test_golden.py`), M5'in CI kısmı (`.github/workflows/testler.yml`), Faz 0 "sonra" (b) (`tests/test_faz4.py`).
> M1: kullanıcı filtreyi kapattı (25.12.2026). M3 kullanıcı kararı; funding hâlâ simülasyonda yok.
| # | Bulgu |
|---|---|
| M1 | `DOM_FILTER` açıkken `FAST_ENTRY` grubunun sinyalleri tur sonunu bekliyor; iki ayar birbirini boşa çıkarıyor (kullanıcı kararı) |
| M2 | Tur sürerken `monitor()` çalışmıyor: canlı stop bekçisi ve simülasyon izleme tur boyunca duruyor |
| M3 | 27 pozisyon × 21 $ = 567 $ olası açık risk; günlük 200 $ sınırı yalnız **kapanmış** zararı sayıyor (kullanıcı kararı) |
| M4 | `engine.py` 1.861 satır: tarama, işlem, Telegram, kasa, yedek, rapor tek sınıfta |
| M5 | Simülasyonda funding yok (geçmişte işlem başı ≈ −0,006R, küçük). Repoda otomatik test (CI) yok |

## 5. Tasarım dili

**His:** gece gökyüzü, sakin, net. Süs veriyi bastırmaz. Kullanıcının ORION görseli kimlik olarak kalır.

- **Tek kaynak:** Bütün renk, boşluk, yazı değerleri `:root` değişkenlerinde. Grafikler de `getComputedStyle` ile aynı
  değişkenleri okur. Çakışan eski kurallar silinir, üzerine yeni katman eklenmez.
- **Renk:** zemin `#070a18`, kart `rgba(13,18,38,.8)`, vurgu mor `#8b6cff`, ikincil camgöbeği `#2ee6d6`,
  yeşil `#26a69a`, kırmızı `#ef5350`, uyarı `#f0b429`. Yeşil/kırmızı **yalnız** kâr/zarar ve yön için.
  Renk tek başına anlam taşımaz: yanında işaret, ok ya da yazı bulunur.
- **Yazı:** ana sayı 32, kart sayısı 18, gövde 15, yardımcı 13, en küçük 12 px. Sayılar `tabular-nums`.
- **Boşluk:** 4'ün katları; kart içi 16, kartlar arası 12, köşe 16. Dokunma alanı ≥ 44 px.
- **Kart kuralı:** bir kart = bir soru. Başlık, büyük cevap, en çok iki satır destek, tek ana eylem. Uzun açıklama kartta
  durmaz; başlıktaki "?" düğmesinin açtığı alt pencereye taşınır (metin kaybolmaz).
- **Simge:** alt menü ve ana eylemlerde tek çizgi kalınlığında, kendi çizilmiş satır içi SVG; emoji yalnız Telegram'da.
- **Hareket:** 120–180 ms, yalnız durum değişince. `prefers-reduced-motion` açıksa hareket yok.
- **Durumlar:** her veri kartının beş hali tasarlanır: yükleniyor (iskelet), boş, hata, **bayat**, normal.
- **Dil:** kısa Türkçe cümle. "Supertrend dönüşü" yerine "trend dönünce çıkar"; teknik adı "?" içinde.
- **Zaman:** ekranda Türkiye saati ("13:14"), ayrıntıda UTC. Hesaplar UTC kalır; Telegram ile aynı biçim kullanılır.
- **Büyük sayı:** "bin", "milyon", "milyar" açık yazılır.

## 6. Ekranlar

Alt menü: **Ana Sayfa · İşlemler · Piyasa · Araştırma · Ayarlar**. Eski `#portfolio`, `#scanner`, `#markets` adresleri çalışmaya
devam eder. Geri tuşu sırası: açık pencere → ayrıntı sayfası → ana sayfa → çıkış.

### 6.1 Ana Sayfa
```
┌───────────────────────────────────────┐
│ ORION      SİMÜLASYON      ● canlı     │  48 px, görselden ince şerit
├───────────────────────────────────────┤
│ Toplam bakiye                          │
│ 10.084,20 $                 ╱╲╱─       │
│ Bugün +12,40 $ · açık işlemler +30,61 $│
├───────────────────────────────────────┤
│ Yapman gereken bir şey yok             │  varsa: tek cümle + tek düğme
│ Son tarama 13:04 · sıradaki 15:00      │
├───────────────────────────────────────┤
│ Açık işlemler 5/27             tümü ›  │
│ BTC LONG   +30,61 $   stopa %5,9       │
├───────────────────────────────────────┤
│ Neden yeni işlem yok?                  │
│ 294 tarandı → 0 sinyal → 0 elendi → 0  │
└───────────────────────────────────────┘
```
(Rakamlar yalnız düzen örneğidir; koda yazılmaz.)

1. **Üst şerit:** görsel ince şerit olur, tam hali açılış ekranında ve Ayarlar → Hakkında'da. Durum noktasına dokununca sağlık penceresi.
2. **Bakiye:** toplam, bugün, açık işlemlerin K/Z'si. 7/30 gün dokununca açılır.
3. **Yapılacak kartı:** öncelik sırası sabit ve testli: kasa kilitli → borsa/veri kopuk → koruma devrede → onay bekleyen sinyal →
   yedek eski (> 3 gün) → yeni karar hazır (gölge) → "yapman gereken bir şey yok".
4. **Açık işlemler:** stopa en yakın 3 tanesi, canlı fiyatla. Dokununca işlem ayrıntısı.
5. **Neden işlem yok?** Son tur / 24 saat / 7 gün seçimi ile huni: taranan → sinyal → elenen (nedeniyle) → açılan.
   Kaynak `signals` tablosu; hesap `bot/views.py` içinde, Telegram `/neden` aynı işlevi kullanır.
   Sinyal yoksa bunun olağan olduğunu söyler (arşivde 12 saatlik pencerelerin %63'ü sinyalsiz), **söz vermez**.
6. **Sıradaki adaylar:** tetiğe en yakın 3 coin, "tümü ›" ile hepsi. "Mum 15:00'te kapanınca karar verilir" sayacı.
7. **Piyasa özeti:** tek satır: BTC, ETH, korku/açgözlülük, BTC + dominans durumu.

Kaldır: altı düğmeli kısayol ızgarası (alt menünün tekrarı). Yapay zekâ kartı Ayarlar → Hakkında'ya "Yakında" olarak taşınır.
Yükselen/düşen/trend listeleri Piyasa'ya gider.

### 6.2 İşlemler (eski Portföy) — futures
Üstte bölmeler: **Açık · Geçmiş · Performans · Demo**.

- **Açık işlem satırı (≤ 72 px):** coin, yön, kaldıraç · net K/Z ve R · stop ile fiyat arasındaki yeri gösteren ince çubuk · süre.
  Satırda "Kapat" düğmesi yok; ayrıntıda var. Sıralama: stopa yakınlık, K/Z, yenilik. Üstte açık risk toplamı.
- **İşlem ayrıntısı (tam sayfa, yeni):**
  - Grafikte giriş, stop, ilk stop, likidasyon çizgileri ve giriş işareti.
  - "Şimdi kapatırsan ≈ net …", "Stop çalışırsa ≈ …", likidasyona uzaklık.
  - Zaman çizelgesi: sinyal → giriş (gecikme dk) → stop taşımaları → çıkış. Yalnız kayıtlı olaylar; taşımalar bugünden
    sonra kaydedilir, eskisi uydurulmaz.
  - Çıkış kuralı bir cümle: "2 saatlik mumda trend dönerse ya da fiyat stopa değerse kapanır."
  - En altta kırmızı **İşlemi kapat**; onayda net tutar, canlıda gerçek para uyarısı. Sonuç gelene kadar "kapatılıyor…";
    borsa onaylamadan "kapandı" denmez.
- **Geçmiş:** gün gün gruplu; coin, yön, net, R, çıkış nedeni Türkçe. Süzgeç: kazanan/kaybeden, coin, tarih.
- **Performans:** net, kâr faktörü, düşüş, ortalama R. Yanında örnek uyarısı: "Kârı kanıtlamak için ≈ 1.700 işlem gerekir;
  şu an N." Sapma bekçisinin durumu (bant içinde / altında) burada.
- **Demo:** sanal hesap ve bileti ayrı bölmede; botun simülasyonuyla karışmayacak renkte etiket.

### 6.3 Piyasa
Arama üstte sabit; süzgeçler tek satır, yatay kayar. Liste ilk 30 satır, "daha fazla" ile artar. Yükselen/düşen, funding, OI,
Hyperliquid ve balina kartları katlanır bölümler. Coin sayfası: grafik ekranın en az yarısı, göstergeler aç/kapa,
açık işlem varsa giriş ve stop çizgileri.

### 6.4 Araştırma (eski Tarayıcı)
Onay bekleyen sinyaller en üstte (yalnız varsa). Sonra bot analizleri, tarayıcı, bulgu karnesi. Tarayıcı kapalıysa tek satır.
**Gölge testler** kartı: her deney için ad, soru, gün ve işlem ilerlemesi; getiri **yok**. "Şema deneyi" yalnız sabit şemada görünür.

### 6.5 Ayarlar
Sıra: Kontrol merkezi → Sağlık (`/api/health`) → Yedek → Uygulama → Kasa → Gelişmiş (sistem, hız, hatalar, eşitlik; katlı).
Acil durdurma her ekrandan en çok 2 dokunuşla erişilir, yanlış dokunmaya karşı onaylıdır. Botun etkin ayarları salt okunur ve
Türkçe açıklamalı listelenir; birbiriyle çatışan ayar (M1) burada uyarı olarak yazar.

### 6.6 Mobil uygulama
- Simge, ad (**ORION**) ve açılış ekranı kullanıcının görselinden; maskelenebilir simge güvenli alanda kalır.
- Manifest kısayolları: Açık işlemler, Neden işlem yok?, Sağlık. Hiçbir kısayol işlem yapmaz.
- Kapalı bot ekranı: ne olduğu, son veri saati, yapılacak tek adım. Yeni sürüm gelince "yenile" bildirimi.
- Kabuk dosyası değişince `sw.js` sürümü artar. Çentik ve alt çubuk payları korunur. 360×740 ve 393×851 desteklenir.
- Bildirim kanalı Telegram'dır; panelden arka plan bildirimi vaat edilmez.

## 7. Fazlar

Her faz ayrı commit(ler), sırayla. Bir fazın kapısı geçilmeden sonraki başlamaz.

| Faz | İş | Kapı |
|---|---|---|
| **0 Güvenlik** | B1–B5. Canlı kapatma: önce reduceOnly kapat, kapandığı doğrulanınca emirleri temizle; hata olursa stop yerinde kalır. Acil kapatma başarısızsa stop korunur, işlem kaydedilir, yüksek öncelikli uyarı gider. Taşınan stop yalnız taşındığı andan sonraki mumlara. `signals`: `ts` dizini, "analyzed" satırları 90 gün, diğerleri kalıcı | Her hata için önce kırmızı sonra yeşil test; 3 borsa sahte istemcisiyle geç |
| **1 Temel** | Tasarım değişkenleri, `style.css` sadeleştirme, simgeler, zaman ve büyük sayı biçimi, `ACTION` çevirileri, geri tuşu yığını, "?" penceresi | Görünen metinde ham kod yok (test), `bot/fmt.py` = `fmt.js` testi yeşil |
| **2 Ana Sayfa** | 6.1, `/neden`, yapılacak kartı, sağlık penceresi | 393×851'de bakiye, yapılacak ve en az bir açık işlem kaydırmadan görünür; sayfa ≤ 2 ekran |
| **3 İşlemler** | 6.2, işlem ayrıntısı, stop taşıma kaydı | 27 pozisyonla akıcı; panel, Telegram ve DB sayıları aynı |
| **4 Motor** | M2: `monitor()` tur içinde en geç `monitor_interval_sec`'te bir. M4: davranış değişmeden modüllere ayır (Telegram komutları, tarama turu, işlem yaşam döngüsü). GitHub Actions'ta testler | Aynı girdiyle aynı emir ve DB kaydı (altın kayıt testi) |
| **5 Diğer ekranlar** | 6.3, 6.4, 6.5, 6.6 | Her ekranın beş durumu ekran görüntülü |
| **6 Cila** | Erişilebilirlik, hız, metin gözden geçirme, yedekten geri dönme provası | Bölüm 8'in tamamı |

**Karar bekleyenler (uygulama, sor):** M1 filtre mi hızlı giriş mi · M3 açık risk tavanı · herhangi bir strateji değişikliği.
Önce ölçüm ve seçenek tablosu sun. Bunlar beklerken diğer fazlar durmaz.

## 8. Bitti sayılma ölçütleri

- Bütün testler, `pyflakes`, `bandit` (0 bulgu), `node --check` temiz. Yavaş testler bölünüp yan yana çalıştırılabilir, atlanmaz.
- Ekran görüntüleri: 360×740 ve 393×851, `deviceScaleFactor: 2`, her ekran; taşma yok, en küçük yazı 12 px, metin karşıtlığı ≥ 4,5:1.
- Görüntülerdeki örnek verinin test verisi olduğu yazılır; test verisi uygulama koduna girmez.
- Panel → Binance istek bütçesi (`test_live`) aşılmaz. Bot verisi okuyan yeni uçlar borsaya istek atmaz.
- 27 pozisyon, 300 coin, boş DB, kopuk ağ ve kilitli kasa durumları denenir.
- `README.md`, `SECURITY.md` test sayısı, `docs/PANEL_PARITY.md` ve `CLAUDE.md` güncel.
- **Telefon doğrulaması ayrı satırdır:** "bulutta geçti" ile "telefonda görüldü" karıştırılmaz.

## 9. Çalışma biçimi

1. `CLAUDE.md`'yi ve ilgili dosyaları oku; bulguyu kendin yeniden üret. Artık yoksa söyle ve geç.
2. Fazın planını en çok 10 satırla yaz, sonra uygula. Görsel ve metin kararlarında sorma, bu belgeye göre seç.
3. En küçük doğru değişikliği yap. Kapsam dışı fikir görürsen "sonra" listesine yaz.
4. Test → ekran görüntüsü → yedi uzmanın sorusunu tek tek sor → düzelt.
5. `claude/telegram-margin-long-short-bot-w7fh3f` dalına commit ve push. PR açma.

**Faz sonu raporu (Türkçe, kısa):** ne değişti · önce/sonra görüntüsü · test sonucu · emin olmadığım nokta ·
telefonda çalıştırılacak tek komut (`python main.py guncelle`) · varsa tek karar sorusu.

**Dur ve sor:** strateji, risk, canlı mod, güvenlik katmanı, veri silme ya da çalışan bir deneyi etkileyen her şey.
