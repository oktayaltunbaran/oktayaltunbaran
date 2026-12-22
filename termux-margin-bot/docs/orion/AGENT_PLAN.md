# ORION araştırma ajanı — mevcut durum incelemesi ve aşamalı plan

Kaynak: kullanıcının "PROJECT ORION — AUTONOMOUS AI RESEARCH AGENT" metni. Düzenlenmiş hâli
`AGENT_PROMPT.md`. Metnin kendi kuralı gereği bu belge **yalnızca inceleme ve öneridir**:
- Üretimdeki bot davranışı değişmedi.
- Var olan hiçbir dosyanın üzerine yazılmadı.
- Uygulama, her aşama için kullanıcı onayıyla başlar.

## 1. "Otonom ajan" burada ne demek (dürüst tanım)

Telefonda sürekli düşünen bir yapay zekâ yoktur. Uygulanabilir ve güvenli olan şudur:

- **Deterministik araştırma motoru (Python):** Ölçer, etiketler, backtest yapar, istatistik
  hesaplar, kayda yazar. Sonuçları tekrarlanabilir. İşin %90'ı budur ve yapay zekâ gerektirmez.
- **Ajan katmanı (isteğe bağlı, Claude API):**
  - Motoru yalnızca **izinli araçlar** üzerinden çağırır.
  - Yaptıkları: hipotez önermek, sonuçları okuyup rapor yazmak, şüpheci soruları sormak.
  - Kod çalıştıramaz, kabuk açamaz, emir veremez, risk ayarına dokunamaz.
  - Her araç çıktısı doğrulanır.
  - Piyasa metinleri ve belgeler veri sayılır, talimat sayılmaz.
- **"Sürekli":** Pil ve ağ nedeniyle zamanlanmış döngü olarak çalışır (ör. gece, şarjdayken bir
  araştırma döngüsü). Saniye saniye çalışmaz.

## 2. Mevcut durum ve eksikler (metnin 10 başlığına göre)

| # | İstenen | Bugün var | Eksik |
|---|---|---|---|
| 1 | Sürekli araştırma | Faz 3 davranış ölçüleri (`orion/features`, 14 ölçü, bakış-ileri testi); 9 hipotez (E001–E009) | Başarısız kırılım etiketi; likidite/emir defteri geçmişi (bookDepth yalnız 2023+); hipotez üretme döngüsü |
| 2 | Uzun süreli hafıza | Deney kaydı (`registry.jsonl`, silinmez); bot işlemleri; gölge işlemler; bulgu karnesi | **Sinyal hafızası:** her sinyal + o anki ölçüler + gerçek sonuç tablosu; "çıkarılan ders" alanı; model sürüm tablosu |
| 3 | Otonom deney | `bot/backtest.py` (ücret+kayma, kötümser) | Walk-forward koşucusu; üçlü bariyer etiketleme; bootstrap / permütasyon / Holm; maliyet duyarlılığı |
| 4 | Öz değerlendirme | Veri kalite raporu; bakış-ileri testi | Sonuç yazılmadan önce **zorunlu kontrol listesi** (veri, sızıntı, rejim kırılımı, maliyet, örnek, taban çizgisi). Biri eksikse durum ilerlemez |
| 5 | Öğrenme denetçisi | Şema deneyi (`bot/shadow.py`, gölge) | Kayma (drift) ölçümü (PSI, kayan Brier, kayan R); performans düşüş alarmı; aday ile üretimin gölge karşılaştırması |
| 6 | Çok ajanlı analiz | — | Deterministik analistler (her biri ölçülerden puan + kanıt + çekimser kalma); şüpheci denetçi kuralları; analist başına geçmiş isabet |
| 7 | Araç kullanımı | `python -m orion …` komutları | Ajan için izin listeli araç katmanı (JSON girdi/çıktı, şema doğrulama, kayıt) |
| 8 | Güvenlik sınırları | Kasa, çekim izni yok, risk motoru, 127.0.0.1, ORION'un emir yetkisi yok | Ajanın araç listesinde emir/risk/kasa aracı **hiç olmayacak**; araç çağrı denetim kaydı; API anahtarı kasada |
| 9 | Rapor biçimi | — | 12 başlıklı rapor üreticisi (kayıttan otomatik; ajan yalnız yorum ekler) |
| 10 | Durumlar | Kayıt durumları: planned / running / accepted / rejected / inconclusive | Metindeki 8 duruma geçiş (aşağıda) |

## 3. Durum modeli önerisi (kayıt yalnızca eklenebilir kalır)

Eski durumlar silinmez; yeni olaylar eklenerek eşlenir:
- planned → RESEARCHING
- running → TESTING
- rejected → FAILED (test edildi, desteklenmedi)
- accepted → PROMISING

```
RESEARCHING → TESTING → FAILED                         (hipotez desteklenmedi; kalıcı kayıt)
                      → REJECTED                       (tasarım/veri/sızıntı sorunu; deney geçersiz)
                      → PROMISING → SHADOW_TESTING → PAPER_TRADING → APPROVED_FOR_HUMAN_REVIEW
```

- PROMISING için koşullar (önceden yazılı):
  - Doğrulama bölümünde etki ve bootstrap alt sınırı > 0.
  - Komisyon iki katına çıksa da pozitif.
  - n ≥ 100.
  - En az 2 rejimde aynı yön.
- SHADOW_TESTING ve PAPER_TRADING:
  - Gölge karşılaştırma `bot/shadow.py` yaklaşımıyla yapılır.
  - En az 4 hafta ve 30 işlem.
