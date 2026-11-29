"""The installation's data connection (ops.data_connection), the connector's reports (ops.data_checks),
approval, and the validation switch.

The institution's data comes from one source at a time:
- `imported`: one JSON file (importfmt.py), stored in ops.imported_data and ops.imported_series and served in-process
  as the Metrics Spec reference API (imported.py);
- `url`: the institution's own reference API at an address (PUT /api/v1/data-connection), read over the network
  through address.SafeTransport. Its key, if any, is stored encrypted with DATA_SECRET_KEY and never returned.
A new import or a saved address replaces the source before and needs checking and approving again, like any changed
connection. Disconnecting (DELETE /api/v1/data-connection) removes the source: the file's data, or the address and
its key, go; the approval is withdrawn and validation is off, so the page is back to "no data connected"."""

import base64
import hashlib
import json
import re
import uuid
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
from cryptography.fernet import Fernet, InvalidToken
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app import auth, settings
from app.clock import Clock
from app.connect import checker, importfmt
from app.connect.address import SafeTransport, UnsafeURL, check_url, local_allowed
from app.connect.client import InstitutionData
from app.connect.imported import (
    IN_PROCESS_HEADER,
    IN_PROCESS_TOKEN,
    PREFIX,
    ImportedStore,
)
from app.institutions.service import Institutions
from app.problems import Problem

INTERNAL = "http://amiri.internal"  # the base an in-process call uses
# headers a key may not go in: they frame or route the request, or are the connector's own
RESERVED_HEADERS = {"host", "content-length", "content-type", "transfer-encoding", "connection", "keep-alive",
                    "upgrade", "te", "trailer", "expect", "proxy-authorization", "proxy-connection",
                    "accept-encoding", "metrics-spec-version", IN_PROCESS_HEADER.lower(), "forwarded",
                    "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip"}
HEADER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,79}$")
KEY_VALUE = re.compile(r"^[\x21-\x7e](?:[\x20-\x7e]*[\x21-\x7e])?$")  # printable ASCII on one line, no outer spaces
MASK = "[key hidden]"


def max_bytes() -> int:
    return int(settings.number("DATA_IMPORT_MAX_MB") * 1024 * 1024)


def auth_allowed() -> bool:
    """Calls with a key: only once DATA_SECRET_KEY is set to encrypt it. The prototype runs without, so an address is
    connected with no authorization (the page says so)."""
    return len(settings.raw("DATA_SECRET_KEY")) >= 32


def _fernet() -> Fernet:
    key = settings.raw("DATA_SECRET_KEY")
    if len(key) < 32:
        raise Problem(422, "auth_off", "DATA_SECRET_KEY isn't set (32+ characters), so a key can't be stored: "
                      "connect without a key, or set it on the server.")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


def _origin(url: str | None) -> tuple | None:
    if not url:
        return None
    p = urlsplit(url)
    return p.scheme, (p.hostname or "").lower(), p.port or (443 if p.scheme == "https" else 80)


async def _safe(url: str, field: str) -> None:
    try:
        await check_url(url)
    except UnsafeURL as e:
        raise Problem(422, "unsafe_url", str(e), errors=[{"field": field, "message": str(e)}]) from e


def _invalid(field: str, message: str) -> Problem:
    return Problem(422, "validation_error", message, errors=[{"field": field, "message": message}])


