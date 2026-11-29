"""The live sample API: the sample bank and insurer as their own small HTTP service, the Metrics Spec reference API
at /{bank,insurer}/metrics/v1 (exactly as the spec's OpenAPI describes it, errors included) and their OpenAPI document
at /{bank,insurer}/openapi.json. It is not part of the main server: run it with `uv run amiri sample-api --port 8240`
(the same image, another command), then connect Data connections to http(s)://<host>/bank/metrics/v1.

The data is generated up to today (yesterday is the last closed day) each time it is asked for, so it is always
current. What shapes it (settings, read at start):
- SAMPLE_API_PROFILE: a profile JSON file ({institution, sections}) for its kind; empty: the bundled demo profiles;
- SAMPLE_API_SCENARIO: empty for the demo's planted effect, none for clean data, or scenario ids (conditions.py);
- SAMPLE_API_KEY (read per request): when set, /metrics/v1 answers only requests that send it in
  SAMPLE_API_KEY_HEADER (default Authorization, where "Bearer <key>" is accepted too). The OpenAPI document stays open.
"""

import hmac
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from app import settings, spec
from app.clock import Clock
from app.connect.refapi import (
    MAX_DAILY_DAYS,
    PAGE_MAX,
    RELATIVE,
    SERIES_PARAMS,
    SPEC_VERSION,
    Fail,
    answer,
    check_filter,
    check_version,
    check_window,
    page_token,
    parse_date,
    parse_filter,
    parse_int,
    problem,
    read_page_token,
    vintage_params,
)
from app.mockinst import conditions as cond
from app.mockinst import data
from app.mockinst.export import KINDS, SCENARIO, bundled
from app.mockinst.model import FX_TO_BASE, Institution, Metric, Product, build


def load_profile(path: str) -> tuple[str, dict]:
    """(kind, profile) from a profile file; ValueError with a sentence when it can't shape a sample."""
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"SAMPLE_API_PROFILE {path} can't be read: {e}") from e
    inst = doc.get("institution") if isinstance(doc, dict) else None
    if not isinstance(inst, dict) or not isinstance(doc.get("sections"), dict):
        raise ValueError(f"SAMPLE_API_PROFILE {path} isn't a profile: it needs institution and sections.")
    kind = inst.get("institution_type")
    if kind not in KINDS:
        raise ValueError(f"SAMPLE_API_PROFILE {path}: institution_type must be bank or insurer, not {kind}.")
    if not inst.get("time_zone"):
        raise ValueError(f"SAMPLE_API_PROFILE {path}: the institution needs a time_zone.")
    return kind, {"institution": inst, "sections": doc["sections"]}


def scenario_conditions(scenario: str) -> dict[str, list[dict]]:
    """Each kind's conditions for SAMPLE_API_SCENARIO; ValueError for an id neither kind has."""
    s = scenario.strip()
    if not s:
        return {k: [{"id": i} for i in SCENARIO[k]] for k in KINDS}
    if s == "none":
        return {k: [] for k in KINDS}
    ids = [x.strip() for x in s.split(",") if x.strip()]
    bad = [i for i in ids if i not in cond.BY_ID]
    if bad:
        raise ValueError(f"SAMPLE_API_SCENARIO: {', '.join(bad)} isn't a scenario; choose from "
                         f"{', '.join(sorted(cond.BY_ID))}, or none.")
    return {k: [{"id": i} for i in ids if k in cond.BY_ID[i].kinds] for k in KINDS}


