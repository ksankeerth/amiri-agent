"""The API address source (PUT /api/v1/data-connection): addresses are checked when saved and again before each
check; the key is refused without DATA_SECRET_KEY, stored encrypted with it, never returned, kept only for the same
header and server, and kept out of the reports; switching between an imported file and an address, either way,
needs checking and approving again; disconnecting removes the source (and the key); and the demo lock covers
both."""

import httpx
import pytest

from app.connect import address
from app.connect.service import MASK
from app.settings import PROJECT
from tests.datafile import ME, C, connect
from tests.test_address_safety import DNS, PUBLIC

BASE = "https://data.bank.example/metrics/v1"
KEY = "Bearer s3cret-token-0123456789"


@pytest.fixture
def dns(monkeypatch):
    d = DNS({"data.bank.example": [[PUBLIC]], "other.bank.example": [[PUBLIC]], "docs.bank.example": [[PUBLIC]]})
    monkeypatch.setattr(address, "resolve", d)
    return d


def put(client, **body):
    return client.put(C, json={"source": "url", "base_url": BASE, **body}, headers=ME)


def through(app, handler):
    """The address answers with `handler` (an httpx.MockTransport), in place of the network."""
    app.state.data_connection.transport = lambda: httpx.MockTransport(handler)


async def test_addresses_are_checked_when_saved(client, dns):
    bad = [("http://169.254.169.254/metrics/v1", "unsafe_url", "https"),
           ("https://169.254.169.254/metrics/v1", "unsafe_url", "metadata"),
           ("https://10.0.0.1/metrics/v1", "unsafe_url", "private"),
           ("https://127.0.0.1/metrics/v1", "unsafe_url", "loopback"),
           ("https://localhost/metrics/v1", "unsafe_url", "this machine"),
           ("https://data.bank.example/api", "validation_error", "/metrics/v1"),
           ("https://user:pw@data.bank.example/metrics/v1", "unsafe_url", "user name"),
           ("https://no-such-host.example/metrics/v1", "unsafe_url", "doesn't resolve"),
           ("", "validation_error", "Give the address")]
    for url, code, why in bad:
        r = await client.put(C, json={"source": "url", "base_url": url}, headers=ME)
        assert r.status_code == 422 and r.json()["code"] == code and why in r.json()["detail"], (url, r.text)
        assert r.json()["errors"][0]["field"] == "base_url"
    r = await put(client, openapi_url="https://10.0.0.1/openapi.json")
    assert r.status_code == 422 and r.json()["errors"][0]["field"] == "openapi_url"
    r = await client.put(C, json={"source": "imported", "base_url": BASE}, headers=ME)
    assert r.status_code == 422  # a file is imported, not put
    assert (await client.get(C)).json()["configured"] is False  # nothing was saved
    v = (await put(client, base_url=BASE + "/", openapi_url="https://docs.bank.example/openapi.json")).json()
    assert v["configured"] is True and v["source"] == "url" and v["base_url"] == BASE and v["imported"] is None
    assert v["openapi_url"] == "https://docs.bank.example/openapi.json" and v["auth_set"] is False
    assert v["auth_allowed"] is False and v["local_allowed"] is False and v["approved"] is None
    assert v["updated_by"] == "admin@x" and v["version"] == 1


async def test_allow_local_lets_a_local_test_server_in(client, env, dns):
    r = await client.put(C, json={"source": "url", "base_url": "http://localhost:8240/bank/metrics/v1"}, headers=ME)
    assert r.status_code == 422 and r.json()["code"] == "unsafe_url"
    env.setenv("DATA_CONNECTION_ALLOW_LOCAL", "true")
    dns.names["localhost"] = [["127.0.0.1"]]
    v = (await client.put(C, json={"source": "url", "base_url": "http://localhost:8240/bank/metrics/v1"},
                          headers=ME)).json()
    assert v["base_url"] == "http://localhost:8240/bank/metrics/v1" and v["local_allowed"] is True
    for url in ("http://169.254.169.254/metrics/v1", "http://10.0.0.1/metrics/v1"):  # still refused
        r = await client.put(C, json={"source": "url", "base_url": url}, headers=ME)
        assert r.status_code == 422 and r.json()["code"] == "unsafe_url", url


