"""Who a request came from, as far as the network says.

Shared by the sign-in email throttle (accounts.magiclink) and the analytics
layer's network hash, so both read the visitor's address the same way."""

import ipaddress


def client_ip(request):
    """The visitor's address. Cloudflare's ``CF-Connecting-IP`` first: the origin
    only answers Cloudflare, so it cannot be forged, whereas a client can put
    anything at the front of ``X-Forwarded-For``."""
    cf = request.META.get("HTTP_CF_CONNECTING_IP", "").strip()
    if cf:
        return cf
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "") or "?"


def network(ip):
    """The block an address belongs to: /24 for IPv4, /48 for IPv6."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    prefix = 24 if addr.version == 4 else 48
    return str(ipaddress.ip_network(f"{addr}/{prefix}", strict=False))