class Samples:
    """The two samples, each built once a day (the day where the institution is)."""

    def __init__(self, clock: Clock, profile_path: str, scenario: str):
        self.clock = clock
        self.profiles: dict[str, tuple[dict, str]] = {k: (bundled(k), "bundled") for k in KINDS}
        if profile_path:
            kind, p = load_profile(profile_path)
            self.profiles[kind] = (p, "file")
        self.conditions = scenario_conditions(scenario)
        self._built: dict[str, tuple[date, Institution, dict]] = {}

    def today(self, kind: str) -> date:
        tz = self.profiles[kind][0]["institution"]["time_zone"]
        return self.clock.now().astimezone(ZoneInfo(tz)).date()

    def get(self, kind: str) -> tuple[Institution, dict, date]:
        today = self.today(kind)
        hit = self._built.get(kind)
        if hit is None or hit[0] != today:
            inst = build(self.profiles[kind][0], kind, today)
            hit = (today, inst, cond.active(kind, self.conditions[kind], today))  # type: ignore[arg-type]
            self._built[kind] = hit
        return hit[1], hit[2], today

    def about(self, kind: str) -> dict:
        p, source = self.profiles[kind]
        today = self.today(kind)
        active = cond.active(kind, self.conditions[kind], today)  # type: ignore[arg-type]
        return {"kind": kind, "shaped_by": {"name": p["institution"].get("name"), "source": source},
                "as_of": (today - timedelta(days=1)).isoformat(),
                "planted": [{"id": i, "label": cond.BY_ID[i].label, "start": a.start.isoformat(), "size": a.size}
                            for i, a in active.items()],
                "base_path": f"/{kind}/metrics/v1", "openapi_path": f"/{kind}/openapi.json"}


# ---------------------------------------------------------------- shared request handling


def _key_ok(request: Request) -> bool:
    key = settings.raw("SAMPLE_API_KEY")
    if not key:
        return True
    header = settings.raw("SAMPLE_API_KEY_HEADER") or "Authorization"
    got = request.headers.get(header) or ""
    want = [key] + ([f"Bearer {key}"] if header.lower() == "authorization" else [])
    return any(hmac.compare_digest(got.encode(), w.encode()) for w in want)


def _unauthorized() -> JSONResponse:
    header = settings.raw("SAMPLE_API_KEY_HEADER") or "Authorization"
    r = problem(Fail("unauthorized", f"Send the API key in the {header} header."))
    if header.lower() == "authorization":
        r.headers["WWW-Authenticate"] = 'Bearer realm="sample"'
    return r


def _not_found(kind: str) -> JSONResponse:
    return JSONResponse({"detail": f"No sample {kind}; there is a bank and an insurer ({', '.join(KINDS)})."},
                        status_code=404)


def _contributor(inst: Institution, prod: Product) -> str:
    if inst.kind == "insurer":
        return "policyholder"
    if prod.category.endswith("_loan") or prod.category in ("vehicle_finance", "cards", "trade_finance"):
        return "obligor"
    return "customer"


def _product_metric(inst: Institution, q) -> tuple[Product, Metric]:
    pid, key = q.get("product_id"), q.get("metric")
    if not pid:
        raise Fail("invalid_parameter", "product_id is required.", "product_id")
    if not key:
        raise Fail("invalid_parameter", "metric is required.", "metric")
    prod = inst.product(pid)
    if prod is None:
        raise Fail("unknown_product", f"No product {pid} in the catalog.", "product_id")
    m = prod.metrics.get(key)
    if m is None:
        raise Fail("unknown_metric", f"{pid} doesn't offer {key}.", "metric")
    return prod, m


