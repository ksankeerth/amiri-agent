"""The live sample API (app/mockinst/standalone.py, `amiri sample-api`): every answer matches the Metrics Spec
reference OpenAPI, errors are the spec's, the data behaves (grid, publication, vintages, suppression, paging) and is
current to the clock, the profile, scenario and key settings do what they say; and the main server connected to it
by address checks Ready and validates against it."""

import json
from datetime import date, timedelta

import httpx
import jsonschema
import pytest
import yaml

from app.connect import address
from app.mockinst.standalone import create_sample_api, load_profile, scenario_conditions
from app.spec import REFERENCE_OPENAPI as OPENAPI
from tests.datafile import ME, C
from tests.test_address_safety import DNS, PUBLIC
from tests.test_institutions_api import seed

DOC = yaml.safe_load(OPENAPI.read_text())
TODAY = date(2026, 10, 7)  # the test clock, in Colombo and Jakarta
ADDRESS = "https://sample.bank.example"


def errors(schema: str, body) -> list[str]:
    v = jsonschema.Draft202012Validator({"$ref": f"#/components/schemas/{schema}", "components": DOC["components"]},
                                        format_checker=jsonschema.FormatChecker())
    return [f"{'/'.join(map(str, e.absolute_path))}: {e.message}" for e in v.iter_errors(body)]


def window(grain: str, end: date, n: int = 6) -> tuple[date, date]:
    """n whole periods ending before `end`, on the grid."""
    if grain == "weekly":
        until = end - timedelta(days=end.weekday())
        return until - timedelta(days=7 * n), until
    if grain in ("monthly", "quarterly"):
        step = 3 if grain == "quarterly" else 1
        y, m = end.year, end.month
        if grain == "quarterly":
            m = (m - 1) // 3 * 3 + 1
        until = date(y, m, 1)
        yy, mm = divmod(y * 12 + m - 1 - step * n, 12)
        return date(yy, mm + 1, 1), until
    return end - timedelta(days=n * 2), end


@pytest.fixture
def make(clock, env):
    """A sample API on the test clock (profile and scenario as given; the key from the environment)."""

    def build(profile: str = "", scenario: str = "none", conditions: dict | None = None):
        sample = create_sample_api(clock, profile=profile, scenario=scenario)
        if conditions:
            sample.state.samples.conditions.update(conditions)  # a start and size of the test's choosing
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=sample), base_url=ADDRESS)  # holds no sockets

    return build


def api(kind="bank"):
    return f"/{kind}/metrics/v1"


@pytest.mark.parametrize("kind", ["bank", "insurer"])
async def test_every_response_matches_the_reference_openapi(make, kind):
    client = make()
    r = await client.get(f"{api(kind)}/catalog")
    assert r.status_code == 200 and r.headers["Metrics-Spec-Version"] == "1.0.0"
    cat = r.json()
    assert errors("Catalog", cat) == []
    assert cat["profile"]["institution_type"] == kind and len(cat["products"]) >= 5
    served = 0
    for p in cat["products"]:
        for m in p["metrics"]:
            start, until = window(m["grain"], TODAY)
            r = await client.get(f"{api(kind)}/series", params={"product_id": p["product_id"], "metric": m["key"],
                                                                 "start": start.isoformat(), "until": until.isoformat()})
            assert r.status_code == 200, (p["product_id"], m["key"], r.text)
            body = r.json()
            assert errors("SeriesResponse", body) == [], (p["product_id"], m["key"])
            assert all(row["until"] <= TODAY.isoformat() for row in body["rows"])  # never an open period
            served += 1
    assert served >= 15
    br = (await client.get(f"{api(kind)}/breaks")).json()
    assert errors("BreaksResponse", br) == []
    cal = (await client.get(f"{api(kind)}/calendar", params={"start": "2026-01-01", "until": "2026-02-01"})).json()
    assert errors("CalendarResponse", cal) == [] and len(cal["days"]) == 31
    oa = (await client.get(f"/{kind}/openapi.json")).json()
    assert oa["info"]["version"] == "1.0.0" and oa["servers"][0]["url"] == f"{ADDRESS}/{kind}"
    assert (await client.get("/agency/metrics/v1/catalog")).status_code == 404
    assert (await client.get(f"{api(kind)}/nothing")).status_code == 404


async def _first(client, kind, grain=None, key=None):
    cat = (await client.get(f"{api(kind)}/catalog")).json()
    for p in cat["products"]:
        for m in p["metrics"]:
            if (key is None or m["key"] == key) and (grain is None or m["grain"] == grain):
                return p, m
    raise AssertionError(f"no {key or grain} metric")


