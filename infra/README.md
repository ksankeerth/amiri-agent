# Deploying Amiri Agent on Google Cloud

Everything runs in **your own Google Cloud project**: your keys and your bill. A new account gets free trial
credit, which covers a prototype for a long time. Terraform describes it all, and a few scripts do the parts
Terraform shouldn't (secrets, images, the on/off switch).

```mermaid
flowchart LR
    U["Browser<br/>(no login: a reCAPTCHA box)"] --> SRV
    SCH["Cloud Scheduler<br/>tick every 15 min"] -- "OIDC token" --> SRV
    subgraph RUN["Cloud Run"]
        SRV["amiri-server<br/>web app · API · tick"]
        INV["amiri-investigation"]
        MON["amiri-monitor"]
        SET["amiri-setup"]
        RDR["amiri-radar"]
    end
    SRV -- "ID token" --> INV & MON & SET & RDR
    INV & SET -- "ID token" --> SRV
    SRV -- "Cloud SQL connector" --> SQL[("Cloud SQL<br/>Postgres 16")]
    INV & MON & SET & RDR --> VTX["Vertex AI · Gemini"]
    RDR -- "capped queries" --> BQ["BigQuery<br/>GDELT (public)"]
    SM["Secret Manager"] -. "values at start" .-> SRV
    AR["Artifact Registry"] -. "images" .-> RUN
```

| What | Where |
|---|---|
| Terraform | `infra/terraform/` (`main.tf`: APIs, registry, secrets, database, budget · `iam.tf` · `run.tf`: services, tick) |
| Images | `server/Dockerfile` (web app + server), each agent's own `Dockerfile`; built by `infra/cloudbuild.yaml` |
| Scripts | `infra/scripts/`: `bootstrap.sh`, `deploy.sh`, `secrets.sh`, `build.sh`, `awake.sh` |
| Steps | [`SETUP.md`](SETUP.md): the first deploy, step by step · [`TESTING.md`](TESTING.md): what to test after it |

**Rules the setup keeps:**
- **No secret values in Terraform, its state or the repository.** Terraform makes empty Secret Manager
  secrets; `secrets.sh` fills them. It also makes the database user, so even the database password stays
  out of the state.
- **Nothing is applied without you seeing it.** `deploy.sh` shows the plan and asks.
- **One switch for the money.** `awake.sh off` stops the database and pauses the tick. The web app still
  opens and says it's paused. `awake.sh on` brings it back, with nothing lost.

---

## 1. First deploy

Follow **[SETUP.md](SETUP.md)**, from an empty Google account to the app running: tools, project, keys,
settings, secrets, images, deploy, first use. Then check it with **[TESTING.md](TESTING.md)**.

In short:

```bash
infra/scripts/bootstrap.sh       # the state bucket, terraform init
infra/scripts/deploy.sh base     # APIs, accounts, empty secrets, the database
infra/scripts/secrets.sh         # the secret values (asked in your terminal)
infra/scripts/build.sh           # the images (Cloud Build)
infra/scripts/deploy.sh          # the services and the tick
```

---

## 2. Day to day

| Task | Command |
|---|---|
| **Stop paying for the database** (nobody is testing) | `infra/scripts/awake.sh off` |
| Start it again (a few minutes; the app wakes by itself) | `infra/scripts/awake.sh on` |
| Which is it? | `infra/scripts/awake.sh` |
| Ship new code | `infra/scripts/build.sh && infra/scripts/deploy.sh` |
| Change a setting | edit `terraform.tfvars` (`server_env = { … }` for any server setting), then `deploy.sh` |
| **Lock the app for a live demo** (editing, deleting and the reset are greyed out; alerts and Scenario Studio still work) | `demo_lock = true` in `terraform.tfvars`, then `deploy.sh`; `false` to edit again |
| Replace a secret | `infra/scripts/secrets.sh RECAPTCHA_SECRET`, then `deploy.sh` (a running service reads secrets when it starts) |
| **Show "Your bank's API" end to end** (a live sample API in the cloud) | `sample_api_enabled = true` in `terraform.tfvars`, then `deploy.sh` (see "The institution's data API" below) |
| Run the tick now | `gcloud scheduler jobs run amiri-tick --location <region>` |
| Logs | §3: what went wrong recently, one request, one run |
| See what Terraform would change | `terraform -chdir=infra/terraform plan` |

