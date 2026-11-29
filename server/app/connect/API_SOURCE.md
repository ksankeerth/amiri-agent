# The API address source, and the live sample API

Besides an imported file ([`IMPORT_FORMAT.md`](IMPORT_FORMAT.md)), AMIRI Agent can read the institution's figures
from **its own Metrics Spec reference API** at an address. One source is active at a time. The **Check**, **Approve**,
the validation switch and the validator work the same on both: they read through the same client.

## Connecting an address

`PUT /api/v1/data-connection` (refused with `403 demo_locked` under `DEMO_LOCK`):

```json
{
  "source": "url",
  "base_url": "https://data.bank.example/metrics/v1",
  "openapi_url": "https://data.bank.example/openapi.json",
  "auth_header": "Authorization",
  "auth_value": "Bearer …"
}
```

| Field | |
|---|---|
| `base_url` | Required. The API's base, ending with `/metrics/v1`. |
| `openapi_url` | Optional. Default: the base without `/metrics/v1`, then `/openapi.json`. |
| `auth_header` | Optional. The header the key goes in (`Authorization`, `X-API-Key`, …). Headers that frame or route a request (`Host`, `Content-Length`, `Metrics-Spec-Version`, …) are refused. |
| `auth_value` | Optional, write only. The header's whole value (e.g. `Bearer …`): printable text on one line. Stored encrypted with `DATA_SECRET_KEY` and never returned. Sent with an `auth_header` and no `auth_value`, the stored key is kept, but only for the same header and the same server (scheme, host, port); left out with its header, no key is sent. |

Saving replaces the source before (an imported file is dropped), bumps the connection's `version`, withdraws the
approval and switches validation off: **Check** and **Approve** again. Importing a file switches back the same way and
drops the address and its key.

`GET /api/v1/data-connection` then says `source: "url"`, `base_url`, `openapi_url`, `auth_header`, `auth_set` (a key is
stored), `auth_allowed` (keys can be stored on this server), `local_allowed` (`DATA_CONNECTION_ALLOW_LOCAL`),
`version`, and the approval, validation and latest check as for a file (`imported` is `null`).

**Keys.** Without `DATA_SECRET_KEY` (32+ characters) a key is refused (`422 auth_off`); an address without a key is
still allowed (the prototype: no authorization). The key goes only to the base address's own origin, never to an
OpenAPI document elsewhere; it is never written to the reports (an API that echoes it back has it replaced by
`[key hidden]`). If `DATA_SECRET_KEY` changes or goes, a check answers `409 secret_unreadable`: enter the key again.

**Disconnecting.** `DELETE /api/v1/data-connection` (also refused under `DEMO_LOCK`) removes whatever is connected: an
imported file's figures, or an address with its key. The approval is withdrawn and validation is switched off; `GET`
then says `configured: false`, and a check answers `409 not_configured`. The connection's version moves on, so a
check made before never counts for whatever is connected next. With nothing connected it does nothing.

## Which addresses are called

Checked when saved (`422 unsafe_url`, with `errors[0].field` `base_url` or `openapi_url`), again before every check
and validation pass, and again on every connection opened, on the address actually connected to (so a name that
later resolves somewhere else, DNS rebinding, is refused at connect time; the check then fails at *reach*):

- `https://` only; no user name or password, query or fragment in the address;
- every address the name resolves to must be public: private (10/8, 172.16/12, 192.168/16, fc00::/7), loopback,
  link-local (169.254/16, fe80::/10), the cloud metadata server (169.254.169.254, `metadata.google.internal`, …),
  carrier-grade NAT (100.64/10), multicast, reserved and documentation ranges are refused, and IPv6 addresses that
  carry an IPv4 one (mapped, 6to4, NAT64) are judged by the IPv4 inside; one internal answer refuses the name;
- internal names (`localhost`, `*.internal`, `*.local`, single-label names) are refused;
- redirects are never followed and proxy settings from the environment are ignored.

`DATA_CONNECTION_ALLOW_LOCAL=true` (local development only, never in the cloud) also allows **this machine**:
`http://` or `https://` to `localhost`, `127.0.0.1` or `::1`. Plain `http://` stays refused for any other host, and
private, link-local and metadata addresses stay refused.

## The live sample API

The sample bank and insurer (`app/mockinst/`) served as their own small service, so the address source can be shown
end to end. It is not part of the main server: same image, another command.

```bash
uv run amiri sample-api --port 8240                          # http://localhost:8240/bank/metrics/v1
SAMPLE_API_KEY=demo-key uv run amiri sample-api --port 8240  # requests need Authorization: Bearer demo-key
uv run amiri sample-api --port 8240 --scenario none          # clean data
uv run amiri sample-api --port 8240 --profile my-bank.json   # shaped by a profile ({institution, sections})
```

| | |
|---|---|
| `GET /{bank,insurer}/metrics/v1/{catalog,series,change-concentration,breaks,calendar}` | The reference API, exactly as the spec's OpenAPI describes it (errors are its RFC 9457 problems). Generated up to today in the institution's time zone (yesterday is the last closed day), so it is always current. L4 with change concentration. |
| `GET /{bank,insurer}/openapi.json` | The reference OpenAPI document, its `servers` pointing here. Open even with a key. |
| `GET /` | What is served: each sample's profile, `as_of`, the planted scenario, and whether a key is needed. |

Settings: `SAMPLE_API_PROFILE` (`--profile`; empty: the bundled demo profile for each kind; a file shapes the sample of
its own kind), `SAMPLE_API_SCENARIO` (`--scenario`; empty: the demo's effect, `remittances_fall` for the bank and
`floods` for the insurer, each starting a few weeks ago; `none`; or ids from `app/mockinst/conditions.py`),
`SAMPLE_API_KEY` with `SAMPLE_API_KEY_HEADER` (default `Authorization`, where both `Bearer <key>` and the bare key
are accepted), `SAMPLE_API_PORT` (8240; `--port`, then `PORT`, win). It listens on 127.0.0.1 unless `--host`.

To try it with a local server: run the server with `DATA_CONNECTION_ALLOW_LOCAL=true` (and a test `DATA_SECRET_KEY`
for a key), connect `http://localhost:8240/bank/metrics/v1` on **Data connections**, then Check: **Ready**. With
`SAMPLE_API_KEY` set, a wrong key gives *The key was refused: HTTP 401*.

In a container (Cloud Run sets `PORT`):

```bash
docker run -e PORT=8080 -p 8240:8080 amiri-server sh -c 'exec amiri sample-api --host 0.0.0.0 --port ${PORT:-8080}'
```
