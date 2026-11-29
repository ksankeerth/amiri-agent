"""Which addresses the connector calls: only public ones, over https, checked when saved and again on every
connection (so DNS rebinding is refused at connect time), with DATA_CONNECTION_ALLOW_LOCAL opening loopback only;
and the key goes to the API's own origin, never elsewhere."""

import ipaddress
import socket

import httpcore
import httpx
import pytest

from app.connect import address
from app.connect.address import SafeTransport, UnsafeURL, check_url, refusal
from app.connect.client import InstitutionData

PUBLIC = "93.184.215.14"

REFUSED = ["10.0.0.1", "10.255.255.255", "172.16.5.4", "172.31.0.1", "192.168.1.1", "127.0.0.1", "127.5.5.5",
           "169.254.169.254", "169.254.1.1", "169.254.170.2", "100.100.100.200", "100.64.0.1", "0.0.0.0",
           "0.1.2.3", "224.0.0.1", "239.255.255.250", "240.0.0.1", "255.255.255.255", "198.18.0.1", "192.0.0.8",
           "192.0.2.1", "198.51.100.7", "203.0.113.9",
           "::", "::1", "fe80::1", "fc00::1", "fd12:3456::1", "fd00:ec2::254", "ff02::1", "2001:db8::1",
           "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::ffff:169.254.169.254", "::ffff:192.168.0.1",
           "2002:a00:1::1",            # 6to4 around 10.0.0.1
           "2002:a9fe:a9fe::1",        # 6to4 around the metadata server
           "64:ff9b::a9fe:a9fe",       # NAT64 around the metadata server
           "64:ff9b::7f00:1",          # NAT64 around 127.0.0.1
           "64:ff9b:1::1",             # local-use NAT64
           "2001:0:4136:e378:8000:63bf:3fff:fdd2"]  # Teredo
ALLOWED = ["8.8.8.8", "1.1.1.1", PUBLIC, "2606:4700:4700::1111", "2a00:1450:4001:80b::200e", "::ffff:8.8.8.8",
           "64:ff9b::808:808"]


@pytest.mark.parametrize("ip", REFUSED)
def test_internal_addresses_are_refused(ip):
    assert refusal(ipaddress.ip_address(ip), local_ok=False), ip


@pytest.mark.parametrize("ip", ALLOWED)
def test_public_addresses_are_allowed(ip):
    assert refusal(ipaddress.ip_address(ip), local_ok=False) is None, ip


def test_allow_local_opens_loopback_only():
    for ip in ("127.0.0.1", "127.8.8.8", "::1", "::ffff:127.0.0.1"):
        assert refusal(ipaddress.ip_address(ip), local_ok=True) is None, ip
    for ip in ("10.0.0.1", "192.168.1.1", "169.254.169.254", "fd00:ec2::254", "fe80::1", "100.64.0.1", "0.0.0.0"):
        assert refusal(ipaddress.ip_address(ip), local_ok=True), ip


class DNS:
    """Acts out name resolution: a name maps to a list of answers, given in turn (the last one repeats)."""

    def __init__(self, names: dict[str, list[list[str]]]):
        self.names, self.asked = names, []

    async def __call__(self, host: str, port: int) -> list[str]:
        self.asked.append(host)
        try:
            ipaddress.ip_address(host)
            return [host]
        except ValueError:
            pass
        answers = self.names.get(host)
        if answers is None:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return answers.pop(0) if len(answers) > 1 else answers[0]


@pytest.fixture
def dns(monkeypatch):
    d = DNS({"data.bank.example": [[PUBLIC]], "two.bank.example": [[PUBLIC, "10.0.0.5"]],
             "localhost": [["127.0.0.1", "::1"]], "sneaky.bank.example": [["::ffff:169.254.169.254"]]})
    monkeypatch.setattr(address, "resolve", d)
    return d


