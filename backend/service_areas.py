"""Source-verified local coverage, with no invented offices or service regions."""
import re

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from . import engine, profiling
from .db import activity, now
from .network import request as fetch, validate_url

router=APIRouter(prefix="/api/sites/{site_id}/service-areas")
CITIES="Adana|Adıyaman|Afyonkarahisar|Ağrı|Aksaray|Amasya|Ankara|Antalya|Ardahan|Artvin|Aydın|Balıkesir|Bartın|Batman|Bayburt|Bilecik|Bingöl|Bitlis|Bolu|Burdur|Bursa|Çanakkale|Çankırı|Çorum|Denizli|Diyarbakır|Düzce|Edirne|Elazığ|Erzincan|Erzurum|Eskişehir|Gaziantep|Giresun|Gümüşhane|Hakkari|Hatay|Iğdır|Isparta|İstanbul|İzmir|Kahramanmaraş|Karabük|Karaman|Kars|Kastamonu|Kayseri|Kırıkkale|Kırklareli|Kırşehir|Kilis|Kocaeli|Konya|Kütahya|Malatya|Manisa|Mardin|Mersin|Muğla|Muş|Nevşehir|Niğde|Ordu|Osmaniye|Rize|Sakarya|Samsun|Siirt|Sinop|Sivas|Şanlıurfa|Şırnak|Tekirdağ|Tokat|Trabzon|Tunceli|Uşak|Van|Yalova|Yozgat|Zonguldak".split("|")


def authenticated(request:Request):
    if not getattr(request.state,"username",None):
        raise HTTPException(401,"Oturum açmanız gerekiyor.")


def summary(site_id):
    site=engine.get_site(site_id)
    pages=[page for page in engine.inventory(site_id) if page.get("active") is not False and page.get("status") not in ("retired","deleted","inactive","unpublished") and engine.same_origin(site["url"],page.get("url",""))]
    candidates=list(dict.fromkeys([*site.get("locations",[]),*CITIES]))
    for page in pages:
        for fact in page.get("meta",{}).get("structuredFacts",[]):
            if fact.get("field")=="locations" and fact.get("serviceArea") and isinstance(fact.get("value"),str):
                candidates.append(fact["value"][:100])
    candidates=list(dict.fromkeys(candidates))[:180]
    areas=[]
    sources=[(page,profiling.page_corpus(page)) for page in pages]
    for location in candidates:
        for page,corpus in sources:
            if not re.search(r"(?<!\w)"+re.escape(profiling.norm(location))+r"(?!\w)",profiling.norm(corpus)):
                continue
            if not profiling.explicit_service_area(location,corpus,page):
                continue
            excerpt=next((sentence.strip() for sentence in re.split(r"[.!?;\n]",str(page.get("text") or "")) if profiling.explicit_service_area(location,sentence,page)),"")
            if not excerpt:
                excerpt=next((str(fact.get("excerpt") or "") for fact in page.get("meta",{}).get("structuredFacts",[]) if fact.get("field")=="locations" and fact.get("serviceArea") and profiling.norm(fact.get("value"))==profiling.norm(location)),"")
            if not excerpt:
                continue
            areas.append({"id":str(len(areas)+1),"location":location,"url":page["url"],"evidence":excerpt[:1000],"verifiedAt":page.get("lastSeen"),"kind":"explicit_service_area"})
            break
    verified={profiling.norm(area["location"]) for area in areas}
    return {"siteId":site_id,"generatedAt":now(),"areas":areas,"pagesChecked":len(pages),"unverifiedConfigured":[value for value in site.get("locations",[]) if profiling.norm(value) not in verified],"limitations":["İletişim adresi tek başına hizmet bölgesi kanıtı değildir.","Doğrulanan bölge, her şehre kopya sayfa üretme veya o konumda şube iddiası izni vermez."]}


@router.get("",dependencies=[Depends(authenticated)])
def report(site_id:str):
    return summary(site_id)


@router.post("/discover",dependencies=[Depends(authenticated)])
def discover(site_id:str):
    result=summary(site_id)
    site=engine.get_site(site_id)
    locations=list(dict.fromkeys([*site.get("locations",[]),*[area["location"] for area in result["areas"]]]))[:100]
    engine.save_site_fields(site_id,locations=locations)
    activity(site_id,"Hizmet bölgeleri kaynaklardan doğrulandı",str(len(result["areas"]))+" doğrulanmış hizmet bölgesi","local_seo")
    return {**result,"saved":True}


@router.post("/sources",dependencies=[Depends(authenticated)])
def add_source(site_id:str,payload:dict=Body(...)):
    """Read one same-origin source the operator identifies, never trust its claims blindly."""
    from bs4 import BeautifulSoup
    site=engine.get_site(site_id)
    url=payload.get("url")
    if not isinstance(url,str) or not engine.same_origin(site["url"],url):
        raise ValueError("Kaynak bu sitenin kendi alan adında olmalıdır.")
    validate_url(url,require_https=True)
    response=fetch(url,max_bytes=2*1024*1024,timeout=20)
    if not engine.same_origin(site["url"],response["url"]):
        raise ValueError("Kaynak başka bir sitenin alan adına yönlendirilemez.")
    if response["status"]!=200 or "text/html" not in response["headers"].get("content-type","").lower():
        raise ValueError("Kaynak sayfa okunabilir HTML döndürmelidir.")
    soup=BeautifulSoup(response["body"],"html.parser")
    facts=profiling.structured_facts(soup)
    title=soup.title.get_text(" ",strip=True) if soup.title else "Hizmet bölgesi kaynağı"
    h1=soup.find("h1")
    heading=h1.get_text(" ",strip=True) if h1 else ""
    description=soup.find("meta",attrs={"name":"description"})
    canonical=soup.find("link",rel="canonical")
    robots=soup.find("meta",attrs={"name":"robots"})
    metadata={"h1":heading,"structuredFacts":facts,"description":description.get("content","") if description else "","canonical":canonical.get("href","") if canonical else "","robots":robots.get("content","") if robots else "","hasStructuredData":bool(soup.find("script",type="application/ld+json"))}
    for node in soup.find_all(["script","style","nav","footer","noscript","form"]):
        node.decompose()
    text=soup.get_text(" ",strip=True)[:20000]
    canonical_url=engine.canonical_url(response["url"])
    existing=next((page for page in engine.inventory(site_id) if page.get("url")==canonical_url),{})
    engine.put_inventory(site_id,{"url":canonical_url,"title":title[:500],"text":text,"type":existing.get("type","page"),"source":"crawl","meta":{**existing.get("meta",{}),**metadata},"image":existing.get("image","")})
    return discover(site_id)
