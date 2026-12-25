# Telegram ↔ panel ↔ veritabanı uyum tablosu (P3)

Tarih: 22.12.2026 · Görev: `docs/PANEL_ARGE_PROMPT.md` v2, P3. Bu belgeyle kod değişmedi; düzeltmeler P4'te.

**Yöntem:**
- Her gösterilen sayı için Telegram kodu (`bot/engine.py`, `bot/fmt.py`) ile panel kodu (`dashboard/api.py`, `dashboard/static/app.js`) satır satır karşılaştırıldı.
- Biçim farkları gerçek çıktıyla doğrulandı: Python `bot/fmt.py` ve Node/Chrome `tr-TR` yerel ayarı, aynı değerler.
- "Aynı": aynı veritabanı alanı + aynı hesap + aynı süzgeç.

## 1. Tablo

| # | Gösterilen | Telegram (kaynak · hesap) | Panel (kaynak · hesap) | DB alanı | Sonuç |
|---|---|---|---|---|---|
| 1 | Bakiye (paper) | `/durum`: `broker.equity()` = kv `paper_equity` | Ana sayfa/Portföy: kv `paper_equity` | `kv.paper_equity` | Aynı değer; biçim farklı (F1) |
| 2 | Bakiye (canlı) | `/durum`: anlık `fetch_balance` | `live.equity` = son `guards()` çağrısının önbelleği, zamanı yok | borsa | **Farklı (F6)** |
| 3 | Kullanılabilir | — | özsermaye − Σ(nominal/kaldıraç), mod süzgeçli | `trades` | Telegram'da yok (paper `free_balance` ile aynı formül) |
| 4 | Açık pozisyon sayısı | `/durum`: tüm modlar | geçerli mod | `trades.status/mode` | **Farklı (F3)** |
| 5 | Pozisyon listesi | `/pozisyon`: tüm modlar | geçerli mod | `trades` | **Farklı (F3)** |
| 6 | Pozisyon "Şimdi" fiyatı | `broker.last_price(sym)`: anlık, sembolün borsasından | `prices()`: yalnız o anki coin evreni, 10 sn önbellek | borsa | **Farklı (F2)** |
| 7 | Gerçekleşmemiş K/Z | yön × (şimdi − giriş) × miktar, komisyon hariç | aynı formül, "komisyon hariç" etiketli | `trades` + fiyat | Formül aynı; girdi fiyatı farklı olabilir (F2) |
| 8 | Giriş / stop / hedef / likidasyon | `trades.entry_price/sl/tp/liq_price` | aynı alanlar | `trades` | Aynı değer; biçim farklı (F1) |
| 9 | Hedef (açık pozisyon) | işlemdeki `tp` fiyatı (açılıştaki ayar) | işlemdeki `tp` fiyatı | `trades.tp` | Aynı |
| 10 | Bugünkü K/Z | `/durum`: UTC gün başından kapananlar, mod süzgeçli | `history.day`: aynı hesap, son 1000 kapanmış işlem içinden | `trades.pnl_usdt/closed_at` | Aynı (F4 sınırına kadar) |
| 11 | 7 gün / tüm zaman istatistiği | `/rapor`: tüm kapanmış işlemler | `history`: son 1000 kapanmış işlem | `trades` | **Farklı (F4)**: 1000 işlemden sonra |
| 12 | İsabet % | `%.0f` | `toFixed(0)` | `trades.pnl_usdt` | Aynı |
| 13 | Kâr faktörü | kayıp yoksa `inf` | kayıp yoksa `—` | `trades.pnl_usdt` | **Farklı (F5)** |
| 14 | Maks. düşüş | kapanış sırasıyla birikimli zirve − dip | aynı | `trades` | Aynı (F4 sınırına kadar) |
| 15 | Kayıp serisi / günlük limit | `guards()` → `check_guards`, SQL'de mod süzgeci | `risk()`: kendi döngüsü; LIMIT 500, mod süzgeci sorgudan sonra | `trades`, `kv.streak_reset_ms` | Hesap aynı, **kod ayrı (F4)** |
| 16 | Ayarlar: stop | "-%7 ROI (~21$ net)" | "stop -21$" | config | **Farklı etiket (F7)** |
| 17 | Ayarlar: hedef | "+%10 ROI (~30$ net)" | "hedef %10" | config | Etiket eksik (F7); açık pozisyonlarla karışabilir (F8) |
| 18 | Bulgu karnesi | `scanner.scorecard.report` | aynı fonksiyon | `scan_*` | Aynı |
| 19 | Şema deneyi / R5 | `shadow.report(conn)` | `shadow.report(conn, "paper")` | `shadow_trades`, `trades` | Aynı (varsayılan mod paper) |
| 20 | Kapatma | `close_trade` / `close_many` (P1) | aynı fonksiyonlar | `trades` | Aynı (P1'de birleşti) |
| 21 | Zaman | "22.12 07:32" (Türkiye) | aynı; UTC, yaş yazısının ipucu metninde (telefonda görünmeyebilir) | `*_at` (ms, UTC) | Aynı (Faz 1, 25.12.2026) |
| 22 | Neden işlem yok | `/neden` | Ana Sayfa hunisi (`/api/why`) | `signals` | Aynı (`views.why_no_trade`, Faz 2) |
| 23 | R, stop çalışırsa, açık toplam | `/pozisyon` | İşlemler → Açık, işlem ayrıntısı (`/api/trade`) | `trades` | Aynı (`views.position_rows`, `open_summary`, Faz 3) |
| 24 | Ortalama R | `/rapor` | İşlemler → Performans | `trades` | Aynı (`views.stats`, Faz 3) |

## 2. Fark listesi (önem sırasıyla)

| Kod | Önem | Fark | Etki | P4 önerisi |
|---|---|---|---|---|
| **F2** | Yüksek | Panel pozisyon fiyatını yalnız o anki coin evreninden alıyor (10 sn önbellek). Telegram her pozisyon için anlık fiyat alıyor. | Hacmi 5M$ altına düşen coinin pozisyonunda panelde "Şimdi" ve K/Z **boş**; toplam gerçekleşmemiş K/Z "—" olur. | Panel fiyat listesine açık pozisyonların coinleri de eklenir. Fiyat yaşı gösterilir. |
| **F1** | Orta | Sayı biçimi: Telegram `87,250.50` · `124.5077` · `0.00229285`; panel `87.250,5` · `124,5077` · `0.0022928`. | Aynı sayı iki yerde farklı görünür. Panel 1'in altındaki fiyatlarda 5 basamağa yuvarlıyor; küçük coinlerde stop/giriş farkı kaybolabilir. Panel kendi içinde de tutarsız (≥1 virgül, <1 nokta). | Tek biçim kuralı (`bot/fmt.py`), panel aynısını uygular; basamak kaybı yok. |
| **F3** | Orta | `/pozisyon` ve `/durum` tüm modları sayar; panel ve `/kapat` (P1) yalnız geçerli modu. | Telegram kendi içinde tutarsız. Bugün telefonda yalnız paper olduğu için görünmüyor. | Tümü geçerli mod. Başka moddaki açık işlem varsa ayrı satırda belirtilir. |
| **F4** | Düşük (büyüdükçe orta) | Panel istatistikleri son 1000 kapanmış işlemle, risk sayacı 500 satır sınırıyla hesaplanıyor; Telegram tümünü kullanıyor. Risk hesabı iki ayrı kodda. | Sayılar ancak 1000 işlemden sonra ayrışır. Risk kilidinin panelde gösterilen hali, botun gerçek kararından farklı kodla hesaplanıyor. | Ortak `bot/views.py`: istatistik ve risk tek fonksiyon (Telegram, panel, risk motoru aynı). |
| **F6** | Orta (canlıda) | Canlı bakiye panelde son kontrolün önbelleği, zaman damgası yok. | Canlı modda panel eski bakiyeyi taze gibi gösterebilir ("eski veri canlı gibi gösterilmez" kuralına aykırı). | Bakiye + ölçüm zamanı; bayatsa "BAYAT" rozeti. |
| **F5** | Düşük | Kayıp yokken kâr faktörü Telegram'da `inf`, panelde `—`. | Kafa karıştırır. | İkisi de "— (kayıp yok)". |
| **F7** | Düşük | Ayarlarda panel stopu dolarla yazıyor, ROI biçimini ve hedefin dolar karşılığını göstermiyor. | Telegram "-%7 ROI (~21$)" derken panel "-21$" der. | Aynı metin: "hedef +%10 ROI (~30$) · stop -%7 ROI (~21$)". |
| **F8** | Düşük | Ayardaki hedef % güncel değer; açık eski pozisyonlar açıldıkları andaki hedefle duruyor (bugün %20 → %10 değişikliği). | "Hedef %10" yazıyor ama pozisyon %20'de kapanıyor gibi görünür. | Pozisyon kartında "hedef: açılıştaki ayar (%20)" bilgisi. Bunun için işlem kaydına açılış hedef yüzdesi yazılır (yeni alan, meta içinde). |

## 3. Değişmeyenler (kanıtlı aynı)

- Kapatma yolu (P1).
- Bulgu karnesi.
- Şema deneyi / R5 raporu.
- Giriş, stop, hedef ve likidasyon değerleri.
- Gerçekleşmemiş K/Z formülü.
- İsabet oranı ve maks. düşüş hesabı.

## 4. Kapı

- Her satırda "aynı / farklı (neden)" yazılı. ✅
- Fark listesi kullanıcıya sunuldu; P4'e geçiş kullanıcı onayıyla. ⏳

## 5. P4 sonucu (22.12.2026)

Kullanıcı kararı: **Türkçe biçim** (`87.250,50` · `124,5077` · `0,00229285` · `+8,04` · `22.12 07:32`, Faz 1'den beri Türkiye saati; büyük tutar `fmt.big` = `TRF.big`: "9,0 milyar $").

| Kod | Durum | Nasıl |
|---|---|---|
| F1 | ✅ | `bot/fmt.py` (`num/px/usd/money/pct/ts_str`) = `dashboard/static/fmt.js` (`TRF`); yarım sıfırdan uzağa yuvarlama; <1 fiyatta 6 anlamlı basamak. 400+ değerde Python = JS testi. Karne ve şema deneyi metinleri de Türkçe. |
| F2 | ✅ | Panel fiyat listesine açık pozisyonların coinleri eklendi. |
| F3 | ✅ | `/pozisyon`, `/durum`, `/kapat`, panel: yalnız geçerli mod; diğer mod ayrı satırda belirtilir. |
| F4 | ✅ | `views.stats`, `views.loss_streak`, `views.day_pnl`: Telegram, panel ve risk motoru aynı fonksiyon. Panel sorguları mod süzgeçli, satır sınırı yok. |
| F5 | ✅ | Kayıp yoksa kâr faktörü iki yerde de "— (kayıp yok)". |
| F6 | ✅ | `equity_ts`. Panel 2 dk'dan eski canlı bakiyede "BAYAT (zaman)" gösterir. |
| F7 | ✅ | `views.scheme_text` iki yerde aynı metin. |
| F8 | ✅ | Pozisyonda "hedefte +21% ROI, brüt" (işlemin kendi hedef fiyatından). Ayarlarda "açık pozisyonlar açıldıkları andaki hedefle kapanır". **Güncelleme 22.12.2026 (kullanıcı kararı):** ayar değişince açık pozisyonların hedefi de güncellenir (`Engine.retarget_open_tps`), metin buna göre değişti. |

## Faz 5 eki (25.12.2026)

| Gösterilen | Telegram / Termux | Panel | Kaynak |
|---|---|---|---|
| Sağlık kartı (Ayarlar) ve sağlık penceresi | `/saglik` | `/api/home`, ikisi de `healthNodes` | `views.health` |
| Botun ayarları + çakışma uyarısı | — | `/api/settings` (salt okunur) | `views.active_settings` |
| Gölge testler (gün, işlem sayısı) | `golge-esneme`, haftalık rapor | `/api/shadows` | `views.shadow_tests` → `progress()` |
| Coin grafiğinde giriş/stop çizgisi | `/pozisyon` | `/api/candles` `open` | `trades.entry_price/sl/tp` |

## Faz 6 eki (25.12.2026)

Telegram, Termux ve panel aynı Türkçe harflerle yazar. Yedek provası yalnız Termux'ta (`python main.py yedek prova`): parola
panelde ve Telegram'da istenmez; panelin Yedek penceresi komutu gösterir.
