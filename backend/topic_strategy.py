"""Source-bound project topic memory; no model calls, ranking claims or publishing.

prepare reserves one brief per run. The caller researches that question, validates
the brief again before generation, and calls generated_commit inside the content
INSERT transaction. A topic is an editorial question, not a permanently consumed
source URL. Current-market angles require separately retrieved external evidence.
"""
import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, urljoin

from . import evidence, profiling
from .db import db, dump, now
from .editorial_quality import has_encoding_damage

MAX_TOPICS = 240
MAX_BRIEF_BYTES = 8192
MAX_CLUSTERS = 24
MAX_OBSERVED_LOCATIONS = 80
INTENTS = ("category", "informational", "commercial", "product", "local")
DEFAULT_CONFIG = {"enabled": True, "targetMarkets": ["Türkiye", "global"], "localEnabled": True}
ANGLES = (
    ("category", "scope", "{cluster}: türler ve ihtiyaçlara göre kapsam", "{cluster}: types, needs and scope"),
    ("informational", "planning", "{cluster} için karar vermeden önce hangi sorular cevaplanmalı?", "What should be clarified before planning {cluster}?"),
    ("commercial", "comparison", "{cluster}: seçenekleri karşılaştırmak için karar ölçütleri", "{cluster}: a framework for comparing options"),
    ("informational", "terms", "{cluster}: temel kavramlar ve sık karıştırılan ayrımlar", "{cluster}: key terms and commonly confused distinctions"),
    ("product", "fit", "{cluster}: kullanım ihtiyacına uygunluk nasıl değerlendirilir?", "How can {cluster} be evaluated against actual needs?"),
    ("commercial", "brief", "{cluster} için teklif veya satın alma kapsamı nasıl hazırlanır?", "How should a purchase or project brief for {cluster} be prepared?"),
    ("informational", "market_context", "{cluster}: Türkiye ve dünyadaki gelişmeleri değerlendirirken hangi kaynaklar izlenmeli?", "{cluster}: which sources help assess domestic and global developments?"),
)


