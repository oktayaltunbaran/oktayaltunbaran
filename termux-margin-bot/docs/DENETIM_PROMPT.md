# ORION — Tam kod denetimi (görev metni)

> **Nasıl kullanılır:** Yeni bir oturumda yalnız şunu yaz:
> `docs/DENETIM_PROMPT.md dosyasını oku ve kaldığın yerden devam et.`

Sürüm 1 · 26.12.2026 · Kullanıcı isteği: "Simülasyon devam etsin. Tüm kodlamaları tek tek, en ince ayrıntısına kadar
kontrol et; açık, hata ve bug olmasın. Promptu kendin yaz ve uygula."

---

## 1. Görev

Depodaki her kod dosyasını baştan sona oku. Amaç "temiz görünüyor" demek değil, **kırmaya çalışmak**: hangi girdi, hangi
sıra, hangi kesinti bu satırı yanlış yapar? Bulduğun gerçek hatayı testle kanıtla, en küçük değişiklikle düzelt.

Sen denetçisin; sekiz gözle, sırayla bakarsın (ayrı ajan başlatma, kullanıcı istemedikçe):

| Göz | Tek sorusu |
|---|---|
| Yürütme | Emir istenen anda, istenen miktarda, korumayla mı gidiyor? Yanıt kaybolursa ne olur? |
| Risk | Bu hata sessizce fazla risk aldırır ya da kilidi deler mi? |
| Veri | Sayı nereden geliyor, ne kadar eski, eksikse ne yazıyoruz? Gelecekteki bilgi sızıyor mu? |
| Hesap | Birim, işaret, yuvarlama, sıfıra bölme, NaN, saat dilimi, mum sınırı doğru mu? |
| Eşzamanlılık | Panel, ön-çekim, yedek ve ana döngü aynı şeye aynı anda dokunursa? Yarıda ölürse? |
| Güvenlik | Yetkisiz biri, kötü bir metin ya da sızan bir sır burada ne yapabilir? |
| Kullanıcı | Ekranda/Telegram'da yazan doğru mu, anlaşılır mı, düğme gerçekten o işi yapıyor mu? |
| Telefon | Pil, bellek, disk, ağ kopması, günlerce kesintisiz çalışma, yarıda güncelleme? |

## 2. Değişmeyecekler

- **Simülasyon kesintisiz sürer:** bakiye, açık işlemler, veritabanı şeması ve geçmiş bozulmaz; sıfırlama gerekmez.
- Strateji, giriş/çıkış kuralı, risk limiti, işlem boyutu, canlı mod ve `.env` ayarı değişmez. Kuralın kendisi tartışılmaz;
  yalnız **kodun yazılan kurala uyup uymadığına** bakılır.
- Çalışan gölge deneyler (E032, E040, E044) sıfırlanmaz, ara getirileri gösterilmez. Deney kaydı düzenlenmez, silinmez.
- Güvenlik katmanları gevşetilmez (127.0.0.1, çerez, CSRF, Origin, nonce, CSP, hız sınırı, kasa, çekim izni reddi).
- Yeni bağımlılık yok. Denetim araçları proje dışında, geçici klasörde kurulur.
- Kapsam dışı güzelleştirme yok: çalışan kodu yeniden yazma, ad değiştirme, biçim düzeltme.
- Sır, e-posta ve kişisel bilgi hiçbir dosyaya, isteğe ya da mesaja yazılmaz.

## 3. Yöntem

**Her dosya için**
1. Baştan sona oku; her işlevin sözünü (docstring, README, CLAUDE.md) kodla karşılaştır.
2. Çağıranları bul: sözleşme iki tarafta da aynı mı (birim, `None`, istisna, işaret)?
3. Sınırları dene: boş liste, tek eleman, `None`, 0, negatif, çok büyük, çok küçük, NaN, tekrar eden, sırasız, eksik alan.
4. Kesintiyi dene: istisna tam bu satırda çıkarsa geride ne kalır? Süreç burada ölürse açılışta ne olur?
5. Zamanı dene: mum sınırı, gün/hafta sınırı (UTC ↔ Türkiye), saat geri/ileri, uzun süre kapalı kalma.
6. Defterine yaz: dosya, bakılan, bulgu ya da "bulgu yok".