def _catalog(inst: Institution, active: dict, today: date) -> dict:
    products = []
    for p in inst.products:
        metrics = [{
            "key": m.key, "grain": m.spec["grain"], "day_basis": m.spec.get("day_basis"), "unit": m.spec["unit"],
            "currency_rule": m.spec["currency_rule"], "capability_level": "L4",
            "history_from": m.history_from.isoformat(), "max_lag_days": data.lag_days(m, active),
            "breakdowns": m.breakdowns, "filter_sets": None, "extras": [], "notes": None} for m in p.metrics.values()]
        products.append({
            "product_id": p.id, "name": p.name, "category": p.category, "product_type": p.product_type,
            "scope": "product", "shariah_compliant": p.islamic,
            "launched_on": p.launched_on.isoformat() if p.launched_on else None,
            "book_size": {"value": p.book, "unit": "currency", "currency": p.currency,
                          "as_of": (today - timedelta(days=today.day)).isoformat()},
            "metrics": metrics})
    cal_id = f"{inst.country.lower()}-banks"
    first = min((m.history_from for p in inst.products for m in p.metrics.values()), default=today)
    return {
        "spec_version": SPEC_VERSION,
        "generated_at": datetime.combine(today, datetime.min.time()).isoformat() + "Z",
        "profile": {
            "institution_type": inst.kind, "legal_entity_name": inst.legal_name, "lei": inst.lei,
            "country": inst.country, "spec_version": SPEC_VERSION, "time_zone": inst.time_zone,
            "business_calendars": [{"id": cal_id, "primary": True, "weekend_days": data.weekend_days(inst),
                                    "regions": [], "source": "served", "url": None}],
            "base_currency": inst.currency, "base_currency_history": [], "pivot_currency": "USD",
            "fx_reference_sources": [{"use": "default", "name": "central bank daily reference rate",
                                      "rate_type": "mid", "fixing_time": None}],
            "inflation_regime": "normal", "region_basis": "home_branch" if inst.kind == "bank" else None,
            "region_levels": {"l1": "iso_3166_2", "l2": "mapped"}, "sector_classification": "ISIC Rev.4",
            "accounting_framework": {"framework": "IFRS 9", "dpd_materiality": None,
                                     "dpd_reset_on_restructure": False, "dpd_note": None},
            "suppression": {"min_contributors": 10, "dominance_one": 0.5, "dominance_two": 0.85, "local_rule": None},
            "renewal_grace_days": 30 if inst.kind == "insurer" else None,
            "free_look_days": 15 if inst.kind == "insurer" else None,
            "capability_level": "L4", "vintages_kept": True,
            "vintage_history_from": date(first.year + 1, first.month, 1).isoformat(),
            "segment_snapshot": "weekly_snapshot", "shariah_compliant": inst.islamic},
        "products": products,
        "dimension_values": {"region_l1": [{"value": c, "label": label, "parent": None, "official_code": c,
                                            "calendar_id": cal_id} for c, label in inst.region_labels.items()]},
        "aliases": [], "deprecations": [],
        "declarations": {"cost_index_baskets": [], "gold_reference": None, "mcc_to_isic": None,
                         "micro_insurance_ceiling": None, "remittance_currency_source": [],
                         "offered_rate_reference_tenors": []}}


def _series(inst: Institution, active: dict, today: date, q) -> dict:
    for k in q:
        if k in RELATIVE:
            raise Fail("relative_window", f"{k} is a relative window; this API takes start and until only.", k)
        if k not in SERIES_PARAMS and not k.startswith("filter["):
            raise Fail("invalid_parameter", f"Unknown parameter {k}.", k)
    prod, m = _product_metric(inst, q)
    start, until = parse_date(q, "start"), parse_date(q, "until")
    check_window(m.key, m.spec["grain"], start, until)
    filt = parse_filter(q)
    check_filter(m.key, m.breakdowns, filt)
    kt, kt_given, same_age = vintage_params(q, today)
    size = parse_int(q, "page_size", 1, PAGE_MAX) or PAGE_MAX
    offset = 0
    if q.get("page_token"):
        offset, kt = read_page_token(q["page_token"], today.toordinal())
    rows, unpublished = data.series(inst, prod, m, filt, start, min(until, kt + timedelta(days=1)), kt, same_age,
                                    kt_given, active)
    basis = q.get("currency_basis", "original")
    rate = FX_TO_BASE.get(inst.currency, 1.0) if basis == "base" and m.spec["currency_rule"] == "original" else 1.0
    page = rows[offset:offset + size]
    nxt = page_token(offset + size, kt, today.toordinal()) if offset + size < len(rows) else None

    def num(x: float | None) -> Any:
        return None if x is None else round(x * rate, 4)

    return {
        "product_id": prod.id, "metric": m.key, "kind": m.spec["kind"], "unit": m.spec["unit"],
        "currency": (inst.currency if rate != 1.0 else m.currency), "currency_rule": m.spec["currency_rule"],
        "currency_basis": basis, "grain": m.spec["grain"], "day_basis": m.spec.get("day_basis"),
        "time_zone": inst.time_zone, "filter": filt, "known_through": kt.isoformat() if kt_given else None,
        "same_age_days": same_age, "segment_as_of": q.get("segment_as_of"), "vintages_kept": True,
        "rows": [{"from": r.start.isoformat(), "until": r.until.isoformat(), "value": num(r.value),
                  "numerator": r.numerator, "denominator": r.denominator, "exposure": r.exposure,
                  "volume": r.volume, "suppressed": r.suppressed, "suppression_reason": r.suppression_reason,
                  "published_at": r.published_at.isoformat() if r.published_at else None,
                  "backfilled": r.backfilled, "data_as_of": r.data_as_of.isoformat(), "vintage": r.vintage,
                  "revised": r.revised, "revision_held": False, "extras": {}} for r in page],
        "unpublished": [d.isoformat() for d in unpublished], "next_page_token": nxt}


