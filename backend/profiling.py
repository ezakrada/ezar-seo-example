"""Evidence-only business learning. No customer facts are inferred from a domain."""
import json
import re
import unicodedata
from urllib.parse import urlsplit

from . import evidence


def norm(value):
    return " ".join(unicodedata.normalize("NFKC",str(value or "")).casefold().split())


def compact(value,limit=1000):
    return " ".join(str(value or "").split())[:limit]


def structured_facts(soup):
    """Keep only explicit schema facts, with the original JSON fragment as proof."""
    facts = []
    def walk(node,depth=0):
        if depth>12 or len(facts)>=100:
            return
        if isinstance(node,list):
            for child in node[:100]:
                walk(child,depth+1)
            return
        if not isinstance(node,dict):
            return
        types = node.get("@type",[])
        types = [types] if isinstance(types,str) else types if isinstance(types,list) else []
        types = [str(x).rsplit("/",1)[-1] for x in types]
        excerpt = json.dumps(node,ensure_ascii=False,separators=(",",":"))[:12000]
        if "Product" in types or "Service" in types:
            name = compact(node.get("name"),200)
            if name:
                facts.append({"field":"products" if "Product" in types else "services","value":name,"excerpt":excerpt})
        if any(t in types for t in ("Organization","LocalBusiness","Corporation","Store","ProfessionalService")) or any(t.endswith("Business") for t in types):
            for field,key in (("name","name"),("industry","industry")):
                if isinstance(node.get(key),str) and compact(node[key]):
                    facts.append({"field":field,"value":compact(node[key],200),"excerpt":excerpt})
        if "areaServed" in node:
            areas = node["areaServed"] if isinstance(node["areaServed"],list) else [node["areaServed"]]
            for area in areas[:30]:
                value = area.get("name","") if isinstance(area,dict) else area if isinstance(area,str) else ""
                if value and len(value)<=100:
                    facts.append({"field":"locations","value":compact(value,100),"excerpt":excerpt,"serviceArea":True})
        audience = node.get("audience",{})
        if isinstance(audience,dict) and isinstance(audience.get("audienceType"),str):
            facts.append({"field":"audience","value":compact(audience["audienceType"],300),"excerpt":excerpt})
        for value in node.values():
            if isinstance(value,(dict,list)):
                walk(value,depth+1)
    for script in soup.find_all("script",type=re.compile(r"application/ld\+json",re.I))[:20]:
        try:
            walk(json.loads(script.string or script.get_text()))
        except (ValueError,TypeError,RecursionError):
            continue
    return facts


def page_corpus(page):
    meta = page.get("meta") if isinstance(page.get("meta"),dict) else {}
    values = []
    primary = evidence.catalog_description(page)
    provenance = evidence.primary_evidence(page)
    if primary:
        values.extend(["[Current authenticated catalogue description; source="+provenance["source"]+"; url="+page["url"]+"]",primary])
    hydrated = meta.get("primaryProductDescription")
    if evidence.primary_evidence({**page,"meta":{key:value for key,value in meta.items() if key!="authenticatedCatalogText"}}) and isinstance(hydrated,str) and hydrated.strip() and hydrated!=primary:
        values.extend(["[Public product description; source=ikas_page_data; url="+page["url"]+"]",hydrated])
    values.extend([page.get("title",""),page.get("text","") if page.get("text")!=primary else "",meta.get("description",""),meta.get("siteName",""),meta.get("language","")])
    for key in ("h1","paragraphs","serviceItems"):
        values.extend(meta.get(key,[]) if isinstance(meta.get(key,[]),list) else [])
    values.extend(f.get("excerpt","") for f in meta.get("structuredFacts",[]) if isinstance(f,dict))
    return "\n".join(str(v) for v in values)


def placeholder_name(site):
    name = norm(site.get("name"))
    host = urlsplit(site["url"]).hostname or ""
    return name in ("",norm(host),norm(host.removeprefix("www.")),norm(site["url"]),norm(site["url"].rstrip("/")+"/"))


def explicit_service_area(value,excerpt,page):
    # An address alone never establishes a service area.
    if norm(value) not in norm(excerpt):
        return False
    for fact in page.get("meta",{}).get("structuredFacts",[]):
        if fact.get("field")=="locations" and fact.get("serviceArea") and norm(fact.get("value"))==norm(value):
            return True
    context = r"hizmet\s+(?:verdiğimiz|bölgelerimiz|bölgeleri|alanımız|veriyoruz|verilmektedir)|hizmet\s+sun(?:uyoruz|duğumuz)|servis\s+bölgelerimiz|service\s+areas?|areas?\s+served|we\s+serve|serving\s+the"
    # Keep the location and the service-area declaration in the same short
    # sentence; an unrelated address elsewhere on a page does not qualify.
    for sentence in re.split(r"[.!?;\n]",excerpt):
        text = norm(sentence)
        if norm(value) not in text or re.search(r"\b(?:adres|address|ofis|office|merkez adresi)\b",text):
            continue
        for match in re.finditer(context,text,re.I):
            position = text.find(norm(value))
            if abs(position-match.start())<=140:
                return True
    return False


