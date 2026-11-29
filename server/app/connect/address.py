"""Which addresses the connector may call: an institution's API typed on the Data connections page.

The server runs inside a cloud network, so an address someone types must never reach it: https only, no user name or
password in it, and every address its name resolves to must be public (not private, loopback, link-local, the
metadata server, carrier-grade NAT, multicast or reserved). An IPv6 address that carries an IPv4 one (mapped, 6to4,
NAT64) is judged by the IPv4 address inside; Teredo is refused.

The check runs twice: when the address is saved (check_url, with a message for the page) and again for every
connection the client opens (SafeTransport), on the addresses it actually connects to, so a name that resolves to
something else later (DNS rebinding) is refused at connect time. Redirects are never followed and proxies from the
environment are ignored.

DATA_CONNECTION_ALLOW_LOCAL=true (local development only) also allows loopback addresses (localhost, 127.0.0.1,
::1), over http or https. Private, link-local and metadata addresses stay refused even then."""

import asyncio
import contextvars
import ipaddress
import socket
import ssl
from urllib.parse import urlsplit

import certifi
import httpcore
import httpx

from app import settings

IP = ipaddress.IPv4Address | ipaddress.IPv6Address

METADATA = {ipaddress.ip_address(a) for a in (
    "169.254.169.254",   # Google Cloud, AWS, Azure, …
    "169.254.170.2",     # AWS ECS task metadata
    "100.100.100.200",   # Alibaba Cloud
    "fd00:ec2::254",     # AWS over IPv6
)}
METADATA_NAMES = ("metadata", "metadata.google.internal", "metadata.goog", "instance-data")
INTERNAL_SUFFIXES = (".internal", ".local", ".localdomain", ".lan", ".intranet", ".corp", ".home.arpa")
NAT64 = ipaddress.ip_network("64:ff9b::/96")
NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")
EXTRA_REFUSED = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "100.64.0.0/10", "192.0.0.0/24", "192.0.2.0/24", "198.18.0.0/15", "198.51.100.0/24",
    "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4", "255.255.255.255/32", "2001:db8::/32", "fc00::/7", "fe80::/10",
    "fec0::/10", "ff00::/8", "::/128", "::1/128")]


class UnsafeURL(ValueError):
    pass


def local_allowed() -> bool:
    return settings.flag("DATA_CONNECTION_ALLOW_LOCAL")


def refusal(ip: IP, local_ok: bool | None = None) -> str | None:
    """Why the connector won't call this address (None: it may)."""
    local_ok = local_allowed() if local_ok is None else local_ok
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return refusal(ip.ipv4_mapped, local_ok)
        if ip.sixtofour is not None:
            return refusal(ip.sixtofour, local_ok)
        if ip in NAT64:
            return refusal(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF), local_ok)
        if ip.teredo is not None or ip in NAT64_LOCAL:
            return "a tunnelled address"
    if ip in METADATA:
        return "the cloud metadata server"
    if ip.is_loopback:
        return None if local_ok else "a loopback address (this machine)"
    if ip.is_link_local:
        return "a link-local address"
    if ip.is_private:
        return "a private address"
    if ip.is_multicast or ip.is_reserved or ip.is_unspecified or any(ip in n for n in EXTRA_REFUSED):
        return "a reserved or special-purpose address"
    if not ip.is_global:
        return "not a public address"
    return None


