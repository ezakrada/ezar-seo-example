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
