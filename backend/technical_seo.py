"""Reversible, capability checked technical SEO changes on a single customer site.

No CREATE, product replacement, redirect, template or credential mutation exists
here. Every supported write addresses a known record and journals its old value.
"""
import hashlib
import json
import secrets
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from . import engine, ikas
from .db import db, dump, now
from .network import NetworkError, json_request, request


V1_URL = "https://api.myikas.com/api/v1/admin/graphql"
FILE_QUERY = "query TechnicalFiles($storefrontId:String){listStorefrontJSScript(storefrontId:$storefrontId){id fileName name storefrontId contentType isActive deleted updatedAt scriptContent}}"
MAX_HTML = 1_000_000
DEFAULT_CONFIG = {"enabled":True,"autoSafe":True,"maxTargets":3}
FILE_UPDATE = "mutation TechnicalUpdate($input:UpdateStorefrontJSScriptInput!){updateStorefrontJSScript(input:$input){id fileName storefrontId contentType isActive deleted}}"
PRODUCT_QUERY = "query TechnicalProduct($id:StringFilterInput!){listProduct(id:$id,pagination:{limit:2,page:1}){data{id name description shortDescription deleted updatedAt salesChannels{id status} metaData{id slug pageTitle description disableIndex canonicals}}}}"
PRODUCT_UPDATE = "mutation TechnicalProductUpdate($input:UpdateProductInput!){updateProduct(input:$input){id metaData{id slug}}}"


class PermissionRequired(ValueError):
    pass


