"""Pazaryeri ürün içeriği: kurallara uygun başlık/açıklama önerisi ve doğrulama.

Sınırlar sektör kaynaklarından alınmış varsayılanlardır; pazaryerleri kurallarını
sık değiştirir. Her site kendi satıcı panelinde gördüğü değerlerle bu sınırları
``PUT /api/sites/{id}/commerce/marketplace/rules`` üzerinden güncelleyebilir.
Üretilen metinler taslaktır ve hiçbir pazaryerine gönderilmez.
"""
import re
import unicodedata
from collections import Counter

from .catalog import plain_text, tr_lower

PROFILES = {
    "trendyol": {"name": "Trendyol", "titleMin": 20, "titleMax": 100, "titleIdealMin": 60, "titleIdealMax": 80, "descriptionMin": 150,
                 "source": "Trendyol satıcı içerik kılavuzu (sektör kaynaklarına göre)"},
    "hepsiburada": {"name": "Hepsiburada", "titleMin": 30, "titleMax": 150, "titleIdealMin": 50, "titleIdealMax": 110, "descriptionMin": 150,
                    "source": "Hepsiburada ürün içerik kuralları (sektör kaynaklarına göre)"},
    "n11": {"name": "n11", "titleMin": 20, "titleMax": 100, "titleIdealMin": 40, "titleIdealMax": 90, "descriptionMin": 120,
            "source": "Resmî üst sınır yayımlanmadı; uygulamada ~100 karakter kullanılır"},
    "amazon_tr": {"name": "Amazon.com.tr", "titleMin": 20, "titleMax": 75, "titleIdealMin": 40, "titleIdealMax": 75, "descriptionMin": 200,
                  "source": "Amazon Seller Central başlık kuralı; 27.07.2026'dan itibaren 75 karakter (sektör kaynaklarına göre)"},
}
LIMIT_KEYS = ("titleMin", "titleMax", "titleIdealMin", "titleIdealMax", "descriptionMin")
PROMO_PHRASES = ("ücretsiz kargo", "bedava kargo", "kargo bedava", "en ucuz", "en uygun fiyat", "son fiyat", "indirim", "indirimli",
                 "kampanya", "kampanyalı", "fırsat", "promosyon", "hediyeli", "stokta", "orijinal ürün", "%100 orijinal", "yeni sezon",
                 "çok satan", "en iyi", "garantili")
COMPARISON_PHRASES = ("muadili", "muadil", "yerine kullanılabilir", "orijinaline göre", "rakip", "benzeri", "replika", "kopya")
ABBREVIATIONS = {"led", "usb", "hdmi", "ssd", "hdd", "ram", "gb", "tb", "mb", "ml", "cm", "mm", "kg", "xl", "xxl", "xs", "uv", "ups",
                 "pvc", "abs", "rgb", "lcd", "oled", "wifi", "tv", "ac", "dc", "ce", "tse", "iso", "bpa", "eva", "pu", "spf", "ipl"}
ALLOWED_SYMBOLS = set("+%&/-.,()'\":×")
STOPWORDS = {"ve", "ile", "için", "de", "da", "bir", "the", "and", "for"}
ATTRIBUTE_HINTS = ("renk", "beden", "numara", "hacim", "kapasite", "ölçü", "boyut", "materyal", "malzeme", "model", "adet", "ağırlık")

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_URL = re.compile(r"(https?://|www\.)\S+|\b[\w-]+\.(com|net|org|com\.tr|tr)\b", re.I)
_PHONE = re.compile(r"(\+?90[\s-]?)?\(?0?\d{3}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}")
_WORD = re.compile(r"[^\W_]+(?:[-'][^\W_]+)*", re.U)

SEVERITY = {"error": 0, "warning": 1, "info": 2}


class MarketplaceError(ValueError):
    pass