def extract(site,pages,stamp):
    profile = {"status":"partial","summary":"","products":[],"services":[],"audience":[],"brandVoice":{},"language":"","industry":"","evidence":[],"discoveredAt":stamp,"missingFields":[],"analysisMethod":"site_extraction","locations":[],"name":""}
    seen = set()
    def add(field,value,page,excerpt):
        value,excerpt = compact(value,1200 if field=="summary" else 300),compact(excerpt,12000)
        if not value or norm(value) not in norm(excerpt) or norm(excerpt) not in norm(page_corpus(page)):
            return
        key = (field,norm(value))
        if key in seen:
            return
        seen.add(key)
        if field in ("products","services"):
            profile[field].append({"name":value,"evidenceUrl":page["url"]})
        elif field=="audience":
            profile[field].append({"text":value,"evidenceUrl":page["url"]})
        elif field=="locations":
            if not explicit_service_area(value,excerpt,page):
                return
            profile[field].append(value)
        elif not profile.get(field):
            profile[field] = value
        else:
            return
        profile["evidence"].append({"field":field,"value":value,"url":page["url"],"excerpt":excerpt})
    ordered = sorted(pages,key=lambda p:(urlsplit(p["url"]).path.strip("/")!="",not bool(re.search(r"hakk|about|kurumsal",urlsplit(p["url"]).path,re.I))))
    # Prefer an explicit organization/site identity anywhere in this site's
    # corpus before falling back to a title that may describe an offering.
    for page in ordered:
        meta = page.get("meta",{}) if isinstance(page.get("meta"),dict) else {}
        for fact in meta.get("structuredFacts",[])[:100]:
            if isinstance(fact,dict) and fact.get("field")=="name":
                add("name",fact.get("value",""),page,fact.get("excerpt",""))
    for page in ordered:
        meta = page.get("meta",{}) if isinstance(page.get("meta"),dict) else {}
        if meta.get("siteName"):
            add("name",meta["siteName"],page,meta["siteName"])
    for page in ordered:
        meta = page.get("meta",{}) if isinstance(page.get("meta"),dict) else {}
        for fact in meta.get("structuredFacts",[])[:100]:
            if isinstance(fact,dict) and fact.get("field") in ("name","industry","products","services","audience","locations"):
                add(fact["field"],fact.get("value",""),page,fact.get("excerpt",""))
        if not profile["name"]:
            name = compact(meta.get("siteName"),120)
            if not name:
                pieces = re.split(r"\s*[|•–—]\s*|\s+-\s+",compact(page.get("title"),500))
                name = next((p for p in pieces if norm(p) not in ("ana sayfa","anasayfa","home","homepage","hakkımızda","about us")),"")[:120]
            add("name",name,page,name)
        description = compact(meta.get("description"),1200)
        if not description:
            paragraphs = meta.get("paragraphs",[])
            if not paragraphs:
                paragraphs = re.split(r"(?<=[.!?])\s+",page.get("text",""))
            description = next((compact(p,1200) for p in paragraphs if 60<=len(compact(p))<=1200 and not re.search(r"cookie|çerez|javascript|tüm hakları",p,re.I)),"")
        add("summary",description,page,description)
        language = compact(meta.get("language"),30)
        if re.fullmatch(r"[a-zA-Z]{2,3}(?:-[a-zA-Z]{2,4})?",language):
            add("language",language,page,language)
        kind = str(page.get("type","")).casefold()
        if kind in ("product","service") and not any(f.get("field")==("products" if kind=="product" else "services") for f in meta.get("structuredFacts",[]) if isinstance(f,dict)):
            names = meta.get("h1",[]) or [page.get("title","")]
            if names:
                add("products" if kind=="product" else "services",names[0],page,names[0])
        for service in meta.get("serviceItems",[])[:30]:
            add("services",service,page,service)
    return finish(profile)


def finish(profile):
    profile["missingFields"] = [key for key in ("summary","industry","language","audience","brandVoice","locations") if not profile.get(key)]
    if not profile["products"] and not profile["services"]:
        profile["missingFields"].append("offerings")
    profile["status"] = "ready" if profile.get("summary") and (profile["products"] or profile["services"]) else "partial"
    return profile


