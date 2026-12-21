# CLAUDE.md — termux-margin-bot

Kullanıcı Türkçe yazar; yanıtlar Türkçe. Repo: `oktayaltunbaran/oktayaltunbaran`, klasör
`termux-margin-bot/`. Yalnızca `claude/telegram-margin-long-short-bot-w7fh3f` dalına push;
istenmedikçe PR açma. Ayrıntı: `README.md`, `ARCHITECTURE.md`, `SECURITY.md`.

## 1. Proje özeti

- Android telefonda **Termux** içinde çalışan kişisel kripto **margin long/short** botu.
- Arayüz: **Telegram** komutları + aynı süreçte çalışan mobil panel (**PWA**, `dashboard/`).
- Veri: **Binance, OKX ve Bybit** vadeli (USDT perpetual) + spot; ccxt (senkron), SQLite (WAL).
- Varsayılan mod **paper** (simülasyon); canlı mod `MODE=live` + şifreli kasa ister.
- Paketler:
  - `bot/`: motor, strateji, risk, emir, kasa, demo hesap, çoklu borsa evreni.
  - `scanner/`: akıllı tarayıcı + bulgu karnesi.
  - `dashboard/`: panel API + statik PWA.
  - `termux/`: kurulum/servis betikleri.

## 2. Strateji ve risk şeması

Kaynak: `bot/config.py` (`Settings`) ve `.env.example`. Telefondaki `.env` bunları
`python main.py ayar ANAHTAR=DEGER` ile ezer; **koddaki varsayılan ≠ telefondaki ayar.**

| Ayar | Koddaki varsayılan | Kullanıcının telefonda kurduğu |
|---|---|---|
| Strateji | `supertrend` (ST 10/3, EMA200 yönü), 2h | aynı |
| Coin evreni | `SYMBOLS=TOP30` (CoinGecko hacmi) | `SYMBOLS=ALL` (3 borsa, hepsi) |
| Veri borsaları | binance, bybit, okx; işlem: binance | aynı |
| Hacim alt sınırı | `VOLUME_MIN_USD=20000000` | `5000000` |
| Fiyat doğrulama | `MIN_PRICE_SOURCES=2` | `1` |
| Risk modu | `fixed` (sabit marjin × kaldıraç) | aynı |
| Kaldıraç | 5x (izinli 1..20, izole) | 5x |
| İşlem başı marjin | `FIXED_MARGIN_USDT=30` | `300` |
| TP | `TP_ROI_PCT=25` (net, marjine göre) | `20` |
| SL | `SL_LOSS_USDT=2.5` net; `SL_ROI_PCT=0` | `SL_ROI_PCT=7` (≈21$ net) |
| Max pozisyon | `MAX_OPEN_POSITIONS=1` (izinli 1..10) | `9` |
| Paper bakiye | `PAPER_START_EQUITY=30` | `3000` |
| Günlük kayıp / seri / min bakiye | 5$ / 6 / 20$ | 200$ / 6 / 2000$ (gevşetme önerildi) |
| Oto işlem | `AUTO_TRADE=false` (onaylı) | açık |

- TP/SL **net** hesaplanır (komisyon %0.06 tek yön + kayma %0.05 dahil).
- Canlıda SL borsada **stop-market** (reduceOnly).
- Paper'da SL/TP 1 dk mumlarla kontrol edilir; aynı mumda ikisi de vurulursa kötümser sonuç alınır.
- `SYMBOLS` biçimleri:
  - `ALL`: üç borsanın birleşimi.
  - `VOLn` (n 10..1000): hacme göre ilk n.
  - `TOPn`: CoinGecko hacmine göre ilk n.
  - Virgüllü liste: sabit coinler.
- Coin evreni (`bot/venues.py`):
  - Coin işlem borsasında varsa veri ve simülasyon oradan, yoksa en hacimli borsadan.
  - Canlıda yalnız işlem borsasındaki coinler.
- Geriye dönük test: %20/%7 şeması işlem başına **−0.09R** (zararlı). `RISK_MODE=risk` (iz süren
  stop) **+0.15R**. Kullanıcı kendi şemasını bilerek seçti; bunu gizleme, kâr vaat etme.

