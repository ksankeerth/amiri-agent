"""InstitutionData: reads a Metrics Spec reference API. Used by the connector and the validator, over an
in-process transport to the institution's imported data (imported.py), or over the network to the institution's own
API (an address checked by address.py, through its SafeTransport).

Every call is recorded (method, path, query, status, time, size), with a limit on calls and on answer
size. The API's key goes in `secret_headers`: sent only to the base address's own origin (never to an OpenAPI
document elsewhere) and never recorded."""

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from app import settings


@dataclass
class Call:
    method: str
    path: str
    query: dict[str, Any]
    status: int | None
    ms: int
    bytes: int
    error: str | None = None
    version_header: str | None = None
    retry_after: str | None = None


@dataclass
class Answer:
    status: int | None
    body: Any                 # parsed JSON, or None
    text: str                 # the raw text, cut at the size limit
    headers: dict[str, str]
    error: str | None = None  # a transport failure: no status
    content_type: str = ""
    truncated: bool = False


class OutOfCalls(Exception):
    pass


@dataclass
class InstitutionData:
    base_url: str                         # ends with /metrics/v1
    headers: dict[str, str] = field(default_factory=dict)
    transport: httpx.AsyncBaseTransport | None = None
    calls: list[Call] = field(default_factory=list)
    max_calls: int | None = None
    secret_headers: dict[str, str] = field(default_factory=dict, repr=False)

    def __post_init__(self):
        self.base_url = self.base_url.rstrip("/")
        self.max_calls = self.max_calls or settings.integer("DATA_CONNECTION_MAX_CALLS")
        t = settings.number("DATA_CONNECTION_TIMEOUT_SECONDS")
        self._client = httpx.AsyncClient(transport=self.transport, timeout=httpx.Timeout(t, connect=min(t, 10)),
                                         follow_redirects=False, headers=self.headers)

    async def aclose(self) -> None:
        await self._client.aclose()

    @property
    def root(self) -> str:
        """The base without /metrics/v1 (where the OpenAPI document normally is)."""
        return self.base_url[: -len("/metrics/v1")] if self.base_url.endswith("/metrics/v1") else self.base_url

    async def get(self, path: str, params: dict[str, Any] | None = None, *, absolute: str | None = None,
                  headers: dict[str, str] | None = None) -> Answer:
        if len(self.calls) >= self.max_calls:
            raise OutOfCalls(f"stopped after {self.max_calls} calls (DATA_CONNECTION_MAX_CALLS)")
        url = absolute or f"{self.base_url}{path}"
        if self.secret_headers and _origin(url) == _origin(self.base_url):
            headers = {**(headers or {}), **self.secret_headers}
        params = {k: v for k, v in (params or {}).items() if v is not None}
        limit = settings.integer("DATA_CONNECTION_MAX_BYTES")
        # the whole answer, not just each read: a server trickling bytes doesn't hold a check open
        deadline = 2 * settings.number("DATA_CONNECTION_TIMEOUT_SECONDS")
        started = time.monotonic()
        try:
            async with asyncio.timeout(deadline), self._client.stream("GET", url, params=params, headers=headers) as r:
                chunks, size, cut = [], 0, False
                async for chunk in r.aiter_bytes():
                    size += len(chunk)
                    if size > limit:
                        cut = True
                        break
                    chunks.append(chunk)
                raw = b"".join(chunks)
        except (httpx.HTTPError, TimeoutError) as e:
            ms = int((time.monotonic() - started) * 1000)
            if isinstance(e, TimeoutError):
                msg = f"TimeoutError: no whole answer within {deadline:g} s"
            else:
                msg = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
            self.calls.append(Call("GET", absolute or path, params, None, ms, 0, error=msg))
            return Answer(None, None, "", {}, error=msg)
        ms = int((time.monotonic() - started) * 1000)
        text = raw.decode("utf-8", errors="replace")
        body = None
        if not cut:
            try:
                import json
                body = json.loads(text) if text else None
            except ValueError:
                body = None
        hdrs = {k.lower(): v for k, v in r.headers.items()}
        self.calls.append(Call("GET", absolute or path, params, r.status_code, ms, size,
                               version_header=hdrs.get("metrics-spec-version"), retry_after=hdrs.get("retry-after")))
        return Answer(r.status_code, body, text[:2000], hdrs, content_type=hdrs.get("content-type", ""), truncated=cut)

    # the reference API's operations (the validator uses these)
    async def catalog(self) -> Answer:
        return await self.get("/catalog")

    async def series(self, **params: Any) -> Answer:
        return await self.get("/series", _flatten(params))

    async def change_concentration(self, **params: Any) -> Answer:
        return await self.get("/change-concentration", _flatten(params))

    async def breaks(self, **params: Any) -> Answer:
        return await self.get("/breaks", params)

    async def calendar(self, **params: Any) -> Answer:
        return await self.get("/calendar", params)


def _origin(url: str) -> tuple[str, str, int | None]:
    p = urlsplit(url)
    return p.scheme, (p.hostname or "").lower(), p.port or (443 if p.scheme == "https" else 80)


def _flatten(params: dict[str, Any]) -> dict[str, Any]:
    """filter={"segment": "importer"} becomes filter[segment]=importer (the spec's deepObject style)."""
    out = {k: v for k, v in params.items() if k != "filter"}
    for k, v in (params.get("filter") or {}).items():
        out[f"filter[{k}]"] = v
    return out
