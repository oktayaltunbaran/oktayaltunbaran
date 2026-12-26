# Güvenlik denetimi

Son denetim: **2026-12-21** · kod `bot/`, `dashboard/`, `main.py`, `termux/`

| Araç | Kapsam | Sonuç |
|---|---|---|
| **Bandit** 1.9.4 | 6.060 satır uygulama kodu | **0 bulgu** (3 orta + 5 düşük bulgu düzeltildi, aşağıda) |
| **Semgrep** 1.190 | `p/python`, `p/security-audit`, `p/secrets` · 266 kural · 31 dosya | **0 bulgu** |
| **pip-audit** 2.10 | `requirements.txt` bağımlılık ağacı | orjson 3.13.0: 4 açık (PYSEC-2026-4403..4406), düzeltilmiş sürüm yok → **etkilenmiyoruz** (aşağıda) |
| **Gizli bilgi taraması** | detect-secrets (çalışma dosyaları) + tüm git geçmişi (10 commit) Gitleaks tarzı kalıplarla | **0 gerçek bulgu**; `.env`, panel anahtarı ve veritabanı hiç commit edilmemiş |
| **Pytest/unittest** | 1311 test (ORION 26.12 araştırma oturumu — F4 günlük trend, deney defteri, 1 dk teyit, 1 dk önbellek, sahte kırılım ölçüleri + modeli, maliyet dökümü, F3 momentum, ST dönüş çıkışında kayma, iki yönlü tetik E048: 71; kullanıcının kendi işlemi: 56; geciken çıkış: 20; boş pozisyon listesi + kapanış kanıtı: 33; canlı giriş belirsizliği: 19; Faz 6 erişilebilirlik + Türkçe metin + yedekten dönüş provası: 13; Faz 5 Piyasa + Araştırma + Ayarlar + mobil uygulama: 20; Faz 4 tur içi izleme + kaçan stop + motor modülleri: 14, altın kayıt: 2; Faz 3 işlemler ekranı + stop taşıma kaydı + geçmiş süzgeci: 18; Faz 2 ana sayfa + neden hunisi + yapılacak kartı + kayıtsız elenen sinyaller: 22; Faz 1 tek stil katmanı + Türkçe kodlar + Türkiye saati + simge + geri tuşu: 17; Faz 0 kapatma güvenliği + paper stop + sinyal tablosu + geri tuşu: 18; E044 esneme gölgesi: 9; esneme payı: 5; check evren satırı: 2; BTC + BTC.D matrisi: 20; ajan ekibi sprint 1 — /saglik: 11, güncelleyici + duman listesi: 18, servis bekçisi: 23, haftalık rapor: 17, F1b gölge E040: 23; U1 piramit + boyut kuralları: 6, giriş önceliği hacim: 4, çoklu paper 27 pozisyon: 5, günlük şifreli yedek: 11, M1 1 dk dönüş teyidi: 11, G2 hızlı giriş: 6, G1 tetikten giriş sayımı: 6, anlık K/Z net + ROI: 3, Hyperliquid verisi + balina takibi: 7, ana sayfa takip kartı: 4, K3 kazanma oranı haritası: 2, K2 sigorta kuralları: 8, K2 yığılma sayımı: 5, K1 kilit sayımı: 4, K0 sapma bekçisi: 10, E036 şema karşılaştırması: 5, piyasa yönü Y1: 8, E032 ileriye dönük gölge: 10, odak motoru: 6, destek/direnç D1–D4 + E031: 26, paralel mum ön-çekimi: 6, alım gecikmesi ölçümü: 8, panelden kapatma tur sırasında: 3, WebSocket H2: 11, canlı akış H1 + ilk açılış hızı: 23, açık pozisyon hedef güncellemesi: 13, eşitlik bekçisi + JS hata günlüğü P6: 14, panel arayüzü P5 + ana ekran simgesi: 8, Telegram–panel eşliği P4: 11, ORION görünümü: 1, panel PIN P2: 13, pozisyon kapatma P1 + tur içi Telegram kısıtlaması: 11, ORION R5 gölge defteri: 7, ORION R4 meta-etiketleme: 11, ORION R3 çıkış aileleri: 14, ORION R2 yol etiketleri: 6, ORION R1 portföy simülatörü: 14, ORION T2 trader toplayıcısı: 6, ORION A3/T1/takip deneyleri: 13, ORION öz değerlendirme kapısı + durum modeli + rapor: 16, ORION sinyal hafızası + funding + kısmi etiketleme + istatistik: 17, ORION evren + davranış ölçüleri + ağ dayanıklılığı: 13, ORION veri + deney kaydı: 19, şema deneyi: 14, duman: 6, kararlılık: 6, varsayılanlar: 6, çoklu borsa: 12, demo hesap: 12, kasa: 17, çekim izni isteği: 2, panel işlem + PWA: 19, bulgu karnesi: 11, ayar komutu: 8) | geçiyor |

