# ÇOKLU — paper'da 10.000 $ bakiye, aynı anda 27 işlem (görev metni)

Kullanıcı 24.12.2026: "Bakiyeyi 10.000 dolar yapalım ve 9 işlem yerine 27 işlem açabilsin, tek seferde 300 dolarlık
5x … testi çoklu olarak daha iyi görebileceğimizi düşünüyorum."

## Rol ve amaç
Kıdemli risk mühendisi + test tasarımcısı. Amaç kâr artırmak DEĞİL; paper'da daha çok işlemle botun gerçek davranışını
(ST modu) daha hızlı ölçmek. Strateji kuralı, işlem başı risk (21 $), marjin (300 $), kaldıraç (5x) değişmez.

## Kapsam (yalnız paper)
- Paper'da `MAX_OPEN_POSITIONS` 1..30; canlıda 1..10 kalır (canlıya 27 ile geçilemez).
- `sim-sifirla 10000 --acik-kalsin`: açık paper pozisyonları kapatmadan bakiyeyi yeniler (eskisi reddederdi).
- Sapma bekçisi (K0) referansı botun pozisyon sayısıyla üretilmeli; uyuşmazsa bekçi sessiz kalır ve `/sapma`
  uyarır (yanlış alarm yok). Referans 27 pozisyon + 10.000 $ ile yeniden üretildi.
- Değişmeyenler: günlük kayıp 200 $, seri 6, min bakiye 2.000 $ (değişmesi kullanıcının risk kararı).

## Ölçüm (önce ölç, sonra uygula) — ORION portföy simülatörü, ST modu, 2021-01..2026-01 (görülmüş veri)
| Evren | Pozisyon | İşlem | Net $ | Ort. R | KF | Max düşüş $ | En uzun kayıp serisi |
|---|---|---|---|---|---|---|---|
| ≥ 20M$ | 9 | 1.631 | +4.105 | +0,120 | 1,33 | 753 | 23 |
| ≥ 20M$ | 27 | 2.465 | +4.190 | +0,081 | 1,21 | 1.373 | 35 |
| ≥ 5M$ (telefon) | 9 | 1.914 | +3.804 | +0,095 | 1,26 | 1.018 | 25 |
| ≥ 5M$ (telefon) | 27 | 3.504 | +5.860 | +0,080 | 1,21 | 1.527 | 46 |

Bakiye 3.000 → 10.000 tek başına sonucu değiştirmez (risk işlem başı sabit 21 $). 27 slot: ≈ 1,5–1,8 kat işlem
(kanıt daha hızlı birikir), ama eklenen işlemler daha düşük ADX'li sinyaller → işlem başı R düşer, düşüş ve seri
büyür. Günlük 200 $ limiti 27 pozisyonda ara sıra devreye giriyor (≥ 5M$: 21 kez; 600 $ ile +6.584 $) — bu bilgi,
öneri değil. Görülmüş veri: kâr tahmini değil, garanti yok.

## Kapı
Testler yeşil (paper 27 kabul, canlı > 10 red, açık pozisyonla yenileme, referans uyumu). Kullanıcı telefonda
uygular; ayarı bot asla kendisi değiştirmez.