def profiles(overrides=None):
    """Varsayılan sınırları siteye özel geçersiz kılmalarla birleştirir."""
    result = {}
    for key, base in PROFILES.items():
        merged = {**base, **{name: value for name, value in (overrides or {}).get(key, {}).items() if name in LIMIT_KEYS}}
        merged["customized"] = bool((overrides or {}).get(key))
        result[key] = merged
    return result


def clean_overrides(payload):
    """Kullanıcının girdiği sınırları doğrular; yalnızca sayısal, tutarlı değerler kabul edilir."""
    if not isinstance(payload, dict):
        raise MarketplaceError("Sınırlar nesne olarak gönderilmelidir.")
    cleaned = {}
    for market, values in payload.items():
        if market not in PROFILES:
            raise MarketplaceError(f"Bilinmeyen pazaryeri: {market}")
        if not isinstance(values, dict) or set(values) - set(LIMIT_KEYS):
            raise MarketplaceError(f"{PROFILES[market]['name']} için yalnızca {', '.join(LIMIT_KEYS)} alanları değiştirilebilir.")
        limits = {}
        for name, value in values.items():
            if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 5000:
                raise MarketplaceError(f"{PROFILES[market]['name']} {name} 0 ile 5000 arasında tam sayı olmalıdır.")
            limits[name] = value
        merged = {**{key: PROFILES[market][key] for key in LIMIT_KEYS}, **limits}
        if not merged["titleMin"] <= merged["titleIdealMin"] <= merged["titleIdealMax"] <= merged["titleMax"]:
            raise MarketplaceError(f"{PROFILES[market]['name']} için başlık sınırları en az ≤ ideal en az ≤ ideal en çok ≤ en çok sırasında olmalıdır.")
        if limits:
            cleaned[market] = limits
    return cleaned


def _tr_upper(value):
    return str(value).replace("i", "İ").replace("ı", "I").upper()


def _title_word(word):
    lower = tr_lower(word)
    return _tr_upper(lower[:1]) + lower[1:] if lower else word


def _is_shouting(word):
    letters = [ch for ch in word if ch.isalpha()]
    return len(letters) >= 4 and all(ch.isupper() for ch in letters) and tr_lower(word) not in ABBREVIATIONS and not any(ch.isdigit() for ch in word)


def _symbols(text):
    found = []
    for ch in text:
        category = unicodedata.category(ch)
        if (category.startswith("S") or category in ("Co", "Cs") or ch in "!?*#@$€₺|~^<>[]{}") and ch not in ALLOWED_SYMBOLS:
            found.append(ch)
    return sorted(set(found))


def _contains(text, phrases):
    lowered = " " + re.sub(r"\s+", " ", tr_lower(text)) + " "
    return [phrase for phrase in phrases if re.search(r"(?<![\w%])" + re.escape(phrase) + r"(?!\w)", lowered)]


def _repeated(text):
    words = [tr_lower(word) for word in _WORD.findall(text)]
    counts = Counter(word for word in words if len(word) >= 3 and word not in STOPWORDS and not word.isdigit())
    return sorted(word for word, count in counts.items() if count > 2)


def _issue(code, severity, message):
    return {"code": code, "severity": severity, "message": message}