Gitleaks ikili dosyası bu ortamdan indirilemediği için git geçmişi aynı türden
kalıplarla (Telegram token, borsa API anahtar/secret, özel anahtar, AWS/GitHub
token, `.env` değerleri) tarandı. OWASP ZAP bu ortamda çalıştırılamadı; işlem uç noktasının OWASP
saldırı sınıfları (CSRF, başka siteden istek, tekrar oynatma, kimliksiz erişim,
DNS rebinding, aşırı büyük gövde, beklenmeyen argüman, hız) `tests/test_panel_actions.py`
içinde gerçek HTTP istekleriyle test edildi.

## Düzeltilen bulgular

| Bulgu | Değerlendirme | Yapılan |
|---|---|---|
| B608 ×3 olası SQL enjeksiyonu (`storage.py`, `dashboard/api.py`) | Sütun adları koddan, değerler parametreli → istismar edilebilir değildi | Sütunlar sabit **izin listesine** (`TRADE_COLUMNS`), panel sorguları sabit **WHERE kalıplarına** bağlandı; bilinmeyen sütun/kalıp hata verir |
| B101 ×3 `assert` | `python -O` ile kaldırılır, kontrol sessizce kaybolur | Açık `if … raise` kontrolleri |
| B110 ×2 sessiz `except: pass` | Hata görünmez olur | Loglanıyor |

## Kabul edilen / yanlış alarm

- `tests/` içindeki B105 ("0x69" sahte kontrat adresi), B311 (sentetik veri için `random`),
  B404/B603 (kilit testinde `subprocess`) — test kodu.
- detect-secrets: CSP stil hash'i (herkese açık), testteki Solana adresi ve sahte token.
- **orjson**: ccxt, orjson *kuruluysa* kullanır. Termux kurulumu ccxt'yi `--no-deps`
  kurar; `install.sh` orjson'u bulursa kaldırır, `doctor.sh` uyarır. Bot stdlib `json` ile çalışır.

## Mimari güvenlik önlemleri

- Panel yalnızca `127.0.0.1`; erişim anahtarı (0600) → HttpOnly + SameSite=Lax çerez (yazma işlemleri ayrıca Origin + CSRF ile korunur); kilit sayfasında bağlantı yapıştırarak veya PIN ile giriş (PIN yalnız Termux'tan `panel-pin` ile belirlenir; tuzlu scrypt karması 0600; `POST /login` Host + Origin + ≤256 bayt; 5 hatadan sonra artan bekleme, diskte kalıcı; giriş ve hatalı denemeler Telegram'a bildirilir);
  Host kontrolü (DNS rebinding); katı CSP; dizin dışına çıkma engeli; dış metinler `textContent`.
- Uygulama (PWA): yalnızca manifest, servis çalışanı ve simgeler anahtarsız verilir (gizli bilgi
  içermez); uygulama kodu ve tüm `/api/` uçları anahtar ister. Servis çalışanı `/api/`
  yanıtlarını önbelleğe almaz (eski veri canlı gibi gösterilmez); `?t=` giriş bağlantısı önbelleğe girmez.
- Panelden işlem (`POST /api/action`): yalnızca çerez (URL anahtarı reddedilir), Origin
  kontrolü, HMAC türevli CSRF anahtarı, JSON + ≤2 KB, işlem/argüman izin listesi ve regex
  doğrulaması, tek kullanımlık nonce, 20 işlem/dk; işlemler ana döngüde Telegram ile aynı
  kod yolundan geçer; her işlem denetim kaydına yazılır ve Telegram'a bildirilir; tehlikeli
  işlemlerde (tümünü kapat) "KAPAT" yazma onayı.
- Panel JS hata günlüğü (`POST /api/clientlog`, P6): `/api/action` ile aynı çerez + Origin + CSRF kontrolü,
  ≤ 1 KB, yalnız `{msg, src, line}`, ayrı hız sınırı (10/dk; işlem bütçesini tüketmez). Metin kaydedilmeden önce
  ayıklanır: URL sorgu dizgisi (`?t=` dahil), 20+ karakterlik anahtar benzeri dizgiler ve e-postalar `[gizli]`;
  dosya adı yalnız taban ad. Yalnız bellekte (son 30) + bot logu; işlem tetiklemez.
