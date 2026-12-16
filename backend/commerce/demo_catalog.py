"""Örnek kip için tamamen kurgusal katalog. Gerçek mağaza veya ürün içermez."""
from . import catalog

STORE = "https://store.example.test"
_LONG = ("Bu kurgusal ürün, EZAR.TR örnek çalışma alanında katalog denetimini göstermek için hazırlanmıştır. "
         "Gerçek bir ürünü, markayı veya fiyatı temsil etmez. Açıklama; kullanım alanı, malzeme, ölçüler, bakım "
         "önerileri ve sık sorulan sorular gibi iyi bir ürün sayfasında bulunması gereken bölümleri örnekler.")
_KUPA = ("Örnek Seramik Kupa, 350 ml hacmiyle sabah kahvesi ve bitki çayı için tasarlanmış kurgusal bir üründür. "
         "Kalın seramik gövdesi içeceği uzun süre sıcak tutar; sırlı yüzeyi leke tutmaz ve bulaşık makinesinde yıkanabilir. "
         "Mikrodalgada ısıtmaya uygundur. Ölçüler: 9 cm çap, 10 cm yükseklik. Bakım: aşındırıcı sünger kullanmayın. "
         "Sık sorulan sorular: Kulp dayanıklı mıdır? Evet, gövdeyle birlikte tek parça pişirilir.")


def load():
    products = [
        catalog.product(id="P-1001", name="Örnek Seramik Kupa 350 ml", url=STORE + "/urun/ornek-seramik-kupa-350-ml", slug="ornek-seramik-kupa-350-ml",
                        seo_title="Örnek Marka Seramik Kupa 350 ml | Bulaşık Makinesinde Yıkanabilir",
                        meta_description="350 ml seramik kupa; bulaşık makinesi ve mikrodalga uyumlu, kurgusal örnek ürün. Aynı gün kargo ve 14 gün iade.",
                        description=_KUPA, brand="Örnek Marka", sku="ORN-KUPA-350", images=4, categories=["Mutfak", "Kupalar"], stock=25, price=149.9,
                        attributes={"Hacim": "350 ml", "Malzeme": "Seramik", "Renk": "Beyaz"}),
        catalog.product(id="P-1002", name="ÖRNEK ÇELİK TERMOS 500 ML", url=STORE + "/urun/örnek-çelik-termos", slug="örnek-çelik-termos",
                        seo_title="Termos", meta_description="", description="Paslanmaz çelik termos.", brand="Örnek Marka",
                        sku="ORN-TRM-500", images=1, categories=["Mutfak"], stock=0, price=389.0, attributes={"Hacim": "500 ml"}),
        catalog.product(id="P-1003", name="Örnek Bambu Kesme Tahtası", url=STORE + "/urun/Ornek_Bambu_Kesme_Tahtasi", slug="Ornek_Bambu_Kesme_Tahtasi",
                        seo_title="Örnek Mağaza - Mutfak Ürünleri", meta_description="Örnek mağazada mutfak ürünleri.",
                        description=_LONG, brand="", sku="ORN-BMB-01", images=0, categories=["Mutfak"], stock=12, price=219.5),
        catalog.product(id="P-1004", name="Örnek Bambu Kesme Tahtası Büyük", url=STORE + "/urun/ornek-bambu-kesme-tahtasi-buyuk", slug="ornek-bambu-kesme-tahtasi-buyuk",
                        seo_title="Örnek Mağaza - Mutfak Ürünleri", meta_description="Örnek mağazada mutfak ürünleri.",
                        description=_LONG, brand="Örnek Marka", sku="ORN-BMB-02", images=3, categories=["Mutfak"], stock=4, price=279.5),
        catalog.product(id="P-1005", name="Örnek Pamuklu Mutfak Önlüğü", url=STORE + "/urun/ornek-pamuklu-mutfak-onlugu", slug="ornek-pamuklu-mutfak-onlugu",
                        seo_title="Örnek Marka Pamuklu Mutfak Önlüğü, Ayarlanabilir Boyun Askılı, Cepli, Lekeye Dayanıklı Kumaş ve Hediye Paketi",
                        meta_description="Ayarlanabilir askılı, cepli ve lekeye dayanıklı pamuklu mutfak önlüğü. Kurgusal örnek ürün.",
                        description="", brand="Örnek Marka", sku="ORN-ONL-01", images=2, categories=["Tekstil"], stock=40, price=129.0),
    ]
    categories = [
        catalog.category(id="C-1", name="Mutfak", url=STORE + "/kategori/mutfak", slug="mutfak", seo_title="Mutfak Ürünleri | Örnek Mağaza",
                         meta_description="Kupa, termos ve kesme tahtası gibi kurgusal mutfak ürünleri.", description=_LONG + " Kategori rehberi."),
        catalog.category(id="C-2", name="Kupalar", url=STORE + "/kategori/kupalar", slug="kupalar", parent_id="C-1"),
        catalog.category(id="C-3", name="Tekstil", url=STORE + "/kategori/tekstil", slug="tekstil", seo_title="Tekstil", meta_description=""),
    ]
    return {"products": products, "categories": categories, "truncated": False}
