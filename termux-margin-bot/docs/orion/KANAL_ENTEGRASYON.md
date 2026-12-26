# E048 iki yönlü tetik: bota giriş tasarımı (yalnız kapı geçerse)

Kaynak: `docs/orion/KANAL_PROMPT.md`. Bu belge KOD DEĞİL; bot 26.12.2026 itibarıyla değişmedi. Bir kol (K1 / K2) doğrulama
kapısını geçmezse hiçbir madde uygulanmaz. Sıra her durumda: gölge → (kullanıcı onayı) → paper ayarı (varsayılan kapalı).
Canlı mod ÖNERİLMEZ. Satır numaraları 26.12.2026 koduna göredir.

## 1. K1: EMA200 süzgecini kapatan ayar

- Ad önerisi `ST_EMA_FILTER=acik|kapali`, varsayılan `acik` (bugünkü davranış birebir). `DOM_FILTER` gibi metin ayar:
  `bot/config.py:517` `_known_keys` kümesine eklenir, değer kontrolü `Settings.validate` (`bot/config.py:250`) içinde.
  `.env.example`'a `DOM_FILTER` (`.env.example:65`) yanına açıklamalı satır; `.env.example`'daki her anahtarı kontrol eden
  genel test zaten var (CLAUDE.md, BTC.D bölümü).
- Canlıda zorla açık: `st_tol_*` örneğindeki gibi (`bot/config.py:236-240`) bir özellik `ema_filter_on` → `True if
  self.is_live else ...`. Ayar dosyasından kapatılsa bile canlı kararı değişmez (test).
- Strateji bağlantısı: `bot/strategy.py:231` `ema_ok` hesaplanır, `:241` `if flipped and ema_ok`. Değişiklik yalnız
  `ema_ok = True if not c.ema_filter_on else (...)`. `an.checks` satırı (`:233`) "EMA200 süzgeci kapalı" diye yazılmalı
  (log/panel yalan söylemesin).
- Plan / tetik: `_st_plan` (`bot/strategy.py:268-269`) EMA200 yanlış taraftaysa `waiting_for` ekler; süzgeç kapalıyken bu
  satır eklenmez. Sonuç: `views.armed_symbols` (`bot/views.py:70`, `waiting_for` olanı atlar) ve panel Takip kartı
  `DashboardAPI.watch` (`dashboard/api.py:962`) iki yönlü dönüşleri de "hazır" sayar → FAST_ENTRY grubu büyür.
- Panelde "Tetik" kartı zaten tek seviye gösterir (bir sonraki dönüş yönü). İki yönlü gösterim K1'de gerekmez: ST'de her an
  yalnız TERS yön tetiklenebilir. Kartta "EMA200 süzgeci kapalı" rozeti yeterli (sahte etiket yok kuralı).
- Altın kayıt (`tests/test_golden.py:303` SCENARIOS): varsayılan `acik` ile hiçbir senaryo değişmemeli; yeni senaryo
  `paper_ema_kapali` eklenir (bilinçli yeni kayıt, `--yaz` + commit mesajında neden).

## 2. K2: önceden belirlenmiş kanal seviyeleri, iki yönlü stop-giriş

- Seviyeler: her 2s mum kapanışında coin başına H = önceki 84 mumun en yükseği, L = en düşüğü, ATR(14). Analiz turunda
  (`bot/engine_cycle.py:153` `run_cycle`) mum önbelleğinden hesaplanır; ağ isteği eklemez. Yeni strateji kodu
  `_eval_supertrend` yanına ayrı fonksiyon (ör. `_eval_channel`); ST'ye dokunmaz.
- **Paper'da mum içi tetik** (önerilen): 1 dk mum, ticker değil. Paper stop/hedef kontrolü zaten 1 dk mumla çalışıyor
  (`bot/execution.py:212-216` `PaperBroker.check` → `fetch_ohlcv(psym, "1m", since=...)`); aynı kalıp "H aşıldı mı / L
  kırıldı mı" için kullanılır, dolum = max(açılış, H)·(1+kayma) (ORION K2 tanımı birebir). Ticker anlık ama dakika içi
  yüksek/düşüğü kaçırır → simülasyonla eşitlik bozulur.
- Kimler izlenir: 27 slotun boş olanı kadar değil, seviyeye en yakın N coin (FAST_ENTRY_N=70 mantığı,
  `bot/engine_cycle.py:313-320` `_fast_first`). Her izleme turunda (`bot/engine_trades.py:292` `monitor_tick`) N coin × 1
  istek. Bütçe: `fetch_ohlcv` 1m limit ≤ 100 ağırlık 1–2; 70 coin dakikada bir ≈ 70–140/dk. Bot tur taraması + panel
  (≤ 150/dk, CLAUDE.md §2d) ile toplam Binance 2.400/dk sınırının altında kalmalı → bütçe testi şart.
