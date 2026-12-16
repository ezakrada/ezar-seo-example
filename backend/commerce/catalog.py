"""Platformdan bağımsız ürün/kategori modeli ve katalog SEO denetimi.

Bağlayıcılar (Ticimax, IdeaSoft, örnek katalog) ham yanıtları bu modüldeki
``product``/``category`` sözlüklerine çevirir; denetim yalnızca bu normalize
edilmiş biçimle çalışır, böylece her kural tüm altyapılar için aynıdır.
"""
import re
from collections import defaultdict
from html import unescape

TURKISH_SLUG_CHARS = set("çğıöşüÇĞİÖŞÜ")
MAX_ITEMS = 20000

SEVERITY_WEIGHT = {"critical": 6, "warning": 3, "info": 1}
SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}

# Arama sonuçlarında kesilmeyi önlemek için yaygın kabul gören aralıklar.
TITLE_RANGE = (30, 65)
META_RANGE = (70, 160)
MIN_DESCRIPTION_CHARS = 300
MAX_SLUG_CHARS = 90

RULES = {
    "seo_title_missing": ("critical", "SEO başlığı eksik", "Arama sonucunda ürün adı otomatik başlık olarak görünür; marka ve ürün tipini içeren özgün bir başlık yazın."),
    "seo_title_short": ("warning", "SEO başlığı çok kısa", "Başlığı marka, ürün tipi ve ayırt edici özellikle 30–65 karakter aralığına getirin."),
    "seo_title_long": ("warning", "SEO başlığı çok uzun", "65 karakteri aşan başlıklar arama sonucunda kesilir; en önemli bilgiyi başa alın."),
    "meta_missing": ("critical", "Meta açıklama eksik", "Arama motoru açıklamayı sayfadan rastgele seçer; fayda ve harekete geçirici ifade içeren 70–160 karakterlik bir açıklama yazın."),
    "meta_short": ("warning", "Meta açıklama çok kısa", "Ürünün öne çıkan faydasını ve kargo/iade gibi güven unsurlarını ekleyin."),
    "meta_long": ("info", "Meta açıklama çok uzun", "160 karakteri aşan kısım arama sonucunda görünmez."),
    "description_missing": ("critical", "Ürün açıklaması yok", "Açıklaması olmayan ürün sayfaları ince içerik sayılır ve uzun kuyruklu aramalarda görünmez."),
    "description_thin": ("warning", "Ürün açıklaması yetersiz", "Kullanım alanı, ölçüler, malzeme, bakım ve sık sorulan sorularla açıklamayı en az 300 karaktere çıkarın."),
    "duplicate_title": ("critical", "Aynı SEO başlığını kullanan ürünler", "Her ürüne renk, beden veya model gibi ayırt edici bilgiyle benzersiz başlık verin."),
    "duplicate_meta": ("warning", "Aynı meta açıklamayı kullanan ürünler", "Şablon açıklamalar yerine ürüne özel açıklamalar yazın."),
    "duplicate_description": ("warning", "Kopya ürün açıklaması", "Aynı metin birden çok üründe tekrarlanıyor; üretici metnini özgünleştirin."),
    "image_missing": ("critical", "Ürün görseli yok", "Görselsiz ürünler Google Görseller ve alışveriş sonuçlarında görünmez; en az bir ana görsel ekleyin."),
    "image_few": ("info", "Görsel sayısı az", "Farklı açılardan en az 3 görsel dönüşümü ve görsel aramada görünürlüğü artırır."),
    "title_all_caps": ("warning", "Başlık tamamen büyük harf", "Büyük harfli başlıklar okunabilirliği düşürür ve pazaryerlerinde reddedilebilir; cümle düzeninde yazın."),
    "slug_turkish_chars": ("warning", "URL'de Türkçe karakter var", "ç, ğ, ı, ö, ş, ü karakterleri URL'de kodlanır ve paylaşımda bozulur; c, g, i, o, s, u kullanın."),
    "slug_quality": ("info", "URL yapısı iyileştirilebilir", "Küçük harf, tire ile ayrılmış ve 90 karakteri aşmayan kısa URL'ler tercih edin."),
    "brand_not_in_title": ("info", "Marka başlıkta yok", "Marka adıyla yapılan aramalarda görünmek için markayı SEO başlığının başına ekleyin."),
    "out_of_stock_indexed": ("info", "Stokta olmayan aktif ürün", "Kalıcı olarak satıştan kalkan ürünleri benzer ürüne 301 ile yönlendirin; geçici ise stok bilgisini ve alternatifleri gösterin."),
    "category_description_missing": ("warning", "Kategori açıklaması yok", "Kategori sayfalarına ürün listesinin altında 150–300 kelimelik rehber metin ekleyin."),
    "category_meta_missing": ("warning", "Kategori meta bilgileri eksik", "Kategori sayfaları genellikle en çok trafik alan sayfalardır; başlık ve açıklama yazın."),
    "duplicate_category_name": ("info", "Aynı adlı kategoriler", "Aynı ada sahip kategoriler birbiriyle yarışır; birleştirin veya ayırt edici ad verin."),
}