class DataConnection:
    def __init__(self, pool: AsyncConnectionPool, institutions: Institutions, clock: Clock):
        self.pool, self.institutions, self.clock = pool, institutions, clock
        self.imported = ImportedStore(pool)
        self.app = None  # set by the app: the imported data is read in-process
        self._key: tuple[tuple, dict[str, str]] | None = None  # the decrypted key header, for one stored key

    async def _row(self) -> dict | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM ops.data_connection WHERE id = 1")
            return await cur.fetchone()

    async def view(self) -> dict:
        row = await self._row()
        meta = await self.imported.meta() if row and row["source"] == "imported" else None
        latest = await self._latest()
        if latest is not None:  # does it describe the data as it is now?
            latest = {**latest, "current": bool(row) and latest["connection_version"] == row["version"]}
        base = {"validation_allowed": self._validation_allowed(), "latest_check": latest,
                "max_import_mb": settings.number("DATA_IMPORT_MAX_MB"), "auth_allowed": auth_allowed(),
                "local_allowed": local_allowed()}
        if row is None or (row["source"] == "imported" and meta is None):
            return {"configured": False, "source": None, "validation_enabled": False, "approved": None, **base}
        return {"configured": True, "source": row["source"], "version": row["version"],
                "imported": {"file_name": meta["file_name"], "bytes": meta["bytes"], "as_of": meta["as_of"],
                             "about": meta["about"], "summary": meta["summary"], "at": meta["imported_at"],
                             "by": meta["imported_by"]} if meta else None,
                "base_url": row["base_url"], "openapi_url": row["openapi_url"], "auth_header": row["auth_header"],
                "auth_set": row["auth_value"] is not None,
                "approved": {"check_id": row["approved_check_id"], "at": row["approved_at"], "by": row["approved_by"]}
                if row["approved_check_id"] else None,
                "validation_enabled": row["validation_enabled"], "updated_at": row["updated_at"],
                "updated_by": row["updated_by"], **base}

    @staticmethod
    def _validation_allowed() -> bool:
        return settings.raw("METRICS_VALIDATION") == "on"

    def _today(self, doc: object):
        """Today where the institution is (the catalog's time zone, else UTC), for as_of."""
        tz = "UTC"
        if isinstance(doc, dict) and isinstance(doc.get("catalog"), dict):
            tz = str((doc["catalog"].get("profile") or {}).get("time_zone") or "UTC")
        try:
            zone = ZoneInfo(tz)
        except (ValueError, KeyError):
            zone = ZoneInfo("UTC")
        return self.clock.now().astimezone(zone).date()

    async def put(self, body: dict, actor: str) -> dict:
        """Connects the institution's API at an address (source url). It replaces the source before (an imported
        file is dropped) and needs checking and approving again."""
        if body.get("source") != "url":
            raise _invalid("source", "Only an address is set here (source url); import a file to use one.")
        base = (body.get("base_url") or "").strip().rstrip("/")
        if not base:
            raise _invalid("base_url", "Give the address of the API (it ends with /metrics/v1).")
        if not base.endswith("/metrics/v1"):
            raise _invalid("base_url", "The address must end with /metrics/v1 (the reference API's base), "
                           "e.g. https://data.bank.example/metrics/v1.")
        await _safe(base, "base_url")
        openapi = (body.get("openapi_url") or "").strip() or None
        if openapi:
            await _safe(openapi, "openapi_url")
        header = (body.get("auth_header") or "").strip() or None
        value = body.get("auth_value") or None
        if (header or value) and not auth_allowed():
            raise Problem(422, "auth_off", "This server connects without authorization (DATA_SECRET_KEY isn't set): "
                          "leave the key header and the key out.",
                          errors=[{"field": "auth_value", "message": "Keys can't be stored on this server."}])
        if header and (not HEADER_NAME.match(header) or header.lower() in RESERVED_HEADERS):
            raise _invalid("auth_header", f"{header} can't carry a key; use a header such as Authorization or "
                           "X-API-Key.")
        old = await self._row()
        enc = None
        if value:
            if not header:
                raise _invalid("auth_header", "Name the header the key goes in (e.g. Authorization).")
            if not KEY_VALUE.match(value):
                raise _invalid("auth_value", "The key must be printable text on one line, without spaces at either "
                               "end.")
            enc = _fernet().encrypt(value.encode())
        elif header:
            # the stored key is kept only for the same header and the same server: it is never sent anywhere new
            same = bool(old and old["source"] == "url" and old["auth_value"] is not None
                        and (old["auth_header"] or "").lower() == header.lower()
                        and _origin(old["base_url"]) == _origin(base))
            if not same:
                raise _invalid("auth_value", "Give the key for that header (a stored key is kept only for the same "
                               "header and the same server).")
            enc = bytes(old["auth_value"])
        now = self.clock.now()
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("TRUNCATE ops.imported_series")  # one source at a time: the file goes
            await conn.execute("DELETE FROM ops.imported_data")
            await conn.execute(
                """INSERT INTO ops.data_connection (id, source, base_url, openapi_url, auth_header, auth_value,
                     approved_check_id, approved_at, approved_by, validation_enabled, updated_at, updated_by)
                   VALUES (1, 'url', %s, %s, %s, %s, NULL, NULL, NULL, false, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET version = ops.data_connection.version + 1, source = 'url',
                     base_url = excluded.base_url, openapi_url = excluded.openapi_url,
                     auth_header = excluded.auth_header, auth_value = excluded.auth_value,
                     approved_check_id = NULL, approved_at = NULL, approved_by = NULL, validation_enabled = false,
                     updated_at = excluded.updated_at, updated_by = excluded.updated_by""",
                (base, openapi, header if enc else None, enc, now, actor))
        self._key = None
        return await self.view()

    async def import_(self, raw: bytes, file_name: str | None, actor: str) -> dict:
        """Replaces the institution's data with a file (and an address before it). It needs checking and approving
        again."""
        if len(raw) > max_bytes():
            raise too_large(len(raw))
        try:
            doc = json.loads(raw)
        except UnicodeDecodeError as e:
            raise Problem(422, "invalid_json", "The file isn't UTF-8 text.") from e
        except json.JSONDecodeError as e:
            raise Problem(422, "invalid_json", f"The file isn't valid JSON: {e.msg} at line {e.lineno}, "
                          f"column {e.colno}.") from e
        try:
            data = importfmt.read(doc, self._today(doc))
        except importfmt.Invalid as e:
            first = e.errors[0]
            raise Problem(422, "invalid_import", f"The file can't be imported: {first['field']}: {first['message']}"
                          + (f" (and {len(e.errors) - 1} more)" if len(e.errors) > 1 else ""),
                          errors=e.errors) from e
        name = (file_name or "").strip()[:200] or None
        now = self.clock.now()
        async with self.pool.connection() as conn, conn.transaction():
            await self.imported.write(conn, data, name, len(raw), hashlib.sha256(raw).hexdigest(), now, actor)
            await conn.execute(
                """INSERT INTO ops.data_connection (id, source, approved_check_id, approved_at, approved_by,
                     validation_enabled, updated_at, updated_by)
                   VALUES (1, 'imported', NULL, NULL, NULL, false, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET version = ops.data_connection.version + 1, source = 'imported',
                     base_url = NULL, openapi_url = NULL, auth_header = NULL, auth_value = NULL,
                     approved_check_id = NULL, approved_at = NULL, approved_by = NULL, validation_enabled = false,
                     updated_at = excluded.updated_at, updated_by = excluded.updated_by""", (now, actor))
        self._key = None
        return await self.view()

    async def disconnect(self, actor: str) -> dict:
        """Removes the data source, whichever it is: the imported data, or the API's address and its stored key. The
        approval goes and validation is switched off. The row stays, with its version moved on, so a check made
        before can never pass for the connection after."""
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("TRUNCATE ops.imported_series")
            await conn.execute("DELETE FROM ops.imported_data")
            await conn.execute(
                """UPDATE ops.data_connection SET version = version + 1, source = 'imported',
                     base_url = NULL, openapi_url = NULL, auth_header = NULL, auth_value = NULL,
                     approved_check_id = NULL, approved_at = NULL, approved_by = NULL, validation_enabled = false,
                     updated_at = %s, updated_by = %s
                   WHERE id = 1""", (self.clock.now(), actor))
        self._key = None
        return await self.view()

    async def client(self) -> tuple[InstitutionData, str, str | None]:
        """The client for the source as it is now, its target as shown, and its OpenAPI address."""
        row = await self._row()
        if row is not None and row["source"] == "url":
            return await self._url_client(row)
        meta = await self.imported.meta() if row else None
        if row is None or meta is None:
            raise Problem(409, "not_configured", "No data yet: import your institution's data as a JSON file, or "
                          "connect its API.")
        headers = {IN_PROCESS_HEADER: IN_PROCESS_TOKEN}
        if auth.gate_on():  # the bot check covers /imported/: an in-process call carries a fresh session
            headers["Cookie"] = f"{auth.COOKIE}={auth.issue('internal')[0]}"
        data = InstitutionData(f"{INTERNAL}{PREFIX}/metrics/v1", headers=headers,
                               transport=httpx.ASGITransport(app=self.app))
        target = f"the imported file{' ' + meta['file_name'] if meta['file_name'] else ''} (as of {meta['as_of']})"
        return data, target, f"{INTERNAL}{PREFIX}/openapi.json"

    async def _url_client(self, row: dict) -> tuple[InstitutionData, str, str | None]:
        """The institution's API at its address: checked again now (the name may resolve elsewhere since it was
        saved, and the transport checks every connection too), with its key decrypted once per connection version."""
        await _safe(row["base_url"], "base_url")
        if row["openapi_url"]:
            await _safe(row["openapi_url"], "openapi_url")
        secret: dict[str, str] = {}
        if row["auth_value"] is not None:
            stamp = (row["version"], row["auth_header"], bytes(row["auth_value"]))  # a reset starts versions again
            if self._key and self._key[0] == stamp:
                secret = self._key[1]
            else:
                if not auth_allowed():
                    raise Problem(409, "secret_unreadable", "A key is stored, but DATA_SECRET_KEY isn't set on this "
                                  "server: set it again, or save the address again without a key.")
                try:
                    secret = {row["auth_header"]: _fernet().decrypt(bytes(row["auth_value"])).decode()}
                except InvalidToken as e:
                    raise Problem(409, "secret_unreadable", "The stored key can't be read (DATA_SECRET_KEY changed): "
                                  "enter the key again.") from e
                self._key = (stamp, secret)
        data = InstitutionData(row["base_url"], secret_headers=dict(secret), transport=self.transport())
        return data, row["base_url"], row["openapi_url"]

    @staticmethod
    def transport() -> httpx.AsyncBaseTransport:
        """How an address is reached: the network, with every connection's address checked (tests put the sample
        API here, in-process)."""
        return SafeTransport()

    async def check(self, actor: str) -> dict:
        data, target, openapi_url = await self.client()
        # what to hide if the API echoes it: the whole value and its token (Bearer <token>), longest first
        secrets = sorted({x for v in data.secret_headers.values() for x in (v, v.split()[-1]) if len(x) >= 6},
                         key=len, reverse=True)
        row = await self._row()
        iid = settings.raw("INSTITUTION_ID")
        try:
            p = await self.institutions.profile(iid)
            profile = {"institution": p["institution"], "sections": p["sections"]}
        except Problem:
            profile = None
        try:
            report = await checker.run(data, profile, self.clock.now(), target, openapi_url)
        finally:
            await data.aclose()
        if secrets:  # an API that echoes the key back (in an error, say) doesn't put it in the report
            text = json.dumps(report, default=str)
            if any(json.dumps(x)[1:-1] in text for x in secrets):
                for x in secrets:
                    text = text.replace(json.dumps(x)[1:-1], MASK)
                report = json.loads(text)
        check_id = "chk-" + uuid.uuid4().hex[:12]
        report = {"check_id": check_id, "run_by": actor, **report}
        async with self.pool.connection() as conn:
            await conn.execute(
                """INSERT INTO ops.data_checks (check_id, connection_version, started_at, finished_at, status, target,
                     server_version, report, run_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (check_id, row["version"], report["started_at"], report["finished_at"], report["status"], target,
                 report["server_version"], Jsonb(report), actor))
            if report["status"] == "not_ready" and row["approved_check_id"]:
                # approved data that now fails: validation stops until it is fixed and approved again
                await conn.execute("UPDATE ops.data_connection SET approved_check_id = NULL, approved_at = NULL, "
                                   "approved_by = NULL, validation_enabled = false WHERE id = 1")
                report["withdrawn"] = "The approval was withdrawn and validation switched off: fix the problems, check, approve."
                await conn.execute("UPDATE ops.data_checks SET report = %s WHERE check_id = %s", (Jsonb(report), check_id))
            await conn.execute("DELETE FROM ops.data_checks WHERE check_id NOT IN "
                               "(SELECT check_id FROM ops.data_checks ORDER BY seq DESC LIMIT 50)")
        return report

    async def _latest(self) -> dict | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute("""SELECT check_id, connection_version, started_at, status, target, server_version,
                                          report -> 'headline' AS headline FROM ops.data_checks
                                        ORDER BY seq DESC LIMIT 1""")
            return await cur.fetchone()

    async def checks(self, limit: int = 20) -> list[dict]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("""SELECT check_id, started_at, finished_at, status, target, server_version, run_by,
                                          report -> 'headline' AS headline, report -> 'summary' AS summary
                                        FROM ops.data_checks ORDER BY seq DESC LIMIT %s""", (limit,))
            return await cur.fetchall()

    async def report(self, check_id: str) -> dict:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT report FROM ops.data_checks WHERE check_id = %s", (check_id,))
            r = await cur.fetchone()
        if not r:
            raise Problem(404, "not_found", f"No check {check_id}.")
        return r["report"]

    async def approve(self, actor: str) -> dict:
        row = await self._row()
        latest = await self._latest()
        if row is None or latest is None:
            raise Problem(409, "not_checked", "Check the data first.")
        if latest["connection_version"] != row["version"]:
            raise Problem(409, "not_checked", "The data changed since the last check; check it again.")
        if latest["status"] == "not_ready":
            raise Problem(409, "not_ready", "The last check found blocking problems; fix them and check again.")
        async with self.pool.connection() as conn:
            await conn.execute("UPDATE ops.data_connection SET approved_check_id = %s, approved_at = %s, approved_by = %s "
                               "WHERE id = 1", (latest["check_id"], self.clock.now(), actor))
        return await self.view()

    async def set_validation(self, enabled: bool, actor: str) -> dict:
        row = await self._row()
        if enabled:
            if not self._validation_allowed():
                raise Problem(409, "validation_off", "Validation is switched off on this server (METRICS_VALIDATION).")
            if row is None or not row["approved_check_id"]:
                raise Problem(409, "not_approved", "Approve checked data first.")
        if row is not None:
            async with self.pool.connection() as conn:
                await conn.execute("UPDATE ops.data_connection SET validation_enabled = %s, updated_by = %s WHERE id = 1",
                                   (enabled, actor))
        return await self.view()

    async def validation_on(self) -> bool:
        """Validation runs: allowed by the server, switched on, on approved data."""
        if not self._validation_allowed():
            return False
        row = await self._row()
        return bool(row and row["validation_enabled"] and row["approved_check_id"])


def too_large(size: int) -> Problem:
    cap = settings.number("DATA_IMPORT_MAX_MB")
    return Problem(413, "too_large", f"The file is {size / 1024 / 1024:.1f} MB; the most this server takes is "
                   f"{cap:g} MB (DATA_IMPORT_MAX_MB).")
