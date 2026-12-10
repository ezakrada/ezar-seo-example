"""Public network access with DNS-pinned connections and redirect revalidation."""
import http.client
import ipaddress
import json
import os
import socket
import ssl
from urllib.parse import urljoin, urlsplit

MAX_RESPONSE = 3_000_000
USER_AGENT = "EZARSEO/1.0 (+https://seo.example.test; site-owner-audit)"


class NetworkError(ValueError):
    pass


def validate_url(url, require_https=False):
    try:
        if not isinstance(url,str) or any(ord(char)<33 or ord(char)==127 for char in url):
            raise NetworkError("URL boşluk veya kontrol karakteri içeremez.")
        parsed = urlsplit(url)
        if parsed.scheme not in (("https",) if require_https else ("http", "https")):
            raise NetworkError("Yalnızca herkese açık HTTP/HTTPS adresleri desteklenir.")
        if not parsed.hostname or parsed.username or parsed.password or parsed.port not in (None,80,443):
            raise NetworkError("URL sunucusu veya portu desteklenmiyor.")
        hostname = parsed.hostname.encode("idna").decode()
        if hostname.lower() in ("localhost", "metadata.google.internal") or hostname.endswith((".local", ".internal", ".localhost")):
            raise NetworkError("Yerel veya özel ağ adreslerine erişilemez.")
        if os.getenv("SEO_EXAMPLE_MODE", "1") == "1":
            if hostname.endswith(".example.test") or hostname == "example.test":
                return parsed, ["192.0.2.1"]
            raise NetworkError("Örnek sürümde yalnızca example.test altındaki kurgusal site adresleri kullanılabilir.")
        addresses = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        ips = list(dict.fromkeys(item[4][0] for item in addresses))
        if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):
            raise NetworkError("Yerel, özel veya ayrılmış IP adreslerine erişilemez.")
        return parsed, ips
    except NetworkError:
        raise
    except Exception as exc:
        raise NetworkError("Adres çözümlenemedi veya geçerli değil.") from exc


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, hostname, ip, port, timeout):
        super().__init__(hostname, port, timeout=timeout, context=ssl.create_default_context())
        self.pinned_ip = ip

    def connect(self):
        raw = socket.create_connection((self.pinned_ip, self.port), timeout=self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def request(url, method="GET", body=None, headers=None, timeout=25, max_bytes=MAX_RESPONSE):
    if os.getenv("SEO_EXAMPLE_MODE", "1") == "1":
        raise NetworkError("Örnek sürümde dış servis bağlantıları kapalıdır.")
    headers = dict(headers or {})
    headers.setdefault("User-Agent", USER_AGENT)
    headers.setdefault("Accept-Encoding", "identity")
    initial_origin = None
    for hop in range(5):
        parsed, addresses = validate_url(url)
        origin = (parsed.scheme, parsed.hostname, parsed.port)
        initial_origin = initial_origin or origin
        if origin != initial_origin and any(k.lower() in ("authorization", "x-seo-signature") for k in headers):
            raise NetworkError("Kimlik bilgileri başka bir sunucuya yönlendirilemez.")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if parsed.scheme == "https":
            connection = PinnedHTTPS(parsed.hostname, addresses[0], port, timeout)
        else:
            connection = http.client.HTTPConnection(addresses[0], port, timeout=timeout)
        headers["Host"] = parsed.hostname + ((":" + str(port)) if port not in (80,443) else "")
        path = (parsed.path or "/") + (("?" + parsed.query) if parsed.query else "")
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            response_headers = {k.lower(): v for k,v in response.getheaders()}
            if response.status in (301,302,303,307,308) and "location" in response_headers:
                if method != "GET":
                    raise NetworkError("Yazma API'si yönlendirme döndürdü; doğrudan API URL'sini kullanın.")
                url = urljoin(url,response_headers["location"])
                continue
            raw = response.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise NetworkError("Yanıt izin verilen boyutu aşıyor.")
            if response.status >= 400:
                # Never persist provider bodies: they may echo authentication inputs.
                raise NetworkError(f"Uzak servis HTTP {response.status} döndürdü.")
            return {"url":url,"status":response.status,"headers":response_headers,"body":raw}
        except (socket.timeout, OSError, http.client.HTTPException) as exc:
            raise NetworkError("Uzak sunucuya bağlantı kurulamadı veya zaman aşımı oluştu.") from exc
        finally:
            connection.close()
    raise NetworkError("Çok fazla yönlendirme.")


def json_request(url, payload=None, headers=None, method=None, timeout=60):
    hdr = {"Accept":"application/json",**(headers or {})}
    raw = None
    if payload is not None:
        raw = json.dumps(payload,ensure_ascii=False,separators=(",", ":")).encode()
        hdr["Content-Type"] = "application/json"
    result = request(url, method or ("POST" if payload is not None else "GET"), raw, hdr, timeout=timeout)
    try:
        return json.loads(result["body"])
    except (ValueError, UnicodeError) as exc:
        raise NetworkError("Uzak servis geçerli JSON döndürmedi.") from exc