async def test_errors_are_the_specs(make):
    client = make()
    p, m = await _first(client, "bank", grain="weekly")
    base = {"product_id": p["product_id"], "metric": m["key"]}

    async def get(**params):
        return await client.get(f"{api()}/series", params={**base, **params})

    cases = [
        (await get(start="2026-09-02", until="2026-09-28"), 400, "off_grid"),          # a Wednesday
        (await get(start="2026-08-31", until="2026-09-28", last_days="7"), 400, "relative_window"),
        (await get(start="2016-08-29", until="2026-09-28"), 400, "range_too_large"),
        (await get(start="2026-08-31", until="2026-09-28", known_through="2026-12-01"), 400, "known_through_in_future"),
        (await get(start="2026-08-31", until="2026-09-28", segment_as_of="2026-09-02"), 400, "segment_date_not_on_grid"),
        (await get(start="2026-08-31", until="2026-09-28", page_token="nonsense"), 400, "invalid_parameter"),
        (await client.get(f"{api()}/series", params={**base, "product_id": "nope", "start": "2026-08-31",
                                                      "until": "2026-09-28"}), 404, "unknown_product"),
        (await client.get(f"{api()}/series", params={**base, "metric": "nope", "start": "2026-08-31",
                                                      "until": "2026-09-28"}), 404, "unknown_metric"),
        (await get(start="2026-08-31", until="2026-09-28", **{"filter[nope]": "x"}), 422, "unknown_breakdown"),
        (await get(start="2026-08-31", until="2026-09-28", **{f"filter[d{i}]": "x" for i in range(4)}), 400,
         "too_many_filters"),
        (await client.get(f"{api()}/series", params={**base, "start": "2026-08-31", "until": "2026-09-28"},
                          headers={"Metrics-Spec-Version": "2.0.0"}), 400, "unsupported_version"),
    ]
    if m["breakdowns"]:
        dim = next(iter(m["breakdowns"]))
        cases.append((await get(start="2026-08-31", until="2026-09-28", **{f"filter[{dim}]": "nope"}), 422,
                      "value_not_allowed"))
    for r, status, code in cases:
        assert r.status_code == status, (code, r.text)
        body = r.json()
        assert body["code"] == code and r.headers["content-type"].startswith("application/problem+json")
        assert errors("Problem", body) == [] and r.headers["Metrics-Spec-Version"] == "1.0.0"


async def test_publication_paging_and_filters(make):
    client = make()
    p, m = await _first(client, "bank", grain="daily")
    base = {"product_id": p["product_id"], "metric": m["key"], "start": "2026-08-01", "until": TODAY.isoformat()}
    full = (await client.get(f"{api()}/series", params=base)).json()
    rows = full["rows"]
    assert rows and rows[-1]["until"] <= TODAY.isoformat()
    pages, token = [], None
    while True:
        r = (await client.get(f"{api()}/series", params={**base, "page_size": 7,
                                                         **({"page_token": token} if token else {})})).json()
        pages += r["rows"]
        token = r["next_page_token"]
        if not token:
            break
    assert [x["from"] for x in pages] == [x["from"] for x in rows]
    if m["breakdowns"]:
        dim, values = next(iter(m["breakdowns"].items()))
        parts = [(await client.get(f"{api()}/series", params={**base, f"filter[{dim}]": v})).json()["rows"] for v in values]
        day = rows[-1]["from"]
        total = sum(next((x["value"] or 0) for x in part if x["from"] == day) for part in parts if part)
        if m["unit"] in ("currency", "count") and not any(x["suppressed"] for part in parts for x in part):
            assert abs(total - rows[-1]["value"]) < max(1.0, 1e-6 * rows[-1]["value"])  # additivity (C07)


async def test_claims_develop_and_same_age_reads(make):
    client = make()
    cat = (await client.get(f"{api('insurer')}/catalog")).json()
    p = next(x for x in cat["products"] if any(m["key"] == "claims_per_1000" and m["grain"] == "weekly"
                                                for m in x["metrics"]))
    base = {"product_id": p["product_id"], "metric": "claims_per_1000", "start": "2026-08-31", "until": "2026-10-05"}
    latest = (await client.get(f"{api('insurer')}/series", params=base)).json()["rows"]
    early = (await client.get(f"{api('insurer')}/series", params={**base, "known_through": "2026-09-27"})).json()["rows"]
    both = {r["from"]: r for r in latest}
    young = [r for r in early if r["from"] >= "2026-09-07"]
    assert young and all(r["value"] < both[r["from"]]["value"] for r in young)  # still coming in then
    assert all(r["vintage"] == "known_through" for r in early)
    same = (await client.get(f"{api('insurer')}/series", params={**base, "same_age_days": 30})).json()
    assert {r["vintage"] for r in same["rows"]} <= {"same_age", "missing"}