async def test_without_data_secret_key_a_key_is_refused(client, dns):
    for body in ({"auth_header": "Authorization", "auth_value": KEY}, {"auth_header": "Authorization"},
                 {"auth_value": KEY}):
        r = await put(client, **body)
        assert r.status_code == 422 and r.json()["code"] == "auth_off", r.text
    v = (await put(client)).json()  # connecting without authorization still works
    assert v["auth_allowed"] is False and v["auth_set"] is False and v["auth_header"] is None


async def test_the_key_is_encrypted_and_never_returned(client, app, env, dns, sql):
    env.setenv("DATA_SECRET_KEY", "k" * 40)
    assert (await client.get(C)).json()["auth_allowed"] is True
    r = await put(client, auth_header="Authorization", auth_value=KEY)
    assert r.status_code == 200 and "s3cret" not in r.text
    v = r.json()
    assert v["auth_set"] is True and v["auth_header"] == "Authorization" and "auth_value" not in v
    stored = bytes((await sql("SELECT auth_value FROM ops.data_connection"))[0]["auth_value"])
    assert b"s3cret" not in stored and stored.startswith(b"gAAAA")  # a Fernet token
    assert "s3cret" not in (await client.get(C)).text
    # the key goes in its header to the API, and only there
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.headers.get("authorization")))
        token = request.headers.get("authorization").split()[-1]  # it echoes the token without its scheme
        return httpx.Response(401, json={"detail": f"token {token} isn't valid"})
    through(app, handler)
    rep = (await client.post(f"{C}:check", headers=ME)).json()
    assert seen and all(h == ("data.bank.example", KEY) for h in seen)
    assert rep["status"] == "not_ready" and "The key was refused: HTTP 401" in rep["steps"][0]["title"]
    assert "s3cret" not in str(rep) and MASK in str(rep)  # the API echoed it: hidden in the report
    assert "s3cret" not in (await client.get(f"{C}/checks/{rep['check_id']}")).text
    assert "s3cret" not in (await client.get(f"{C}/checks")).text
    assert "s3cret" not in str(await sql("SELECT report::text AS r FROM ops.data_checks"))


async def test_a_stored_key_is_kept_only_for_the_same_header_and_server(client, env, dns, sql):
    env.setenv("DATA_SECRET_KEY", "k" * 40)
    await put(client, auth_header="Authorization", auth_value=KEY)
    first = bytes((await sql("SELECT auth_value FROM ops.data_connection"))[0]["auth_value"])
    v = (await put(client, auth_header="authorization", openapi_url="https://docs.bank.example/openapi.json")).json()
    assert v["auth_set"] is True and v["version"] == 2  # same header, same server: the key stays
    assert bytes((await sql("SELECT auth_value FROM ops.data_connection"))[0]["auth_value"]) == first
    r = await put(client, auth_header="X-API-Key")
    assert r.status_code == 422 and r.json()["errors"][0]["field"] == "auth_value"
    r = await put(client, base_url="https://other.bank.example/metrics/v1", auth_header="Authorization")
    assert r.status_code == 422 and "same server" in r.json()["detail"]  # never sent to a new server
    v = (await put(client)).json()  # no header: no key
    assert v["auth_set"] is False and v["auth_header"] is None
    assert (await sql("SELECT auth_value FROM ops.data_connection"))[0]["auth_value"] is None


@pytest.mark.parametrize("body, field", [
    ({"auth_header": "Host", "auth_value": "x"}, "auth_header"),
    ({"auth_header": "Content-Length", "auth_value": "1"}, "auth_header"),
    ({"auth_header": "Metrics-Spec-Version", "auth_value": "2.0.0"}, "auth_header"),
    ({"auth_header": "X-Amiri-In-Process", "auth_value": "x"}, "auth_header"),
    ({"auth_header": "Bad Header", "auth_value": "x"}, "auth_header"),
    ({"auth_value": KEY}, "auth_header"),
    ({"auth_header": "Authorization", "auth_value": "Bearer a\r\nX-Evil: 1"}, "auth_value"),
    ({"auth_header": "Authorization", "auth_value": " padded "}, "auth_value"),
    ({"auth_header": "Authorization", "auth_value": "clé"}, "auth_value"),
])
async def test_key_headers_and_values_are_checked(client, env, dns, body, field):
    env.setenv("DATA_SECRET_KEY", "k" * 40)
    r = await put(client, **body)
    assert r.status_code == 422 and r.json()["errors"][0]["field"] == field, r.text