def init_schema():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS topic_strategy_config(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,data TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS editorial_topics(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,topic_key TEXT NOT NULL,intent TEXT NOT NULL,cluster TEXT NOT NULL,state TEXT NOT NULL,data TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,UNIQUE(site_id,topic_key));
        CREATE INDEX IF NOT EXISTS editorial_topics_project ON editorial_topics(site_id,state,intent);
        CREATE TABLE IF NOT EXISTS editorial_topic_reservations(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,run_id TEXT NOT NULL,topic_id TEXT NOT NULL REFERENCES editorial_topics(id),state TEXT NOT NULL,data TEXT NOT NULL,content_id TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,PRIMARY KEY(site_id,run_id));
        """)


def _hash(value):
    return hashlib.sha256(dump(value).encode("utf-8")).hexdigest()


def _site_fingerprint(site,language):
    values = [site["id"],site.get("url"),site.get("name"),site.get("locations",[]),language]
    if site.get("ownerConfirmedServiceArea"):
        values.append(site["ownerConfirmedServiceArea"])
    return _hash(values)


def _config(con, site_id):
    row = con.execute("SELECT data FROM topic_strategy_config WHERE site_id=?", (site_id,)).fetchone()
    return {**DEFAULT_CONFIG, **(json.loads(row["data"]) if row else {})}


def _site(con, site_id):
    row = con.execute("SELECT data FROM sites WHERE id=?", (site_id,)).fetchone()
    if not row:
        raise ValueError("Proje bulunamadı.")
    return {**json.loads(row["data"]), "id": site_id}


def configure(site_id, payload):
    if not isinstance(payload, dict) or set(payload)-set(DEFAULT_CONFIG):
        raise ValueError("Konu stratejisi ayarları geçersiz.")
    init_schema()
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        _site(con, site_id)
        config = _config(con, site_id)
        for key in ("enabled", "localEnabled"):
            if key in payload:
                if not isinstance(payload[key], bool):
                    raise ValueError("Konu stratejisi seçimi açık veya kapalı olmalıdır.")
                config[key] = payload[key]
        if "targetMarkets" in payload:
            markets = payload["targetMarkets"]
            if not isinstance(markets, list) or len(markets)>4 or any(not isinstance(value, str) or not 2<=len(value.strip())<=60 or re.search(r"[<>\r\n]|https?://", value) for value in markets):
                raise ValueError("En fazla dört bilgi araştırması pazarı belirtin.")
            config["targetMarkets"] = list(dict.fromkeys(value.strip() for value in markets))
        con.execute("INSERT INTO topic_strategy_config(site_id,data,updated_at) VALUES(?,?,?) ON CONFLICT(site_id) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at", (site_id,dump(config),now()))
    return report(site_id)


def _source_digest(page):
    meta = page.get("meta") if isinstance(page.get("meta"),dict) else {}
    proof = meta.get("authenticatedCatalogText") if isinstance(meta.get("authenticatedCatalogText"),dict) else {}
    # Observation timestamps/current flags change during refresh without a
    # change in facts. Their underlying identity/text do affect this fence.
    values = [page["url"],page.get("title"),page.get("text"),page.get("type"),page.get("active",True),meta.get("h1"),meta.get("h2"),meta.get("contentHeadings"),meta.get("serviceItems"),meta.get("description"),meta.get("language"),meta.get("canonical"),meta.get("robots"),proof.get("text"),proof.get("recordId"),proof.get("configuration")]
    scoped = []
    for fact in meta.get("structuredFacts",[]) if isinstance(meta.get("structuredFacts"),list) else []:
        if not isinstance(fact,dict) or fact.get("field") not in ("services","locations"):
            continue
        try:
            node = json.loads(fact.get("excerpt",""))
        except (TypeError,ValueError):
            node = {}
        scoped.append([fact.get("field"),fact.get("value"),fact.get("serviceArea"),{key:node.get(key) for key in ("@type","name","url","provider","areaServed")} if isinstance(node,dict) else {}])
    if scoped:
        values.append(scoped)
    return _hash(values)


def _proof_text(page):
    meta = page.get("meta") if isinstance(page.get("meta"),dict) else {}
    categories = [meta[key] for key in ("categories","category","productCategory") if isinstance(meta.get(key),(str,list,dict))]
    headings = (meta.get("h2") if isinstance(meta.get("h2"),list) else [])+(meta.get("contentHeadings") if isinstance(meta.get("contentHeadings"),list) else [])
    return profiling.page_corpus(page)+"\n"+dump(categories)+"\n"+"\n".join(value for value in headings if isinstance(value,str))


def _generic_heading(value):
    return profiling.norm(value) in {"hizmetler","hizmetlerimiz","ürünler","ürünlerimiz","urunler","urunlerimiz","kategoriler","tüm ürünler","services","our services","products","our products","all products","categories"}


def _service_heading(value,page):
    text = profiling.norm(value)
    meaningful = not _generic_heading(value) and 2<=len(text.split())<=6 and not re.search(r"[?!:]|\b(?:güvence|guvence|standart|sunulanlar|neden|nasıl|nasil|bulalım|bulalim|başlayın|baslayin|iletişim|iletisim|teklif|sorular|avantajlar|teslimatlar|contact|benefits|questions|started)\b",text)
    native = evidence.catalog_description(page)
    if native:
        # Observed headings must also match a real native service-row prefix.
        # This rejects adjacent benefit cards (insurance/GPS/24h support) while
        # preserving actual service names; it never invents a heading from prose.
        meaningful = meaningful and any(profiling.norm(line).startswith(text+" ") or profiling.norm(line)==text for line in native.splitlines())
    return meaningful


def _label(page):
    meta = page.get("meta") if isinstance(page.get("meta"),dict) else {}
    names = meta.get("h1") if isinstance(meta.get("h1"),list) else []
    candidates = [re.split(r"\s+[|•–—]\s+",str(name),maxsplit=1)[0].strip()[:180] for name in names+[page.get("title", "")] if isinstance(name,str) and name.strip()]
    return next((name for name in candidates if not _generic_heading(name)),candidates[0] if candidates else "")


def _brand_words(products):
    words = set()
    def add(value):
        if isinstance(value,dict):
            value = value.get("name")
        if isinstance(value,str):
            words.update(profiling.norm(word) for word in re.findall(r"[^\W\d_]+",value,re.UNICODE))
    for page in products:
        meta = page.get("meta") if isinstance(page.get("meta"),dict) else {}
        add(meta.get("brand"));add(meta.get("manufacturer"))
        for fact in meta.get("structuredFacts",[]) if isinstance(meta.get("structuredFacts"),list) else []:
            if not isinstance(fact,dict) or fact.get("field")!="products":
                continue
            try:
                product = json.loads(fact.get("excerpt",""))
                if isinstance(product,dict):
                    add(product.get("brand"));add(product.get("manufacturer"))
            except (ValueError,TypeError):
                continue
    return words


def _family_phrase(words,brands):
    """Reject descriptive fragments, without a product/category noun whitelist.

    These are generic colour, material and promotional qualifiers. Explicit
    catalogue categories are unaffected; the guard applies only to inferred
    adjacent title phrases whose final word must name more than an attribute.
    """
    terms = [profiling.norm(word) for word in words]
    descriptors = {"yeşil","yesil","mavi","siyah","beyaz","kırmızı","kirmizi","bordo","sarı","sari","gri","green","blue","black","white","red","grey","gray","metal","plastik","plastic","çelik","celik","steel","kompakt","compact","ağır","agir","heavy","duty","yüksek","yuksek","high","güçlü","guclu","powerful","ultra","premium","uzun","long","güç","guc","power","performans","performance","kapasite","capacity","tork","torque","hız","hiz","speed"}
    descriptors.update({"gücü","gucu","hızı","hizi","çapı","capi","alanı","alani","genişliği","genisligi","yüksekliği","yuksekligi","uzunluğu","uzunlugu","bağlantısı","baglantisi"})
    if set(terms).intersection({"metre","meter","metres","litre","litres","watt","volt","ampere","inch"}):
        return False
    if terms[0] in {"başlıklı","baslikli","girişli","girisli","çıkışlı","cikisli","ayarlı","ayarli","kademeli","modlu","fonksiyonlu"}:
        return False
    if terms[-1] in descriptors or re.search(r"(?:lı|li|lu|lü|sız|siz|suz|süz)$",terms[-1]):
        return False
    if not any(term not in descriptors and term not in brands for term in terms):
        return False
    if terms[-1] in {"set","seti","kit"} and all(term in descriptors|brands or re.search(r"(?:lı|li|lu|lü|sız|siz|suz|süz)$",term) for term in terms[:-1]):
        return False
    if all(term in descriptors|brands|{"hizmet","motor","engine","service"} for term in terms):
        return False
    return True


def _origin(value):
    try:
        parsed = urlsplit(value)
        return (parsed.scheme.casefold(),(parsed.hostname or "").casefold(),parsed.port)
    except (TypeError,ValueError):
        return None


def _service_nodes(page):
    """Read a Service's own scope, never an Organization's blanket geography."""
    meta = page.get("meta") if isinstance(page.get("meta"),dict) else {}
    clean = {**page,"meta":{**meta,"structuredFacts":[]}}
    prose = profiling.page_corpus(clean)
    headings = [str(page.get("title") or "")]+[str(value) for value in (meta.get("h1") if isinstance(meta.get("h1"),list) else []) if isinstance(value,str)]
    seen = set()
    for fact in meta.get("structuredFacts",[]) if isinstance(meta.get("structuredFacts"),list) else []:
        if not isinstance(fact,dict) or fact.get("field") not in ("services","locations"):
            continue
        try:
            node = json.loads(fact.get("excerpt",""))
        except (TypeError,ValueError):
            continue
        if not isinstance(node,dict):
            continue
        kinds = node.get("@type",[])
        kinds = [kinds] if isinstance(kinds,str) else kinds if isinstance(kinds,list) else []
        name = node.get("name")
        if not {str(kind).rsplit("/",1)[-1] for kind in kinds}.intersection({"Service","Offer"}) or not isinstance(name,str) or not 3<=len(name.strip())<=180 or has_encoding_damage(name):
            continue
        words = [word for word in re.findall(r"[^\W_]+",profiling.norm(name),re.UNICODE) if word not in ("ve","and")]
        heading_match = len(words)>=2 and any(re.search(r"\b"+r"\b.{0,32}?\b".join(re.escape(word) for word in words)+r"\b",profiling.norm(heading)) for heading in headings)
        if profiling.norm(name) not in profiling.norm(prose) and not heading_match:
            continue
        if node.get("url") and (not isinstance(node["url"],str) or node["url"].rstrip("/")!=page["url"].rstrip("/")):
            continue
        provider = node.get("provider")
        if isinstance(provider,dict):
            owner = provider.get("url") or provider.get("@id")
            if isinstance(owner,str) and _origin(urljoin(page["url"],owner))!=_origin(page["url"]):
                continue
        key = _hash(node)
        if key not in seen:
            seen.add(key)
            yield node


def _location_priority(location,pages,cluster=""):
    rank = 1
    home_scope = False
    for page in pages:
        addresses = []
        for fact in (page.get("meta") or {}).get("structuredFacts",[]):
            if not isinstance(fact,dict) or fact.get("field")!="name":
                continue
            try:
                owner = json.loads(fact.get("excerpt",""))
            except (TypeError,ValueError):
                continue
            address = owner.get("address") if isinstance(owner,dict) else None
            if isinstance(address,dict):
                addresses.extend(str(address.get(key) or "") for key in ("streetAddress","addressLocality","addressRegion"))
        for node in _service_nodes(page):
            if cluster and profiling.norm(node["name"])!=profiling.norm(cluster):
                continue
            areas = node.get("areaServed",[])
            for area in areas if isinstance(areas,list) else [areas]:
                if not isinstance(area,dict) or profiling.norm(area.get("name"))!=profiling.norm(location):
                    continue
                kinds = area.get("@type",[])
                kinds = [kinds] if isinstance(kinds,str) else kinds if isinstance(kinds,list) else []
                if set(kinds).intersection({"City","AdministrativeArea","State","Place"}):
                    rank = 0
                elif "Country" in kinds and rank!=0:
                    rank = 2
                parent = area.get("containedInPlace")
                parent_name = parent.get("name") if isinstance(parent,dict) else ""
                # Address affinity only orders already proven service areas;
                # it never establishes that service coverage in the first place.
                if any(profiling.norm(location) in profiling.norm(address) or (parent_name and profiling.norm(parent_name) in profiling.norm(address)) for address in addresses):
                    home_scope = True
    return (rank,0 if home_scope else 1,0 if cluster and profiling.norm(location) in profiling.norm(cluster) else 1)


def _local_area(location,page,cluster=""):
    """Organization-wide coverage cannot grant every service that territory."""
    meta = page.get("meta") if isinstance(page.get("meta"),dict) else {}
    clean_page = {**page,"meta":{**meta,"structuredFacts":[]}}
    prose = profiling.page_corpus(clean_page)
    if profiling.explicit_service_area(location,prose,clean_page):
        return True
    for node in _service_nodes(page):
        if cluster and profiling.norm(node["name"])!=profiling.norm(cluster):
            continue
        areas = node.get("areaServed",[])
        areas = areas if isinstance(areas,list) else [areas]
        if any(profiling.norm(area.get("name") if isinstance(area,dict) else area)==profiling.norm(location) for area in areas):
            return True
    return False


def _business_presence(site,pages):
    """An explicit canonical contact address proves presence, not service area.

    Deliberately require the visible Address field, a street/number and an
    explicitly separated locality/region. Do not infer a city from a phone,
    domain, neighbouring company's address or empty LocalBusiness schema.
    """
    for page in pages:
        parsed = urlsplit(page["url"])
        meta = page.get("meta") if isinstance(page.get("meta"),dict) else {}
        if parsed.query or not re.search(r"/(?:pages/)?(?:iletisim|iletişim|contact(?:-us)?)(?:\.php)?/?$",parsed.path,re.I) or meta.get("canonical")!=page["url"]:
            continue
        text = str(page.get("text") or "")
        match = re.search(r"\b(?:Adres|Address)\s*[:\-]?\s+(.{12,300}?)(?=\s+(?:Telefon|Phone|Tel\b|E[- ]?posta|E[- ]?mail|Ad Soyad)\b)",text,re.I)
        if not match:
            continue
        address = match.group(1).strip()
        if not re.search(r"\d",address) or not re.search(r"\b(?:mah(?:allesi)?|cad(?:desi)?|sok(?:ak)?|street|road|avenue|blvd)\b",address,re.I) or "," not in address:
            continue
        street,tail = address.rsplit(",",1)
        parts = [part.strip() for part in tail.split("/")]
        if len(parts)!=2 or not 2<=len(street.strip())<=240:
            continue
        if any(not 2<=len(part)<=60 or not all(char.isalpha() or char in " '-’" for char in part) or len(part.split())>4 for part in parts):
            continue
        if has_encoding_damage(address):
            continue
        return {"sourceUrl":page["url"],"addressQuote":address,"streetAddress":street.strip(),"locality":parts[0],"region":parts[1],"page":page}
    return None


def _owner_service_area(site):
    value = site.get("ownerConfirmedServiceArea")
    if not isinstance(value,dict) or any(value.get(key)!=expected for key,expected in (("source","owner_confirmation"),("country","TR"),("scope","nationwide"),("coverage","all_provinces_and_districts"))):
        return None
    if not isinstance(value.get("statement"),str) or not 10<=len(value["statement"].strip())<=1000 or has_encoding_damage(value["statement"]):
        return None
    try:
        stamp = datetime.fromisoformat(value.get("confirmedAt","").replace("Z","+00:00"))
        if stamp.tzinfo is None or stamp>datetime.now(timezone.utc)+timedelta(minutes=5):
            return None
    except (TypeError,ValueError,AttributeError):
        return None
    return {key:value[key] for key in ("country","scope","coverage","statement","confirmedAt","source")}


def _clusters(site, pages):
    """Use explicit categories/services and literal shared product phrases.

    A shared phrase is an editorial grouping, never a claim that the merchant
    defined an official category or that two products have equal specifications.
    """
    own = evidence.ordered_pages(site,pages)
    language = evidence.primary_language(site,own)
    pool = [page for page in own if evidence.editorial_priority(site,page,language)[0]<2 and not evidence.editorial_priority(site,page,language)[1] and not has_encoding_damage(page.get("title")) and page.get("noindex") is not True and not re.search(r"\b(?:noindex|none)\b",str((page.get("meta") or {}).get("robots","")),re.I)]
    offerings = evidence.focused_offerings(site,pool)
    clusters = []
    def add(label, sources, kind):
        label = " ".join(label.split())[:180]
        if not label or len(label)<3 or has_encoding_damage(label):
            return
        valid = [page for page in sources if profiling.norm(label) in profiling.norm(_proof_text(page))]
        if not valid:
            return
        existing = next((cluster for cluster in clusters if profiling.norm(cluster["name"])==profiling.norm(label)),None)
        if existing:
            for page in valid:
                if page["url"] not in {row["url"] for row in existing["pages"]} and len(existing["pages"])<4:
                    existing["pages"].append(page)
            return
        clusters.append({"name":label,"kind":kind,"pages":valid[:4],"proof":[{"kind":kind,"sourceUrl":page["url"],"quote":label} for page in valid[:2]]})
    for page in pool:
        if page.get("type") in ("category","product_category","collection") or (page.get("type")=="page" and re.search(r"/(?:categor(?:y|ies)|kategor[iı](?:ler)?|collections?)(?:/|$)",urlsplit(page["url"]).path,re.I)):
            add(_label(page),[page],"category_page")
    for page in offerings:
        if page.get("type")=="service":
            label = _label(page)
            if not _generic_heading(label):
                add(label,[page],"service")
            meta = page.get("meta") if isinstance(page.get("meta"),dict) else {}
            explicit = meta.get("serviceItems",[]) if isinstance(meta.get("serviceItems"),list) else []
            headings = (meta.get("h2",[]) if isinstance(meta.get("h2"),list) else [])+(meta.get("contentHeadings",[]) if isinstance(meta.get("contentHeadings"),list) else [])
            for name in explicit+headings:
                if isinstance(name,str) and 3<=len(name.strip())<=120 and not _generic_heading(name) and (name in explicit or _service_heading(name,page)):
                    add(name,[page],"service")
        meta = page.get("meta") if isinstance(page.get("meta"),dict) else {}
        values = meta.get("categories",meta.get("category",[]))
        values = [values] if isinstance(values,(str,dict)) else values if isinstance(values,list) else []
        for value in values[:5]:
            label = value.get("name") if isinstance(value,dict) else value
            if isinstance(label,str):
                add(label,[page],"catalogue_category")
    # Real regional Service pages are often delivered by a generic page CMS.
    # Their declared type is not a reason to discard service-specific scope.
    scoped = []
    for page in pool:
        for node in _service_nodes(page):
            areas = node.get("areaServed",[])
            areas = areas if isinstance(areas,list) else [areas]
            names = [area.get("name") if isinstance(area,dict) else area for area in areas]
            names = [value for value in names if isinstance(value,str) and value.strip()]
            if names:
                scoped.append((min(_location_priority(value,[page],node["name"]) for value in names),node["name"],page))
    for _,name,page in sorted(scoped,key=lambda value:value[0]):
        add(name,[page],"scoped_service")
    products = [page for page in offerings if page.get("type")=="product"]
    # Reserve a small part of the family set for genuine new catalogue items;
    # the intent scheduler still prevents a new-product-only editorial feed.
    for page in [page for page in products if page.get("change")=="new"][:2]:
        add(_label(page),[page],"product")
    phrases = {}
    brands = _brand_words(products)
    excluded = {"ve","ile","için","icin","the","and","with","for","çok","cok","tam","profesyonel","professional","new","yeni","model","modeli","serisi","tipi","version","versiyon"}
    for page in products[:150]:
        tokens = re.findall(r"[^\W\d_]+",_label(page),re.UNICODE)
        for width in (4,3,2):
            for offset in range(len(tokens)-width+1):
                words = tokens[offset:offset+width]
                if any(word.casefold() in excluded or len(word)<3 for word in words) or not _family_phrase(words,brands):
                    continue
                phrase = " ".join(words)
                # Rejoining tokens must not introduce a phrase absent from the
                # actual title (e.g. removed voltage/quantity in between).
                if profiling.norm(phrase) not in profiling.norm(page.get("title","")):
                    continue
                entry = phrases.setdefault(profiling.norm(phrase),{"label":phrase,"pages":[],"tails":[]})
                if page["url"] not in {row["url"] for row in entry["pages"]}:
                    entry["pages"].append(page)
                    entry["tails"].append(tokens[offset+width] if offset+width<len(tokens) else "")
    for phrase in sorted(phrases.values(),key=lambda row:(-len(row["pages"]),-len(row["label"].split()),row["label"])):
        tails = {profiling.norm(value) for value in phrase["tails"]}
        if len(tails)==1 and next(iter(tails)) not in excluded|{""}:
            extension = phrases.get(profiling.norm(phrase["label"]+" "+next(iter(tails))))
            if extension and len(extension["pages"])==len(phrase["pages"]):
                # When every observation continues with the same noun, prefer
                # its complete observed name rather than the cut-off prefix.
                continue
        if len(phrase["pages"])>=2 and not any(cluster["kind"]!="product" and profiling.norm(phrase["label"]) in profiling.norm(cluster["name"]) for cluster in clusters):
            add(phrase["label"],phrase["pages"],"shared_product_phrase")
    # Sparse catalogues still have a real product to discuss, but exact product
    # names are not allowed to monopolize a larger set of broader families.
    for page in products:
        if not any(page["url"] in {row["url"] for row in cluster["pages"]} for cluster in clusters):
            add(_label(page),[page],"product")
    return clusters[:MAX_CLUSTERS], pool, language


def _candidates(site, pages, config):
    clusters,pool,language = _clusters(site,pages)
    language = language or "tr"
    candidates = []
    verified_locations = []
    if config["localEnabled"]:
        for location in list(dict.fromkeys(value.strip() for value in site.get("locations",[]) if isinstance(value,str) and 2<=len(value.strip())<=100))[:MAX_OBSERVED_LOCATIONS]:
            if isinstance(location,str) and any(_local_area(location,page) for page in pool):
                verified_locations.append(location)
        verified_locations.sort(key=lambda value:_location_priority(value,pool))
    angles = list(ANGLES)
    if verified_locations:
        angles.append(("local","local_needs","{cluster}: {location} için gerçek hizmet kapsamı ve ihtiyaç planlaması","{cluster}: verified service scope and planning in {location}"))
    for intent,angle,turkish,english in angles:
        for cluster in clusters:
            if intent=="product" and not any(page.get("type")=="product" for page in cluster["pages"]):
                continue
            matched = [location for location in verified_locations if any(_local_area(location,page,cluster["name"]) for page in cluster["pages"])] if intent=="local" else []
            # Evaluate the whole bounded set before selecting a real service's
            # strongest local scope. One source/family is not a city-name
            # substitution factory for a series of near-identical doorway pages.
            matched.sort(key=lambda value:_location_priority(value,cluster["pages"],cluster["name"]))
            locations = matched[:1] if intent=="local" else [""]
            for location in locations:
                if location and not any(_local_area(location,page,cluster["name"]) for page in cluster["pages"]):
                    continue
                sources = [page for page in cluster["pages"] if _local_area(location,page,cluster["name"])][:4] if location else cluster["pages"][:4]
                urls = [page["url"] for page in sources]
                key = _hash([site["id"],language,profiling.norm(cluster["name"]),intent,angle,profiling.norm(location)])
                question = (turkish if language=="tr" else english).format(cluster=cluster["name"],location=location)
                if angle=="market_context":
                    if not config["targetMarkets"]:
                        continue
                    markets = ", ".join(config["targetMarkets"])
                    question = (cluster["name"]+": "+markets+" kapsamındaki gelişmeler için hangi kaynaklar izlenmeli?") if language=="tr" else (cluster["name"]+": which sources help assess developments in "+markets+"?")
                brief = {"siteId":site["id"],"topicKey":key,"intent":intent,"angle":angle,"cluster":cluster["name"],"workingQuestion":question,"requiredOwnUrls":urls,"language":language,"location":location,"targetMarkets":config["targetMarkets"] if angle=="market_context" else [],"requiresExternalEvidence":angle=="market_context","allowedClaims":{"ownBusiness":"Yalnız güncel kaynakların açıkça desteklediği ürün/hizmet kapsamı.","geography":"Hedef pazarlar hizmet verilen bölge veya ofis varlığı kanıtı değildir.","marketFacts":"Güncel pazar, mevzuat, fiyat ve istatistik iddiaları yeni harici kaynak gerektirir.","editorialGrouping":cluster["kind"]},"proof":cluster["proof"],"sourceFingerprint":_hash([[page["url"],_source_digest(page)] for page in sources]),"configFingerprint":_hash(config),"siteFingerprint":_site_fingerprint(site,language)}
                if len(dump(brief).encode("utf-8"))<=MAX_BRIEF_BYTES:
                    candidates.append(brief)
                if len(candidates)>=MAX_TOPICS:
                    return candidates,clusters,verified_locations
    presence = _business_presence(site,pool) if config["localEnabled"] and clusters else None
    if presence:
        location = presence["locality"]
        company = str(site.get("profile",{}).get("name") or site.get("name") or "İşletme")[:180]
        sources = [presence["page"]]
        extra = next((page for cluster in clusters for page in cluster["pages"] if page["url"]!=presence["sourceUrl"]),None)
        if extra:
            sources.append(extra)
        offering = _label(extra) if extra else company
        key = _hash([site["id"],language,"business_presence",presence["sourceUrl"],profiling.norm(presence["addressQuote"])])
        proof = {key:value for key,value in presence.items() if key!="page"}
        brief = {"siteId":site["id"],"topicKey":key,"intent":"local","angle":"business_presence","cluster":company,"workingQuestion":f"{location} konumundaki {company} ile {offering} seçeneklerini görüşmeden önce hangi ihtiyaçlar ve seçim soruları hazırlanmalı?","requiredOwnUrls":[page["url"] for page in sources],"language":language,"location":location,"targetMarkets":[],"requiresExternalEvidence":False,"publicationType":"blog","businessPresence":proof,"allowedClaims":{"ownBusiness":"Yalnız mevcut adres ve katalog kaynaklarının açıkça desteklediği bilgiler.","geography":"Yalnız fiziksel işletme konumu; hizmet bölgesi, yeni şube, teslimat, rota, çalışma saati veya park bilgisi çıkarılamaz.","editorialGrouping":"business_presence","publicationType":"blog"},"proof":[{"kind":"business_presence","sourceUrl":presence["sourceUrl"],"quote":presence["addressQuote"]}],"sourceFingerprint":_hash([[page["url"],_source_digest(page)] for page in sources]),"configFingerprint":_hash(config),"siteFingerprint":_site_fingerprint(site,language)}
        if len(candidates)<MAX_TOPICS and len(dump(brief).encode("utf-8"))<=MAX_BRIEF_BYTES:
            candidates.append(brief)
    owner_area = _owner_service_area(site) if config["localEnabled"] else None
    services = [cluster for cluster in clusters if cluster["kind"] in ("service","scoped_service")]
    if owner_area and services:
        sources = []
        for cluster in services:
            for page in cluster["pages"]:
                if page["url"] not in {item["url"] for item in sources} and len(sources)<2:
                    sources.append(page)
        company = str(site.get("profile",{}).get("name") or site.get("name") or "İşletme")[:180]
        service_names = " ve ".join(_label(page) for page in sources)
        key = _hash([site["id"],language,"owner_service_scope",owner_area])
        brief = {"siteId":site["id"],"topicKey":key,"intent":"local","angle":"owner_service_scope","cluster":company,"workingQuestion":f"{company} ile Türkiye genelinde {service_names} için görüşmeden önce ihtiyaç, proje kapsamı ve teklif soruları nasıl hazırlanır?","requiredOwnUrls":[page["url"] for page in sources],"language":language,"location":"Türkiye","targetMarkets":[],"requiresExternalEvidence":False,"publicationType":"blog","ownerConfirmedServiceArea":owner_area,"allowedClaims":{"ownBusiness":"Yalnız gerçek hizmet kataloğundaki kapsam ve açık işletme sahibi beyanı.","geography":"Türkiye geneli kapsam işletme sahibi tarafından doğrulanmıştır; fiziksel ofis, şube, uzaktan hizmet biçimi, ilçe özelinde kaynak veya yerel başarı çıkarılamaz. Şehir bazlı seri sayfa oluşturulmaz.","editorialGrouping":"owner_service_scope","publicationType":"blog"},"proof":[{"kind":"owner_confirmation","statement":owner_area["statement"],"confirmedAt":owner_area["confirmedAt"]}]+[{"kind":"service","sourceUrl":page["url"],"quote":page["title"][:180]} for page in sources],"sourceFingerprint":_hash([[page["url"],_source_digest(page)] for page in sources]),"configFingerprint":_hash(config),"siteFingerprint":_site_fingerprint(site,language)}
        if len(candidates)<MAX_TOPICS and len(dump(brief).encode("utf-8"))<=MAX_BRIEF_BYTES:
            candidates.append(brief)
    return candidates,clusters,verified_locations


def validate_brief(site, pages, brief):
    if not isinstance(brief,dict) or brief.get("siteId")!=site.get("id") or brief.get("intent") not in INTENTS or len(dump(brief).encode("utf-8"))>MAX_BRIEF_BYTES:
        raise ValueError("Konu brifi bu projeye ait değil veya geçersiz.")
    init_schema()
    with db() as con:
        config = _config(con,site["id"])
    candidates,_,_ = _candidates(site,pages,config)
    actual = next((candidate for candidate in candidates if candidate["topicKey"]==brief.get("topicKey")),None)
    if not actual or any(actual[key]!=brief.get(key) for key in actual):
        raise ValueError("Konu kaynakları veya proje stratejisi değişti; eski brifle içerik üretilmedi.")
    return brief


def research_query(brief):
    if not isinstance(brief,dict) or brief.get("intent") not in INTENTS:
        raise ValueError("Araştırma konu brifi geçersiz.")
    parts = [brief.get("cluster",""),brief.get("workingQuestion",""),brief.get("location","")]
    if brief.get("requiresExternalEvidence"):
        parts += brief.get("targetMarkets",[]) + ["sector developments verified primary sources"]
    return " ".join(str(value) for value in parts if value).strip()[:1200]


def _legacy_observations(con,site_id,clusters):
    observations = []
    for row in con.execute("SELECT c.id,c.data,c.status,c.published_at FROM contents c LEFT JOIN editorial_topic_reservations r ON r.site_id=c.site_id AND r.content_id=c.id WHERE c.site_id=? AND r.content_id IS NULL ORDER BY c.created_at DESC LIMIT 100",(site_id,)):
        article = json.loads(row["data"])
        title = str(article.get("title") or "")[:220]
        matches = [cluster["name"] for cluster in clusters if profiling.norm(cluster["name"]) in profiling.norm(title)]
        urls = [source.get("url") if isinstance(source,dict) else source for source in article.get("sources",[]) if isinstance(source,(dict,str))][:20]
        if not matches:
            sourced = [cluster["name"] for cluster in clusters if any(page["url"] in urls for page in cluster["pages"])]
            if len(sourced)<=2:
                matches = sourced
        intent = "commercial" if re.search(r"seç|secim|karşılaştır|karsilastir|satın|choose|choosing|compar|buying",title,re.I) else "informational"
        observations.append({"contentId":row["id"],"title":title,"status":row["status"],"publishedAt":row["published_at"],"clusterMatches":matches,"intentHint":intent,"sourceUrls":urls})
    return observations


def _release_terminal_reservations(con,site_id):
    cutoff = (datetime.now(timezone.utc)-timedelta(days=1)).isoformat()
    rows = con.execute("SELECT r.run_id,r.topic_id FROM editorial_topic_reservations r JOIN runs u ON u.id=r.run_id AND u.site_id=r.site_id WHERE r.site_id=? AND r.state='reserved' AND r.content_id IS NULL AND (u.status='cancelled' OR (u.status='failed' AND COALESCE(u.finished_at,r.updated_at)<?)) AND NOT EXISTS(SELECT 1 FROM jobs j WHERE j.site_id=r.site_id AND j.ref_id=r.run_id AND j.status IN ('queued','running'))",(site_id,cutoff)).fetchall()
    for row in rows:
        con.execute("UPDATE editorial_topic_reservations SET state='released',updated_at=? WHERE site_id=? AND run_id=? AND state='reserved'",(now(),site_id,row["run_id"]))
        con.execute("UPDATE editorial_topics SET state='pending',updated_at=? WHERE id=? AND site_id=? AND state='reserved' AND NOT EXISTS(SELECT 1 FROM editorial_topic_reservations WHERE topic_id=? AND state IN ('reserved','generated'))",(now(),row["topic_id"],site_id,row["topic_id"]))


def prepare(site_id, site, pages, run_id=None):
    if site.get("id")!=site_id:
        raise ValueError("Konu stratejisinin proje kimliği eşleşmiyor.")
    init_schema()
    with db() as con:
        config = _config(con,site_id)
    if not config["enabled"]:
        raise ValueError("Bu projenin otomatik konu stratejisi kapalı.")
    candidates,clusters,_ = _candidates(site,pages,config)
    if not candidates:
        raise ValueError("Konu planı için ana dilde gerçek kategori, ürün veya hizmet kaynağı gerekli.")
    stamp = now()
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        _site(con,site_id)
        if _hash(_config(con,site_id))!=_hash(config):
            raise ValueError("Konu stratejisi ayarları değişti.")
        _release_terminal_reservations(con,site_id)
        if run_id:
            run = con.execute("SELECT site_id,status FROM runs WHERE id=?",(run_id,)).fetchone()
            if not run or run["site_id"]!=site_id:
                raise ValueError("Konu rezervasyonunun çalışma kaydı bu projeye ait değil.")
            if run["status"]=="cancelled":
                raise ValueError("İptal edilmiş çalışma için konu rezerve edilmedi.")
            prior = con.execute("SELECT data,state FROM editorial_topic_reservations WHERE site_id=? AND run_id=?",(site_id,run_id)).fetchone()
            if prior:
                brief = json.loads(prior["data"])
                actual = next((candidate for candidate in candidates if candidate["topicKey"]==brief["topicKey"]),None)
                if not actual or any(actual[key]!=brief.get(key) for key in actual):
                    raise ValueError("Rezerve konunun kaynakları değişti; aynı çalışma farklı bir konuya aktarılmadı.")
                if prior["state"]=="released":
                    topic = con.execute("SELECT state FROM editorial_topics WHERE site_id=? AND id=?",(site_id,brief["id"])).fetchone()
                    if not topic or topic["state"]!="pending":
                        raise ValueError("Önceki konu başka bir çalışmada ele alınıyor; aynı konu paralel üretilmedi.")
                    con.execute("UPDATE editorial_topic_reservations SET state='reserved',updated_at=? WHERE site_id=? AND run_id=?",(stamp,site_id,run_id))
                    con.execute("UPDATE editorial_topics SET state='reserved',updated_at=? WHERE site_id=? AND id=?",(stamp,site_id,brief["id"]))
                return brief
        available_keys = {brief["topicKey"] for brief in candidates}
        placeholders = ",".join("?" for _ in available_keys)
        # Catalogue/policy changes retire only unused queue entries. Retain
        # every historical row and every in-flight/generated topic; history
        # cannot consume the bounded active working set forever.
        con.execute("UPDATE editorial_topics SET state='superseded',updated_at=? WHERE site_id=? AND state='pending' AND topic_key NOT IN ("+placeholders+")",(stamp,site_id,*sorted(available_keys)))
        count = con.execute("SELECT count(*) FROM editorial_topics WHERE site_id=? AND state IN ('pending','reserved')",(site_id,)).fetchone()[0]
        for brief in candidates:
            topic_id = _hash([site_id,brief["topicKey"]])
            existing = con.execute("SELECT state FROM editorial_topics WHERE site_id=? AND topic_key=?",(site_id,brief["topicKey"])).fetchone()
            if not existing and count<MAX_TOPICS:
                con.execute("INSERT INTO editorial_topics(id,site_id,topic_key,intent,cluster,state,data,created_at,updated_at) VALUES(?,?,?,?,?,'pending',?,?,?)",(topic_id,site_id,brief["topicKey"],brief["intent"],brief["cluster"],dump(brief),stamp,stamp));count += 1
            elif existing and existing["state"]=="superseded" and count<MAX_TOPICS:
                updated = con.execute("UPDATE editorial_topics SET state='pending',data=?,updated_at=? WHERE id=? AND site_id=? AND state='superseded' AND NOT EXISTS(SELECT 1 FROM editorial_topic_reservations WHERE topic_id=? AND (state IN ('reserved','generated') OR content_id IS NOT NULL))",(dump(brief),stamp,topic_id,site_id,topic_id))
                count += updated.rowcount
            elif existing and existing["state"]=="pending":
                con.execute("UPDATE editorial_topics SET data=?,updated_at=? WHERE id=? AND site_id=?",(dump(brief),stamp,topic_id,site_id))
        available = [dict(row) for row in con.execute("SELECT * FROM editorial_topics WHERE site_id=? AND state='pending'",(site_id,)) if row["topic_key"] in available_keys]
        if not available:
            raise ValueError("Mevcut kaynaklara dayalı farklı konu kuyruğu tamamlandı; yeni konu kanıtı gerekli.")
        history = [json.loads(row["data"]) for row in con.execute("SELECT data FROM editorial_topic_reservations WHERE site_id=? ORDER BY created_at DESC LIMIT 240",(site_id,))]
        intent_counts = Counter(brief["intent"] for brief in history)
        family_counts = Counter(brief["cluster"] for brief in history)
        for article in _legacy_observations(con,site_id,clusters):
            intent_counts[article["intentHint"]] += 1
            family_counts.update(article["clusterMatches"])
        # Product focus is one balanced intent, not an overriding catalogue
        # freshness loop. Informational/category work can reuse real sources.
        chosen = min(available,key=lambda row:(intent_counts[row["intent"]],family_counts[row["cluster"]],INTENTS.index(row["intent"]),next(index for index,brief in enumerate(candidates) if brief["topicKey"]==row["topic_key"])))
        brief = {**json.loads(chosen["data"]),"id":chosen["id"],"reservationRunId":run_id}
        if len(dump(brief).encode("utf-8"))>MAX_BRIEF_BYTES:
            raise ValueError("Konu brifi güvenli boyut sınırını aşıyor.")
        if run_id:
            con.execute("INSERT INTO editorial_topic_reservations(site_id,run_id,topic_id,state,data,created_at,updated_at) VALUES(?,?,?,'reserved',?,?,?)",(site_id,run_id,chosen["id"],dump(brief),stamp,stamp))
            con.execute("UPDATE editorial_topics SET state='reserved',updated_at=? WHERE id=? AND site_id=? AND state='pending'",(stamp,chosen["id"],site_id))
        return brief


def generated_commit(con, run_id, content_id, brief):
    """Caller must use the same transaction as its actual contents INSERT."""
    site_id = brief.get("siteId") if isinstance(brief,dict) else None
    row = con.execute("SELECT * FROM editorial_topic_reservations WHERE site_id=? AND run_id=?",(site_id,run_id)).fetchone()
    content = con.execute("SELECT site_id FROM contents WHERE id=?",(content_id,)).fetchone()
    run = con.execute("SELECT site_id,status FROM runs WHERE id=?",(run_id,)).fetchone()
    if not row or row["state"] not in ("reserved","generated") or not content or content["site_id"]!=site_id or not run or run["site_id"]!=site_id or run["status"]=="cancelled" or json.loads(row["data"])!=brief or brief.get("reservationRunId")!=run_id:
        raise ValueError("İçerik ve konu rezervasyonu aynı projeye/çalışmaya bağlı değil.")
    if row["content_id"]:
        if row["content_id"]!=content_id:
            raise ValueError("Bu konu rezervasyonu zaten başka bir içerikle tamamlandı.")
        return
    if _hash(_config(con,site_id))!=brief["configFingerprint"]:
        raise ValueError("Konu stratejisi içerik hazırlanırken değişti.")
    current_site = _site(con,site_id)
    current_pages = [json.loads(source["data"]) for source in con.execute("SELECT data FROM inventory WHERE site_id=?",(site_id,))]
    if _site_fingerprint(current_site,evidence.primary_language(current_site,current_pages) or "tr")!=brief.get("siteFingerprint"):
        raise ValueError("Projenin adresi, kimliği veya yerel konu kapsamı içerik hazırlanırken değişti.")
    rows = []
    for url in brief["requiredOwnUrls"]:
        source = con.execute("SELECT data FROM inventory WHERE site_id=? AND url=?",(site_id,url)).fetchone()
        if not source:
            raise ValueError("Konu kaynağı içerik hazırlanırken kaldırıldı.")
        page = json.loads(source["data"])
        rows.append([url,_source_digest(page)])
    if _hash(rows)!=brief["sourceFingerprint"]:
        raise ValueError("Konu kaynakları içerik hazırlanırken değişti; eski içerik kaydedilmedi.")
    stamp = now()
    con.execute("UPDATE editorial_topic_reservations SET state='generated',content_id=?,updated_at=? WHERE site_id=? AND run_id=? AND content_id IS NULL",(content_id,stamp,site_id,run_id))
    con.execute("UPDATE editorial_topics SET state='generated',updated_at=? WHERE id=? AND site_id=?",(stamp,row["topic_id"],site_id))


def report(site_id):
    init_schema()
    from . import engine
    site = engine.get_site(site_id)
    with db() as con:
        _site(con,site_id)
        config = _config(con,site_id)
        counts = {row["state"]:row["n"] for row in con.execute("SELECT state,count(*) n FROM editorial_topics WHERE site_id=? GROUP BY state",(site_id,))}
        queue = [json.loads(row["data"]) for row in con.execute("SELECT data FROM editorial_topics WHERE site_id=? AND state='pending' ORDER BY created_at,id LIMIT 240",(site_id,))]
        recent = [{**json.loads(row["data"]),"state":row["state"],"contentId":row["content_id"],"updatedAt":row["updated_at"]} for row in con.execute("SELECT * FROM editorial_topic_reservations WHERE site_id=? ORDER BY created_at DESC LIMIT 12",(site_id,))]
    candidates,clusters,locations = _candidates(site,engine.inventory(site_id),config)
    presence = next((brief.get("businessPresence") for brief in candidates if brief.get("angle")=="business_presence"),None)
    owner_area = _owner_service_area(site)
    actual = {brief["topicKey"]:brief for brief in candidates}
    queue = [brief for brief in queue if brief.get("topicKey") in actual and all(actual[brief["topicKey"]][key]==brief.get(key) for key in actual[brief["topicKey"]])][:20]
    with db() as con:
        prior_articles = _legacy_observations(con,site_id,clusters)
    gaps = []
    if not clusters:
        gaps.append("Ana dilde doğrulanmış kategori, ürün veya hizmet kaynağı bulunamadı.")
    if not locations:
        gaps.append("Açık hizmet alanı kanıtı bulunmadığından yerel hizmet konusu üretilmedi.")
    active_count = counts.get("pending",0)+counts.get("reserved",0)
    if active_count>=MAX_TOPICS:
        gaps.append("Aktif konu kuyruğu sınırına ulaştı; tamamlanan çalışmalar geçmişte korunur ve yeni konulara yer açar.")
    state = "disabled" if not config["enabled"] else "needs_sources" if not candidates else "ready"
    if candidates and counts and not queue and not counts.get("reserved"):
        state = "needs_topics"
        gaps.append("Önceki soruları yeniden yayınlamak yerine güncel kaynaklarla yeni konu kuyruğu hazırlanmalı.")
    return {"siteId":site_id,"config":config,"state":state,"counts":counts,"maxTopics":MAX_TOPICS,"clusters":[{"name":cluster["name"],"kind":cluster["kind"],"sourceUrls":[page["url"] for page in cluster["pages"]],"proof":cluster["proof"]} for cluster in clusters],"verifiedLocations":locations,"businessPresence":presence,"ownerConfirmedServiceArea":owner_area,"queue":queue,"recent":recent,"priorArticles":prior_articles[:20],"gaps":gaps,"limitations":["Konu kapsamı gerçek arama hacmi, sıralama veya AI önerilme başarısı ölçümü değildir.","Hedef pazar seçimi işletmenin o bölgede ofisi veya hizmeti bulunduğu anlamına gelmez.","Fiziksel adres yalnız işletmenin konumunu kanıtlar; hizmet bölgesi veya yeni şube kapsamı değildir.","İşletme sahibi beyanı ayrı kaynak türüdür; webde okunmuş şehir bazlı hizmet veya şube kanıtı sayılmaz.","Güncel pazar iddiaları için yeni harici kaynak gerekir; kaynak olmadan istatistik üretilmez."]}
