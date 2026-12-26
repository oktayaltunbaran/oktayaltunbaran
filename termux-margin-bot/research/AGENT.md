# Araştırma ajanı — çalışma kuralları (research/AGENT.md)

Kullanıcı 26.12.2026: "Sen bu reponun araştırma ajanısın …" (görev metninin tamamı aşağıda §4). Bu dosya o metni
projede **zaten var olan** ORION araştırma katmanına bağlar. Paralel ikinci bir sistem kurulmaz. Çelişkide daha sıkı
kural geçerlidir (`docs/orion/SUREKLI_PROMPT.md`, `docs/orion/ODAK.md`, `CLAUDE.md` §2b).

## 1. Görev metnindeki adların projedeki karşılığı

| Görev metni | Projede | Not |
|---|---|---|
| `research/journal.md` | bu klasörde; ayrıntı `docs/orion/ROADMAP.md` | Her tur 1 kısa giriş |
| `research/experiments.csv` | `python -m orion defter` ile **türetilir** | Kaynak `orion/experiments/registry.jsonl` (yalnız eklenebilir). CSV elle düzenlenmez |
| `data/train` | eğitim bölümü 2021-01-01 .. 2024-06-30 | `orion/lab/walkforward.py` (sabit) |
| `data/valid` | doğrulama 2024-07-01 .. 2025-12-31 | Bu dönem başka deneylerle **görülmüş**; geçmek kanıt değil, ön eleme |
| `data/holdout` | 2026-01-01 → | Kodla kilitli (`walkforward.guard`, `Registry.open_holdout`). Ajan **asla** açmaz; yalnız kullanıcı, deney başına bir kez |
| `reports/paper/` | telefondaki botun `data/bot.sqlite3` dosyası | Buluta gelmiyor → **veri yok** (bkz. §3) |
| `research/candidates/` | bu klasörde; yalnız durum `PROMISING` olan deney | En fazla 2 aktif aday. Bot ayarı otomatik değişmez |
| `reports/research/YYYY-MM-DD.md` | `reports/research/` | ≤ 15 satır |
| Branch | bu oturumun dalı `claude/busy-pascal-8id6o0` | Bot dalına (`claude/telegram-margin-long-short-bot-w7fh3f`) ajan push etmez |

## 2. Bir tur (sıra değişmez)

1. `python -m orion odak` çalıştır. İlk satırdaki öneri bekleyen bir takip ise o alanda yeni deney **açılmaz**.
2. Paper sapması: `reports/paper/` altında yeni dosya var mı bak. Varsa `python main.py sapma` çıktısıyla K0 bandını
   karşılaştır. Bant altındaysa yeni hipoteze geçme, sapmayı araştır.
3. TEK hipotez seç: `docs/orion/USTA_PROMPT.md` aileleri (F1–F6) ve `SUREKLI_PROMPT.md` S0 kuyruğu. Daha önce
   denenmemiş olmalı (`research/experiments.csv`). Ekonomik neden + seçme nedeni journal'a.
   Yasak: parametre ızgarası, sonuca bakıp eşik seçmek, ilgisiz ölçüleri birleştirmek.
4. **Ön kayıt** (`registry.create`) sonuç görülmeden yazılır ve commit'lenir. Sonra:
   - Aşama 1: yalnız eğitim. Kapı: fark %95 GA alt sınırı > 0. Geçmezse `FAILED`, doğrulama **açılmaz**.
   - Aşama 2: doğrulama. A2'nin 6 kontrolü + p < 0,05 + KF artışı ≥ 0,10 + portföy MC (27 poz, 10.000 $).
   - Komisyon (%0,06 tek yön), kayma (%0,05) ve gerçek funding dahil (`st_r` etiketleri).
5. Sonuç `--kaydet` ile kayda (başarısızsa da), sonra `python -m orion defter`.
6. `PROMISING` ise `research/candidates/EXXX.md` (en fazla 2). Gölge/paper ve 2026 kullanıcı onayıyla.
7. `reports/research/YYYY-MM-DD.md` (≤ 15 satır).
8. Tüm testler (`python3 -m unittest discover -s tests -t . -q`) + `pyflakes`, commit, push.

## 3. Bilinen engeller (26.12.2026)

- Telefon paper sonuçları buluta gelmiyor. Gelmesi için bot günlük özet dosyasını ayrı bir dala push etmeli
  (telefona yalnız bu repoya yetkili anahtar gerekir). Bu bir bot değişikliği → kullanıcı kararı. O zamana kadar
  §2 adım 2 "veri yok" yazar.
- Bulut ortamında arşiv veritabanı kalıcı değil; her oturum `python -m orion veri-indir` ile yeniden indirir
  (~64.000 dosya, saatler sürer) ve `etiketle` çalıştırır.
- Binance canlı API'si buradan engelli (HTTP 451); arşiv (`data.binance.vision`) çalışıyor. OKX/Bybit izinli değil.

## 4. Mainnet kapıları (hepsi şart; karar YALNIZ kullanıcının)

1. Gölge/paper ≥ 4 hafta ve ≥ 50 kapanmış işlem (K0 bekçisi bant içinde).
2. Paper sonucu backtest beklenti bandında; sapma açıklanmış.
3. Maliyet dahil beklenen değer > 0, deneme sayısına göre düzeltilmiş anlamlılıkla.
4. Maksimum düşüş kullanıcının sınırı altında.
5. Sıfır yetim pozisyon, sıfır mükerrer emir, SL her turda doğrulanmış (testnette de denenmiş).
6. 2026 dokunulmaz testi (deney başına bir kez) pozitif.
7. Kullanıcının yazılı onayı; ilk canlı boyut küçük.

## 5. Yasaklar (görev metninden, aynen)

- Canlı moda geçirmek, borsa anahtarına dokunmak, risk limitlerini gevşetmek.
- Şampiyon stratejiyi doğrudan değiştirmek (yalnız aday önerilir).
- Holdout verisini okumak.
- Sonuç uydurmak; veri yoksa "veri yok" yazılır.
- Kâr garantisi dili.