def validate_ai_payload(payload,pages):
    """Reject unsupported output before the provider pool records success."""
    scalar = {"name","summary","industry","language","brandVoice"}
    listed = {"products","services","audience","locations"}
    if not isinstance(payload,dict) or not {"summary","products","services"}.issubset(payload):
        raise ValueError("AI site profili beklenen özet, ürün ve hizmet alanlarını içermiyor.")
    verified = {p["url"]:p for p in pages}
    for field in scalar | listed:
        value = payload.get(field)
        if value is None:
            continue
        if field in scalar:
            if not isinstance(value,dict):
                raise ValueError("AI site profilinde kanıt nesnesi bekleniyor.")
            facts = [value]
        else:
            if not isinstance(value,list) or len(value)>50:
                raise ValueError("AI site profilinde kanıt listesi bekleniyor.")
            facts = value
        for fact in facts:
            if not isinstance(fact,dict):
                raise ValueError("AI site profilindeki kanıt geçersiz.")
            text = fact.get("name") or fact.get("text") or fact.get("value")
            url,excerpt = fact.get("evidenceUrl"),fact.get("excerpt")
            if not all(isinstance(v,str) and v.strip() for v in (text,url,excerpt)) or len(text)>(1200 if field=="summary" else 300) or len(excerpt)>12000:
                raise ValueError("AI site profilinde bilgi ve kaynak metni gereklidir.")
            page = verified.get(url)
            if not page or norm(text) not in norm(excerpt) or norm(excerpt) not in norm(page_corpus(page)):
                raise ValueError("AI site profilinde doğrulanmamış bir kaynak veya bilgi var.")
            if field=="locations" and not explicit_service_area(text,excerpt,page):
                raise ValueError("AI site profilindeki hizmet bölgesi doğrulanamadı.")
            if field=="language" and norm(text)!=norm(page.get("meta",{}).get("language","")):
                raise ValueError("AI site profilindeki dil bilgisi doğrulanamadı.")
            if field in ("products","services") and page.get("type") not in ("product","service") and not re.search(r"hizmet|ürün|product|service|offer",norm(excerpt)):
                raise ValueError("AI site profilindeki ürün veya hizmet doğrulanamadı.")
    return payload


def merge_ai(profile,payload,pages):
    """Accept only exact extractive facts backed by the same site's known pages."""
    verified = {p["url"]:p for p in pages}
    accepted = 0
    for field in ("name","summary","industry","language","brandVoice","products","services","audience","locations"):
        values = payload.get(field,[])
        values = values if isinstance(values,list) else [values]
        for fact in values[:50]:
            if not isinstance(fact,dict):
                continue
            value = compact(fact.get("name") or fact.get("text") or fact.get("value"),1200 if field=="summary" else 300)
            url,excerpt = fact.get("evidenceUrl",""),compact(fact.get("excerpt"),12000)
            page = verified.get(url)
            if not page or not value or not excerpt or norm(value) not in norm(excerpt) or norm(excerpt) not in norm(page_corpus(page)):
                continue
            if field=="locations" and not explicit_service_area(value,excerpt,page):
                continue
            if any(e["field"]==field and norm(e["value"])==norm(value) for e in profile["evidence"]):
                continue
            if field in ("products","services"):
                # Evidence must identify an offering, not merely mention a phrase.
                if page.get("type") not in ("product","service") and not re.search(r"hizmet|ürün|product|service|offer",norm(excerpt)):
                    continue
                profile[field].append({"name":value,"evidenceUrl":url})
            elif field=="audience":
                profile[field].append({"text":value,"evidenceUrl":url})
            elif field=="locations":
                profile[field].append(value)
            elif field=="brandVoice":
                profile[field] = {"text":value,"evidenceUrl":url}
            elif not profile.get(field) or field=="summary":
                profile[field] = value
            else:
                continue
            profile["evidence"].append({"field":field,"value":value,"url":url,"excerpt":excerpt})
            accepted += 1
    if accepted:
        profile["analysisMethod"] = "ai"
    return finish(profile)


def retain_verified_ai(profile,previous,pages):
    """A cheap monitor may keep AI facts only while their exact proof survives."""
    if not isinstance(previous,dict) or previous.get("analysisMethod")!="ai":
        return profile
    listed = {"products","services","audience","locations"}
    scalar = {"name","summary","industry","language","brandVoice"}
    retained = 0
    for evidence in previous.get("evidence",[]):
        if not isinstance(evidence,dict):
            continue
        field,value = evidence.get("field"),evidence.get("value")
        if field not in listed | scalar or not isinstance(value,str):
            continue
        # Fresh explicit scalar extraction takes precedence over historical AI.
        if field in scalar and profile.get(field):
            continue
        old = previous.get(field)
        if field in listed:
            old_values = [x.get("name") or x.get("text") if isinstance(x,dict) else x for x in old or []]
        else:
            old_values = [old.get("text") if isinstance(old,dict) else old]
        if norm(value) not in {norm(v) for v in old_values}:
            continue
        fact = {"text":value,"evidenceUrl":evidence.get("url"),"excerpt":evidence.get("excerpt")}
        payload = {"summary":None,"products":[],"services":[],field:[fact] if field in listed else fact}
        try:
            validate_ai_payload(payload,pages)
        except (ValueError,TypeError):
            continue
        before = len(profile["evidence"])
        merge_ai(profile,payload,pages)
        retained += len(profile["evidence"])-before
    if retained:
        profile["retainedEvidenceCount"] = retained
    return finish(profile)
