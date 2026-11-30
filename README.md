# Etsy Hunter AI — ABD pazarı için hazırlık uygulaması

Bu depo, ABD alıcı pazarına yönelik POD araştırma ve taslak hazırlama uygulamasının başlangıç kodunu içerir. Önceki sürümde arama hacmi ve rekabet sayıları sabit örneklerden rastgele üretiliyor, sonuçlar canlı Etsy verisi gibi kaydediliyordu. Bu davranış kaldırıldı.

## Mevcut durum

- Uygulama yerelde çalıştırılabilir; `python run.py` varsayılan olarak `127.0.0.1:5050` adresine bağlanır.
- Google Trends'in herkese açık Trending Now RSS akışı seçilen ülke için düzenli olarak alınabilir. Akıştaki yaklaşık trafik bantları Google arama ilgisini gösterir; Etsy arama hacmi, rekabet veya satış talebi değildir.
- Trend algoritması ilgi bandını, son sekiz başarılı taramadaki değişimi ve kalıcılığı puanlar; ticari kelime eşleşmesini ayrı gösterir. Az geçmiş veride güven seviyesi düşüktür. Otomatik ürün adayı, Etsy ilanı veya Printful siparişi oluşturmaz.
- Eski veritabanı satırları silinmez. Kaynağı olmayan trendler doğrulanmamış sayılır; yeni kod bunları doğrulanmış trend olarak göstermez.
- Kaynak ve maliyet kanıtı doğrulanmayan ürün adaylarının onayı engellenir.
- AI sohbet arayüzü ve OpenAI Responses/Gemini Interactions istemcileri eklendi; anahtar ve açma ayarı olmadığı için kapalıdır.
- Printify mağaza bağlantısı yalnızca salt okunur durum kontrolü yapar. Etsy OAuth erişim bilgileri yerelde yapılandırılmadı; mağaza yayını tamamlanmadı.
- Printful katalog ve mağaza ürünlerini okuyan V1 API adaptörüne ek olarak, ayrı ve varsayılan kapalı bir draft-order writer eklendi. Writer otomatik receipt worker’a bağlı değildir; ürün yayını ve sipariş onaylama yoktur.
- Partner siparişleri için yerel bir varyant eşleme/doğrulama adımı, Printful taslak gövdesi hazırlar ama siparişi saklamaz veya göndermez.
- Etsy `order.*` webhook’ları için ham gövde imza/replay doğrulama ve varsayılan kapalı `/webhooks/etsy/orders` endpoint’i eklendi. Receipt HTTP adapter’ı ayrıca varsayılan kapalıdır; yalnızca Etsy makbuzlarını okur. `python run_etsy_order_worker.py` ve Printful eşleme dry-run’ı hiçbir Printful siparişi oluşturmaz.
- Bulut için WSGI ve giriş koruması eklendi. Public deployment, parola/oturum sırları ayarlanmadan başlatılamaz.

