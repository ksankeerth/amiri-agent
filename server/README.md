# amiri-server

The Amiri Agent server: the web app's API, the work tick, and the code components. A prototype: it
runs against a demo bank with sample data.

What it does:

- **Institution profile** (bank or insurer): identity, footprint, customer groups, products, flows,
  regulators, rivals, counterparties and known risks, with suggestions, readiness checks, history
  with undo, import, and the context the agents read.
- **Market series**: prices and rates watched by code (Twelve Data, hourly); a move far outside its
  normal range becomes a finding. "Simulate a move" makes a sandbox finding for demos.
- **Monitors**: standing questions about the news, drafted from the profile, approved by a Risk
  Manager, checked by the monitor agent.
- **Radar**: reads the world's news for the institution's footprint and sends what matters.
- **Findings → investigation → events → alerts**: the tick batches new findings to the investigation
  agent, stores the events it traces to the institution's products, and raises an early warning for the
  team that owns each affected product.
- **Scenario Studio**: run a what-if (a template or your own headlines and price move) in a sandbox
  world that never touches live data; record a run and replay it without any agent.
- **Setup agent chat**: one thread per institution, with tracks and proposals the person confirms.
- **A bot check** for a public URL (no login), **prototype reset**, and an **Overview** page that gathers it all.

The models are only in the agents. This server is code: it chooses nothing a person didn't approve and
never produces a number a model wrote.

## Run it locally

```bash
docker compose up -d postgres           # Postgres 16 + pgvector (compose.yaml at the repository root)
cd server
cp .env.example .env                    # then set TWELVEDATA_API_KEY in .env
uv sync
uv run amiri serve                      # http://localhost:8000/docs
uv run amiri seed-series                # optional: the demo bank's series (--institution insurer: the insurer's)
uv run amiri seed-institution           # optional: the demo bank (--institution insurer: the demo insurer); see demo/
```

The web app: `cd ../web && npm install && npm run build`, and the server serves it at
http://localhost:8000 (or `npm run dev` for http://localhost:5173 with live reload).

The hourly work runs on the tick. Locally, call it yourself (`uv run amiri tick`, or
`curl -X POST localhost:8000/internal/tick`), or start the ticker container, which plays the part of
Cloud Scheduler (every 15 minutes): `docker compose --profile ticker up -d`.

The agents (investigation, monitor, setup, Radar) are separate services; each is connected by a URL
setting (`INVESTIGATION_URL`, `MONITOR_URL`, `ASSISTANT_URL`, `RADAR_URL`). Without them the server runs
and says what is not connected. `uv run amiri fake-agent` and `uv run amiri radar-fake` start fakes that
follow the contracts in `contracts/` (OpenAPI for the setup, Radar and investigation agents; the
setup and Radar ones are generated from the server's own models, `tests/test_agent_contracts.py` checks that what the
server sends the investigation agent fits its contract).

Every setting is in `.env.example` (generated from `app/settings.py` by `uv run amiri env-example`).
Tests use the `amiri_test` database and fake agents: `uv run pytest`. `uv run amiri openapi` rewrites
`openapi.yaml`. `uv run python scripts/demo_seed.py --server http://localhost:8000` fills a running
server with a demo state through its own API.

## Keeping bots out

The prototype has no login. `AUTH_MODE=off` (the default) lets everyone in: for local runs.
`AUTH_MODE=prototype` is for a public URL: a visitor ticks Google reCAPTCHA's "I'm not a robot" box, and the
app opens; a signed cookie keeps them in for `SESSION_HOURS`. Set `RECAPTCHA_SITE_KEY`, `RECAPTCHA_SECRET`
and `SESSION_SECRET`; the agents and Cloud Scheduler call with Google ID tokens (`INTERNAL_AUTH=id_token`,
`INTERNAL_CALLERS`). On a public URL also set `PROTOTYPE_RESET=false`. For a live demo set `DEMO_LOCK=true`: every edit, delete and the reset answers 403 `demo_locked` (`app/demo_lock.py`; alerts and Scenario Studio runs still work). Search engines and AI crawlers are
asked to stay away (`robots.txt`, `noindex`) and known ones are refused (`BLOCK_AI_CRAWLERS`). Each check costs
one reCAPTCHA verification (10,000 a month are free for an organisation); `LOGIN_CHECKS_PER_DAY` caps them.

## Logs