async def test_a_changed_data_secret_key_asks_for_the_key_again(client, app, env, dns):
    env.setenv("DATA_SECRET_KEY", "k" * 40)
    await put(client, auth_header="X-API-Key", auth_value="abc123")
    app.state.data_connection._key = None  # another instance: nothing decrypted yet
    env.setenv("DATA_SECRET_KEY", "j" * 40)
    r = await client.post(f"{C}:check", headers=ME)
    assert r.status_code == 409 and r.json()["code"] == "secret_unreadable" and "enter the key again" in r.json()["detail"]
    env.setenv("DATA_SECRET_KEY", "")
    r = await client.post(f"{C}:check", headers=ME)
    assert r.status_code == 409 and r.json()["code"] == "secret_unreadable"
    assert "s3cret" not in r.text and "abc123" not in r.text


async def test_the_decrypted_key_follows_the_stored_one(client, app, env, dns, sql):
    """Another instance resets the prototype and saves a new key: the version starts at 1 again, and this instance
    must not send the key it decrypted before."""
    env.setenv("DATA_SECRET_KEY", "k" * 40)
    await put(client, auth_header="X-API-Key", auth_value="first-key")
    dc = app.state.data_connection
    data, _, _ = await dc.client()
    await data.aclose()
    assert data.secret_headers == {"X-API-Key": "first-key"}
    from app.connect.service import _fernet
    await sql("UPDATE ops.data_connection SET auth_value = %s, version = 1", (_fernet().encrypt(b"second-key"),))
    data, _, _ = await dc.client()
    await data.aclose()
    assert data.secret_headers == {"X-API-Key": "second-key"}


async def test_the_address_is_checked_again_before_each_check(client, app, dns):
    """Saved while public; by the next check the name resolves to a private address."""
    dns.names["data.bank.example"] = [[PUBLIC], ["10.1.2.3"]]
    await put(client)
    called = []
    through(app, lambda request: called.append(request) or httpx.Response(200, json={}))
    r = await client.post(f"{C}:check", headers=ME)
    assert r.status_code == 422 and r.json()["code"] == "unsafe_url" and "10.1.2.3" in r.json()["detail"]
    assert called == []


async def test_switching_source_either_way_needs_check_and_approve_again(client, app, env, dns, sql):
    env.setenv("DATA_SECRET_KEY", "k" * 40)
    await connect(client, app, products=["pawning"])
    assert (await client.post(f"{C}:check", headers=ME)).json()["status"] in ("ready", "ready_with_gaps")
    assert (await client.post(f"{C}:approve", headers=ME)).json()["approved"]
    env.setenv("METRICS_VALIDATION", "on")
    assert (await client.put("/api/v1/validation", json={"enabled": True}, headers=ME)).json()["validation_enabled"]
    # to the address: approval and validation go, the file goes
    v = (await put(client, auth_header="X-API-Key", auth_value="abc123")).json()
    assert v["source"] == "url" and v["approved"] is None and v["validation_enabled"] is False
    assert v["imported"] is None and v["latest_check"]["current"] is False and v["auth_set"] is True
    assert (await sql("SELECT count(*) AS n FROM ops.imported_series"))[0]["n"] == 0
    assert (await client.post(f"{C}:approve", headers=ME)).json()["code"] == "not_checked"
    assert not await app.state.data_connection.validation_on()
    # and back to a file: the address and its key go
    v = await connect(client, app, products=["pawning"])
    assert v["source"] == "imported" and v["approved"] is None and v["validation_enabled"] is False
    assert v["base_url"] is None and v["auth_set"] is False and v["auth_header"] is None and v["imported"]
    assert (await client.post(f"{C}:approve", headers=ME)).json()["code"] == "not_checked"
    row = (await sql("SELECT * FROM ops.data_connection"))[0]
    assert row["auth_value"] is None and row["openapi_url"] is None and row["version"] == 3