@pytest.mark.parametrize("url, why", [
    ("http://169.254.169.254/metrics/v1", "https"),
    ("http://10.0.0.1/metrics/v1", "https"),
    ("http://data.bank.example/metrics/v1", "https"),
    ("ftp://data.bank.example/metrics/v1", "starting with https://"),
    ("data.bank.example/metrics/v1", "starting with https://"),
    ("https://169.254.169.254/metrics/v1", "metadata"),
    ("https://10.0.0.1/metrics/v1", "private"),
    ("https://192.168.1.10:8443/metrics/v1", "private"),
    ("https://127.0.0.1/metrics/v1", "loopback"),
    ("https://[::1]/metrics/v1", "loopback"),
    ("https://[::ffff:10.0.0.1]/metrics/v1", "private"),
    ("https://[fe80::1]/metrics/v1", "link-local"),
    ("https://localhost/metrics/v1", "this machine"),
    ("https://api.localhost/metrics/v1", "this machine"),
    ("https://metadata.google.internal/metrics/v1", "metadata"),
    ("https://metadata/metrics/v1", "metadata"),
    ("https://db.internal/metrics/v1", "internal name"),
    ("https://intranet/metrics/v1", "internal name"),
    ("https://2130706433/metrics/v1", "internal name"),  # 127.0.0.1 written as one number
    ("https://two.bank.example/metrics/v1", "10.0.0.5"),  # one public answer and one internal: refused
    ("https://sneaky.bank.example/metrics/v1", "metadata"),
    ("https://user:pw@data.bank.example/metrics/v1", "user name"),
    ("https://data.bank.example/metrics/v1?x=1", "query"),
    ("https://data.bank.example/metrics/v1#top", "fragment"),
    ("https://data.bank.example:99999/metrics/v1", "isn't an address"),
    ("https://data.bank.example/metrics/v1\r\nX: y", "control characters"),
    ("https://no-such-host.bank.example/metrics/v1", "doesn't resolve"),
])
async def test_check_url_refuses(dns, env, url, why):
    with pytest.raises(UnsafeURL, match=why):
        await check_url(url)


async def test_check_url_allows_a_public_https_address(dns, env):
    await check_url("https://data.bank.example/metrics/v1")
    await check_url("https://data.bank.example:8443/metrics/v1")
    await check_url(f"https://{PUBLIC}/metrics/v1")


async def test_allow_local_lets_this_machine_in_and_nothing_else(dns, env):
    env.setenv("DATA_CONNECTION_ALLOW_LOCAL", "true")
    await check_url("http://localhost:8240/bank/metrics/v1")
    await check_url("http://127.0.0.1:8240/bank/metrics/v1")
    await check_url("https://localhost:8240/bank/metrics/v1")
    for url, why in [("http://169.254.169.254/metrics/v1", "metadata"), ("http://10.0.0.1/metrics/v1", "private"),
                     ("https://192.168.1.1/metrics/v1", "private"), ("http://metadata.google.internal/x", "metadata"),
                     ("http://data.bank.example/metrics/v1", "plain http is only allowed")]:
        with pytest.raises(UnsafeURL, match=why):
            await check_url(url)


class Recorder(httpcore.AsyncNetworkBackend):
    """Stands in for the network: records where it was asked to connect, connects nowhere."""

    def __init__(self):
        self.hosts = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.hosts.append((host, port))
        raise httpcore.ConnectError("recorded, not connected")


def guarded(t: SafeTransport) -> Recorder:
    backend = t._pool._network_backend
    assert isinstance(backend, address._GuardedBackend)  # httpx/httpcore still let the check sit in the pool
    backend.inner = Recorder()
    return backend.inner


async def test_dns_rebinding_is_refused_at_connect_time(dns, env):
    """The name was public when saved and checked; when the connection is opened it resolves to this machine."""
    dns.names["rebind.bank.example"] = [[PUBLIC], ["127.0.0.1"]]
    await check_url("https://rebind.bank.example/metrics/v1")  # the save-time check: public
    t = SafeTransport()
    net = guarded(t)
    data = InstitutionData("https://rebind.bank.example/metrics/v1", transport=t)
    try:
        a = await data.catalog()
    finally:
        await data.aclose()
    assert a.status is None and "127.0.0.1" in a.error and "loopback" in a.error, a.error
    assert net.hosts == []  # never connected