async def test_planted_scenarios(make):
    plain = make()
    cat = (await plain.get(f"{api()}/catalog")).json()
    p, m = next((p, m) for p in cat["products"] for m in p["metrics"] if m["key"] == "lc_openings")
    params = {"product_id": p["product_id"], "metric": "lc_openings", "start": "2026-08-17", "until": "2026-10-05"}
    if "importer" in m["breakdowns"].get("segment", []):
        params["filter[segment]"] = "importer"
    before = (await plain.get(f"{api()}/series", params=params)).json()["rows"]
    hit = make(conditions={"bank": [{"id": "currency_slide_importers", "start": "2026-09-14", "size": 20},
                                    {"id": "floods", "start": "2026-08-17"}, {"id": "few_customers"},
                                    {"id": "dominant_obligor", "start": "2026-09-14"}]})
    after = (await hit.get(f"{api()}/series", params=params)).json()["rows"]
    for a, b in zip(before, after, strict=True):
        ratio = b["value"] / a["value"] if a["value"] else 1.0
        assert abs(ratio - (0.8 if a["from"] >= "2026-09-14" else 1.0)) < 0.06, (a["from"], ratio)
    br = (await hit.get(f"{api()}/breaks")).json()["breaks"]
    assert br and br[0]["kind"] == "relief" and br[0]["type"] == "episode"
    cat = (await hit.get(f"{api()}/catalog")).json()
    smallest = min(cat["products"], key=lambda x: x["book_size"]["value"])
    sm = smallest["metrics"][0]
    start, until = window(sm["grain"], TODAY)
    rows = (await hit.get(f"{api()}/series", params={"product_id": smallest["product_id"], "metric": sm["key"],
                                                     "start": start.isoformat(), "until": until.isoformat()})).json()["rows"]
    assert rows and all(r["suppressed"] and r["value"] is None and r["suppression_reason"] == "small_count" for r in rows)
    fu = next(p for p in cat["products"] if p["category"] == "business_loan")
    r = (await hit.get(f"{api()}/change-concentration", params={
        "product_id": fu["product_id"], "metric": "facility_utilization", "a_start": "2026-08-31",
        "a_until": "2026-09-14", "b_start": "2026-09-21", "b_until": "2026-10-05"})).json()
    assert errors("ChangeConcentration", r) == [] and r["top_share_band"] == "from_0.8"
    bad = await hit.get(f"{api()}/change-concentration", params={
        "product_id": fu["product_id"], "metric": "facility_utilization", "a_start": "2026-08-31",
        "a_until": "2026-09-21", "b_start": "2026-09-14", "b_until": "2026-10-05"})
    assert bad.status_code == 400 and bad.json()["code"] == "windows_invalid"


async def test_the_scenario_setting(make, clock):
    about = (await make(scenario="").get("/")).json()["samples"]  # the default: the demo's own effect
    assert [x["planted"][0]["id"] for x in about] == ["remittances_fall", "floods"]
    assert about[0]["planted"][0]["start"] == (TODAY - timedelta(days=21)).isoformat()
    assert all(x["planted"] == [] for x in (await make(scenario="none").get("/")).json()["samples"])
    both = scenario_conditions("dominant_obligor, late_revision")
    assert both == {"bank": [{"id": "dominant_obligor"}, {"id": "late_revision"}],
                    "insurer": [{"id": "late_revision"}]}  # each kind takes its own
    with pytest.raises(ValueError, match="old_major_version isn't a scenario"):
        create_sample_api(clock, profile="", scenario="old_major_version")