async def resolve(host: str, port: int) -> list[str]:
    """Every address `host` resolves to (tests replace this to act out DNS)."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(i[4][0]).split("%")[0] for i in infos))


async def checked_addresses(host: str, port: int) -> list[str]:
    """The addresses to connect to, all of them allowed; UnsafeURL otherwise."""
    name = host.strip("[]").lower().rstrip(".")
    local_ok = local_allowed()
    if name in METADATA_NAMES:
        raise UnsafeURL(f"{host} is the cloud platform's metadata server; the connector doesn't call it.")
    if not local_ok and (name == "localhost" or name.endswith(".localhost")):
        raise UnsafeURL(f"{host} is this machine; the connector doesn't call it.")
    if name.endswith(INTERNAL_SUFFIXES) or ("." not in name and not _is_ip(name) and name != "localhost"):
        raise UnsafeURL(f"{host} is an internal name; give the API's public address.")
    try:
        ips = await resolve(name, port)
    except (socket.gaierror, UnicodeError) as e:
        raise UnsafeURL(f"The name {host} doesn't resolve ({getattr(e, 'strerror', None) or e}).") from e
    if not ips:
        raise UnsafeURL(f"The name {host} doesn't resolve.")
    for a in ips:
        why = refusal(ipaddress.ip_address(a), local_ok)
        if why:
            raise UnsafeURL(f"{host} resolves to {a}, {why}; the connector only calls public addresses.")
    return ips


def _is_ip(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def _scheme_rule(scheme: str, local_ok: bool) -> None:
    if scheme == "https":
        return
    if scheme == "http" and local_ok:
        return
    if scheme == "http":
        raise UnsafeURL("Use https://; plain http is only allowed for a local test server "
                        "(DATA_CONNECTION_ALLOW_LOCAL).")
    raise UnsafeURL("Give a full address starting with https://.")


async def check_url(url: str) -> None:
    """Refuses an address the server shouldn't call, with a sentence for the page."""
    if any(c.isspace() for c in url) or any(ord(c) < 32 for c in url):
        raise UnsafeURL("The address can't contain spaces or control characters.")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as e:
        raise UnsafeURL(f"That isn't an address: {e}.") from e
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise UnsafeURL("Give a full address starting with https://.")
    local_ok = local_allowed()
    _scheme_rule(parts.scheme, local_ok)
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise UnsafeURL("Don't put a user name or password in the address; use the key field.")
    if parts.query or parts.fragment:
        raise UnsafeURL("The address can't have a query (?…) or a fragment (#…).")
    ips = await checked_addresses(parts.hostname, port or (443 if parts.scheme == "https" else 80))
    if parts.scheme == "http" and not all(_loopback(a) for a in ips):
        raise UnsafeURL(PLAIN_HTTP)


PLAIN_HTTP = "Use https://; plain http is only allowed for a local test server on this machine."


def _loopback(a: str) -> bool:
    ip = ipaddress.ip_address(a)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


# ---------------------------------------------------------------- at connect time


_plain_http: contextvars.ContextVar[bool] = contextvars.ContextVar("plain_http", default=False)


class _GuardedBackend(httpcore.AsyncNetworkBackend):
    """Resolves the name itself, refuses it unless every address is allowed, and connects to the address it
    checked (TLS still verifies the name: httpcore passes the URL's host as the server name)."""

    def __init__(self):
        self.inner = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            ips = await asyncio.wait_for(checked_addresses(host, port), timeout)
        except UnsafeURL as e:
            raise httpcore.ConnectError(str(e)) from e
        except TimeoutError as e:
            raise httpcore.ConnectTimeout(f"resolving {host} took too long") from e
        if _plain_http.get() and not all(_loopback(a) for a in ips):
            raise httpcore.ConnectError(PLAIN_HTTP)
        last: Exception | None = None
        for a in ips:
            try:
                return await self.inner.connect_tcp(a, port, timeout=timeout, local_address=local_address,
                                                    socket_options=socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as e:
                last = e
        raise last or httpcore.ConnectError(f"couldn't connect to {host}")

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise httpcore.ConnectError("unix sockets aren't allowed")

    async def sleep(self, seconds: float) -> None:
        await self.inner.sleep(seconds)


class SafeTransport(httpx.AsyncHTTPTransport):
    """httpx's transport with the connect-time address check, no proxies from the environment, https only (or http
    to this machine with DATA_CONNECTION_ALLOW_LOCAL)."""

    def __init__(self):
        super().__init__(trust_env=False, retries=0)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(cafile=certifi.where()), max_connections=10,
            max_keepalive_connections=5, keepalive_expiry=5.0, http1=True, http2=False, retries=0,
            network_backend=_GuardedBackend())

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            _scheme_rule(request.url.scheme, local_allowed())
        except UnsafeURL as e:
            raise httpx.ConnectError(str(e), request=request) from e
        if request.url.userinfo:
            raise httpx.ConnectError("no user name or password in the address", request=request)
        token = _plain_http.set(request.url.scheme == "http")
        try:
            return await super().handle_async_request(request)
        finally:
            _plain_http.reset(token)
