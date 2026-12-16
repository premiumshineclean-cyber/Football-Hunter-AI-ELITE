"""URL safety for user-supplied addresses (SSRF protection).

The bot runs inside a cloud network. A user-supplied URL must never reach internal
services, cloud metadata endpoints or private address space, so every hop (including
redirects) is validated: scheme, credentials, port, hostname and every resolved IP.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

ALLOWED_SCHEMES = {"http", "https"}
ALLOWED_PORTS = {None, 80, 443, 8080, 8443}
BLOCKED_SUFFIXES = (".local", ".localhost", ".internal", ".intranet", ".lan", ".home", ".corp",
                    ".railway.internal")


class UnsafeURL(ValueError):
    """The URL points somewhere the extractor must not go."""


def _host_allowed(host: str, allowed_domains: set[str] | None) -> bool:
    if not allowed_domains:
        return True
    return any(host == d or host.endswith("." + d) for d in allowed_domains)


def validate_url(url: str, allowed_domains: set[str] | None = None) -> tuple[str, str, int | None]:
    """Static checks; returns (scheme, host, port). Raises UnsafeURL."""
    if not isinstance(url, str) or len(url) > 2048:
        raise UnsafeURL("رابط غير صالح")
    parts = urlsplit(url.strip())
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        raise UnsafeURL("مسموح فقط بروابط http/https")
    if parts.username or parts.password:
        raise UnsafeURL("الروابط التي تحتوي بيانات دخول غير مسموحة")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise UnsafeURL("الرابط بلا اسم نطاق")
    try:
        port = parts.port
    except ValueError as exc:
        raise UnsafeURL("منفذ غير صالح") from exc
    if port not in ALLOWED_PORTS:
        raise UnsafeURL("منفذ غير مسموح")
    if host == "localhost" or host.endswith(BLOCKED_SUFFIXES) or "." not in host and not _is_ip(host):
        raise UnsafeURL("عنوان داخلي غير مسموح")
    if _is_ip(host):
        check_ip(host)
    if not _host_allowed(host, allowed_domains):
        raise UnsafeURL("النطاق غير موجود في قائمة النطاقات المسموحة")
    return parts.scheme.lower(), host, port


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def check_ip(value: str) -> None:
    ip = ipaddress.ip_address(value.strip("[]"))
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_link_local or ip.is_loopback or ip.is_private:
        raise UnsafeURL("العنوان يشير إلى شبكة خاصة أو محجوزة")


async def resolve_public(host: str, port: int | None = None) -> list[str]:
    """Resolve and require that EVERY address is public (defeats mixed public/private DNS)."""
    if _is_ip(host):
        check_ip(host)
        return [host.strip("[]")]
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeURL("تعذر حل اسم النطاق") from exc
    addresses = sorted({str(info[4][0]) for info in infos})
    if not addresses:
        raise UnsafeURL("تعذر حل اسم النطاق")
    for address in addresses:
        check_ip(address)
    return addresses