async def test_the_profile_setting(make, clock, tmp_path):
    doc = json.loads((OPENAPI.parents[1] / "seeds" / "serendib_bank.json").read_text())
    doc["institution"]["name"] = doc["institution"]["legal_name"] = "Harbour Bank"
    doc["sections"]["products"] = [x for x in doc["sections"]["products"] if x["id"] in ("pawning", "migrant-savings")]
    f = tmp_path / "harbour.json"
    f.write_text(json.dumps(doc))
    client = make(profile=str(f))
    cat = (await client.get(f"{api()}/catalog")).json()
    assert sorted(p["product_id"] for p in cat["products"]) == ["migrant-savings", "pawning"]
    about = (await client.get("/")).json()["samples"]
    assert about[0]["shaped_by"] == {"name": "Harbour Bank", "source": "file"}
    assert about[1]["shaped_by"]["source"] == "bundled"  # the profile is a bank's: the insurer stays the demo's
    for content, why in [("{", "can't be read"), ('{"institution": {}}', "isn't a profile"),
                         ('{"institution": {"institution_type": "agency"}, "sections": {}}', "bank or insurer")]:
        f.write_text(content)
        with pytest.raises(ValueError, match=why):
            load_profile(str(f))
    with pytest.raises(ValueError, match="can't be read"):
        create_sample_api(clock, profile=str(tmp_path / "missing.json"), scenario="none")


async def test_always_current(make, clock):
    client = make()
    cat = (await client.get(f"{api()}/catalog")).json()
    assert cat["generated_at"].startswith(TODAY.isoformat())
    p, m = await _first(client, "bank", grain="daily")
    q = {"product_id": p["product_id"], "metric": m["key"], "start": "2026-09-01", "until": "2026-12-01"}
    last = (await client.get(f"{api()}/series", params=q)).json()["rows"][-1]["until"]
    clock.advance(days=3)  # the same running service, three days on
    assert (await client.get(f"{api()}/catalog")).json()["generated_at"].startswith("2026-10-10")
    later = (await client.get(f"{api()}/series", params=q)).json()["rows"][-1]["until"]
    assert later > last and later <= "2026-10-10"
    assert (await client.get("/")).json()["samples"][0]["as_of"] == "2026-10-09"


async def test_the_key_setting(make, env):
    env.setenv("SAMPLE_API_KEY", "sample-key-123")
    client = make()
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "sample-key-1234"},
                    {"X-API-Key": "sample-key-123"}):
        r = await client.get(f"{api()}/catalog", headers=headers)
        assert r.status_code == 401 and r.json()["code"] == "unauthorized", headers
        assert errors("Problem", r.json()) == [] and r.headers["WWW-Authenticate"].startswith("Bearer")
    for value in ("Bearer sample-key-123", "sample-key-123"):
        assert (await client.get(f"{api()}/catalog", headers={"Authorization": value})).status_code == 200
    assert (await client.get("/bank/openapi.json")).status_code == 200  # the document stays open
    idx = (await client.get("/")).json()
    assert idx["key_required"] is True and "sample-key-123" not in str(idx)
    env.setenv("SAMPLE_API_KEY_HEADER", "X-API-Key")
    assert (await client.get(f"{api()}/catalog", headers={"X-API-Key": "sample-key-123"})).status_code == 200
    assert (await client.get(f"{api()}/catalog", headers={"X-API-Key": "Bearer sample-key-123"})).status_code == 401


# ---------------------------------------------------------------- the main server connected to it by address


@pytest.fixture
def sample_dns(monkeypatch):
    monkeypatch.setattr(address, "resolve", DNS({"sample.bank.example": [[PUBLIC]]}))


def wire(app, client):
    """The main server reaches the sample API in-process instead of over the network (the address checks still run)."""
    app.state.data_connection.transport = lambda: client._transport


async def test_the_main_server_checks_it_ready_by_address(client, app, make, sample_dns, env):
    await seed(client, "bank-a")  # the installation is the demo bank the sample is shaped by
    wire(app, make())
    v = (await client.put(C, json={"source": "url", "base_url": f"{ADDRESS}/bank/metrics/v1"}, headers=ME)).json()
    assert v["source"] == "url" and v["base_url"] == f"{ADDRESS}/bank/metrics/v1"
    rep = (await client.post(f"{C}:check", headers=ME)).json()
    assert rep["status"] == "ready", (rep["headline"], [c for c in rep["checks"] if c["status"] == "fail"],
                                      rep["formats"][:3], rep["missing_for_profile"])
    assert rep["target"] == f"{ADDRESS}/bank/metrics/v1" and rep["accepted"] is True
    steps = {s["step"]: s["status"] for s in rep["steps"]}
    assert steps["reach"] == "pass" and steps["reference_api"] == "pass" and steps["formats"] == "pass"
    ran = {c["id"]: c["status"] for c in rep["checks"]}
    assert all(ran[c] == "pass" for c in ("C01", "C02", "C03", "C04", "C05", "C06", "C07", "C09", "C11", "C12",
                                          "C13", "C14", "C16", "C17", "C18", "C19", "C20")), ran
    cov = rep["coverage"]["products"]
    assert cov and all(p["status"] == "full" for p in cov) and not rep["missing_for_profile"]
    assert (await client.post(f"{C}:approve", headers=ME)).json()["approved"]["by"] == "admin@x"


