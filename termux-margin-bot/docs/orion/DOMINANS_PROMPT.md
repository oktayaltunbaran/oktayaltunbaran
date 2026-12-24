# DOMINANS_PROMPT — BTC + BTC.D matrisiyle işlem (B0–B3)

Kullanıcı 24.12.2026: "Trade yaparken BTC dominansına da dikkat etmeli … Promptu kendin yaz ve uygula, bana sormana
gerek yok." Kullanıcının matrisi (düzeltilmiş hali):

| Durum | BTC | BTC.D | Kullanıcının yorumu | Kural (E041 "matris") | E042 "alt odaklı" |
|---|---|---|---|---|---|
| R1 | ↑ | ↑ | Ralliyi ağırlıklı olarak Bitcoin sürükler | yalnız long | yalnız **BTC** long (altcoin long da elenir) |
| R2 | yatay/↑ | ↓ | Likidite altcoinlere kayıyor olabilir | yalnız long | yalnız long |
| R3 | ↓ | ↑ | Savunma / kaçış eğilimi | yalnız short | yalnız short |
| R4 | ↓ | ↓ | Geniş çaplı satış dalgası | yalnız short | yalnız short |
| R0 | yatay | ↑, ya da D yatay | tanımsız | filtre yok | filtre yok |

## Görev

Sen hem kantitatif trader hem yazılım mühendisisin. Bu matrisi botun kararına sokmadan önce ölç; ölçüm ve canlı
kullanım aynı tanımla yapılsın; sonuç ne çıkarsa çıksın dürüstçe raporla.

## Kurallar (ORION anayasası geçerli)

- Veri uydurma yok. Gerçek BTC.D geçmişi arşivde yok (CoinGecko ücretsiz sürüm yalnız son 365 gün, piyasa değeri
  geçmişi PRO). Bu yüzden **vekil**: `rel = BTC 24s getiri − likit altcoin sepetinin (30 g ort. günlük hacim
  ≥ 20M$, hacim ağırlıklı) 24s getirisi`. `rel > 0` = BTC altlardan güçlü = dominans ↑. Gerçek BTC.D stablecoin
  payını da içerir (piyasa düşerken stablecoin payı artar, BTC.D düşer); vekilde stablecoin yok. Bu fark R4'ün
  yorumunu etkiler; raporda yazılır.
- Eşikler **önceden** ve sabit: BTC yatay bandı ±%1, dominans yatay bandı ±0,5 puan. Sonuca bakılıp değiştirilmez;
  değişiklik = yeni deney kimliği.
- Bakış-ileri yok: t mumundaki değer yalnız t kapanışında bilinen veriden (`lookahead_check` testi).
- Sıra: B0 ön kayıt → B1 yalnız eğitim betimlemesi → B2 doğrulama kapısı (A2 altı kontrol + Holm p < 0,05 + KF
  artışı ≥ 0,10 + portföy 27 poz / 10.000 $ MC medyanı tabandan iyi, alt sınıra inme taban + 2 puandan kötü değil)
  → B3 canlı. 2026 dokunulmaz test yalnız kapı geçilirse ve kullanıcı onayıyla.
- Şema botun gerçek Supertrend modu (telefonda `RISK_MODE=risk`; stop > `MAX_SL_PCT` sinyaller yok).
- Bot ayarı/strateji otomatik değişmez. Filtre bir ayardır (`DOM_FILTER`), varsayılan `kapali`; açmak kullanıcının
  komutu. Canlı modda filtre uygulanmaz (paper doğrulanmadan canlı yok).

## B3 canlı (bot)

- `bot/dominance.py`: her 2s tur sonunda vekil botun zaten çektiği mumlardan (ek borsa isteği yok), gerçek BTC.D
  CoinGecko `/global`'den (turda bir istek, yalnız bilgi). Durum `kv dom:state`, geçmiş `kv dom:hist`, her tur
  `signals` tablosuna (`symbol='BTC.D'`, `action='dom'`) yazılır → ileriye dönük ölçüm.
- `DOM_FILTER=matris|alt` (yalnız paper): matrise ters sinyal açılmaz (`skipped_dominance`, sessiz bildirim).
  Durum bilinmiyor/R0/bayatsa filtre yok. Filtre açıkken hızlı giriş sinyalleri tur sonunu bekler (bu mumun tüm
  coinleri gerekir; geçmiş testle aynı tanım).
- `/dominans` (Telegram, hızlı komut) ve `python main.py dominans` (salt okunur).

## Sonuç (B1–B2, 24.12.2026) → ROADMAP §51

E041 ve E042 **FAILED** (kayıtta). Ayrıntı ROADMAP §51.