- Dolum sonrası: giriş yine `Engine.execute` (`bot/engine_trades.py:97`) üzerinden, slot/seri/günlük kilitler aynı; stop =
  giriş ∓ 2×ATR, iz süren çıkış karşı 42 mumluk kanal (paper 1 dk kontrolü ile). Aynı coinde karşı seviye o anda geçersiz.
- **Canlıda önceden STOP_MARKET giriş emri koymak (ÖNERİLMEZ; riskler):**
  - Coin başına iki bekleyen emir (H üstü long, L altı short): 70 coin → 140 açık koşullu emir; borsanın sembol/hesap başına
    açık emir sınırları ve "sahipsiz emir" temizliği (`_ours`, `_clear_coin`, CLAUDE.md Faz 6) karmaşıklaşır.
  - Her 2s mumda seviye kayar → 140 emir iptal + yeniden koyma; mum kapanışında ağırlık patlaması (2.400/dk) ve panelle
    ortak IP.
  - OCO yok: biri dolunca diğeri ayrıca iptal edilmeli; iptal gecikirse ya da istek kaybolursa hızlı geri dönüşte İKİ yön
    birden açılabilir (hedge kapalı hesapta ters işlem pozisyonu kapatır/çevirir).
  - Dolumdan sonra stop ancak bot fark edince konur (`LiveBroker._place_stop`, `bot/execution.py:712`); telefon uyurken /
    ağ koparken dolan giriş STOPSUZ kalır. Bugünkü "belirsiz giriş" ve "boş liste" korumaları bot emri gönderdiğinde
    çalışıyor; borsada kendiliğinden dolan emir için yeni yol gerekir (önce `_whose`).
  - Sahte kırılım: G1/E046 mum içi dokunuşların %73'ü sahte; canlıda her sahte dokunuş komisyon + kayma demek.

## 3. Önce gölge (S4 benzeri)

- `bot/tol_shadow.py` kalıbı: ayrı modül (ör. `bot/kanal_shadow.py`), tur sonunda `_tol_tick` gibi try/except içinde
  (`bot/engine_cycle.py:450-458`): hata yalnız loglanır, gerçek işlem ASLA etkilenmez; bakiye/slot/kilit görmez.
- Tablo `kanal_shadow(symbol, arm TEXT 'K1'|'K2', side, level REAL, entry_ts, entry, sl, exit_ts, exit, reason, r, fee_r,
  created, PRIMARY KEY(symbol, arm, entry_ts))`, yalnız KAPANMIŞ işlemler `INSERT OR IGNORE` (sonra değişmez), başlangıç
  `kv kanal_shadow:start`. K1 gölgesi mum önbelleğinden `run_backtest` ile (tol_shadow gibi); K2 için 2s OHLC kötümser kural
  (ORION ile birebir, eşitlik testi).
- Karar: ≥ 100 kapanan işlem + ≥ 90 gün → TEK bakış (`python -m orion e048 --karar --bot-db …` benzeri). Ara çıktı yalnız
  sayı/gün, getiri GÖSTERMEZ (`views.shadow_tests` kuralı). Kapı ön kayıttaki A3 kapısıyla aynı; sonuç kullanıcıya gider.

## 4. Gerekli testler

- `ST_EMA_FILTER`: varsayılan davranış birebir (altın kayıt değişmez); `kapali` iken EMA200 ters dönüş sinyal üretir;
  `MODE=live` + `kapali` → süzgeç açık; `.env.example` anahtar testi; `armed_symbols`/`watch` süzgeç kapalıyken iki yönlü.
- K2: seviyeler yalnız önceki 84 mumdan (bakış-ileri testi); paper 1 dk dolum = ORION tanımı (eşitlik); aynı mumda iki
  yön → işlem yok; Binance ağırlık bütçe testi (`test_live` örneği); gölge hatası turu düşürmez; `kanal_shadow` getiri
  göstermez; canlı modda K2 tamamen kapalı testi.
- Altın kayıt: yeni senaryo yalnız bilinçli; mevcut 9 senaryo değişmemeli.

## 5. Açık sorular (kullanıcı kararı)

- Hangi kol (yalnız geçen) ve gölge mi, doğrudan paper ayarı mı? (Öneri: gölge.)
- K1 açılınca ST'nin EMA200'lü işlemleri ile aynı slotlar paylaşılır: 27 slot yetmezse öncelik (ADX / hacim) ne olsun?
- K2 seçilirse bot ST'yi BIRAKIP kanal mı işlesin, yoksa ikisi aynı anda mı (aynı coinde çakışma kuralı)?
- 1 dk izleme için telefon yükü (70 coin × dakikada 1 istek) kabul mü? Pil/ağ.
- Canlı: K2 için borsaya bekleyen giriş emri koymak bu tasarımda yok; istenirse ayrı güvenlik denetimi gerekir.