def validate(market, title, description="", brand="", limits=None):
    """Başlık ve açıklamayı pazaryeri kurallarına göre denetler; puan ve sorun listesi döndürür."""
    if market not in PROFILES:
        raise MarketplaceError("Pazaryeri trendyol, hepsiburada, n11 veya amazon_tr olmalıdır.")
    rules = (limits or profiles())[market]
    title = re.sub(r"\s+", " ", str(title or "")).strip()
    description = plain_text(description)
    issues = []
    length = len(title)
    if not title:
        issues.append(_issue("title_missing", "error", "Ürün başlığı boş."))
    elif length < rules["titleMin"]:
        issues.append(_issue("title_short", "error", f"Başlık {length} karakter; en az {rules['titleMin']} olmalı."))
    elif length > rules["titleMax"]:
        issues.append(_issue("title_long", "error", f"Başlık {length} karakter; en çok {rules['titleMax']} olabilir."))
    elif not rules["titleIdealMin"] <= length <= rules["titleIdealMax"]:
        issues.append(_issue("title_not_ideal", "warning", f"Başlık {length} karakter; önerilen aralık {rules['titleIdealMin']}–{rules['titleIdealMax']}."))
    promo = _contains(title, PROMO_PHRASES)
    if promo:
        issues.append(_issue("title_promo", "error", "Başlıkta kampanya veya fiyat ifadesi var: " + ", ".join(promo) + "."))
    symbols = _symbols(title)
    if symbols:
        issues.append(_issue("title_symbols", "error", "Başlıkta emoji veya özel simge var: " + " ".join(symbols)))
    in_title = [name for name, pattern in (("e-posta", _EMAIL), ("web adresi", _URL), ("telefon", _PHONE)) if pattern.search(title)]
    if in_title:
        issues.append(_issue("title_contact", "error", "Başlıkta iletişim bilgisi var (" + ", ".join(in_title) + ")."))
    repeated = _repeated(title)
    if repeated:
        issues.append(_issue("title_repeated", "warning", "Başlıkta ikiden fazla tekrar eden kelime: " + ", ".join(repeated) + "."))
    shouting = [word for word in _WORD.findall(title) if _is_shouting(word)]
    if shouting:
        issues.append(_issue("title_caps", "warning", "Tamamı büyük harfle yazılmış kelimeler: " + ", ".join(shouting[:6]) + "."))
    if brand and title and not tr_lower(title).startswith(tr_lower(brand)):
        issues.append(_issue("title_brand_first", "info", "Pazaryerleri başlığın marka adıyla başlamasını önerir."))
    if not description:
        issues.append(_issue("description_missing", "error", "Ürün açıklaması boş."))
    elif len(description) < rules["descriptionMin"]:
        issues.append(_issue("description_short", "warning", f"Açıklama {len(description)} karakter; en az {rules['descriptionMin']} önerilir."))
    contact = [name for name, pattern in (("e-posta", _EMAIL), ("web adresi", _URL), ("telefon", _PHONE)) if pattern.search(description)]
    if contact:
        issues.append(_issue("description_contact", "error", "Açıklamada iletişim bilgisi var (" + ", ".join(contact) + "); pazaryerleri bunu yasaklar."))
    if _contains(description, PROMO_PHRASES):
        issues.append(_issue("description_promo", "warning", "Açıklamada kampanya veya fiyat ifadesi var; bunlar pazaryeri kampanya alanlarında yönetilmeli."))
    comparison = _contains(description, COMPARISON_PHRASES) + _contains(title, COMPARISON_PHRASES)
    if comparison:
        issues.append(_issue("comparison", "error", "Başka markayla karşılaştırma veya muadil ifadesi var: " + ", ".join(sorted(set(comparison))) + "."))
    issues.sort(key=lambda issue: SEVERITY[issue["severity"]])
    penalty = sum({"error": 25, "warning": 10, "info": 3}[issue["severity"]] for issue in issues)
    return {"marketplace": market, "titleLength": length, "descriptionLength": len(description), "score": max(0, 100 - penalty),
            "ready": not any(issue["severity"] == "error" for issue in issues), "issues": issues}


def _strip_phrases(text, phrases):
    for phrase in sorted(phrases, key=len, reverse=True):
        text = re.sub(r"(?i)(?<![\w%])" + re.escape(phrase) + r"(?!\w)", " ", text)
        text = re.sub(r"(?<![\w%])" + re.escape(_tr_upper(phrase)) + r"(?!\w)", " ", text)
    return text