def tr_lower(value):
    """Türkçe büyük/küçük harf dönüşümü (I -> ı, İ -> i)."""
    return str(value or "").replace("I", "ı").replace("İ", "i").lower()


def plain_text(value):
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", str(value or ""), flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", unescape(text)).strip()


def slugify(value):
    table = str.maketrans({"ç": "c", "ğ": "g", "ı": "i", "ö": "o", "ş": "s", "ü": "u", "Ç": "c", "Ğ": "g", "İ": "i", "Ö": "o", "Ş": "s", "Ü": "u", "I": "i"})
    text = str(value or "").translate(table).lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:MAX_SLUG_CHARS]


def _text(value, limit):
    return plain_text(value)[:limit] if value not in (None, "") else ""


def _bool(value, default=True):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "hayir", "hayır", "passive", "pasif", "")
    return default


def product(*, id, name, url="", slug="", seo_title="", meta_description="", description="", brand="", sku="",
            images=0, categories=(), active=True, stock=None, price=None, currency="TRY", attributes=None):
    """Normalize edilmiş ürün kaydı. Tüm metinler düz metne çevrilip sınırlandırılır."""
    return {
        "id": str(id)[:100],
        "name": _text(name, 300),
        "url": str(url or "")[:2000],
        "slug": str(slug or "")[:300],
        "seoTitle": _text(seo_title, 300),
        "metaDescription": _text(meta_description, 1000),
        "description": _text(description, 20000),
        "brand": _text(brand, 120),
        "sku": str(sku or "")[:120],
        "imageCount": max(0, int(images)) if isinstance(images, (int, float)) and not isinstance(images, bool) else len(images or []),
        "categories": [str(item)[:200] for item in list(categories or [])[:20]],
        "active": _bool(active),
        "stock": stock if isinstance(stock, (int, float)) and not isinstance(stock, bool) else None,
        "price": price if isinstance(price, (int, float)) and not isinstance(price, bool) else None,
        "currency": str(currency or "TRY")[:3].upper(),
        "attributes": {str(k)[:60]: _text(v, 200) for k, v in list((attributes or {}).items())[:30]},
    }


def category(*, id, name, url="", slug="", parent_id=None, seo_title="", meta_description="", description="", active=True):
    return {
        "id": str(id)[:100],
        "name": _text(name, 200),
        "url": str(url or "")[:2000],
        "slug": str(slug or "")[:300],
        "parentId": str(parent_id)[:100] if parent_id not in (None, "", 0, "0") else None,
        "seoTitle": _text(seo_title, 300),
        "metaDescription": _text(meta_description, 1000),
        "description": _text(description, 20000),
        "active": _bool(active),
    }


def _ref(item):
    return {"id": item["id"], "name": item["name"], "url": item.get("url") or None}


def _slug_of(item):
    if item.get("slug"):
        return item["slug"]
    url = item.get("url") or ""
    return url.rstrip("/").rsplit("/", 1)[-1] if url else ""


def _is_all_caps(text):
    letters = [ch for ch in text if ch.isalpha()]
    return len(letters) >= 8 and all(ch.isupper() for ch in letters)


def _check_product(item, hits):
    if not item["active"]:
        return
    title = item["seoTitle"] or ""
    if not title:
        hits["seo_title_missing"].append(item)
    elif len(title) < TITLE_RANGE[0]:
        hits["seo_title_short"].append(item)
    elif len(title) > TITLE_RANGE[1]:
        hits["seo_title_long"].append(item)
    meta = item["metaDescription"]
    if not meta:
        hits["meta_missing"].append(item)
    elif len(meta) < META_RANGE[0]:
        hits["meta_short"].append(item)
    elif len(meta) > META_RANGE[1]:
        hits["meta_long"].append(item)
    if not item["description"]:
        hits["description_missing"].append(item)
    elif len(item["description"]) < MIN_DESCRIPTION_CHARS:
        hits["description_thin"].append(item)
    if item["imageCount"] == 0:
        hits["image_missing"].append(item)
    elif item["imageCount"] < 3:
        hits["image_few"].append(item)
    if _is_all_caps(item["name"]) or (title and _is_all_caps(title)):
        hits["title_all_caps"].append(item)
    slug = _slug_of(item)
    if slug:
        if any(ch in TURKISH_SLUG_CHARS for ch in slug):
            hits["slug_turkish_chars"].append(item)
        elif slug != slug.lower() or "_" in slug or "--" in slug or len(slug) > MAX_SLUG_CHARS:
            hits["slug_quality"].append(item)
    if item["brand"] and tr_lower(item["brand"]) not in tr_lower(title or item["name"]):
        hits["brand_not_in_title"].append(item)
    if item["stock"] is not None and item["stock"] <= 0:
        hits["out_of_stock_indexed"].append(item)