def _change_concentration(inst: Institution, active: dict, today: date, q) -> dict:
    prod, m = _product_metric(inst, q)
    if m.spec["kind"] in ("level", "stock"):
        raise Fail("unsupported_capability", f"Change concentration isn't defined for a {m.spec['kind']} metric.",
                   "metric")
    a0, a1, b0, b1 = (parse_date(q, n) for n in ("a_start", "a_until", "b_start", "b_until"))
    check_window(m.key, m.spec["grain"], a0, a1, ("a_start", "a_until"))
    check_window(m.key, m.spec["grain"], b0, b1, ("b_start", "b_until"))
    pa, pb = data.periods(inst, m, a0, a1), data.periods(inst, m, b0, b1)
    if a1 > b0 or len(pa) != len(pb) or not pa:
        raise Fail("windows_invalid", "Windows a and b must be disjoint, b after a, with the same number of "
                   "grid periods.", "b_start")
    filt = parse_filter(q)
    check_filter(m.key, m.breakdowns, filt)
    kt, kt_given, same_age = vintage_params(q, today)
    if b1 > kt + timedelta(days=1):
        raise Fail("invalid_parameter", "Window b must have closed by known_through.", "b_until")
    ra, _ = data.series(inst, prod, m, filt, a0, a1, kt, same_age, kt_given, active)
    rb, _ = data.series(inst, prod, m, filt, b0, b1, kt, same_age, kt_given, active)
    few = any(r.suppressed for r in ra + rb) or not ra or not rb
    total = sum(r.value or 0 for r in rb) - sum(r.value or 0 for r in ra)
    c = active.get("dominant_obligor")
    band, reason = None, None
    if few:
        reason = "too_few_contributors"
    elif abs(total) < 1e-9:
        reason = "no_change"
    elif c and m.key == "facility_utilization" and prod.category == "business_loan" and b1 > c.start:
        band = "from_0.8"
    else:
        band = "below_0.5"
    return {"product_id": prod.id, "metric": m.key, "filter": filt, "time_zone": inst.time_zone,
            "windows": {"a": {"from": a0.isoformat(), "until": a1.isoformat()},
                        "b": {"from": b0.isoformat(), "until": b1.isoformat()}},
            "known_through": kt.isoformat() if kt_given else None, "same_age_days": same_age,
            "segment_as_of": q.get("segment_as_of"), "contributor_basis": _contributor(inst, prod),
            "top_share_band": band, "suppressed": few, "reason": reason}


def _breaks(inst: Institution, active: dict, today: date, q) -> dict:
    start, until = parse_date(q, "start", required=False), parse_date(q, "until", required=False)
    out = []
    for b in data.breaks(inst, active):
        if q.get("product_id") and b["product_ids"] and q["product_id"] not in b["product_ids"]:
            continue
        if q.get("metric") and b["metrics"] and q["metric"] not in b["metrics"]:
            continue
        end = date.fromisoformat(b["until"]) if b["until"] else None
        if start and end and end <= start:
            continue
        if until and date.fromisoformat(b["date"]) >= until:
            continue
        out.append(b)
    return {"time_zone": inst.time_zone, "breaks": out}


