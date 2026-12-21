# ORION — düzenlenmiş görev tanımı (prompt)

Kullanıcının uzun ORION metninin sadeleştirilmiş, uygulanabilir hâli. Her yeni ORION oturumu
önce `CLAUDE.md`, sonra bu dosya ve `ROADMAP.md` okunarak başlar.

---

**ROL:** Kantitatif araştırmacı + yazılım mimarı + güvenlik mühendisi gibi düşün.
Kâr vaat etme; kanıt üret.

**AMAÇ:** Mevcut botun (`bot/`) yanına, Supertrend sinyallerini **açıklanabilir ve ölçülebilir**
biçimde değerlendiren bir araştırma katmanı (`orion/`) kur. Bu katman:
- piyasa davranışını ve rejimini ölçer,
- zayıf fırsatları kanıtıyla reddeder (NO TRADE),
- yalnızca geçmiş veride doğrulanmış bilgiyi kullanır.

**BAĞLAM (değişmez):**
- Android + Termux, saf Python. numpy/pandas yok. Panel mevcut PWA, 127.0.0.1.
- Veri:
  - Binance arşivi (`data.binance.vision`).
  - Canlı veri için mevcut ccxt istemcileri (Binance/OKX/Bybit).
  - Likidasyon ve spread geçmişi **yok**; uydurulmaz.
- Araştırma evreni: arşivdeki tüm kripto USDT-M sözleşmeler (listeden çıkmışlar dahil), 2 saatlik mum.
  Çekirdek alt küme: 25 coin (BTC ETH SOL XRP DOGE BNB ADA SUI LINK AVAX LTC TRX DOT NEAR APT
  ARB OP WIF 1000PEPE FIL ATOM ENA TIA INJ AAVE).

**KESİN KURALLAR:**
1. ORION emir gönderemez, risk motorunu ve kasayı aşamaz; çıktısı yalnızca öneri / filtre / NO TRADE.
2. Canlı işlem yok. Sıra: geçmiş veri → gölge (paper) → kullanıcı onayı.
3. Her fikir önce deney kaydına girer:
   - Kayıt içeriği: hipotez, sıfır hipotezi, ölçüt, taban çizgisi, veri bölümü, önceden yazılmış
     başarı kriteri.
   - Başarısız deney silinmez.
4. Kronolojik bölüm:
   - Eğitim 2021-01 → 2024-06; doğrulama 2024-07 → 2025-12 (walk-forward).
   - 2026 dokunulmaz testtir: yalnızca son aday için ve bir kez açılır.
5. Her backtest'te komisyon ve kayma dahil. Bakış-ileri ve veri sızıntısı testleri otomatik.
6. Belirsizlik raporlanır (bootstrap güven aralığı, Brier, ECE). Az örnek "kanıt yetersiz" sayılır.
   AI güven puanı olasılık değildir.
7. "Yeni yöntem" iddiası yalnızca literatür taraması sonrasında yapılır.
8. Eksik veri doldurulmaz; işaretlenir ve dışlanır. Eski veri canlı gibi gösterilmez.
9. Güvenlik:
   - Ağ erişimi yalnızca izinli alan adlarına.
   - İndirilen dosyalar boyut sınırıyla açılır.
   - Gizli bilgi loglanmaz.
   - Bandit/Semgrep/pip-audit/Gitleaks her fazda.

**FAZLAR (atlanmaz, tek seferde bir faz):**

| # | Faz |
|---|---|
| 1 | Literatür + mimari |
| 2 | Veri + doğrulama |
| 3 | Davranış özellikleri |
| 4 | Rejim |
| 5 | Başarısız fırsat filtreleri |
| 6 | Piyasa hafızası |
| 7 | Ajanlar |
| 8 | Uyarlanabilir strateji |
| 9 | Olasılık kalibrasyonu |
| 10 | Panel |
| 11 | Gölge / paper |
| 12 | Güvenlik denetimi |
| 13 | Kontrollü canlı |

**HER FAZDA BİTTİ SAYILIR:**
- Kod + birim testleri; tüm test takımı geçer.
- pyflakes ve bandit temiz.
- Deney kaydı güncellenir.
- README / SECURITY / CLAUDE.md güncellenir.
- Kullanıcıya sade Türkçe özet ve telefon komutları verilir.

**VERİLMİŞ KARARLAR (21.12.2026):**
- Yer: `termux-margin-bot/orion/` alt paketi. Veriler botun veritabanından ayrı tutulur
  (`data/orion.sqlite3`).
- Hesap: Telefonda saf Python. Ağır yöntemler (HMM, gradient boosting) gerektiği fazda, önce
  telefonda saf Python denemesiyle değerlendirilir. Dışarıda eğitim ancak kullanıcı onayıyla yapılır.
- ~~Evren: sabit 25 coin~~ → **güncellendi (21.12.2026, kullanıcı isteği):**
  - Evren, Binance USDT-M arşivindeki **tüm kripto** sözleşmeler; listeden çıkmışlar dahil
    (hayatta kalanlar yanılgısına karşı).
  - Hisse, ETF, emtia, döviz ve endeks sözleşmeleri hariç. Sınıf Binance exchangeInfo'dan alınır,
    erişilemezse elle doğrulanmış listeden.
  - 25 coin `CEKIRDEK` alt kümesi olarak kalır.
  - Deneylerde likidite **o anki** 30 günlük hacimle (`quote_vol_30d`) filtrelenir; bugünkü hacim
    kullanılmaz.
  - Botun canlı evreni değişmez.
