"""İstemci IP adresini güvenilir ters vekil sunucular arkasında doğru belirler.

Varsayılan olarak doğrudan bağlanan adres kullanılır. Panel nginx, Caddy veya
bir yük dengeleyici arkasındaysa ``SEO_TRUSTED_PROXIES`` ile o vekillerin
IP/CIDR adresleri virgülle verilir (ör. ``127.0.0.1,10.0.0.0/8``). Yalnızca
güvenilir bir vekilden gelen ``X-Forwarded-For`` başlığına bakılır ve sağdan
sola ilk güvenilmeyen adres istemci kabul edilir; böylece istemci başlığı
taklit ederek giriş denemesi sınırını aşamaz.
"""
import ipaddress
import os
from functools import lru_cache


@lru_cache(maxsize=8)
def _networks(raw):
    networks = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            networks.append(ipaddress.ip_network(part, strict=False))
        except ValueError as exc:
            raise RuntimeError(f"SEO_TRUSTED_PROXIES geçersiz bir adres içeriyor: {part}") from exc
    return tuple(networks)


def trusted_networks():
    return _networks(os.getenv("SEO_TRUSTED_PROXIES", ""))


def _trusted(address, networks):
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in network for network in networks)


def client_address(request):
    peer = request.client.host if request.client else "unknown"
    networks = trusted_networks()
    if not networks or not _trusted(peer, networks):
        return peer
    hops = [hop.strip() for hop in request.headers.get("x-forwarded-for", "").split(",") if hop.strip()]
    for hop in reversed(hops):
        try:
            ipaddress.ip_address(hop)
        except ValueError:
            # Bozuk zincir: taklit edilmiş olabilir, vekilin adresine geri dön.
            return peer
        if not _trusted(hop, networks):
            return hop
    return hops[0] if hops else peer