async def test_the_transport_connects_to_the_address_it_checked(dns, env, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://10.0.0.1:3128")  # proxies from the environment are ignored
    monkeypatch.setenv("ALL_PROXY", "http://10.0.0.1:3128")
    t = SafeTransport()
    net = guarded(t)
    async with httpx.AsyncClient(transport=t) as c:
        with pytest.raises(httpx.ConnectError, match="recorded"):
            await c.get("https://data.bank.example/metrics/v1/catalog")
    assert net.hosts == [(PUBLIC, 443)]  # the checked address, not the name (resolved again) nor the proxy


async def test_the_transport_refuses_internal_and_plain_http(dns, env):
    t = SafeTransport()
    net = guarded(t)
    async with httpx.AsyncClient(transport=t) as c:
        for url, why in [("https://10.0.0.1/x", "private"), ("https://169.254.169.254/x", "metadata"),
                         ("https://[::ffff:127.0.0.1]/x", "loopback"), ("http://data.bank.example/x", "https"),
                         ("https://localhost/x", "this machine"), ("https://two.bank.example/x", "10.0.0.5")]:
            with pytest.raises(httpx.ConnectError, match=why):
                await c.get(url)
        env.setenv("DATA_CONNECTION_ALLOW_LOCAL", "true")
        with pytest.raises(httpx.ConnectError, match="plain http is only allowed"):
            await c.get("http://data.bank.example/x")  # http, but not to this machine
        with pytest.raises(httpx.ConnectError, match="private"):
            await c.get("http://10.0.0.1/x")
        with pytest.raises(httpx.ConnectError, match="recorded"):
            await c.get("http://localhost:8240/x")
    assert {h for h, _ in net.hosts} <= {"127.0.0.1", "::1"} and net.hosts


async def test_redirects_are_not_followed():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})

    data = InstitutionData("https://data.bank.example/metrics/v1", transport=httpx.MockTransport(handler))
    try:
        a = await data.catalog()
    finally:
        await data.aclose()
    assert a.status == 302 and seen == ["https://data.bank.example/metrics/v1/catalog"]


async def test_a_trickling_answer_is_cut_off_at_the_deadline(env):
    """Every read arrives within the read timeout, but the whole answer never ends."""
    import asyncio

    env.setenv("DATA_CONNECTION_TIMEOUT_SECONDS", "0.2")

    class Trickle(httpx.AsyncByteStream):
        async def __aiter__(self):
            while True:
                await asyncio.sleep(0.05)
                yield b" "

    data = InstitutionData("https://data.bank.example/metrics/v1",
                           transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=Trickle())))
    try:
        a = await data.catalog()
    finally:
        await data.aclose()
    assert a.status is None and a.error.startswith("TimeoutError: no whole answer within 0.4 s")


async def test_the_key_goes_to_the_apis_own_origin_only():
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((str(request.url), request.headers.get("x-api-key")))
        return httpx.Response(200, json={})

    data = InstitutionData("https://data.bank.example/metrics/v1", secret_headers={"X-API-Key": "s3cret"},
                           transport=httpx.MockTransport(handler))
    try:
        await data.catalog()
        await data.get("", absolute="https://data.bank.example/openapi.json")
        await data.get("", absolute="https://docs.bank.example/openapi.json")
        await data.get("", absolute="http://data.bank.example/openapi.json")  # another scheme: another origin
    finally:
        await data.aclose()
    assert sent == [("https://data.bank.example/metrics/v1/catalog", "s3cret"),
                    ("https://data.bank.example/openapi.json", "s3cret"),
                    ("https://docs.bank.example/openapi.json", None),
                    ("http://data.bank.example/openapi.json", None)]
    assert "s3cret" not in repr(data) and "s3cret" not in str(data.calls)
