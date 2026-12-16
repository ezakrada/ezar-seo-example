"""Ticimax UrunServis (SOAP) katalog okuyucusu, yalnızca okuma.

Belgelenen yöntemler (https://static.ticimax.com/dokumanlar/webservis.pdf):
- ``SelectUrun(UyeKodu, UrunFiltre f, UrunSayfalama s)``
- ``SelectKategori(UyeKodu, kategoriID)`` (0 tüm kategoriler)

Belge SOAP ad alanlarını vermez; WCF varsayılanları (``http://tempuri.org/``)
kullanılır. Mağazanızın WSDL'i farklıysa ``TICIMAX_SERVICE_NAMESPACE`` ve
``TICIMAX_DATA_NAMESPACE`` ortam değişkenleriyle değiştirilebilir.
"""
import os
import time
import xml.etree.ElementTree as ET
from urllib.parse import urljoin
from xml.sax.saxutils import escape

from ..network import NetworkError, request
from . import catalog

PAGE_SIZE = 100
MAX_PAGES = 200
SERVICE_PATH = "/Servis/UrunServis.svc"
SOAP_ENV = "http://schemas.xmlsoap.org/soap/envelope/"


def _namespaces():
    service = os.getenv("TICIMAX_SERVICE_NAMESPACE", "http://tempuri.org/")
    data = os.getenv("TICIMAX_DATA_NAMESPACE", "http://schemas.datacontract.org/2004/07/")
    return service, data


def _envelope(method, body):
    service, data = _namespaces()
    return (f'<?xml version="1.0" encoding="utf-8"?><soapenv:Envelope xmlns:soapenv="{SOAP_ENV}" xmlns:tem="{escape(service)}" '
            f'xmlns:ns="{escape(data)}"><soapenv:Body><tem:{method}>{body}</tem:{method}></soapenv:Body></soapenv:Envelope>').encode()


def _call(base_url, method, body):
    service, _ = _namespaces()
    result = request(base_url.rstrip("/") + SERVICE_PATH, "POST", _envelope(method, body),
                     {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{service}IUrunServis/{method}"'}, timeout=60)
    raw = result["body"]
    if b"<!DOCTYPE" in raw[:2000].upper():
        raise NetworkError("Ticimax yanıtı güvenli olmayan XML içeriyor.")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise NetworkError("Ticimax geçerli XML döndürmedi.") from exc
    if any(_local(node.tag) == "Fault" for node in root.iter()):
        raise NetworkError("Ticimax isteği reddetti; üye kodunu ve servis yetkilerini kontrol edin.")
    return root


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _children(node):
    return {_local(child.tag): child for child in node}


def _value(fields, *names):
    for name in names:
        node = fields.get(name)
        if node is not None and (node.text or "").strip():
            return node.text.strip()
    return ""


def _number(text):
    try:
        return float(text) if text not in ("", None) else None
    except ValueError:
        return None


def map_product(node, store_url):
    fields = _children(node)
    images = fields.get("Resimler")
    image_count = len(list(images)) if images is not None else 0
    category_names = []
    categories = fields.get("Kategoriler")
    if categories is not None:
        category_names = [(child.text or "").strip() for child in categories if (child.text or "").strip()]
    stock = None
    variants = fields.get("Varyasyonlar")
    if variants is not None:
        amounts = [_number(_value(_children(variant), "StokAdedi")) for variant in variants]
        amounts = [amount for amount in amounts if amount is not None]
        stock = sum(amounts) if amounts else None
    explicit = _value(fields, "UrunSayfaAdresi", "SayfaAdresi", "Url", "UrunUrl")
    url = urljoin(store_url.rstrip("/") + "/", explicit) if explicit else ""
    return catalog.product(
        id=_value(fields, "ID", "UrunKartiID"), name=_value(fields, "UrunAdi"), url=url,
        slug=url.rstrip("/").rsplit("/", 1)[-1] if url else "", seo_title=_value(fields, "SeoSayfaBaslik"),
        meta_description=_value(fields, "SeoSayfaAciklama"), description=_value(fields, "Aciklama"),
        brand=_value(fields, "Marka", "MarkaAdi"), sku=_value(fields, "StokKodu", "UrunKodu"), images=image_count,
        categories=category_names or [name for name in [_value(fields, "AnaKategori")] if name],
        active=_value(fields, "Aktif") or "true", stock=stock)


def map_category(node, store_url):
    fields = _children(node)
    explicit = _value(fields, "Url", "SayfaAdresi", "KategoriUrl")
    return catalog.category(
        id=_value(fields, "ID"), name=_value(fields, "Tanim"), url=urljoin(store_url.rstrip("/") + "/", explicit) if explicit else "",
        parent_id=_value(fields, "PID"), seo_title=_value(fields, "SeoSayfaBaslik"),
        meta_description=_value(fields, "SeoSayfaAciklama"), description=_value(fields, "Icerik", "Aciklama"),
        active=_value(fields, "Aktif") or "true")


def _product_page(base_url, member_code, start):
    body = (f"<tem:UyeKodu>{escape(member_code)}</tem:UyeKodu>"
            "<tem:f><ns:Aktif>-1</ns:Aktif><ns:Firsat>-1</ns:Firsat><ns:Indirimli>-1</ns:Indirimli><ns:KategoriID>0</ns:KategoriID>"
            "<ns:MarkaID>0</ns:MarkaID><ns:UrunKartiID>0</ns:UrunKartiID><ns:Vitrin>-1</ns:Vitrin></tem:f>"
            f"<tem:s><ns:BaslangicIndex>{int(start)}</ns:BaslangicIndex><ns:KayitSayisi>{PAGE_SIZE}</ns:KayitSayisi>"
            "<ns:SiralamaDegeri>ID</ns:SiralamaDegeri><ns:SiralamaYonu>ASC</ns:SiralamaYonu></tem:s>")
    root = _call(base_url, "SelectUrun", body)
    return [node for node in root.iter() if _local(node.tag) == "UrunKarti"]


def fetch_catalog(config, member_code, time_budget=50):
    deadline = time.monotonic() + time_budget
    base, store = config["apiBaseUrl"], config["storeUrl"]
    nodes, truncated = [], False
    for page in range(MAX_PAGES):
        if time.monotonic() > deadline:
            truncated = True
            break
        batch = _product_page(base, member_code, page * PAGE_SIZE)
        nodes.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
    else:
        truncated = True
    root = _call(base, "SelectKategori", f"<tem:UyeKodu>{escape(member_code)}</tem:UyeKodu><tem:kategoriID>0</tem:kategoriID>")
    categories = [map_category(node, store) for node in root.iter() if _local(node.tag) == "Kategori"]
    return {"products": [map_product(node, store) for node in nodes], "categories": categories, "truncated": truncated}
