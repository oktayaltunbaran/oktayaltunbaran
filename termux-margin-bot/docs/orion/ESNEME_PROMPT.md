# ESNEME_PROMPT — tetiğe yakın kapanışta esneme payı (E043)

Kullanıcı 25.12.2026: "Tetiğe yakın %1'lik fiyat esneme payı olmalı, mesela 0.10 cent ile işleme giremeyebiliyor."

## Görev

Kantitatif trader + yazılım mühendisi olarak: 2s kapanış Supertrend çizgisine %X kadar yaklaşınca da dönüş
(giriş) saymanın sonucunu botun kendi backtest motoruyla ölç. Kural kapanışa bakar (mum içi dokunuş değil; o G1'de
ölçüldü). Giriş ve çıkış aynı göstergeden geldiği için pay çıkışı da erkene çeker; bu kaçınılmaz ve raporda yazılır.

## Kurallar

- Pay önceden sabit: %1 (kullanıcının önerisi). Sonuca bakıp değiştirilmez; başka pay = yeni deney kimliği.
- Ölçüm `bot.backtest.run_backtest` (botun gerçek ST modu, `labels.schemes()[1]`), coin başına tek pozisyon,
  ücret + kayma, funding yok; işlem yalnız giriş anında likitse (30 g ort. ≥ 20M$).
- Eşli aylık toplam R farkı, ay-blok bootstrap %95 GA. Eğitim betimleme, karar doğrulama; 2026 kapalı.
- Bot ayarı otomatik değişmez. Gösterge parametresi `bot.indicators.supertrend(tol=…)`; `Settings.st_tol_pct`
  yalnız araştırma (E043 FAILED → `.env`'den ayarlanamaz, canlıda her zaman 0).

## Sonuç → ROADMAP §52
