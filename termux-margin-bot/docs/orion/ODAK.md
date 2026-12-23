# ORION odak kuralı — "kazanç bulunca o alana odaklan"

Kullanıcı isteği 23.12.2026: "Bir kazanç faktörü bulduğunda bu alana odaklanmalı AI ajanı."
Motor: `orion/lab/focus.py`, komut `python -m orion odak`. Yalnız öneri verir: deney çalıştırmaz, kayıt açmaz, 2026'yı açmaz, bot ayarına dokunmaz.

## Neden kural gerekiyor

Kazanç gibi görünen bir sonucun çevresinde çok deneme yapmak, rastlantıyı "keşif" gibi gösterir (çoklu deneme). E027 → E031 bunu yaşadı:
- Doğrulamada anlamlı görünen etki 2026'da ters çıktı.
- Odak kuralı bu yüzden **ne zaman odaklanılacağını** ve **ne kadar** deneneceğini önceden sabitler.

## Kanıt seviyesi (yalnız motorun yazdığı kayıttan)

| Seviye | Koşul | Odak? |
|---|---|---|
| 3 | İleriye dönük gölge "sonuç insana" ya da durum SHADOW_TESTING ve ötesi | Evet (en önde) |
| 2 | PROMISING: A2 kapısı + gerekiyorsa 2026 tuttu | Evet |
| 1 | FAILED ama doğrulama farkının %95 alt sınırı > 0 | **Hayır**: zayıf ipucu olarak yalnız listelenir |
| 0 | Diğer | Hayır |

- **Alan:** `parent` zincirinin kökü (ör. E013 → E010 "kalabalığa karşı").
- **Sıralama:** seviye, sonra 2026 güven aralığının alt sınırı, sonra doğrulamanınki.

## Odak bütçesi (kazanç bulunduktan SONRA açılan takipler)

- **Takip sayısı:** Alan başına en fazla **3** takip deneyi.
- **Alfa harcama:** k. takibin anlamlılık sınırı **0,05 / 2^k**. Yani 0,05, 0,025, 0,0125.
- **Durdurma:** Üst üste **2** takip düşerse odak biter. Yeni ileriye dönük veri gelmeden o alanda yeni deney açılmaz.
- **Tek tek ilerleme:** Bekleyen takip varken yenisi açılmaz.

**İzinli takip türleri (bu sırayla):**
1. İleriye dönük gölge: geçmiş veri harcamaz, ilk tercih.
2. Aynı kural, başka coin evreni (eşik değişmez).
3. Aynı kural, başka çıkış şeması (eşik değişmez).
4. Parametre komşuluğu: kayıtlı eşiğin bir üst ve bir alt dilimi, hepsi raporlanır.

**Yasak:**
- Görülmüş veriden yeni eşik seçmek.
- İlgisiz ölçüyle birleştirip "daha iyi" kombinasyon aramak.
- Başarısız takibi silmek.
- Odak yüzünden ön kayıt ya da kullanıcı onayını atlamak.

## Ajanın işi

- Her araştırma oturumu `python -m orion odak` çıktısının **ilk satırındaki** öneriyle başlar.
- Öneriyi ön kayda çevirir ve kullanıcıya sorar.
- Odak alanı yoksa genel plana (ARGE / SR görev metinleri) döner.
- Bot ayarı ve strateji asla otomatik değişmez; üretime geçiş yalnız kullanıcı kararıdır.