- Canlı akış (`GET /api/stream`, Server-Sent Events, H1): diğer GET uçları gibi çerez + Host kontrolü; izleme listesi
  regex beyaz liste (≤ 40 coin); en fazla 4 bağlantı, 10 dk ömür; yalnız okur. Fiyatı panelin kendi ccxt istemcileri
  (`dashboard/live.py`) okur, botun istemcilerine dokunmaz; abone yokken borsaya istek yok; Binance ≤ ~150 ağırlık/dk.
- Borsa WebSocket'i (H2, `dashboard/ws.py`, yalnız stdlib): yalnız herkese açık piyasa yayını okunur (anahtar/emir yok);
  TLS sertifika + ana bilgisayar adı doğrulanır, el sıkışma `Sec-WebSocket-Accept` ile doğrulanır, maskeli sunucu
  çerçevesi ve 1 MiB üstü mesaj reddedilir. Bağlantıyı panel sunucusu kurar; tarayıcının CSP'si (`connect-src 'self'`) değişmedi.
- Eşitlik bekçisi (`GET /api/diag`): Telegram'ın sorgu yolunu panelin salt okunur bağlantısıyla çalıştırır
  (`Storage.reader`); yazma, bildirim veya işlem yok.
- API anahtarları: yalnızca okuma + işlem, **çekim kapalı**; loglarda maskeleme.
- **Şifreli kasa** (`data/credentials.enc`, 0600): scrypt (N=2¹⁵, r=8, p=1, 16 bayt tuz) →
  AES-256-GCM (12 bayt rastgele nonce); başlık (biçim, sürüm, KDF parametreleri) AAD olarak
  bağlı, zayıf parametreler reddedilir; atomik yazım. Canlı mod kilitli başlar; parola
  yalnızca panelden (127.0.0.1, CSRF korumalı) veya Termux'ta gizli girişle verilir; diske,
  loga, Telegram'a, denetim kaydına yazılmaz (`***`). Hatalı deneme freni (3 hata → 30 sn, ×2,
  ≤ 1 sa). Kilit açılırken borsadan **çekim izni** sorgulanır; izin varsa kilit açılmaz.
  Kasa oluşturulunca `.env`/`.env.bak` içindeki düz metin anahtarlar boşaltılır.
  Sınır: çözülen anahtarlar süreç belleğinde (root erişimine karşı koruma yok).
- **Günlük şifreli yedek** (`bot/backup.py`, `.orionbak`): yedek parolası → scrypt (N=2¹⁵, 16 bayt tuz) → X25519
  gizli anahtar; diske yalnız açık anahtar + tuz (`data/backup_key.json`). Her yedek geçici X25519 + HKDF-SHA256 →
  AES-256-GCM, 1 MB parçalar; nonce = parça sayacı + son-parça işareti, AAD = başlık + parça no (oynama, sıra
  değişikliği ve kırpma reddedilir). Bot yedek alabilir, açamaz; parola diske/loga/Telegram'a yazılmaz. İçerik `.env`
  (Telegram token) ve kasa dosyasını (zaten şifreli) kapsar; dosya adları bile şifreli. Geri yüklemede zip yolları
  denetlenir (mutlak yol, `..` reddedilir), mevcut `data/` ve `.env` silinmez, yeniden adlandırılır.
- Borsada stop emri (sunucu tarafı), stop bekçisi, açılışta uzlaştırma (fail-closed),
  tek kopya kilidi, belirsiz girişte körü körüne tekrar yok. Kapanış yalnız borsadaki dolum kaydıyla kabul edilir;
  boş ya da okunamayan pozisyon listesi stopu sildirmez. Botun işlemi olduğu dolum kaydıyla doğrulanamayan pozisyona
  bot kendi kararıyla emir göndermez (istisna: hiç değişmemiş, hiç gözden kaybolmamış pozisyonun silinen stopu yeniden
  konur). İşlemi bitince yalnız kendi numarasını taşıyan emirleri siler; başka koruma emirleri ancak yeni girişten hemen
  önce, coinde hiç pozisyon yokken temizlenir.

## Denetimi tekrarlamak (bilgisayarda)

```bash
pip install bandit pip-audit semgrep detect-secrets
bandit -r bot dashboard main.py
semgrep scan --config p/python --config p/security-audit --config p/secrets --metrics=off bot dashboard main.py termux
pip-audit -r requirements.txt
detect-secrets scan --all-files
```