def _calendar(inst: Institution, active: dict, today: date, q) -> dict:
    cal_id = f"{inst.country.lower()}-banks"
    if q.get("calendar_id") not in (None, "", cal_id):
        raise Fail("invalid_parameter", f"No calendar {q['calendar_id']}; this institution serves {cal_id}.",
                   "calendar_id")
    start, until = parse_date(q, "start"), parse_date(q, "until")
    if until <= start:
        raise Fail("invalid_parameter", "until must be after start.", "until")
    if (until - start).days > MAX_DAILY_DAYS:
        raise Fail("range_too_large", f"At most {MAX_DAILY_DAYS} days per call.", "until")
    return {"calendar_id": cal_id, "primary": True, "regions": [], "time_zone": inst.time_zone,
            "weekend_days": data.weekend_days(inst),
            "days": [{"date": d.date.isoformat(), "business": d.business, "partial": False,
                      "holidays": [{"name": n, "moving": False, "kind": "public"} for n in d.holidays],
                      "flags": list(d.flags), "month_bday": d.month_bday,
                      "month_bday_from_end": d.month_bday_from_end} for d in data.days(inst, start, until)]}


OPERATIONS = {"catalog": lambda inst, active, today, q: _catalog(inst, active, today), "series": _series,
              "change-concentration": _change_concentration, "breaks": _breaks, "calendar": _calendar}


# ---------------------------------------------------------------- the app


def create_sample_api(clock: Clock | None = None, profile: str | None = None, scenario: str | None = None) -> FastAPI:
    """The live sample API. `profile` and `scenario` default to SAMPLE_API_PROFILE and SAMPLE_API_SCENARIO."""
    samples = Samples(clock or Clock(), settings.raw("SAMPLE_API_PROFILE") if profile is None else profile,
                      settings.raw("SAMPLE_API_SCENARIO") if scenario is None else scenario)
    app = FastAPI(title="AMIRI Agent: live sample API", version=SPEC_VERSION, docs_url=None, redoc_url=None,
                  openapi_url=None,
                  description="The sample bank and insurer as Metrics Spec reference APIs, generated up to today.")
    app.state.samples = samples
    Version = Annotated[str | None, Header(alias="Metrics-Spec-Version")]

    @app.get("/")
    async def index():
        return {"service": "AMIRI Agent live sample API", "spec_version": SPEC_VERSION,
                "key_required": bool(settings.raw("SAMPLE_API_KEY")),
                "key_header": settings.raw("SAMPLE_API_KEY_HEADER") if settings.raw("SAMPLE_API_KEY") else None,
                "samples": [samples.about(k) for k in KINDS]}

    @app.get("/{kind}/openapi.json")
    async def openapi(request: Request, kind: str):
        if kind not in KINDS:
            return _not_found(kind)
        doc = dict(spec.reference_openapi())
        doc["servers"] = [{"url": f"{str(request.base_url).rstrip('/')}/{kind}",
                           "description": f"AMIRI Agent's live sample {kind}."}]
        return doc

    @app.get("/{kind}/metrics/v1/{operation}")
    async def operation(request: Request, kind: str, operation: str, expected: Version = None):
        if kind not in KINDS:
            return _not_found(kind)
        if not _key_ok(request):
            return _unauthorized()
        make = OPERATIONS.get(operation)
        if make is None:
            return JSONResponse({"detail": f"No operation {operation}; the reference API has "
                                 f"{', '.join(OPERATIONS)}."}, status_code=404)
        inst, active, today = samples.get(kind)
        try:
            check_version(expected)
            body = make(inst, active, today, request.query_params)
        except Fail as f:
            return problem(f)
        return answer(body)

    return app