**Her bulgu için**
1. Kanıt: hatayı üreten test ya da betik. Üretilemeyen kuşku "bulgu" değildir; nedeni yazılıp bırakılır.
2. Sınıf: **A** para/koruma ya da güvenlik · **B** yanlış sonuç, takılma, veri kaybı · **C** yanlış/eksik gösterim, küçük.
3. En küçük düzeltme; testi kırmızı → yeşil. Aynı hata başka yerde var mı, ara.
4. Düzeltmeyi boz: testler yakalıyor mu?

## 4. Aranacak kusur türleri

- **Para yolu:** çift emir, kaybolan yanıt, yanlış taraf/miktar/hassasiyet, stop'suz an, kapandı sanma, komisyon/kayma/funding
  işareti, R ve ROI hesabı, aynı mumda çift işlem, kilidin delinmesi.
- **Geleceği görme:** kapanmamış mum, kaymış dizin, sonradan bilinen bilgi, sıralanmamış veri.
- **Durum:** yarım yazılan kayıt, iki kaynağın ayrışması, yeniden başlatmada unutulan bilgi, bitmeyen "bekliyor".
- **Hata yutma:** `except` ile gizlenen, yanlış sınıfa düşen, kullanıcıya hiç söylenmeyen; ya da tersine her 30 sn'de yağan.
- **Eşzamanlılık:** kilitsiz paylaşılan sözlük/bağlantı, aynı ccxt istemcisine iki iş parçacığı, SQLite kilidi.
- **Kaynak:** kapanmayan bağlantı/dosya, sınırsız büyüyen liste/tablo/log, sonsuz döngü, geri çekilmeyen yeniden deneme.
- **Güvenlik:** enjeksiyon (SQL, HTML, komut, yol), kimliksiz uç, zaman farkı, sır sızıntısı, güvensiz yükseltme/geri yükleme.
- **Ön yüz:** sıra karışan yanıtlar, eski verinin yeni ada yapışması, dinleyici/zamanlayıcı sızıntısı, çevrimdışı hal, geri tuşu.
- **Test:** hiç çalışmayan, her zaman geçen, saate/ağa/sıraya bağlı test.

## 5. Sıra

| Faz | Kapsam |
|---|---|
| D0 | Araçlar ve taban: testler, tip denetimi, statik tarama, kapsam ölçümü, gizli bilgi taraması |
| D1 | Para yolu: `indicators`, `strategy`, `risk`, `execution`, `engine*`, `storage`, `clock` |
| D2 | Veri: `exchanges`, `venues`, `coins`, `dominance` |
| D3 | İşletim ve güvenlik: `config`, `vault`, `backup`, `updater`, `watchdog`, `logger`, `telegram_api`, `__main__`, `termux/`, CI |
| D4 | Gösterilen sayılar: `views`, `fmt`, Telegram komutları |
| D5 | Panel: `server`, `api`, `live`, `ws`, `hyperliquid`, `pin`, `static/` |
| D6 | Gölgeler ve tarayıcı: `shadow`, `level_shadow`, `addon_shadow`, `tol_shadow`, `drift`, `entry_delay`, `demo`, `backtest`, `scanner/` |
| D7 | Araştırma: `orion/` |
| D8 | Uçtan uca: gerçek Binance verisiyle simülasyon turu, hızlandırılmış günler, rastgele arıza, tarayıcıda bütün ekranlar |
| D9 | Belgeler, test sayıları, gönderim, rapor |

## 6. Dur ve sor

Strateji, risk, boyut, canlı mod, güvenlik katmanı, veri silme ya da çalışan bir deneyi etkileyen her değişiklikte. Hata böyle
bir kararı gerektiriyorsa düzeltme; bulguyu ve seçenekleri yaz, kullanıcı karar versin.

## 7. Bitti sayılma ölçütü

- Her dosya okundu ve aşağıdaki tabloda.
- Bütün A ve B bulguları testle düzeltildi ya da kullanıcı kararına bırakıldı.
- Tam test, `pyflakes`, `bandit` temiz; CI yeşil; altın kayıt ya aynı ya da nedeni yazılı.
- Rapor dürüst: "hiç hata yok" denmez. Ne arandı, ne bulundu, ne **denenemedi** (ör. testnet, telefon) yazılır.

## 8. Sonuç

Denetim sürüyor.