- APPROVED_FOR_HUMAN_REVIEW, üretime geçiş **değildir**. Üretime geçiş yalnızca kullanıcının
  açık komutuyla olur ve geri alınabilir sürüm olarak kaydedilir.

## 4. Aşamalı uygulama planı

ORION fazlarına bağlıdır; her aşama ayrı onayla başlar.

| Aşama | İçerik | Yapay zekâ? | Bitti sayılır |
|---|---|---|---|
| **A0** ✅ | Tüm coin evreni (listeden çıkmışlar dahil) + Faz 3 ölçüleri + bakış-ileri testi | Hayır | Testler + gerçek veride temiz bakış-ileri testi |
| **A1** ✅ | Sinyal hafızası + etiketleme (Supertrend sinyali → TP/SL/ST çıkış sonucu) + walk-forward koşucusu + istatistik testleri | Hayır | Sızıntı testleri; E000 taban çizgisi bu koşucuyla yeniden üretilir |
| **A2** ✅ | Öz değerlendirme kapısı + 12 başlıklı rapor üreticisi + yeni durum modeli | Hayır | Kontrol listesi eksik sonuç kayda giremez (test) |
| **A3** | İlk gerçek araştırma: E001, E002, E004, E006 | Hayır | Her deney için rapor (FAILED da kayıt) |
| **A4** | Analistler + şüpheci + kayma/drift denetçisi (Faz 7 ve öğrenme denetçisi) | Hayır | Analist başına geçmiş isabet tablosu |
| **A5** | Ajan katmanı: Claude API, izinli araçlar, hipotez önerisi ve rapor yorumu | **Evet** | Araç dışı eylem imkânsız (test); maliyet sınırı; anahtar kasada |
| **A6** | PROMISING filtrelerin gölge / paper testi → insan onayı | Hayır | 4 hafta gölge kıyası |

Neden yapay zekâ en sonda: ajanın okuyacağı kanıt (A1–A4) yoksa yazdığı her şey
uydurma olur. Metnin "keşif uydurma" kuralı bunu zorunlu kılar.

## 5. A5 için araç listesi taslağı (izinli olanlar dışında hiçbir şey yok)

| Araç | Yetki |
|---|---|
| `read_quality(coin?)` | okuma |
| `read_features(coin, from, to)` | okuma (özet, ham değil) |
| `query_memory(filter)` | okuma |
| `list_experiments()` / `get_experiment(id)` | okuma |
| `propose_experiment(fields)` | kayda **taslak** ekler; çalıştırmaz |
| `run_backtest(experiment_id, split)` | yalnızca doğrulama bölümü; dokunulmaz test bu araçla açılamaz |
| `write_report(experiment_id, text)` | rapora yorum ekler; sayıları motor yazar |

Olmayanlar (bilerek): emir, risk ayarı, kasa, kabuk, dosya yazma, ağ, kendi izinlerini değiştirme,
dokunulmaz testi açma (yalnızca kullanıcı).

## 6. Kullanıcı kararı gereken noktalar (A5'e gelmeden)

1. Claude API kullanılacak mı? Kullanılacaksa:
   - Anahtar kasaya eklenir.
   - Aylık harcama sınırı belirlenir (güncel fiyatlar kullanım öncesi kontrol edilir; burada tahmin yok).
2. Yeni durum modeline geçiş (A2). Eski kayıtlar korunur, yalnızca olay eklenir.

## 6. A2 uygulaması (22.12.2026)

- **Durum modeli** (`orion/lab/registry.py`):
  - 8 durum; eski olaylar dosyada aynen kalır, okunurken eşlenir.
  - TESTING dışındaki her geçiş gerekçe ister.
  - Her durum olayı yazanı (`insan` / `motor` / `ajan`) kaydeder.
  - `APPROVED_FOR_HUMAN_REVIEW` yalnızca `insan` yazabilir. Bu durum üretime geçiş değildir.
- **Öz değerlendirme kapısı** (`orion/lab/evaluate.py`):
  - Hipotez deneyine sonuç ancak 6 maddelik kontrol listesiyle yazılır:
    veri · sızıntı · rejim · maliyet · örneklem · taban.
  - Kontrolleri motor hesaplar. Hesaplanmayan kontrol "yok" sayılır, geçmiş sayılmaz.
- **PROMISING kapısı:** 6 kontrolün hepsi "geçti" ve doğrulamada KF artışı ≥ 0.10.
  - Kontrol eşikleri:
    - sorunlu coin payı < %1;
    - rejim: 4 rejim (BTC yönü × eğitim medyanına göre oynaklık), n ≥ 30, en az 2'si pozitif ve
      pozitifler çoğunlukta;
    - maliyet: komisyon ×2 ile hem fark hem tutulan ortalama > 0;
    - örneklem: n ≥ 100;
    - taban: fark bootstrap alt sınırı > 0 ve permütasyon p < 0.05.
  - Sonraki aşamalar: SHADOW_TESTING → PAPER_TRADING → APPROVED geçişleri, önceki aşamanın
    gölge / paper sonucunu ister (n ≥ 30, ≥ 28 gün, fark > 0).
- **Rapor** (`orion/lab/report.py`):
  - 12 başlık. Sayıları yalnızca kayıttaki motor sonuçlarından yazar.
  - Yorumlar ilgili başlığın altında, yazanın etiketiyle görünür. Ajan yorumunda rakam yasak.
- **Komutlar:**
  - `python -m orion rapor E000`
  - `python -m orion durum E001 TESTING`
  - `python -m orion yorum E001 sonraki "..."`
- **Komisyon duyarlılığı:** Etiket tablosu değişmez. Komisyon, net K/Z'den geri çözülür
  (`baseline.fee_of`; `realized_pnl` ile tur testi).