def _duplicates(items, field, code, hits, minimum=1):
    groups = defaultdict(list)
    for item in items:
        value = tr_lower(item.get(field) or "").strip()
        if item["active"] and len(value) >= minimum:
            groups[value].append(item)
    for group in groups.values():
        if len(group) > 1:
            hits[code].extend(group)


def audit(products, categories=()):
    """Katalog SEO denetimi. Sorunları kurala göre gruplanmış, önem sırasıyla döndürür."""
    products = list(products)[:MAX_ITEMS]
    categories = list(categories)[:MAX_ITEMS]
    hits = defaultdict(list)
    for item in products:
        _check_product(item, hits)
    _duplicates(products, "seoTitle", "duplicate_title", hits)
    _duplicates(products, "metaDescription", "duplicate_meta", hits)
    _duplicates(products, "description", "duplicate_description", hits, minimum=80)
    for item in categories:
        if not item["active"]:
            continue
        if not item["description"]:
            hits["category_description_missing"].append(item)
        if not item["seoTitle"] or not item["metaDescription"]:
            hits["category_meta_missing"].append(item)
    names = defaultdict(list)
    for item in categories:
        if item["active"] and item["name"]:
            names[(tr_lower(item["name"]), item.get("parentId"))].append(item)
    for group in names.values():
        if len(group) > 1:
            hits["duplicate_category_name"].extend(group)

    issues = []
    for code, items in hits.items():
        severity, title, recommendation = RULES[code]
        unique = list({item["id"]: item for item in items}.values())
        issues.append({"code": code, "severity": severity, "title": title, "recommendation": recommendation,
                       "count": len(unique), "items": [_ref(item) for item in unique[:50]], "truncated": len(unique) > 50})
    issues.sort(key=lambda issue: (SEVERITY_ORDER[issue["severity"]], -issue["count"], issue["code"]))

    active_products = [item for item in products if item["active"]]
    active_categories = [item for item in categories if item["active"]]
    checked = len(active_products) + len(active_categories)
    per_record = defaultdict(int)
    for code, items in hits.items():
        for record_id in {item["id"] for item in items}:
            per_record[record_id] += SEVERITY_WEIGHT[RULES[code][0]]
    # Her kayıt en fazla 10 ceza puanı alır; puan kayıtların ortalama sağlığını gösterir,
    # tek bir çok sorunlu ürün tüm kataloğu sıfırlamaz.
    penalty = sum(min(10, value) for value in per_record.values())
    score = None if not checked else max(0, round(100 - 10 * penalty / checked))
    by_severity = {level: sum(issue["count"] for issue in issues if issue["severity"] == level) for level in SEVERITY_ORDER}
    complete = {
        "seoTitle": _ratio(active_products, lambda p: TITLE_RANGE[0] <= len(p["seoTitle"]) <= TITLE_RANGE[1]),
        "metaDescription": _ratio(active_products, lambda p: META_RANGE[0] <= len(p["metaDescription"]) <= META_RANGE[1]),
        "description": _ratio(active_products, lambda p: len(p["description"]) >= MIN_DESCRIPTION_CHARS),
        "images": _ratio(active_products, lambda p: p["imageCount"] >= 1),
    }
    return {
        "summary": {"products": len(products), "activeProducts": len(active_products), "categories": len(categories),
                    "score": score, "bySeverity": by_severity, "completeness": complete},
        "issues": issues,
        "limitations": ["Denetim, platform API'sinin döndürdüğü alanlarla sınırlıdır; canlı sayfadaki şablon başlıkları ve yapısal veri ayrıca taranmalıdır.",
                        "Karakter aralıkları yaygın arama motoru görünümüne göre seçilmiştir; kesin piksel genişliği cihaza göre değişir."],
    }


def _ratio(items, test):
    return round(sum(1 for item in items if test(item)) / len(items), 3) if items else None