def clean_title_text(text):
    text = plain_text(text)
    text = "".join(" " if ch in _symbols(ch) else ch for ch in text)
    text = _strip_phrases(text, PROMO_PHRASES + COMPARISON_PHRASES)
    words, seen = [], Counter()
    for word in text.split():
        key = tr_lower(word.strip(",.-"))
        if key and key not in STOPWORDS:
            seen[key] += 1
            if seen[key] > 1 and len(key) >= 3:
                continue
        words.append(_title_word(word) if _is_shouting(word) else word)
    return re.sub(r"\s+([,.)])", r"\1", " ".join(words)).strip(" ,.-")


def _fit(parts, maximum):
    title = ""
    for part in parts:
        candidate = (title + " " + part).strip() if title else part
        if len(candidate) <= maximum:
            title = candidate
        elif not title:
            title = candidate[:maximum].rsplit(" ", 1)[0]
    return title


def _attributes(product):
    picked = []
    for key, value in (product.get("attributes") or {}).items():
        if value and any(hint in tr_lower(key) for hint in ATTRIBUTE_HINTS):
            picked.append((key, clean_title_text(value)))
    return picked[:4]


def suggest(product, market, limits=None):
    """Mevcut ürün bilgisinden pazaryerine uygun başlık ve açıklama taslağı üretir (yapay zekâ kullanmaz)."""
    rules = (limits or profiles())[market]
    brand = clean_title_text(product.get("brand") or "")
    name = clean_title_text(product.get("name") or product.get("seoTitle") or "")
    if brand and tr_lower(name).startswith(tr_lower(brand)):
        name = name[len(brand):].strip(" -")
    attributes = _attributes(product)
    existing = tr_lower(name)
    extras = [value for _, value in attributes if value and tr_lower(value) not in existing]
    title = _fit([part for part in [brand, name, *extras] if part], rules["titleMax"])
    # İletişim, kampanya veya karşılaştırma içeren cümleler parça bırakmamak için tümüyle çıkarılır.
    sentences = re.split(r"(?<=[.!?])\s+", plain_text(product.get("description") or ""))
    kept = [sentence for sentence in sentences if sentence and not any(pattern.search(sentence) for pattern in (_EMAIL, _URL, _PHONE))
            and not _contains(sentence, PROMO_PHRASES + COMPARISON_PHRASES)]
    body = " ".join(kept).strip()
    lines = [body] if body else []
    if attributes:
        lines.append("Ürün özellikleri:")
        lines.extend(f"- {key}: {value}" for key, value in attributes)
    if product.get("sku"):
        lines.append(f"- Stok kodu: {product['sku']}")
    description = "\n".join(lines)
    notes = []
    if len(title) < rules["titleIdealMin"]:
        notes.append("Başlık kısa kaldı; ürün tipi, renk, ölçü veya kullanım alanı gibi ayırt edici bilgileri ekleyin.")
    if len(plain_text(description)) < rules["descriptionMin"]:
        notes.append("Açıklama kısa; kullanım alanı, malzeme, ölçüler ve bakım bilgisini ekleyin.")
    return {"title": title, "description": description, "notes": notes}


def preview(product, markets=None, limits=None):
    limits = limits or profiles()
    markets = markets or list(PROFILES)
    results = []
    for market in markets:
        if market not in PROFILES:
            raise MarketplaceError(f"Bilinmeyen pazaryeri: {market}")
        draft = suggest(product, market, limits)
        rules = limits[market]
        results.append({
            "marketplace": market, "name": rules["name"], "source": rules["source"], "customized": rules.get("customized", False),
            "limits": {key: rules[key] for key in LIMIT_KEYS},
            "current": validate(market, product.get("name") or "", product.get("description") or "", product.get("brand") or "", limits),
            "suggestion": {**draft, "validation": validate(market, draft["title"], draft["description"], product.get("brand") or "", limits)},
        })
    return {"productId": product.get("id"), "productName": product.get("name"), "results": results,
            "notice": "Taslak önerilerdir; pazaryerine gönderilmez. Kategoriye özel kuralları satıcı panelinizde doğrulayın."}