async def test_with_a_key_wrong_is_refused_and_right_is_ready(client, app, make, sample_dns, env):
    env.setenv("SAMPLE_API_KEY", "sample-key-123")
    env.setenv("DATA_SECRET_KEY", "k" * 40)
    wire(app, make(scenario="none"))
    body = {"source": "url", "base_url": f"{ADDRESS}/insurer/metrics/v1", "auth_header": "Authorization"}
    await client.put(C, json={**body, "auth_value": "Bearer nope"}, headers=ME)
    rep = (await client.post(f"{C}:check", headers=ME)).json()
    assert rep["status"] == "not_ready" and rep["steps"][0]["title"] == "The key was refused: HTTP 401"
    v = (await client.put(C, json={**body, "auth_value": "Bearer sample-key-123"}, headers=ME)).json()
    assert v["auth_set"] is True and "sample-key-123" not in str(v)
    rep = (await client.post(f"{C}:check", headers=ME)).json()
    assert rep["status"] == "ready", [c for c in rep["checks"] if c["status"] == "fail"]
    assert "sample-key-123" not in json.dumps(rep)


async def test_validation_reads_the_live_api(client, app, make, sample_dns, sql, env):
    """An investigation's task judged by the tick against the sample API by address, as for an imported file."""
    from psycopg.types.json import Jsonb

    from tests.test_validation import LC, SLIDE, task
    await seed(client, "bank-a")
    wire(app, make(conditions={"bank": SLIDE}))
    t = task(**LC, expect="fall", tid="vt-run1-1")
    await sql("""INSERT INTO cases.investigations (run_id, institution_id, world, status, trigger, finding_ids, validation,
                   request, created_at) VALUES ('run1', 'bank-a', 'live', 'completed', 'tick', '{fd-test-1}', true, '{}', now())""")
    await sql("""INSERT INTO cases.events (event_id, run_id, institution_id, world, title, themes, country, anchor,
                   anchor_basis, finding_ids, created_at, open_until)
                 VALUES ('ev-test-1', 'run1', 'bank-a', 'live', 'Rupee slides', '[]', 'Sri Lanka', now(), 'finding',
                   '{fd-test-1}', now(), now())""")
    await sql("""INSERT INTO cases.hypotheses (hypothesis_id, event_id, run_id, product_id, product_type, angle,
                   mechanism_id, chain_label, statement, expected)
                 VALUES ('hy-test-1', 'ev-test-1', 'run1', 'trade-finance', 'import_lc', 'volume', 'm1', 'chain',
                   'Importers open fewer LCs', '{}')""")
    await sql("""INSERT INTO cases.validation_tasks (task_id, hypothesis_id, event_id, run_id, task, created_at)
                 VALUES ('vt-run1-1', 'hy-test-1', 'ev-test-1', 'run1', %s, now())""",
              (Jsonb(t.model_dump(mode="json", by_alias=True)),))
    await client.put(C, json={"source": "url", "base_url": f"{ADDRESS}/bank/metrics/v1"}, headers=ME)
    assert (await client.post(f"{C}:check", headers=ME)).json()["status"] == "ready"
    await client.post(f"{C}:approve", headers=ME)
    env.setenv("METRICS_VALIDATION", "on")
    assert (await client.put("/api/v1/validation", json={"enabled": True}, headers=ME)).json()["validation_enabled"]
    step = next(s for s in (await client.post("/internal/tick")).json()["ran"] if s["step"] == "validate")
    assert step["evaluated"] == 1 and step["verdicts"] == {"confirms": 1}, step
    items = (await client.get("/api/v1/validation/verdicts", params={"event_id": "ev-test-1"})).json()["items"]
    assert items[0]["verdict"] == "confirms" and items[0]["latest"]["observation"]["change"]["pct"] < -15
    cov = (await client.get("/api/v1/internal/coverage", params={"institution_id": "bank-a"})).json()
    assert "institution-data" in json.dumps(cov) and f"{ADDRESS}/bank/metrics/v1" in json.dumps(cov)