## 3. Değişmez kurallar

- **Canlı modda demo hesap kapalı** (`cfg.is_live` → demo uçları devre dışı).
- **API anahtarları yalnız şifreli kasada**:
  - `data/credentials.enc`, scrypt + AES-256-GCM.
  - Parola diske, loga ve Telegram'a yazılmaz.
  - Anahtar, parola veya token sohbete/Telegram'a yazılmaz, koda gömülmez, commit'lenmez.
- **Çekim (withdraw) izni yok**: kilit açılırken izin sorgulanır; çekim izni olan anahtar reddedilir.
- **Panel yalnız `127.0.0.1`**:
  - Erişim anahtarı → HttpOnly çerez.
  - POST istekleri Origin + CSRF + nonce + hız sınırı ile korunur.
  - Dış ağa açma.
- **Yapay zekâ önerisi asla doğrudan işlem açamaz**:
  - Deterministik doğrulama + bağımsız risk motorundan geçer.
  - Elle onay ve acil durdurma her zaman çalışır.
- **Sahte veri ve sahte buton yok**:
  - Veri yoksa boş bırakılır, uydurulmaz.
  - Simülasyon / gerçek / tahmin etiketlenir; eski veri canlı gibi gösterilmez.
  - Çalışmayan kontrol "Yakında" diye işaretlenir.
- Paper ve risk kontrolleri doğrulanmadan canlıya geçilmez. Garanti kâr vaadi yok.
- Başka markaların logosu veya marka kimliği kopyalanmaz.

## 4. Çalıştırma ve test (Termux, `termux-margin-bot/` içinde)

```bash
# Kurulum (paketler, .venv, ccxt --no-deps, .env şablonu chmod 600, testler)
bash termux/install.sh
bash termux/doctor.sh                      # ortam/erişim raporu (bir şey kurmaz)
nano .env                                  # TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
.venv/bin/python -m bot check              # Telegram + 3 borsa bağlantı testi
bash termux/run.sh                         # ön planda deneme (Ctrl+C)

# Arka plan servisi (runit + Termux:Boot)
bash termux/service-install.sh && sv-enable marginbot && sv up marginbot
sv restart marginbot | sv status marginbot
tail -f data/logs/bot.log

# Ayar / güncelleme
python main.py ayar ANAHTAR=DEGER          # doğrular, .env.bak alır; sonra sv restart
python main.py sim-sifirla [3000]          # paper bakiyeyi sıfırla
python main.py kasa olustur                # şifreli anahtar kasası
bash termux/update.sh                      # git pull + testler

# Testler (ağ gerektirmez)
.venv/bin/python -m unittest discover -s tests -t . -q
```

## 5. Çalışma kuralları

- **Her düzeltmeye test ekle**:
  - Hatayı yeniden üreten test önce kırmızı, sonra yeşil olmalı.
  - Test yeri `tests/test_<modül>.py`; sahte borsa/Telegram için `tests/helpers.py`.
- **İşin sonunda tüm testleri çalıştır.** Sonucu dürüstçe raporla; kırmızı testi gizleme veya atlama.
- Statik kontroller:
  - `pyflakes bot dashboard scanner tests` temiz kalmalı.
  - Güvenlik değişikliğinde `bandit -r bot dashboard scanner`.
- `README.md` ve `SECURITY.md` içindeki test sayısını güncel tut.
- **Kapsam dışı değişiklik yapma**: istenmeyen yeniden düzenleme, ayar varsayılanı değişikliği
  veya yeni bağımlılık ekleme.
- Bağımlılık kuralları:
  - Termux'ta derleme gerektiren paketlerden kaçın (numpy/pandas yok).
  - Saf Python veya stdlib tercih et.
- **Emin olmadığında sor**: strateji, risk, canlı mod ve güvenlik kararları kullanıcınındır.
- Telefon açısından düşün:
  - Pil, ağ kopması, yüzlerce coinde istek sayısı.
  - Panel iş parçacığından botun ccxt istemcilerine ağ isteği atılmaz.
- Commit mesajına model adı yazılmaz. Kullanıcının e-postası paylaşılmaz.
