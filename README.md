# EZAR.TR SEO Paneli

![EZAR.TR](frontend/public/ezar-logo.png)

[EZAR.TR](https://www.ezar.tr/) markasıyla hazırlanmış bir SEO, içerik ve site çalışma alanı örneğidir. React arayüzü, FastAPI API katmanı, site bazlı SQLite saklama, taslak düzenleme, yayın takvimi, işlem geçmişi ve bağlantı ekranlarını içerir.

## Ekran görüntüleri

![Masaüstü demo](docs/screenshots/masaustu.png)

[Mobil görünüm](docs/screenshots/mobil.png)

## Yerel kurulum

Python 3.11+ ve Node.js 22+ gerekir.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.lock
cd frontend
npm ci
npm run build
cd ..
python -m backend.demo_server
```

`http://127.0.0.1:18614` adresini açın. Örnek kullanıcı **ezar**, yerel demo parolası **ezar-demo-password-2026**. Sunucu yalnızca loopback adresinde dinler. Bu kimlik bilgileri yalnızca kurgusal yerel örnek içindir.

İlk açılışta `store.example.test` adresli kurgusal bir mağaza ve bir içerik taslağı oluşturulur. SQLite verileri ve otomatik oluşturulan yerel şifreleme anahtarı `data/` altında tutulur ve Git'e dahil edilmez. Sıfırlamak için sunucuyu kapatıp yalnızca bu örneğin `data/` klasörünü kaldırın.

## Örneğin sınırları

`SEO_EXAMPLE_MODE=1` varsayılandır. Bu kipte dış HTTP bağlantıları merkezi ağ katmanında engellenir ve arka plan çalışanı başlatılmaz. Gerçek siteler taranmaz; AI sağlayıcısı çağrılmaz; içerik veya reklam yayımlanmaz. İçerik taslakları ve yerel ayarlar incelenip düzenlenebilir. Harici bağlantı, araştırma ve yayın işlemleri kullanılamadığını açıkça bildirir. Performans veya sıralama sonucu uydurulmaz.

Kaynakta WordPress, ikas, AI ve Google entegrasyonlarının genel uygulama kodu mimari örnek olarak bulunur. Gerçek sağlayıcı hesapları veya müşteriye özel bağlayıcılar bu depoya dahil değildir. Demo kipini kapatmak üretim kurulumunu hazır hale getirmez: bağımsız kimlik bilgileri, HTTPS, güçlü yönetici parolası, dış şifreleme anahtarı ve entegrasyon testleri gerekir.

## Ters vekil arkasında çalıştırma

Panel nginx, Caddy veya bir yük dengeleyici arkasındaysa `SEO_TRUSTED_PROXIES` değişkenine vekillerin IP veya CIDR adreslerini virgülle yazın (ör. `127.0.0.1,10.0.0.0/8`). Giriş denemesi sınırı ve herkese açık ölçüm toplayıcısının istemci başına sınırı bu durumda `X-Forwarded-For` zincirindeki gerçek istemci adresini kullanır. Değişken boşsa başlık yok sayılır, böylece istemciler adreslerini taklit edemez.

## E-ticaret katalog denetimi (Ticimax ve IdeaSoft)

Site sayfasındaki **E-ticaret** sekmesi mağaza kataloğunu yalnızca okuyarak ürün ve kategori sayfalarındaki SEO eksiklerini önceliklendirir: eksik, kısa veya uzun SEO başlığı ve meta açıklama, ince veya kopya ürün açıklaması, görselsiz ürün, tamamı büyük harf ürün adı, Türkçe karakterli veya hatalı URL, başlıkta olmayan marka, stokta olmayan aktif ürün, eksik kategori metni ve aynı adlı kategoriler. Örnek kipte eşitleme kurgusal bir katalogla çalışır ve dış servise bağlanmaz.

- **Ticimax:** Yönetim panelinden web servis yetki (üye) kodunu alın, E-ticaret sekmesinde Ticimax'i seçip mağaza adresini ve kodu kaydedin. Katalog `UrunServis.svc` üzerinden `SelectUrun` ve `SelectKategori` ile okunur. Mağazanızın WSDL'i farklı ad alanları kullanıyorsa `TICIMAX_SERVICE_NAMESPACE` ve `TICIMAX_DATA_NAMESPACE` ile değiştirin.
- **IdeaSoft:** Mağaza panelinde bir API tanımı oluşturun, geri dönüş adresine `{SEO_ORIGIN}/public/commerce/ideasoft/callback` yazın ve yalnızca ürün/kategori okuma izni verin. İstemci kimliği ve sırrını kaydedip **IdeaSoft ile yetkilendir** düğmesine basın. Yenileme belirteci her kullanımda değişir ve şifreli saklanır. Ürün adresleri `/urun/{slug}` kalıbıyla oluşturulur; temanız farklıysa kalıbı sekmeden değiştirin.

Kimlik bilgileri ve belirteçler `SEO_MASTER_KEY` ile şifrelenir, hiçbir API yanıtında geri döndürülmez. Bu bağlayıcılar herkese açık API belgelerine göre yazılmıştır; ilk gerçek mağazada alan eşlemesini birkaç ürünle doğrulayın.

## Pazaryeri içerik stüdyosu

E-ticaret sekmesindeki **Pazaryeri içerik stüdyosu**, eşitlenen bir ürün için Trendyol, Hepsiburada, n11 ve Amazon.com.tr kurallarına uygun başlık ve açıklama taslağı hazırlar, mevcut ürün bilgisini ve düzenlenen metni bu kurallara göre denetler. Denetim; başlık uzunluğu, kampanya ve fiyat ifadeleri (indirim, ücretsiz kargo, en ucuz vb.), emoji ve özel simgeler, ikiden fazla tekrar eden kelimeler, tamamı büyük harfli kelimeler, açıklamadaki iletişim bilgileri ve muadil/karşılaştırma ifadelerini kapsar. Taslaklar yapay zekâ kullanmadan, ürünün kendi bilgilerinden kurallı olarak üretilir ve hiçbir pazaryerine gönderilmez.

Varsayılan başlık sınırları sektör kaynaklarından alınmıştır (Trendyol 20–100, Hepsiburada 30–150, n11 ~100, Amazon.com.tr 75). Pazaryerleri kuralları kategoriye göre ve sık değiştirdiği için her site **Pazaryeri sınırlarını düzenle** bölümünden satıcı panelinde gördüğü değerleri kaydedebilir.

## Beyaz etiketli aylık müşteri raporu

Site sayfasındaki **Müşteri raporu** sekmesi, seçilen ay için ajansınızın markasıyla (ad, logo, ana renk, iletişim, alt bilgi) yazdırılabilir bir HTML rapor hazırlar; tarayıcının Yazdır komutuyla PDF olarak kaydedilebilir. Rapor yalnızca panelde bulunan verileri kullanır: o ay yayımlanan, hazırlanan ve onaylanan içerikler, yeni/güncellenen/yayından kalkan sayfa ve ürünler, tamamlanan otomasyonlar, Search Console'un eşitlenen son görüntüsünden tıklama, gösterim, tıklama oranı, ortalama konum ve önceki aya göre değişim, en çok tıklanan arama ve sayfalar, son katalog denetimi puanı ve öne çıkan çalışmalar. Ay sınırları sitenin saat dilimine göre hesaplanır. Ajans markası tüm müşterilerde ortaktır; müşteri adı ve aya özel not her site için ayrıca kaydedilir. Rapor betik içermez ve panelin güvenlik başlıklarıyla (CSP, noindex, önbelleksiz) sunulur.

## Yapı ve doğrulama

- `frontend/`: React, TypeScript ve Vite arayüzü.
- `backend/`: FastAPI, kimlik doğrulama, site izolasyonu, içerik ve entegrasyon modelleri.
- `connectors/php` ve `connectors/node`: genel bağlayıcı örnekleri; demo bunları çalıştırmaz.
- `backend/demo.py`: yalnızca kurgusal başlangıç kayıtları.

```sh
cd frontend && npm run build
cd ..
python -m compileall -q backend
python -m pytest
(cd connectors/node && npm ci && npm test)
php connectors/php/self-test.php
```

Aynı kontroller her PR'da GitHub Actions ile çalışır (`.github/workflows/ci.yml`): Python 3.11 ve 3.13 testleri, ruff, frontend derlemesi, Node ve PHP bağlayıcı testleri ile `pip-audit` ve `npm audit` güvenlik denetimleri. Dependabot bağımlılık güncellemelerini haftalık olarak önerir.

Logo ve marka varlıkları EZAR.TR'ye aittir. Üçüncü taraf bağımlılıkların lisansları kendi koşullarıyla geçerlidir.