**Keep it awake while people are reviewing.** Asleep, the app opens but only shows the paused page. Use
`awake.sh off` only when nobody needs it.

**What it costs.**
- **The database is the main cost while it runs**, and the trial credit covers it. Stopped, only its storage,
  backups and IP address are charged.
- **Cloud Run** scales to zero; its free tier covers a prototype's traffic.
- **Gemini** is charged per call, from the agents' work: monitor checks, investigations, setup-agent turns.
- **Cloud Build** has 2,500 free build-minutes a month.
- **Artifact Registry** keeps the last three images of each service (the free tier is 0.5 GB; beyond it, cents).
- **Secret Manager:** the six secrets fit its free tier, because `secrets.sh` destroys replaced versions.
- **reCAPTCHA:** 10,000 checks a month are free; `LOGIN_CHECKS_PER_DAY` (1,000) caps a day, so a flood of bots can't use them all.
- **The budget alert** emails the billing account's admins at 50%, 90% and 100% of `budget_amount`.
- **The live sample API** (if on) is one more Cloud Run service that scales to zero; it has no database.

### The institution's data API (Data connections)

Platform Admin › Data connections can read the institution's figures from **its own Metrics Spec API at an address**
("Your bank's API"), besides a sample or a file. Two things in the cloud setup belong to it:

- **`DATA_SECRET_KEY`** is a Secret Manager secret the server reads as an environment variable (like the others).
  `secrets.sh` generates it. It encrypts the key (such as `Authorization: Bearer …`) that a person types in; the key is
  never shown again. Replace it and every stored key becomes unreadable (the page then asks for the key again).
  Without a value the server doesn't start, so run `secrets.sh` before the first `deploy.sh` of this version.
- **`DATA_CONNECTION_ALLOW_LOCAL` is never set in the cloud.** Without it the server calls `https://` addresses only,
  and only public ones (no private, loopback, link-local or metadata addresses; checked again on every connection).
  It is for a developer's machine (`http://localhost`). Don't put it in `server_env`.

**The live sample API (optional).** `sample_api_enabled = true` adds a second public Cloud Run service,
`amiri-sample-api`: the server's own image started as `amiri sample-api --host 0.0.0.0 --port 8080`, serving the sample
bank and insurer as a Metrics Spec API with figures generated up to today (no database; the figures are made up).
After `deploy.sh`, `terraform -chdir=infra/terraform output sample_api_url` is its address; on Data connections choose
**Your bank's API** and enter `<that address>/bank/metrics/v1` (`/insurer/metrics/v1` for an insurer), then Check, Approve
and switch checks on. It is `https` and public, so the server accepts it.

| Variable | |
|---|---|
| `sample_api_enabled` | `false` (default): no second service. `true`: the service above |
| `sample_api_scenario` | what it plants: empty for the demo's own effect (the bank: remittances fall; the insurer: floods), `none` for clean data, or condition ids (`app/mockinst/conditions.py`), comma-separated |
| `sample_api_profile` | whose figures it serves: empty for the bundled demo of each kind (the bank: Serendib Commercial Bank), or a demo folder with a `profile.json`, e.g. `austin-tech-bank` (its products, so a check finds what the story needs) |
| `sample_api_key_enabled` | `true`: it asks for a key, to show key authorization. Needs the `SAMPLE_API_KEY` secret: `terraform apply` makes it (`deploy.sh` base first), `secrets.sh SAMPLE_API_KEY` fills it, then `deploy.sh` again. Type the same key into **Key** (header `Authorization`; `Bearer <key>` or the bare key) |

Turn it off again with `sample_api_enabled = false` and `deploy.sh`; a connection that points at it then fails its next
check at *reach*.

## 3. Finding a problem

Every service writes **one JSON line per thing worth knowing**. Cloud Logging reads its severity, keeps a
traceback in one entry, and links the line to its trace. Nothing is logged per normal request: Cloud Run's
own request log already has those.