`app/logs.py`. Locally plain lines; on Cloud Run (`LOG_FORMAT=json`) one JSON line per entry, with its severity,
tracebacks in one entry and a link to the request's trace. INFO is one line per tick and per passed bot check; WARNING is
anything that failed (an agent run, a tick step, a series' fetches, the bot check's setup); ERROR is an unexpected
exception. Nothing per request, and never a prompt, a person's words or an IP address. `infra/README.md` §3 has
the filters to find a problem.

## When the database is stopped

In Google Cloud the database can be stopped to save money (`infra/scripts/awake.sh off`). The server starts
anyway (`app/sleep.py`): the bot check and the web app work, every API call answers 503 `asleep`, and the web app
shows a paused page. While asleep, a request at most every `DB_WAKE_PROBE_SECONDS` tries the database; once it
answers, the server migrates and wakes without a restart.

## The institution's data

Verification reads the institution's own figures from one source at a time: an imported JSON file, or the
institution's own Metrics Spec reference API at an address. Either way the connector's **Check**, **Approve**, the
validation switch and the validator read it through the same client; changing the source needs Check and Approve
again.

**A file.** `POST /api/v1/data-connection:import` with the file as the JSON body (`?file_name=` for the page), at most
`DATA_IMPORT_MAX_MB` (25 MB), refused under `DEMO_LOCK`. The format, `amiri-institution-data/1`, is a snapshot of what
a Metrics Spec reference API would answer: [`app/connect/IMPORT_FORMAT.md`](app/connect/IMPORT_FORMAT.md). It is
checked strictly on upload (each problem says where and what), stored in `ops.imported_data` and
`ops.imported_series`, and served in-process at `/imported/metrics/v1` to the connector and the validator only. A new
file replaces the old one and needs **Check** and **Approve** again. `GET /api/v1/data-connection:example` hands out
a valid file: the sample bank (or insurer) from `app/mockinst/`, shaped by the profile, with the demo's effect
planted (`?scenario=none` for none).

**An address.** `PUT /api/v1/data-connection` with `{"source": "url", "base_url": "https://…/metrics/v1",
"openapi_url"?, "auth_header"?, "auth_value"?}`, refused under `DEMO_LOCK`. The address must be https and public:
private, loopback, link-local and metadata addresses are refused when it is saved, before each check and on every
connection (against DNS rebinding); `DATA_CONNECTION_ALLOW_LOCAL=true` lets a local test server on this machine in
(development only). A key needs `DATA_SECRET_KEY` (32+ characters): it is stored encrypted, sent only to that server,
and never returned (`auth_set` and `auth_header` say it is there). Details: [`app/connect/API_SOURCE.md`](app/connect/API_SOURCE.md).

**The live sample API.** `uv run amiri sample-api --port 8240` serves the sample bank and insurer as reference APIs,
generated up to today, at `http://localhost:8240/{bank,insurer}/metrics/v1` (and `/{kind}/openapi.json`): its own
small service, not part of this server (same image, another command). `SAMPLE_API_PROFILE` / `--profile` shapes it,
`SAMPLE_API_SCENARIO` / `--scenario` (empty: the demo's effect; `none`) plants what it shows, and `SAMPLE_API_KEY`
makes it ask for a key. Connect it with `DATA_CONNECTION_ALLOW_LOCAL=true` and Check: **Ready**.

## Prototype limits (shown in the UI through `GET /api/v1/series:status`)

| Limit | Default | Setting |
|---|---|---|
| Prices are pulled hourly, not live | every 60 min, on the hour | `SERIES_FETCH_EVERY_MINUTES` |
| Refresh now, per series | once per 120 s | `SERIES_REFRESH_COOLDOWN_SECONDS` |
| Series watched | 8 | `SERIES_MAX` |
| Twelve Data credits | 8 a minute, 800 a day (free plan) | `TWELVEDATA_CREDITS_PER_MINUTE`, `_PER_DAY` |
| Only closed hourly bars | the current hour appears once it closes | — |
| One institution per installation | on | `SINGLE_INSTITUTION` |

## API

The full API is in `openapi.yaml` (and at `/docs` on a running server), under `/api/v1`. Errors are
RFC 9457 problem details with a `code`. No role checks in the API: the web app applies roles.

## States a series can be in

`pending` (no prices yet) · `warming_up` (fewer than 20 trading days to know a typical move) ·
`normal` · `moved` (fired; quiet for the cooldown) · `stale` (no new bar for longer than
`stale_after_hours`, counting weekday hours only) · `paused`. Separately, `fetch.last_status` is `ok`,
`no_new_data` or `error` (with Twelve Data's message as raised).
