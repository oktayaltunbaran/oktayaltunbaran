# İki yönlü tetik (E048) — görev metni

Kullanıcı 26.12.2026 (ME grafiği): "Tetik fiyatını geçmiş verilerle önceden belirlemeli bot; tetiğin altına inerse short,
üstüne çıkarsa long işleme girmeli. Promtu yaz ve kendin uygula ekibinle beraber."

## Bugünkü kural ve neden bazı yükselişlere girilmiyor

Bot 2s Supertrend(10,3) dönüşünde girer, iki süzgeçle: (1) fiyat EMA200'ün doğru tarafında olmalı (long için üstünde),
(2) stop mesafesi ≤ `MAX_SL_PCT` (%6). Uzun düşüşten sonra yükselmeye başlayan coin (ME) EMA200'ün ALTINDA dönerse long
sinyali sessizce oluşmaz; çok oynak coinde stop %6'yı aşarsa "geniş stop" ile elenir. Panelde görünen "Tetik" bir SONRAKİ
işlemin seviyesidir, tek yönlüdür.

## Kullanıcı isteğinin iki ölçülebilir karşılığı (iki kol, aynı deney)

| Kol | Tetik (önceden, yalnız geçmiş mumlardan) | Giriş | Stop / çıkış |
|---|---|---|---|
| **K1 — ST iki yönlü** | 2s ST çizgisi (botun aynısı) | ST hangi yöne dönerse o yön, EMA200 süzgeci YOK; 2s kapanış → sonraki açılış + kayma (botun girişi) | Botun ST stop/iz süren çıkışı (`bot/backtest.py`) |
| **K2 — kanal kırılımı** | Önceki 84 mumun (7 gün) en yükseği H ve en düşüğü L, mum açılmadan bilinir | Mum içinde H aşılırsa long, L kırılırsa short; dolum max(açılış, H)·(1+kayma) / min(açılış, L)·(1−kayma) (stop-giriş emri); aynı mumda ikisi → işlem yok (sayılır) | İlk stop giriş ∓ 2×ATR(14) (önceki mum); iz süren çıkış karşı 42 mumluk (3,5 gün) kanal; stop yalnız lehte; giriş mumunda stop vurulursa kötümser (stop) |

Ortak (risk kuralları DEĞİŞMEZ): ≥ 20M$ evren (o anki 30 gün ort. günlük hacim; ≥ 5M$ ikincil), A3 bozuk mum dışarıda,
stop ≤ %6 (aşan sinyal yok, sayılır), coin başına tek pozisyon, çıkış mumunda yeniden giriş yok, komisyon %0,06 + kayma
%0,05 her bacak, gerçek funding, R = 21 $. Portföy: `orion/lab/portfolio.py`, 27 pozisyon, 10.000 $, 200 $ / 6 / 2.000 $.

## Aşamalar (E048 ön kaydı koşudan önce; kollar Bonferroni: %97,5 GA)

- **A0** bu metin + ön kayıt (commit). **A1** ekip: kantitatif → `orion/lab/kanal.py` (+ bakış-ileri testi), yazılım →
  `docs/orion/KANAL_ENTEGRASYON.md` (bot tasarımı, kod yok), baş mühendis → değerlendirme + CLI, denetçi → koşu öncesi.
- **A2 eğitim** (sinyal mumu 2021-01..2024-06): kol başına kapı = işlem başı net R gün-küme %97,5 GA alt > 0 **VE** portföy
  bitiş bakiyesi ≥ botun bugünkü ST modu (aynı dönem, aynı portföy). K1 ayrıca betimleme: yalnız EMA200'e TERS dönüşlerin R'si.
  Geçmeyen kol FAILED, doğrulaması açılmaz.
- **A3 doğrulama** (2024-07..2025-12), yalnız geçen kol, tek bakış: GA alt > 0, 6 çeyreğin ≥ 4'ü > 0, komisyon ×2 > 0,
  portföy ≥ ST modu. Geçerse PROMISING; 2026 ve bot entegrasyonu (önce gölge, sonra paper ayarı, varsayılan kapalı) yalnız
  kullanıcı onayıyla.

Yasak: canlı mod, risk limiti/MAX_SL gevşetme, botu doğrudan değiştirme, 2026 okumak, sonuca bakıp tanım değiştirmek.
Önceki kanıt (dürüstlük için): G1/E046 — tetikte mum içi girişte dokunuşların %73'ü sahte kırılım; K2 bu riski taşır.