async def test_the_migration_leaves_an_imported_row_as_it_was(client, app, sql):
    await connect(client, app, products=["pawning"])
    before = (await sql("SELECT * FROM ops.data_connection"))[0]
    await sql((PROJECT / "app" / "migrations" / "0027_data_connection_url.sql").read_text())  # runs again safely
    assert (await sql("SELECT * FROM ops.data_connection"))[0] == before
    assert (await client.get(C)).json()["source"] == "imported"
    with pytest.raises(Exception, match="data_connection_url_check"):
        await sql("UPDATE ops.data_connection SET source = 'url'")  # an address row needs its address


async def test_the_demo_lock_covers_saving_an_address(client, env, dns):
    env.setenv("DEMO_LOCK", "true")
    r = await put(client)
    assert r.status_code == 403 and r.json()["code"] == "demo_locked"
    assert dns.asked == []  # refused before anything was looked up
    assert (await client.get(C)).json()["configured"] is False


async def test_disconnecting_removes_the_api_and_its_key(client, app, env, dns, sql):
    env.setenv("DATA_SECRET_KEY", "k" * 40)
    await put(client, auth_header="Authorization", auth_value=KEY)
    through(app, lambda request: httpx.Response(503))
    old = (await client.post(f"{C}:check", headers=ME)).json()
    r = await client.delete(C, headers=ME)
    assert r.status_code == 200
    v = r.json()
    assert v["configured"] is False and v["source"] is None and v["approved"] is None
    assert v["validation_enabled"] is False and v["latest_check"]["check_id"] == old["check_id"]
    assert v["latest_check"]["current"] is False  # the check before describes a connection that is gone
    row = (await sql("SELECT * FROM ops.data_connection"))[0]
    assert row["base_url"] is None and row["auth_value"] is None and row["auth_header"] is None
    assert row["approved_check_id"] is None and row["validation_enabled"] is False and row["version"] == 2
    assert (await client.post(f"{C}:check", headers=ME)).json()["code"] == "not_configured"
    assert not await app.state.data_connection.validation_on()


async def test_disconnecting_removes_an_imported_file(client, app, env, sql):
    await connect(client, app, products=["pawning"])
    assert (await client.post(f"{C}:check", headers=ME)).json()["status"] in ("ready", "ready_with_gaps")
    assert (await client.post(f"{C}:approve", headers=ME)).json()["approved"]
    env.setenv("METRICS_VALIDATION", "on")
    assert (await client.put("/api/v1/validation", json={"enabled": True}, headers=ME)).json()["validation_enabled"]
    v = (await client.delete(C, headers=ME)).json()
    assert v["configured"] is False and v["approved"] is None and v["validation_enabled"] is False
    assert (await sql("SELECT count(*) AS n FROM ops.imported_series"))[0]["n"] == 0
    assert (await sql("SELECT count(*) AS n FROM ops.imported_data"))[0]["n"] == 0
    assert not await app.state.data_connection.validation_on()
    # connecting again starts over: a new version, to check and approve
    v = await connect(client, app, products=["pawning"])
    assert v["configured"] is True and v["approved"] is None and v["version"] == 3


async def test_disconnecting_with_nothing_connected_is_harmless(client, sql):
    v = (await client.delete(C, headers=ME)).json()
    assert v["configured"] is False
    assert await sql("SELECT * FROM ops.data_connection") == []


async def test_the_demo_lock_covers_disconnecting(client, app, env, dns):
    await put(client)
    env.setenv("DEMO_LOCK", "true")
    r = await client.delete(C, headers=ME)
    assert r.status_code == 403 and r.json()["code"] == "demo_locked"
    assert (await client.get(C)).json()["source"] == "url"  # still connected
