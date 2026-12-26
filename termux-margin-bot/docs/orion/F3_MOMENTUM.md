# F3 — Kesitsel momentum (E047), ön tanım

Kullanıcı 26.12.2026: "kazancı artırmak için başka ne deneyebiliriz" → "evet ikisini de yap" (maliyet dökümü + F3).
Kaynak: `docs/orion/USTA_PROMPT.md` F3 satırı. Supertrend'den ayrı bir getiri kaynağı: göreli güç. Bot DEĞİŞMEZ;
bu yalnız geçmiş veride bir sistemin ölçümü. Tanım sonuç görülmeden sabitlendi (registry E047).

| Öğe | Tanım |
|---|---|
| Evren | `symbols.klass = COIN`, PAXG/XAUT hariç; o an 30 gün ortalama günlük hacim ≥ 20M$ (360 ardışık 2s mum) |
| Uygunluk | t ve t−L kapanışı var; A3 bozuk mum yok [t−L, t+7g]; elde tutma penceresinde funding kaydı var (yoksa dışarıda, sayılır) |
| Yeniden dengeleme | Her pazartesi 00:00 UTC (t) |
| Sinyal | L = 14 gün getirisi: kapanış(t) / kapanış(t−14g) − 1 (t'de biten mum) |
| Portföy | Üst beşte bir long, alt beşte bir short (k = n // 5, n ≥ 15 yoksa hafta boş); brüt 1: her long 0,5/k, her short 0,5/k |
| Giriş / çıkış | t'de açılan 2s mumun açılışı; t+7g'de biten mumun kapanışı (veri biterse son kapanış, sayılır) |
| Maliyet | Komisyon %0,06 + kayma %0,05, ağırlık değişimi Σ|Δw| üzerinden (ilk hafta tam); gerçek funding (long öder, short alır) |
| Ölçü | Haftalık net getiri (brüt pozisyonun %'si) |

**Aşama 1 — eğitim** (t ≥ 2021-01-01 + L, t + 7g ≤ 2024-07-01): 4 haftalık blok bootstrap (10.000, tohum 47) ortalama
haftalık net getiri %95 GA alt > 0 **VE** haftalık getirinin, botun ST modunun aynı haftada açılan işlemlerinin R
toplamıyla Pearson korelasyonu < 0,5. Geçmezse FAILED, doğrulama açılmaz. Betimleme (kapı değil): L = 7 ve 28,
long/short bacak ayrı, en büyük düşüş, komisyon ×2.

**Aşama 2 — doğrulama** (t ≥ 2024-07-01, t + 7g ≤ 2026-01-01), yalnız aşama 1 geçerse, tek bakış: blok GA alt > 0,
komisyon ×2 ortalama > 0, 6 çeyreğin ≥ 4'ünde toplam > 0, korelasyon < 0,5. Geçerse PROMISING; gölge/paper yalnız
kullanıcı kararıyla. 2026 açılmaz.

Sınırlılık (önceden yazıldı): stop yok (kripto çöküşünde short bacak yükselen coinde sınırsız zarar edebilir);
hafta içi yeniden dengeleme yok; likidite eşiği kayma varsayımını taşır; bot bu sistemi bugün çalıştıramaz.