| Level | What is logged |
|---|---|
| INFO | one line per tick (what each step did, how long it took); one line per agent run or setup-chat turn (model, counts, time); passed bot checks; the database waking |
| WARNING | an agent run that failed or broke the contract; a tick step that failed (the other steps still run); a series whose Twelve Data fetches start failing (once, not every hour); a model failing over to the next; a bot check refused by reCAPTCHA (with the hostname it saw); the daily reCAPTCHA cap reached; the database unreachable (once) |
| ERROR | unexpected exceptions, with the traceback in one entry |

**Never logged:** prompts, model answers, what people type into the chat, IP addresses. Agent traces leave out
the prompt text too. They keep timings, model and tool calls, so a slow or failing run is still easy to follow.

**What went wrong in the last day** (all services):

```bash
gcloud logging read 'resource.type="cloud_run_revision" AND severity>=WARNING' --freshness=1d --limit=50 \
  --format='table(timestamp, resource.labels.service_name, severity, jsonPayload.message)'
```

In the console, open **Logs Explorer** with the same filter. Narrow it with these:

| To see | Add |
|---|---|
| one service | `resource.labels.service_name="amiri-server"` (or `amiri-investigation`, `amiri-monitor`, `amiri-setup`, `amiri-radar`) |
| the ticks | `jsonPayload.logger="amiri.tick"` |
| agent runs, chat turns, model failovers | `jsonPayload.logger=~"^app\.(runs\|engine\|models)"` |
| the bot check | `jsonPayload.logger="amiri.auth"` |
| a run or turn by id | `jsonPayload.message:"inv-20261014…"` |
| the tick's own calls (Scheduler) | `resource.type="cloud_scheduler_job"` instead of Cloud Run |

**Everything one request did:** open any of its lines and choose *Show entries for this trace*. The trace
(**Trace Explorer**) shows the time each step took, down to each model and tool call in an agent.

**Errors, grouped:** the **Error Reporting** page lists each distinct traceback once, with how often and when
it happened. Turn on its notifications to get an email for a new kind of error.

**More or less detail:** set `log_level` in `terraform.tfvars`, then run `deploy.sh`. `WARNING` is quieter;
`DEBUG` is for chasing one problem, and goes back afterwards.

**Cost.** Cloud Logging is free up to 50 GiB a month per project. At these levels the services write a few MB
a day, so the free allowance covers it many times over. The **Logs Storage** page shows the month's volume.

## 4. When something is wrong

| What you see | Why, and what to do |
|---|---|
| `deploy.sh`: "No image_tag yet" | Run `build.sh` first |
| A service won't start: "secret … has no versions" | Run `secrets.sh` (every secret needs a value before the services) |
| The app says "paused" | The database is stopped: `awake.sh on`, wait a few minutes, then "Check again" |
| The bot check: "the check failed" | The reCAPTCHA key doesn't list the hostname you opened: use the `server_url` output |
| Setting `allUsers` fails | An organisation policy forbids public services (domain-restricted sharing). Use a project outside that organisation |
| `build.sh`: permission denied on the build account | Your account needs to act as `amiri-build` (Owner has it) |
| A script against the API (as the ops account): 401 | The token's audience must be exactly the `server_url` output, with `--include-email` |
| The tick fails with 401 | The scheduler account must be in the server's `INTERNAL_CALLERS` (Terraform sets it). Check that `server_url` matches the service's address |

## 5. Taking it down

```bash
# 1. allow deleting the database: in terraform.tfvars, protect_database = false
infra/scripts/deploy.sh
# 2. then everything (the database and its data are gone for good)
terraform -chdir=infra/terraform destroy
```

The state bucket (`<project>-amiri-tfstate`) stays; delete it by hand if you want. Or delete the whole project.

## 6. Later

- **Radar's project quota** (optional, a backstop behind its other cost guards): in the console, IAM & Admin
  → Quotas, BigQuery API, "Query usage per day", set a custom limit (for example 0.05 TiB). The agent's own
  guards already stop at 20 GB a day and 600 GB a month, under BigQuery's free terabyte.
- **A custom domain**, then a reCAPTCHA key for it.