## Yerel başlatma

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python run.py
```

SQLite yerel geliştirme için varsayılandır. `DATABASE_URL` Neon bağlantısı vermek için kullanılabilir. WSGI başlangıcında şema oluşturulur. Public deployment için `PUBLIC_DEPLOYMENT=true`, `COOKIE_SECURE=true`, rastgele `SECRET_KEY`, `DASHBOARD_USERNAME` ve güçlü `DASHBOARD_PASSWORD` gerekir.

Printful adaptörü varsayılan olarak herhangi bir istek yapmaz. İleride yalnızca katalog/mağaza ürünü okumak için yerel `.env` dosyasında `PRINTFUL_API_TOKEN` ve mağaza kapsamlı okumalar gerekiyorsa `PRINTFUL_STORE_ID` ayarlanır. Partner satış ve sipariş/üretim akışının sınırları [Printful ve partner satış tasarımında](docs/PRINTFUL_PARTNER_SALES_DESIGN.md) açıklanmıştır.

## Resmî Etsy ilan CSV'sini yerel içe aktarma

Shop Manager'dan indirilen **Currently for Sale Listings** CSV'si ağ isteği yapmadan yerel veritabanına değiştirilemez bir anlık görüntü olarak alınabilir:

```powershell
python import_etsy_listings.py "C:\path\to\EtsyListingsDownload.csv"
```

Aynı dosya SHA-256 özetiyle tekilleştirilir. Boş Etsy dışa aktarımı `empty` olarak kaydedilir ve sahte ilan üretmez. Satırlar yalnızca ilan anlık görüntüsü tablosuna gider; trend, aday veya mağaza değişikliği oluşturmaz. Resim URL'leri saklanır, indirilmez. Geçersiz başlıklar ve alanlar içe aktarımı iptal eder.

## AI sohbeti

Sohbet OpenAI Responses API veya Gemini Interactions API kullanır. Açmak için sunucu secret ayarlarında `AI_PROVIDER` (`openai` veya `gemini`), ilgili API anahtarı ve `AI_CHAT_ENABLED=true` gerekir. Varsayılan model, mesaj uzunluğu, çıktı token sınırı, geçmiş uzunluğu ve günlük istek tavanı `.env.example` dosyasındadır. Web araması varsayılan olarak kapalıdır (`AI_WEB_SEARCH_ENABLED=false`). API çağrıları ücret doğurabilir; kapalı tutmak sıfır kullanım maliyetini korur. Anahtar tarayıcıya gönderilmez.

Sohbet geçmişi uygulama veritabanında saklanır ve sağlayıcıya son mesajlarla birlikte gönderilir. Sohbet, güncel Etsy arama hacmi veya rekabet verisi yerine geçmez.

## Google Trends otomatik taraması

Google'ın Trending Now sayfasının RSS dışa aktarım akışı 3 saatte bir çekilir. Resmî Google Trends API ayrı bir alpha programa başvuru gerektirir; bu sistem alpha API yerine Google'ın RSS akışını kullanır. Akış yalnızca o sırada yükselen sorguları ve yaklaşık trafik bandını verir. Zaman içindeki momentum ve kalıcılık puanı, bu uygulamanın kendi başarılı tarama geçmişinden hesaplanır.

Puan bileşenleri ve sınırları [Google Trends algoritması belgesinde](docs/GOOGLE_TRENDS_ALGORITHM.md) açıklanmıştır.

Otomasyonu etkinleştirmek için GitHub depo ayarlarında:

1. `DATABASE_URL` adıyla GitHub Actions secret ekle. Neon'daki mevcut `etsy-hunter-ai` projesinin `main` dalında `neondb` için bağlantı URL'sini kullan; URL'yi sohbete veya depoya koyma.
2. `GOOGLE_TRENDS_SCHEDULE_ENABLED=true` depo Actions variable'ını ekle.
3. İsteğe bağlı olarak `workflow_dispatch` ile ilk taramayı elle başlat. `Google Trends snapshot` workflow'u 3 saatte bir sonraki taramaları yürütür.

İlk taramalarda geçmiş kısa olduğundan güven seviyesi düşük olur. Trend puanı Etsy pazar talebi değildir; mağaza verisiyle ayrıca doğrula. Kaynak kapalıysa veya erişilemiyorsa sistem tahmini veri üretmez.

## ABD pazarı ve satıcı ücretleri

ABD hedef pazarı, satıcının Etsy ödeme hesabı ülkesine bağlı ücretleri ABD ücretlerine dönüştürmez. Ürün/kargo maliyetleri de Printify ürün, beden, renk ve sağlayıcı seçimine göre değişir. Bu nedenle katalogdaki eski kâr tahminlerini kesin net kâr olarak kullanmayın; gerçek mağaza ülkesi, güncel Etsy ücretleri ve seçilmiş Printify ürün seçenekleriyle yeniden hesaplanmalıdır.

## Güvenli tamamlanma sırası

1. Etsy Marketplace Insights verisi veya başka bir izinli, doğrulanabilir veri kaynağı için içe aktarma yolu ve kanıt alanları tamamlanır.
2. Satıcı ülkesi ve gerçek Printify SKU/sağlayıcı maliyetleriyle kâr hesabı doğrulanır.
3. GitHub/hosting secret alanlarına Neon `DATABASE_URL` eklenir; public panel WSGI üzerinden, parola korumalı dağıtılır.
4. AI sağlayıcısı ve anahtarı seçilir; kullanıcı API harcama sınırlarını onaylamadan sohbet açılmaz.
5. Yapay zekâ sohbeti ve taslak üretimi, anahtar ve harcama sınırları ayarlandıktan sonra açılır.
6. Etsy/Printify API yetkileri ve yayın onayı sağlanmadan hiçbir ürün mağazaya gönderilmez.