def init_schema():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS technical_config(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS technical_runs(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,mode TEXT NOT NULL,status TEXT NOT NULL,data TEXT NOT NULL DEFAULT '{}',started_at TEXT NOT NULL,finished_at TEXT);
        CREATE TABLE IF NOT EXISTS technical_candidates(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,target_key TEXT NOT NULL,status TEXT NOT NULL,data TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS technical_candidate_site ON technical_candidates(site_id,status,created_at);
        CREATE TABLE IF NOT EXISTS technical_revisions(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,candidate_id TEXT NOT NULL REFERENCES technical_candidates(id),status TEXT NOT NULL,data TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS technical_revision_site ON technical_revisions(site_id,status,updated_at);
        CREATE TABLE IF NOT EXISTS technical_tasks(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,mode TEXT NOT NULL,data TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS technical_checks(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,target_key TEXT NOT NULL,checked_at TEXT NOT NULL,PRIMARY KEY(site_id,target_key));
        CREATE TABLE IF NOT EXISTS technical_locks(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,token TEXT NOT NULL,expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS technical_daily(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,day TEXT NOT NULL,PRIMARY KEY(site_id,day));
        """)


def _hash(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()


def _html(value):
    return str(value).replace("\r\n","\n").strip()


def _configuration(site):
    return _hash([site["id"],site.get("url"),site.get("connectionType"),site.get("ikasStorefrontId"),site.get("ikasAuthMode"),site.get("wpUser"),site.get("_secrets",{})])


def _current(site):
    current = engine.get_site(site["id"],True)
    if _configuration(current)!=_configuration(site):
        raise ValueError("Bağlantı teknik işlem sırasında değişti; eski ayarlarla yazılmadı.")
    return current


@contextmanager
def _lease(site_id):
    token = secrets.token_hex(16)
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        old = con.execute("SELECT expires FROM technical_locks WHERE site_id=?",(site_id,)).fetchone()
        if old and old["expires"]>time.time():
            raise NetworkError("Bu sitenin teknik kontrolü zaten çalışıyor; kuyruk yeniden deneyecek.")
        con.execute("INSERT INTO technical_locks(site_id,token,expires) VALUES(?,?,?) ON CONFLICT(site_id) DO UPDATE SET token=excluded.token,expires=excluded.expires",(site_id,token,time.time()+600))
    try:
        yield
    finally:
        with db() as con:
            con.execute("DELETE FROM technical_locks WHERE site_id=? AND token=?",(site_id,token))


def get_config(site_id):
    init_schema()
    engine.get_site(site_id)
    with db() as con:
        row = con.execute("SELECT data FROM technical_config WHERE site_id=?",(site_id,)).fetchone()
    return {**DEFAULT_CONFIG,**(json.loads(row["data"]) if row else {})}


def configure(site_id,payload):
    config = get_config(site_id)
    if not isinstance(payload,dict) or set(payload)-set(DEFAULT_CONFIG):
        raise ValueError("Desteklenmeyen teknik otomasyon ayarı.")
    for field in ("enabled","autoSafe"):
        if field in payload and not isinstance(payload[field],bool):
            raise ValueError("Teknik otomasyon seçimi doğru/yanlış olmalıdır.")
    if "maxTargets" in payload and (type(payload["maxTargets"]) is not int or not 1<=payload["maxTargets"]<=5):
        raise ValueError("Bir çalışmada 1–5 hedef incelenebilir.")
    config.update(payload)
    with db() as con:
        con.execute("INSERT INTO technical_config(site_id,data) VALUES(?,?) ON CONFLICT(site_id) DO UPDATE SET data=excluded.data",(site_id,dump(config)))
    return config


def _public(site,target):
    url = target["url"]
    if not engine.same_origin(site["url"],url):
        raise ValueError("Teknik hedef bu siteye ait değil.")
    response = request(url,timeout=12,max_bytes=MAX_HTML)
    if response["status"]!=200 or not engine.same_origin(site["url"],response["url"]) or "text/html" not in response["headers"].get("content-type","").lower():
        raise NetworkError("Teknik hedef gerçek HTML olarak doğrulanamadı.")
    return _html(response["body"].decode("utf-8-sig",errors="strict"))


def _files(site):
    client = ikas.Client(site)
    response = json_request(V1_URL,{"query":FILE_QUERY,"variables":{"storefrontId":site["ikasStorefrontId"]}},{"Authorization":"Bearer "+client.access_token()},timeout=12)
    values = response.get("data",{}).get("listStorefrontJSScript") if isinstance(response,dict) and not response.get("errors") else None
    if not isinstance(values,list) or len(values)>2000:
        raise NetworkError("İkas teknik kayıt listesi doğrulanamadı.")
    return values


def _product(site,target):
    if not ikas.connection_ready(site):
        raise ValueError("İkas mağaza bağlantısı doğrulanmış değil.")
    response = json_request(V1_URL,{"query":PRODUCT_QUERY,"variables":{"id":{"eq":target["id"]}}},{"Authorization":"Bearer "+ikas.Client(site).access_token()},timeout=12)
    rows = response.get("data",{}).get("listProduct",{}).get("data") if isinstance(response,dict) and not response.get("errors") else None
    if not isinstance(rows,list) or len(rows)!=1 or not isinstance(rows[0],dict) or rows[0].get("id")!=target["id"]:
        raise ValueError("İkas ürününün düzenlenebilir kaydı tekil olarak doğrulanamadı.")
    row,channel = rows[0],site["ikasConnection"].get("salesChannelId")
    meta = row.get("metaData")
    if row.get("deleted") or not channel or not any(isinstance(value,dict) and value.get("id")==channel and value.get("status")=="VISIBLE" for value in row.get("salesChannels") or []):
        raise ValueError("Ürün bu mağazanın görünür satış kanalında değil.")
    if not isinstance(meta,dict) or not isinstance(meta.get("id"),str) or not isinstance(meta.get("slug"),str) or not meta["slug"] or any(char in meta["slug"] for char in "/\\?#"):
        raise ValueError("Ürünün mevcut metadata kimliği ve adresi doğrulanamadı.")
    expected = site["url"].rstrip("/")+"/"+quote(meta["slug"],safe="-._~")
    if expected!=target["url"]:
        raise ValueError("Ürün adresi envanterdeki hedeften farklı; eski adrese yazılmaz.")
    if any(value not in meta for value in ("pageTitle","description","disableIndex","canonicals")) or any(meta[value] is not None and not isinstance(meta[value],str) for value in ("pageTitle","description")):
        raise ValueError("İkas tam SEO metadata alanlarını göstermiyor.")
    return {"values":{key:meta.get(key) for key in ("pageTitle","description")},"version":row.get("updatedAt"),"guard":{"metaId":meta["id"],"slug":meta["slug"],"disableIndex":meta["disableIndex"],"canonicals":meta["canonicals"],"name":row.get("name"),"description":row.get("description"),"shortDescription":row.get("shortDescription")}}


def _product_document(site,target,source):
    soup = BeautifulSoup(_public(site,target),"html.parser")
    canonicals = soup.find_all("link",rel="canonical")
    heading = soup.find("h1")
    expected = engine.normalized(str(source["guard"]["name"] or ""))
    # CSR storefronts may serialize a real SEO title without H1. A merchant's
    # exact, freshly read pageTitle is also evidence of this record's identity;
    # it is not approval to rewrite an explicit SEO title after a product rename.
    # Do not infer title suffixes or accept a contradictory visible H1.
    title = soup.title.get_text(" ",strip=True) if soup.title else ""
    allowed_titles = {expected}
    explicit_title = source.get("values",{}).get("pageTitle")
    if isinstance(explicit_title,str) and engine.normalized(explicit_title):
        allowed_titles.add(engine.normalized(explicit_title))
    identity = engine.normalized(heading.get_text(" ",strip=True))==expected if heading else engine.normalized(title) in allowed_titles
    if not soup.head or not expected or not identity or len(canonicals)!=1 or canonicals[0].get("href")!=target["url"]:
        raise ValueError("Canlı ürün başlığı ve canonical adresi API ürünüyle eşleşmiyor.")
    return soup


def _public_head(soup):
    """Retain the real theme fallback, including absent versus empty metadata."""
    description = soup.find("meta",attrs={"name":"description"})
    return {"title":soup.title.get_text(" ",strip=True) if soup.title else None,"description":description.get("content","") if description else None}


def _description_snippet(value,limit=160):
    """Copy source words, preferring whole specification segments over a cutoff."""
    text = " ".join(BeautifulSoup(str(value or ""),"html.parser").get_text(" ",strip=True).split()).rstrip(" |")
    if len(text)<=limit:
        return text
    if "|" in text:
        result = ""
        for segment in (value.strip() for value in text.split("|")):
            if not segment:
                continue
            candidate = result+" | "+segment if result else segment
            if len(candidate)>limit:
                break
            result = candidate
        if result:
            return result
        # A first segment longer than the limit can still yield a literal
        # word-boundary prefix, without copying half of a later specification.
        text = text.split("|",1)[0].strip()
    clipped = text[:limit]
    if len(text)>limit and not text[limit].isspace():
        clipped = clipped.rsplit(" ",1)[0] if " " in clipped else ""
    return clipped.rstrip(" |")


def _read(site,target,cached_files=None):
    if not engine.same_origin(site["url"],target.get("url","")):
        raise ValueError("Teknik hedef bu siteye ait değil.")
    if target["adapter"]=="ikas_product":
        return _product(site,target)
    if target["adapter"]=="ikas_file":
        values = cached_files if cached_files is not None else _files(site)
        matches = [row for row in values if row.get("id")==target["id"]]
        duplicates = [row for row in values if row.get("fileName")==target["fileName"] and row.get("storefrontId")==site["ikasStorefrontId"] and row.get("isActive") and not row.get("deleted")]
        if len(matches)!=1 or len(duplicates)!=1:
            raise ValueError("İkas dosya kimliği tekil değil veya uygulama bu kayda erişemiyor.")
        row = matches[0]
        if row.get("deleted") or row.get("isActive") is not True or row.get("contentType")!="FILE" or row.get("storefrontId")!=site["ikasStorefrontId"] or row.get("fileName")!=target["fileName"] or not isinstance(row.get("scriptContent"),str):
            raise ValueError("İkas teknik dosyasının mağaza, tür ve aktiflik bilgileri eşleşmiyor.")
        html = _html(row["scriptContent"])
        if len(html.encode())>MAX_HTML:
            raise ValueError("Teknik dosya güvenli boyut sınırını aşıyor.")
        soup = BeautifulSoup(html,"html.parser")
        marker = soup.find("meta",attrs={"name":"ezar-seo-content-id"})
        if not marker or marker.get("content")!=target["contentId"]:
            raise ValueError("Dosya bu merkezin yönetilen içeriğiyle eşleşmiyor.")
        return {"values":{"html":html},"version":row.get("updatedAt")}
    if target["adapter"]=="wordpress":
        if not engine.same_origin(site["url"],target["endpoint"]) or "/wp-json/wp/v2/" not in target["endpoint"]:
            raise ValueError("WordPress API hedefi bu siteye ait değil.")
        row = json_request(target["endpoint"]+"?context=edit",headers=engine.wp_headers(site),timeout=12)
        marker = "<!-- ezar-seo-content:"+target["contentId"]+" -->"
        raw = row.get("content",{}).get("raw","") if isinstance(row,dict) else ""
        if not isinstance(row,dict) or row.get("id")!=target["id"] or row.get("status")!="publish" or row.get("link")!=target["url"] or marker not in raw:
            raise ValueError("WordPress kaydı merkezin bu siteye ait yayınıyla eşleşmiyor.")
        title,excerpt = row.get("title",{}).get("raw"),row.get("excerpt",{}).get("raw")
        if not isinstance(title,str) or not isinstance(excerpt,str):
            raise ValueError("WordPress düzenlenebilir alanları göstermiyor.")
        return {"values":{"title":title,"excerpt":excerpt},"version":row.get("modified_gmt"),"contentHash":_hash(raw)}
    raise ValueError("Bu teknik adaptör yazma işlemini desteklemiyor.")


def _patch_html(site,target,before):
    from .ikas_render import article_structured_data
    soup = BeautifulSoup(before,"html.parser")
    if not soup.head or not soup.find("h1"):
        raise ValueError("Yönetilen HTML başlık/gövde yapısı geçerli değil.")
    item,fields = target["item"],[]
    if engine.normalized(soup.find("h1").get_text(" ",strip=True))!=engine.normalized(str(item["title"])):
        raise ValueError("Yönetilen yazının başlığı dışarıdan değişti; otomatik üzerine yazılmaz.")
    sample = engine.normalized(BeautifulSoup(str(item.get("html") or ""),"html.parser").get_text(" ",strip=True))[:180]
    if not sample or sample not in engine.normalized(soup.get_text(" ",strip=True)):
        raise ValueError("Yönetilen yazının gövdesi kayıtla eşleşmiyor; otomatik değiştirilmez.")
    robots = soup.find("meta",attrs={"name":"robots"})
    if robots and "noindex" in str(robots.get("content","")).lower():
        return before,[]
    title = soup.find("title")
    if not title or not title.get_text(strip=True):
        if title:
            title.decompose()
        title = soup.new_tag("title")
        title.string = str(item.get("metaTitle") or item["title"])
        soup.head.append(title)
        fields.append("title")
    description = soup.find("meta",attrs={"name":"description"})
    text = str(item.get("metaDescription") or item.get("excerpt") or "").strip()
    if text and (not description or not str(description.get("content","")).strip()):
        if description:
            description.decompose()
        description = soup.new_tag("meta",attrs={"name":"description","content":text})
        soup.head.append(description)
        fields.append("description")
    canonical = soup.find("link",rel="canonical")
    if canonical and canonical.get("href")!=target["url"]:
        raise ValueError("Mevcut canonical farklı; otomatik değiştirilmez.")
    if not canonical:
        soup.head.append(soup.new_tag("link",attrs={"rel":"canonical","href":target["url"]}))
        fields.append("canonical")
    own = soup.find("script",id="ezar-seo-structured-data")
    foreign_types = set()
    for tag in soup.find_all("script",type="application/ld+json"):
        if tag is own:
            continue
        try:
            data = json.loads(tag.string or tag.get_text())
            rows = data if isinstance(data,list) else data.get("@graph",[data]) if isinstance(data,dict) else []
            for row in rows:
                if isinstance(row,dict):
                    kind = row.get("@type",[])
                    foreign_types.update(kind if isinstance(kind,list) else [kind])
        except (ValueError,TypeError):
            raise ValueError("Mevcut yapılandırılmış veri çözümlenemedi; üzerine yazılmadı.") from None
    desired = [row for row in article_structured_data(site,item,target["url"]) if row["@type"] not in foreign_types and not (row["@type"] in ("Article","BlogPosting") and foreign_types.intersection({"Article","BlogPosting","NewsArticle"}))]
    try:
        existing = json.loads(own.string or own.get_text()) if own else []
    except (ValueError,TypeError):
        existing = None
    if desired and existing!=desired:
        if own:
            own.decompose()
        tag = soup.new_tag("script",attrs={"id":"ezar-seo-structured-data","type":"application/ld+json"})
        tag.string = dump(desired).replace("<","\\u003c").replace(">","\\u003e").replace("&","\\u0026").replace("\u2028","\\u2028").replace("\u2029","\\u2029")
        soup.head.append(tag)
        fields.append("structured_data")
    return str(soup) if fields else before,fields


def _targets(site,limit):
    targets,capabilities,files = [],[],None
    if site.get("connectionType")=="ikas" and ikas.file_ready(site):
        try:
            files = _files(site)
        except (ValueError,NetworkError):
            files = []
            capabilities.append({"id":"managed_html_read","supported":False,"reason":"Uygulamanın mevcut FILE kayıtlarını okuma yetkisi doğrulanamadı."})
        with db() as con:
            rows = con.execute("SELECT p.publication_key,p.data FROM ikas_publications p LEFT JOIN technical_checks c ON c.site_id=p.site_id AND c.target_key=p.publication_key WHERE p.site_id=? AND p.status='verified' ORDER BY c.checked_at ASC,p.updated_at DESC",(site["id"],)).fetchall()
        for row in rows:
            data = json.loads(row["data"])
            if data.get("kind")!="content" or data.get("fingerprint")!=ikas._fingerprint(site) or not data.get("scriptId") or not engine.same_origin(site["url"],data.get("url","")):
                continue
            if files:
                targets.append({"adapter":"ikas_file","key":row["publication_key"],"id":data["scriptId"],"contentId":data["contentId"],"fileName":data["fileName"],"url":data["url"],"item":data["item"]})
        capabilities.append({"id":"managed_html","supported":bool(files),"writePermission":"requires_actual_write_verification","scope":"Bu uygulamanın doğrulanmış FILE içerikleri","fields":["missing_title","missing_description","missing_canonical","article_schema","breadcrumb_schema"]})
    if site.get("connectionType")=="ikas" and ikas.connection_ready(site):
        with db() as con:
            rows = con.execute("SELECT i.data FROM inventory i WHERE i.site_id=?",(site["id"],)).fetchall()
        for row in rows:
            item = json.loads(row["data"])
            product_id = (item.get("meta") or {}).get("ikasProductId")
            if item.get("active") is False or item.get("type")!="product" or not isinstance(product_id,str) or not product_id or not engine.same_origin(site["url"],item.get("url","")):
                continue
            targets.append({"adapter":"ikas_product","key":"ikas-product:"+product_id,"id":product_id,"url":item["url"]})
        capabilities.append({"id":"ikas_product_metadata","supported":True,"writePermission":"requires_actual_write_verification","scope":"Doğrulanmış mağazanın görünür ürünlerinde yalnız boş SEO başlığı/açıklaması","fields":["pageTitle","description"],"preserved":["slug","disableIndex","canonicals","translations","variants"]})
    elif site.get("connectionType")=="wordpress":
        headers = engine.wp_headers(site)
        for kind in ("posts","pages"):
            endpoint = site["url"].rstrip("/")+"/wp-json/wp/v2/"+kind
            schema = json_request(endpoint,headers=headers,method="OPTIONS",timeout=12)
            properties = schema.get("schema",{}).get("properties",{}) if isinstance(schema,dict) else {}
            writable = [key for key in ("title","excerpt") if isinstance(properties.get(key),dict) and not properties[key].get("readonly")]
            if not writable:
                continue
            capabilities.append({"id":"wordpress_"+kind,"supported":True,"fields":writable,"scope":"Yalnız merkezin yayımladığı, edit bağlamıyla doğrulanan kayıtlar"})
            with db() as con:
                rows = con.execute("SELECT * FROM contents WHERE site_id=? AND status='published' AND type "+("IN ('city','page')" if kind=="pages" else "NOT IN ('city','page')")+" ORDER BY published_at DESC LIMIT ?",(site["id"],limit)).fetchall()
            for row in rows:
                item = engine.content_record(row)
                slug = item.get("slug","")[:130]+"-"+row["id"][:10]
                records = json_request(endpoint+"?"+urlencode({"slug":slug,"context":"edit","status":"publish"}),headers=headers,timeout=12)
                if not isinstance(records,list) or len(records)!=1 or type(records[0].get("id")) is not int:
                    continue
                targets.append({"adapter":"wordpress","key":"wp:"+row["id"],"id":records[0]["id"],"contentId":row["id"],"url":row["published_url"],"endpoint":endpoint+"/"+str(records[0]["id"]),"item":item,"writable":writable})
    capabilities.extend([{"id":"global_theme_performance_redirects","supported":False,"reason":"Tema, sunucu, performans ve yönlendirme değişiklikleri için hedefe özel adaptör gerekir."},{"id":"wordpress_head_meta","supported":False,"reason":"WordPress çekirdek excerpt alanı SEO description değildir; kayıtlı SEO eklentisi/tema head adaptörü olmadan head metası değiştirilemez."}])
    if not targets:
        capabilities.append({"id":"managed_targets","supported":False,"reason":"Yazılabilir ve bu merkeze ait doğrulanmış hedef kayıt bulunamadı."})
    with db() as con:
        checked = {row["target_key"]:row["checked_at"] for row in con.execute("SELECT target_key,checked_at FROM technical_checks WHERE site_id=?",(site["id"],))}
    targets.sort(key=lambda target:(checked.get(target["key"],""),target["key"]))
    return targets[:limit],capabilities,files


def _scan(site,config):
    targets,capabilities,files = _targets(site,config["maxTargets"])
    findings,errors,read_adapters = [],[],set()
    attempted = 0
    started = time.monotonic()
    for target in targets:
        if time.monotonic()-started>60:
            errors.append("Bu çalışmanın süre sınırına ulaşıldı; kalan hedefler sonraki taramada incelenecek.")
            break
        # This is an attempt timestamp, not successful verification. Persist
        # before network work so a rejected/failed or interrupted target cannot
        # monopolize the bounded daily scan and starve the rest of the catalogue.
        with db() as con:
            con.execute("INSERT INTO technical_checks(site_id,target_key,checked_at) VALUES(?,?,?) ON CONFLICT(site_id,target_key) DO UPDATE SET checked_at=excluded.checked_at",(site["id"],target["key"],now()))
        attempted += 1
        try:
            before = _read(site,target,files)
            read_adapters.add(target["adapter"])
            public_before = None
            if target["adapter"]=="ikas_file":
                if _public(site,target)!=before["values"]["html"]:
                    raise ValueError("API ve canlı dosya farklı; sürüm uzlaştırılmadan teknik değişiklik yapılmaz.")
                html,fields = _patch_html(site,target,before["values"]["html"])
                after = {"html":html}
            elif target["adapter"]=="ikas_product":
                public_before = _public_head(_product_document(site,target,before))
                after,fields = dict(before["values"]),[]
                if before["guard"]["disableIndex"] is not True:
                    name = " ".join(BeautifulSoup(str(before["guard"]["name"] or ""),"html.parser").get_text(" ",strip=True).split())
                    description = _description_snippet(before["guard"]["shortDescription"] or before["guard"]["description"])
                    for key,value in (("pageTitle",name),("description",description)):
                        if value and not str(before["values"].get(key) or "").strip():
                            after[key] = value
                            fields.append(key)
            else:
                after,fields = dict(before["values"]),[]
                for key in target["writable"]:
                    value = target["item"].get(key,"")
                    if value and not BeautifulSoup(before["values"].get(key,""),"html.parser").get_text(strip=True):
                        after[key] = str(value)
                        fields.append(key)
            if not fields:
                continue
            data = {"target":target,"before":before,"after":after,"fields":fields,"autoSafe":True,"configuration":_configuration(site),"beforeHash":_hash(before),"afterHash":_hash(after)}
            if public_before is not None:
                data["publicBefore"] = public_before
            identifier = _hash([site["id"],target["key"],data["beforeHash"],data["afterHash"],data["configuration"],public_before])
            with db() as con:
                con.execute("INSERT INTO technical_candidates(id,site_id,target_key,status,data,created_at,updated_at) VALUES(?,?,?,'ready',?,?,?) ON CONFLICT(id) DO NOTHING",(identifier,site["id"],target["key"],dump(data),now(),now()))
            findings.append(identifier)
        except (ValueError,NetworkError) as exc:
            errors.append({"url":target["url"],"message":str(exc)[:350]})
    for capability in capabilities:
        adapter = {"managed_html":"ikas_file","ikas_product_metadata":"ikas_product","wordpress_posts":"wordpress","wordpress_pages":"wordpress"}.get(capability["id"])
        if adapter:
            capability["supported"] = adapter in read_adapters
            capability["state"] = "read_verified" if adapter in read_adapters else "not_verified"
            capability["writePermission"] = "requires_actual_write_verification"
            if adapter not in read_adapters:
                capability["reason"] = "Bu taramada kimliği ve düzenlenebilir kaynak alanları doğrulanan hedef bulunamadı."
    return {"capabilities":capabilities,"candidateIds":findings,"errors":errors,"scanned":attempted}


def _save_revision(site_id,identifier,data,status):
    with db() as con:
        con.execute("UPDATE technical_revisions SET status=?,data=?,updated_at=? WHERE id=? AND site_id=?",(status,dump(data),now(),identifier,site_id))


def _ledger(site,target,html,revision_id,state):
    if target["adapter"]!="ikas_file":
        return
    _current(site)
    with db() as con:
        row = con.execute("SELECT data FROM ikas_publications WHERE site_id=? AND publication_key=?",(site["id"],target["key"])).fetchone()
        if not row:
            return
        data = json.loads(row["data"])
        if data.get("scriptId")!=target["id"] or data.get("fingerprint")!=ikas._fingerprint(site):
            raise ValueError("Teknik kayıt ana yayının kimliğiyle eşleşmiyor.")
        data.update(technicalHtmlHash=hashlib.sha256(html.encode()).hexdigest(),technicalRevisionId=revision_id,technicalVerification=state)
        con.execute("UPDATE ikas_publications SET data=?,updated_at=? WHERE site_id=? AND publication_key=?",(dump(data),now(),site["id"],target["key"]))


def _write(site,target,values,fields):
    _current(site)
    if target["adapter"]=="ikas_file":
        client = ikas.Client(site)
        # Preserve the already-verified FILE identity explicitly. A native body
        # acknowledgement alone does not prove the public FILE was regenerated.
        # Omit merchant-owned name, priority, order and activation attributes.
        payload = {"id":target["id"],"contentType":"FILE","fileName":target["fileName"],"storefrontId":site["ikasStorefrontId"],"scriptContent":values["html"]}
        try:
            response = json_request(ikas.GRAPHQL_URL,{"query":FILE_UPDATE,"variables":{"input":payload}},{"Authorization":"Bearer "+client.access_token()},timeout=12)
        except NetworkError as exc:
            if "HTTP 401" in str(exc) or "HTTP 403" in str(exc):
                raise PermissionRequired("İkas mevcut dosyayı düzenleme yetkisi vermedi.") from None
            raise
        errors = response.get("errors",[]) if isinstance(response,dict) else []
        denied = {"FORBIDDEN","UNAUTHORIZED","ACCESS_DENIED","PERMISSION_DENIED","INSUFFICIENT_SCOPE"}
        if any(isinstance(error,dict) and str((error.get("extensions") or {}).get("code","")) in denied for error in errors):
            raise PermissionRequired("İkas mevcut dosyayı düzenleme yetkisi vermedi.")
        record = response.get("data",{}).get("updateStorefrontJSScript") if isinstance(response,dict) and not errors else None
        if not isinstance(record,dict) or record.get("id")!=target["id"] or record.get("storefrontId")!=site["ikasStorefrontId"] or record.get("fileName")!=target["fileName"] or record.get("contentType")!="FILE":
            raise NetworkError("İkas teknik güncelleme yanıtı doğrulanamadı; aynı kayıt kontrol edilecek.")
    elif target["adapter"]=="ikas_product":
        if not fields or set(fields)-{"pageTitle","description"}:
            raise ValueError("Ürün güncellemesi yalnız desteklenen SEO alanlarını içerebilir.")
        try:
            response = json_request(ikas.GRAPHQL_URL,{"query":PRODUCT_UPDATE,"variables":{"input":{"id":target["id"],"metaData":{key:values[key] for key in fields}}}},{"Authorization":"Bearer "+ikas.Client(site).access_token()},timeout=12)
        except NetworkError as exc:
            if "HTTP 401" in str(exc) or "HTTP 403" in str(exc):
                raise PermissionRequired("İkas ürün SEO alanlarını düzenleme yetkisi vermedi.") from None
            raise
        errors = response.get("errors",[]) if isinstance(response,dict) else []
        if any(isinstance(error,dict) and str((error.get("extensions") or {}).get("code","")).upper() in {"FORBIDDEN","UNAUTHORIZED","ACCESS_DENIED","PERMISSION_DENIED","INSUFFICIENT_SCOPE"} for error in errors):
            raise PermissionRequired("İkas ürün SEO alanlarını düzenleme yetkisi vermedi.")
        record = response.get("data",{}).get("updateProduct") if isinstance(response,dict) and not errors else None
        if not isinstance(record,dict) or record.get("id")!=target["id"]:
            raise NetworkError("İkas ürün güncellemesi doğrulanamadı; aynı ürün kimliği kontrol edilecek.")
    elif target["adapter"]=="wordpress":
        try:
            json_request(target["endpoint"],{key:values[key] for key in fields},headers=engine.wp_headers(site),timeout=12)
        except NetworkError as exc:
            if "HTTP 401" in str(exc) or "HTTP 403" in str(exc):
                raise PermissionRequired("WordPress bu kaydı düzenleme yetkisi vermedi.") from None
            raise
    else:
        raise ValueError("Desteklenmeyen teknik yazma yolu.")


def _verify(site,revision_id,data,*,rollback=False):
    target = data["target"]
    desired = data["before"]["values"] if rollback else data["after"]
    current = _read(site,target)
    for key in ("guard","contentHash"):
        if key in data["before"] and current.get(key)!=data["before"][key]:
            raise ValueError("Teknik değişiklik dışındaki ürün/gövde alanları değişti; üzerine yazılmadı.")
    if current["values"]!=desired:
        allowed = data["after"] if rollback else data["before"]["values"]
        if current["values"]==allowed:
            return "pending"
        raise ValueError("Hedef başka bir işlemde değişti; teknik işlem üzerine yazmadı.")
    if target["adapter"]=="ikas_file":
        if _public(site,target)!=desired["html"]:
            return "pending"
        _ledger(site,target,desired["html"],revision_id,"rolled_back" if rollback else "verified")
    elif target["adapter"]=="ikas_product":
        soup = _product_document(site,target,current)
        if rollback:
            if not isinstance(data.get("publicBefore"),dict):
                raise ValueError("Geri alma öncesindeki canlı başlık kaydı yok; canlı geri alma doğrulanamaz.")
            if _public_head(soup)!=data["publicBefore"]:
                return "pending"
        else:
            if "pageTitle" in data["fields"] and (not soup.title or engine.normalized(str(desired["pageTitle"])) not in engine.normalized(soup.title.get_text(" ",strip=True))):
                return "pending"
            description = soup.find("meta",attrs={"name":"description"})
            if "description" in data["fields"] and (not description or engine.normalized(description.get("content",""))!=engine.normalized(str(desired["description"]))):
                return "pending"
    return "rolled_back" if rollback else "applied"


def _apply(site,candidate_id):
    with db() as con:
        row = con.execute("SELECT * FROM technical_candidates WHERE id=? AND site_id=?",(candidate_id,site["id"])).fetchone()
        if not row:
            raise ValueError("Teknik öneri bu siteye ait değil.")
        candidate = json.loads(row["data"])
        existing = con.execute("SELECT * FROM technical_revisions WHERE site_id=? AND candidate_id=? ORDER BY created_at DESC LIMIT 1",(site["id"],candidate_id)).fetchone()
    if existing:
        return _recheck(site,dict(existing))
    current = _read(site,candidate["target"])
    if candidate["configuration"]!=_configuration(site) or _hash(current)!=candidate["beforeHash"]:
        raise ValueError("Önerinin kaynağı değişti; yeniden tara ve güncel farkı incele.")
    if candidate["target"]["adapter"]=="ikas_file" and _public(site,candidate["target"])!=candidate["before"]["values"]["html"]:
        raise ValueError("Canlı dosya sürümü değişti; eski öneri uygulanmadı.")
    if candidate["target"]["adapter"]=="ikas_product" and _public_head(_product_document(site,candidate["target"],current))!=candidate.get("publicBefore"):
        raise ValueError("Canlı ürün başlığı taramadan sonra değişti; eski öneri uygulanmadı.")
    identifier = engine.ident()
    data = {**candidate,"verifyAttempts":0,"nextCheckAt":time.time()+300}
    with db() as con:
        con.execute("INSERT INTO technical_revisions(id,site_id,candidate_id,status,data,created_at,updated_at) VALUES(?,?,?,'submitting',?,?,?)",(identifier,site["id"],candidate_id,dump(data),now(),now()))
        con.execute("UPDATE technical_candidates SET status='submitting',updated_at=? WHERE id=? AND site_id=?",(now(),candidate_id,site["id"]))
    try:
        _write(site,data["target"],data["after"],data["fields"])
        data["writeAccepted"] = True
        _save_revision(site["id"],identifier,data,"pending")
        state = _verify(site,identifier,data)
    except NetworkError:
        state = "pending"
        data["message"] = "Gönderilen değişiklik aynı kayıt kimliğiyle kontrol ediliyor; yeni kayıt oluşturulmadı."
    except PermissionRequired:
        state = "needs_permission"
        data["message"] = "Hedef API bu alanı düzenleme yetkisi vermedi; yetki tamamlanmalıdır."
    except ValueError:
        state = "conflict"
        data["message"] = "Hedefin kimliği veya sürümü değişti; güvenli uzlaştırma gerekir."
    _save_revision(site["id"],identifier,data,state)
    with db() as con:
        con.execute("UPDATE technical_candidates SET status=?,updated_at=? WHERE id=? AND site_id=?",(state,now(),candidate_id,site["id"]))
    return {"revisionId":identifier,"state":state}


def _recheck(site,row):
    data,identifier = json.loads(row["data"]),row["id"]
    if data["configuration"]!=_configuration(site):
        raise ValueError("Teknik revizyon eski bağlantıya ait.")
    if row["status"] in ("rolled_back","conflict","needs_permission"):
        return {"revisionId":identifier,"state":row["status"]}
    try:
        rollback = bool(data.get("rollbackRequested"))
        current = _read(site,data["target"])
        flag = "rollbackWriteAccepted" if rollback else "writeAccepted"
        source_values = data["after"] if rollback else data["before"]["values"]
        source_hash = data.get("rollbackBeforeHash") if rollback else data["beforeHash"]
        if not data.get(flag) and current["values"]==source_values:
            if _hash(current)!=source_hash:
                raise ValueError("Belirsiz yazma sonrası kaynak sürümü değişti.")
            if data["target"]["adapter"]=="ikas_file" and _public(site,data["target"])!=source_values["html"]:
                raise ValueError("Belirsiz yazma sonrası canlı dosya kaynak sürümünden farklı.")
            _write(site,data["target"],data["before"]["values"] if rollback else data["after"],data["fields"])
            data[flag] = True
            _save_revision(site["id"],identifier,data,"pending")
        state = _verify(site,identifier,data,rollback=rollback)
    except NetworkError:
        state = "pending"
    except PermissionRequired:
        state = "needs_permission"
    except ValueError:
        state = "conflict"
    data["verifyAttempts"] = data.get("verifyAttempts",0)+1
    data["nextCheckAt"] = time.time()+300
    if state=="pending" and data["verifyAttempts"]>=24:
        state = "verification_failed"
    _save_revision(site["id"],identifier,data,state)
    with db() as con:
        con.execute("UPDATE technical_candidates SET status=?,updated_at=? WHERE id=? AND site_id=?",(state,now(),row["candidate_id"],site["id"]))
    return {"revisionId":identifier,"state":state}


def _rollback(site,revision_id):
    with db() as con:
        row = con.execute("SELECT * FROM technical_revisions WHERE id=? AND site_id=?",(revision_id,site["id"])).fetchone()
    if not row:
        raise ValueError("Revizyon bu siteye ait değil.")
    data = json.loads(row["data"])
    if data["configuration"]!=_configuration(site):
        raise ValueError("Revizyon bağlantısı değişti; geri alma uygulanmadı.")
    if data["target"]["adapter"]=="ikas_product" and not isinstance(data.get("publicBefore"),dict):
        raise ValueError("Revizyonun önceki canlı başlığı kaydedilmemiş; güvenli geri alma doğrulanamaz.")
    current = _read(site,data["target"])
    if current["values"]==data["before"]["values"]:
        data.update(rollbackRequested=True,rollbackWriteAccepted=True,nextCheckAt=time.time()+300,verifyAttempts=0)
        state = _verify(site,revision_id,data,rollback=True)
        _save_revision(site["id"],revision_id,data,state)
        with db() as con:
            con.execute("UPDATE technical_candidates SET status=?,updated_at=? WHERE id=? AND site_id=?",(state,now(),row["candidate_id"],site["id"]))
        return {"revisionId":revision_id,"state":state}
    if current["values"]!=data["after"]:
        raise ValueError("Revizyon sonrası dış değişiklik var; geri alma üzerine yazamaz.")
    for key in ("guard","contentHash"):
        if key in data["before"] and current.get(key)!=data["before"][key]:
            raise ValueError("Revizyon sonrası ürün/gövde alanları değişti; geri alma uygulanmadı.")
    if data["target"]["adapter"]=="ikas_file" and _public(site,data["target"])!=data["after"]["html"]:
        raise ValueError("Canlı son sürüm doğrulanmadan geri alma yapılmaz.")
    data.update(rollbackRequested=True,rollbackBeforeHash=_hash(current),nextCheckAt=time.time()+300,verifyAttempts=0)
    _save_revision(site["id"],revision_id,data,"submitting")
    try:
        _write(site,data["target"],data["before"]["values"],data["fields"])
        data["rollbackWriteAccepted"] = True
        _save_revision(site["id"],revision_id,data,"pending")
        state = _verify(site,revision_id,data,rollback=True)
    except NetworkError:
        state = "pending"
    except PermissionRequired:
        state = "needs_permission"
    except ValueError:
        state = "conflict"
    _save_revision(site["id"],revision_id,data,state)
    with db() as con:
        con.execute("UPDATE technical_candidates SET status=?,updated_at=? WHERE id=? AND site_id=?",(state,now(),row["candidate_id"],site["id"]))
    return {"revisionId":revision_id,"state":state}


def run_for_site(site_id,*,apply_safe=None):
    init_schema()
    site,config = engine.get_site(site_id,True),get_config(site_id)
    if not config["enabled"]:
        return {"state":"disabled"}
    identifier = engine.ident()
    with _lease(site_id):
        with db() as con:
            con.execute("INSERT INTO technical_runs(id,site_id,mode,status,started_at) VALUES(?,?,'scan','running',?)",(identifier,site_id,now()))
        try:
            result = _scan(site,config)
            automatic = site.get("publishMode")=="auto" and config["autoSafe"] if apply_safe is None else apply_safe
            result["changes"] = [_apply(site,value) for value in result["candidateIds"]] if automatic else []
            state = "partial" if result["errors"] else "completed"
        except Exception:
            with db() as con:
                con.execute("UPDATE technical_runs SET status='failed',data=?,finished_at=? WHERE id=?",(dump({"message":"Teknik kontrol tamamlanamadı; bağlantı ve yetkileri kontrol edin."}),now(),identifier))
            raise
        with db() as con:
            con.execute("UPDATE technical_runs SET status=?,data=?,finished_at=? WHERE id=?",(state,dump(result),now(),identifier))
        return {"runId":identifier,"state":state,**result}


def queue_task(site_id,mode,payload=None):
    init_schema()
    engine.get_site(site_id)
    payload = payload or {}
    if mode not in ("scan","apply","rollback"):
        raise ValueError("Teknik işlem desteklenmiyor.")
    allowed = {"scan":set(),"apply":{"candidateIds"},"rollback":{"revisionId"}}[mode]
    if not isinstance(payload,dict) or set(payload)-allowed:
        raise ValueError("Teknik görev desteklenmeyen alan içeriyor.")
    if mode=="apply":
        values = payload.get("candidateIds")
        if not isinstance(values,list) or not 1<=len(values)<=3 or any(not isinstance(value,str) or len(value)>100 for value in values) or len(set(values))!=len(values):
            raise ValueError("1–3 tekil teknik öneri seçilmelidir.")
        with db() as con:
            for value in values:
                if not con.execute("SELECT 1 FROM technical_candidates WHERE site_id=? AND id=?",(site_id,value)).fetchone():
                    raise ValueError("Teknik öneri bu siteye ait değil.")
    if mode=="rollback":
        with db() as con:
            if not con.execute("SELECT 1 FROM technical_revisions WHERE site_id=? AND id=?",(site_id,payload.get("revisionId"))).fetchone():
                raise ValueError("Revizyon bu siteye ait değil.")
    identifier = engine.ident()
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        con.execute("INSERT INTO technical_tasks(id,site_id,mode,data,status,created_at,updated_at) VALUES(?,?,?,?,'queued',?,?)",(identifier,site_id,mode,dump(payload),now(),now()))
        job_id = engine.ident()
        con.execute("INSERT INTO jobs(id,site_id,kind,ref_id,status,due_at,created_at) VALUES(?,?,'technical',?,'queued',?,?)",(job_id,site_id,"technicaltask-"+identifier,time.time(),now()))
    return {"ok":True,"taskId":identifier,"jobId":job_id,"state":"queued"}


def execute_job(site_id,ref_id):
    init_schema()
    if ref_id.startswith("technicalverify-"):
        with db() as con:
            row = con.execute("SELECT * FROM technical_revisions WHERE site_id=? AND id=?",(site_id,ref_id.removeprefix("technicalverify-"))).fetchone()
        if not row:
            raise ValueError("Teknik doğrulama bu siteye ait değil.")
        with _lease(site_id):
            return _recheck(engine.get_site(site_id,True),dict(row))
    if not ref_id.startswith("technicaltask-"):
        return run_for_site(site_id)
    task_id = ref_id.removeprefix("technicaltask-")
    with db() as con:
        row = con.execute("SELECT * FROM technical_tasks WHERE site_id=? AND id=?",(site_id,task_id)).fetchone()
        if not row:
            raise ValueError("Teknik görev bu siteye ait değil.")
        if row["status"]=="completed":
            return {"state":"completed","duplicate":True}
        con.execute("UPDATE technical_tasks SET status='running',updated_at=? WHERE id=?",(now(),task_id))
    payload = json.loads(row["data"])
    try:
        if row["mode"]=="scan":
            result = run_for_site(site_id,apply_safe=False)
        else:
            with _lease(site_id):
                site = engine.get_site(site_id,True)
                result = {"changes":[_apply(site,value) for value in payload["candidateIds"]]} if row["mode"]=="apply" else _rollback(site,payload["revisionId"])
        with db() as con:
            con.execute("UPDATE technical_tasks SET status='completed',updated_at=? WHERE id=?",(now(),task_id))
        return result
    except Exception:
        with db() as con:
            con.execute("UPDATE technical_tasks SET status='failed',updated_at=? WHERE id=?",(now(),task_id))
        raise


def queue_due(site_id):
    config,site = get_config(site_id),engine.get_site(site_id)
    if not config["enabled"]:
        return False
    queued = False
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        for row in con.execute("SELECT id,data FROM technical_revisions WHERE site_id=? AND status IN ('pending','submitting')",(site_id,)).fetchall():
            if json.loads(row["data"]).get("nextCheckAt",0)>time.time():
                continue
            ref = "technicalverify-"+row["id"]
            con.execute("INSERT INTO jobs(id,site_id,kind,ref_id,status,due_at,created_at) VALUES(?,?,'technical',?,'queued',?,?) ON CONFLICT(kind,ref_id) DO UPDATE SET status='queued',due_at=excluded.due_at,attempts=0,last_error=NULL WHERE jobs.status NOT IN ('queued','running')",(engine.ident(),site_id,ref,time.time(),now()))
            queued = True
        local = datetime.now(ZoneInfo(site.get("timezone","Europe/Istanbul")))
        if site.get("autopilot") and local.hour>=site.get("runHour",9):
            day = local.date().isoformat()
            if not con.execute("SELECT 1 FROM technical_daily WHERE site_id=? AND day=?",(site_id,day)).fetchone():
                con.execute("INSERT INTO technical_daily(site_id,day) VALUES(?,?)",(site_id,day))
                con.execute("INSERT INTO jobs(id,site_id,kind,ref_id,status,due_at,created_at) VALUES(?,?,'technical',?,'queued',?,?)",(engine.ident(),site_id,"technicaldaily-"+site_id+"-"+day,time.time(),now()))
                queued = True
    return queued


def _target_title(data):
    target = data["target"]
    name = (data.get("before",{}).get("guard") or {}).get("name") or (target.get("item") or {}).get("title")
    return " ".join(BeautifulSoup(str(name or target["url"]),"html.parser").get_text(" ",strip=True).split())


def report(site_id):
    config = get_config(site_id)
    with db() as con:
        run = con.execute("SELECT * FROM technical_runs WHERE site_id=? ORDER BY started_at DESC LIMIT 1",(site_id,)).fetchone()
        candidates = con.execute("SELECT * FROM technical_candidates WHERE site_id=? ORDER BY created_at DESC LIMIT 30",(site_id,)).fetchall()
        revisions = con.execute("SELECT * FROM technical_revisions WHERE site_id=? ORDER BY created_at DESC LIMIT 30",(site_id,)).fetchall()
        tasks = con.execute("SELECT id,mode,status,created_at,updated_at FROM technical_tasks WHERE site_id=? ORDER BY created_at DESC LIMIT 10",(site_id,)).fetchall()
    result = json.loads(run["data"]) if run else {}
    findings = []
    for row in candidates:
        data = json.loads(row["data"])
        findings.append({"id":row["id"],"title":_target_title(data),"url":data["target"]["url"],"adapter":data["target"]["adapter"],"fields":data["fields"],"autoSafe":data["autoSafe"],"status":row["status"],"beforeHash":data["beforeHash"],"afterHash":data["afterHash"],"preview":_preview(data),"createdAt":row["created_at"]})
    changes = []
    for row in revisions:
        data = json.loads(row["data"])
        changes.append({"id":row["id"],"title":_target_title(data),"candidateId":row["candidate_id"],"url":data["target"]["url"],"fields":data["fields"],"status":row["status"],"createdAt":row["created_at"],"updatedAt":row["updated_at"],"canRollback":row["status"]=="applied","verification":{"ikas_file":"public_html","ikas_product":"api_metadata_and_public_head","wordpress":"wordpress_core_fields"}.get(data["target"]["adapter"],"unknown")})
    return {"siteId":site_id,"config":config,"capabilities":result.get("capabilities",[]),"findings":findings,"changes":changes,"tasks":[dict(row) for row in tasks],"lastRun":{"id":run["id"],"status":run["status"],"startedAt":run["started_at"],"finishedAt":run["finished_at"],"scanned":result.get("scanned",0),"errors":result.get("errors",[])} if run else None,"limitations":["Yalnız gerçek API yetkisi ve yönetilen kayıt kimliği doğrulanan alanlara yazılır.","WordPress excerpt kaydı SEO head açıklaması olarak raporlanmaz.","Tema, hız, robots dosyası veya yönlendirmeler desteklenen hedef adaptör olmadan değiştirilmez."]}


def _preview(data):
    before,after = data["before"]["values"],data["after"]
    if data["target"]["adapter"]!="ikas_file":
        return [{"field":key,"before":before.get(key),"after":after.get(key)} for key in data["fields"]]
    def fields(html):
        soup = BeautifulSoup(html,"html.parser")
        description,canonical = soup.find("meta",attrs={"name":"description"}),soup.find("link",rel="canonical")
        schema = soup.find("script",id="ezar-seo-structured-data")
        try:
            structured = json.loads(schema.string or schema.get_text()) if schema else []
        except (ValueError,TypeError):
            structured = "Geçersiz JSON-LD"
        return {"title":soup.title.get_text(" ",strip=True) if soup.title else "","description":description.get("content","") if description else "","canonical":canonical.get("href","") if canonical else "","structured_data":structured}
    previous,desired = fields(before["html"]),fields(after["html"])
    return [{"field":key,"before":previous.get(key),"after":desired.get(key)} for key in data["fields"]]
