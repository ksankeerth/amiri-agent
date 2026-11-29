// Words and small decisions for the Data connection page: the four sources, the sample's conditions, the five-step
// strip, the API address, and the check's result in a person's words. Plain logic, tested by dataWords.test.ts.
import type { Problem } from "../../api/client";
import type { CheckState, CheckStatus, ConformanceCheck, CoverageProduct } from "../../api/connect";

export type Kind = "bank" | "insurer";
export type SourceId = "bank" | "insurer" | "file" | "api";

/** The cards of step 1: two samples, a file, and the institution's own API at an address. */
export const SOURCES: { id: SourceId; title: string; line: string }[] = [
  { id: "bank", title: "The sample bank", line: "Shaped by your profile: made-up figures for your products" },
  { id: "insurer", title: "The sample insurer", line: "A bundled insurer: made-up figures for an insurer" },
  { id: "file", title: "Import a JSON file", line: "Your institution's own figures, as a file in the Metrics Spec format" },
  { id: "api", title: "Your bank's API", line: "Your institution's own Metrics Spec API, read live at its address" },
];
/** The card's title: "Your bank's API" says "insurer's" for an insurer. */
export const sourceTitle = (s: (typeof SOURCES)[number], kind: Kind) => (s.id === "api" && kind === "insurer" ? "Your insurer's API" : s.title);

/** What the server can serve as a sample: the installation's own kind only. Why the other card is off. */
export function sampleOff(id: SourceId, kind: Kind): string | null {
  if (id === "file" || id === "api" || id === kind) return null;
  return id === "insurer" ? "Only for an insurer: this institution is a bank." : "Only for a bank: this institution is an insurer.";
}

// ---------------------------------------------------------------- conditions
export interface Condition { id: string; label: string; kinds: Kind[]; note: string; startDaysAgo: number }

/** The data conditions a sample can show (the server's presets, app/mockinst/conditions.py; same ids and order). */
export const CONDITIONS: Condition[] = [
  { id: "currency_slide_importers", label: "A currency slide hits importers", kinds: ["bank"], startDaysAgo: 21,
    note: "Importers open fewer letters of credit and their facility use rises." },
  { id: "remittances_fall", label: "Remittances fall", kinds: ["bank"], startDaysAgo: 21,
    note: "Inward remittances fall from the start." },
  { id: "floods", label: "Floods, then relief", kinds: ["bank", "insurer"], startDaysAgo: 28,
    note: "Flood claims jump; for a bank, a repayment moratorium follows." },
  { id: "late_revision", label: "A late revision", kinds: ["bank", "insurer"], startDaysAgo: 10,
    note: "Two months were first published too high, then revised down." },
  { id: "dominant_obligor", label: "One customer drives a move", kinds: ["bank"], startDaysAgo: 21,
    note: "Facility use rises, almost all of it from one customer." },
  { id: "few_customers", label: "Too few customers in a product", kinds: ["bank", "insurer"], startDaysAgo: 21,
    note: "The smallest product is so small its numbers are hidden." },
  { id: "reporting_lag", label: "Late publication", kinds: ["bank", "insurer"], startDaysAgo: 21,
    note: "Every metric is published later than usual." },
];
export const conditionsFor = (kind: Kind) => CONDITIONS.filter(c => c.kinds.includes(kind));
/** What the sample plants when nothing is chosen (the demo's own). */
export const defaultOn = (kind: Kind): string[] => (kind === "bank" ? ["remittances_fall"] : ["floods"]);
/** ?scenario= for the example file: the ids in order, or "none". Ids the kind doesn't have are dropped. */
export function scenarioParam(kind: Kind, on: string[]): string {
  const ids = conditionsFor(kind).filter(c => on.includes(c.id)).map(c => c.id);
  return ids.length ? ids.join(",") : "none";
}
export const startWords = (days: number) => `Starts ${days} days ago`;
/** The first two stay in view; the rest sit under "N more conditions". */
export const CONDITIONS_SHOWN = 2;
export function moreConditions(kind: Kind, on: string[]): { count: number; on: number } {
  const rest = conditionsFor(kind).slice(CONDITIONS_SHOWN);
  return { count: rest.length, on: rest.filter(c => on.includes(c.id)).length };
}
export const moreLine = (m: { count: number; on: number }) => `${m.count} more condition${m.count === 1 ? "" : "s"}, ${m.on ? `${m.on} on` : "off"}`;

// ---------------------------------------------------------------- where the data came from
/** The sample's own "about" line starts like this (server: mockinst/export.py); anything else is somebody's file. */
export function sourceOf(imp: { about: string | null } | null | undefined): SourceId | null {
  if (!imp) return null;
  const m = /^Synthetic data from AMIRI Agent's sample (bank|insurer)/.exec(imp.about ?? "");
  return m ? (m[1] as Kind) : "file";
}
/** The conditions a sample was made with, read back from its "about" line ("Planted: Remittances fall (from 2026-11-04, 6); ….").
 *  null when the line doesn't say (a file of your own). */
export function plantedIds(about: string | null | undefined, kind: Kind): string[] | null {
  if (!about || !/^Synthetic data from AMIRI Agent's sample/.test(about)) return null;
  if (/Nothing planted\.$/.test(about)) return [];
  const at = about.indexOf("Planted: ");
  if (at < 0) return null;
  const tail = about.slice(at);
  return conditionsFor(kind).filter(c => tail.includes(`${c.label} (from `)).map(c => c.id);
}
/** The source the connection reads from now: an address is "api", else what the imported file says it is. */
export function sourceOfConnection(c: { source?: "imported" | "url" | null; imported?: { about: string | null } | null }): SourceId | null {
  return c.source === "url" ? "api" : sourceOf(c.imported);
}
export const sourceName = (s: SourceId | null) => (s === "bank" ? "Sample bank" : s === "insurer" ? "Sample insurer" : s === "file" ? "JSON file" : s === "api" ? "Your API" : "Not chosen yet");

// ---------------------------------------------------------------- the API address
/** Why an address can't work, in words, before it is sent (the server decides in the end: this is the same shape rule, early).
 *  null: nothing to say, or it looks right. `localOk`: the server allows http://localhost (local testing). */
export function addressHint(raw: string, localOk: boolean): string | null {
  const v = raw.trim();
  if (!v) return null;
  const example = "e.g. https://data.bank.example/metrics/v1";
  let u: URL;
  try { u = new URL(v); } catch { return `That doesn't look like an address: start with https:// (${example}).`; }
  if (u.protocol !== "https:" && u.protocol !== "http:") return `Use https:// (${example}).`;
  const local = localOk && ["localhost", "127.0.0.1", "[::1]"].includes(u.hostname);
  if (u.protocol === "http:" && !local) return `Use https://: plain http isn't accepted${localOk ? " (http://localhost works here, for local testing)" : ""}.`;
  if (u.username || u.password) return "Leave the user name and password out of the address: the key has its own field.";
  if (u.search || u.hash) return "Leave the ? part and anything after # out of the address.";
  if (!/\/metrics\/v1$/.test(u.pathname.replace(/\/+$/, ""))) return `The address ends with /metrics/v1 (${example}).`;
  return null;
}

export type ApiField = "base_url" | "openapi_url" | "auth_header" | "auth_value";
export interface ApiRefusal { field: ApiField | null; message: string }
/** A refused save: the server's own detail, and which field it names (errors[0].field); null field: it isn't about one field. */
export function apiRefusal(p: Pick<Problem, "detail" | "errors">): ApiRefusal {
  const f = p.errors?.[0]?.field;
  return { field: f === "base_url" || f === "openapi_url" || f === "auth_header" || f === "auth_value" ? f : null, message: p.detail };
}

/** "key stored (Authorization)" or "no key". */
export const keyWords = (c: { auth_set?: boolean; auth_header?: string | null }) => (c.auth_set ? `key stored (${c.auth_header ?? "header"})` : "no key");
/** The host of an address, for the strip ("data.bank.example"); null when it isn't one. */
export function hostOf(url: string | null | undefined): string | null {
  if (!url) return null;
  try { return new URL(url).host || null; } catch { return null; }
}
/** The Metrics Spec version the API serves, against the one AMIRI Agent reads. */
export function versionWords(served: string | null | undefined, spec: string): string {
  if (!served) return "Not read yet: check it";
  const major = spec.split(".")[0];
  return served.split(".")[0] === major ? `Metrics Spec ${served} · compatible with ${major}.x` : `Metrics Spec ${served} · not compatible: AMIRI Agent reads ${major}.x`;
}
/** Where the connection stands, in a line. */
export function stateLine(f: { approved: { by: string; when: string } | null; check: { status: CheckStatus; current: boolean } | null }): string {
  if (f.approved) return `Approved by ${f.approved.by}, ${f.approved.when}`;
  if (!f.check) return "Not checked yet";
  if (!f.check.current) return "Changed since the last check: check it again";
  return `Checked: ${CHECK_WORDS[f.check.status].toLowerCase()}, not approved yet`;
}
/** What saving or importing does to what is connected now: the approval goes whenever the source is replaced. null: nothing is connected. */
export function resetWords(current: "api" | "imported" | null, next: "api" | "imported"): string | null {
  if (!current) return null;
  if (current === "api" && next === "api") return "Saving replaces the address now connected, and withdraws its approval. You check and approve again.";
  if (current === "imported" && next === "api") return "Connecting the API replaces the file now loaded, and withdraws its approval and the checks switch. You check and approve again.";
  if (current === "api") return "Importing replaces the API connection now saved (its address and key are dropped), and withdraws its approval and the checks switch. You check and approve again.";
  return "Replaces the data now loaded. You check and approve again.";
}

// ---------------------------------------------------------------- disconnecting
type Connected = { configured: boolean; source?: "imported" | "url" | null; base_url?: string | null; auth_set?: boolean;
  imported?: { about: string | null; file_name: string | null } | null };
/** What is connected, as the Disconnect line and its question name it: the API's host, the file's name, or the sample. */
export function connectedName(c: Connected): string | null {
  if (!c.configured) return null;
  const s = sourceOfConnection(c);
  if (s === "api") return hostOf(c.base_url) ?? "your API";
  if (s === "bank") return "the sample bank";
  if (s === "insurer") return "the sample insurer";
  return c.imported?.file_name ?? "your JSON file";
}
/** What disconnecting does, said before it is done. */
export function disconnectWords(c: Connected): string {
  const gone = sourceOfConnection(c) === "api"
    ? `Its address${c.auth_set ? " and stored key are" : " is"} deleted`
    : "Its figures are deleted from AMIRI Agent";
  return `Checks stop using its data. ${gone}, the approval is withdrawn and the checks switch goes off. You can connect again at any time; it then needs a new check and approval.`;
}

// ---------------------------------------------------------------- the five-step strip
export interface StepFacts {
  source: SourceId | null; fileName: string | null;
  /** the API's host, for the Source step when the source is an address */
  host?: string | null;
  /** conditions on in the sample just imported (from its about line) are not known; the page's own choice is shown */
  conditionsOn: number | null;
  configured: boolean;
  check: { status: CheckStatus; current: boolean } | null;
  approved: { by: string; when: string } | null;
  validationOn: boolean; validationAllowed: boolean;
}
export interface StripStep { n: number; name: string; note: string; done: boolean; current: boolean }

export const CHECK_WORDS: Record<CheckStatus, string> = { ready: "Ready", ready_with_gaps: "Ready, with gaps", not_ready: "Not ready" };

export function stepStrip(f: StepFacts): StripStep[] {
  const checked = !!f.check && f.check.current;
  const steps = [
    { name: "Source", note: f.source === "file" && f.fileName ? f.fileName : f.source === "api" && f.host ? f.host : sourceName(f.source), done: f.configured },
    { name: "Conditions", note: f.source === "file" ? "Not used for a file" : f.source === "api" ? "Not used for an API" : f.conditionsOn == null ? "Optional" : f.conditionsOn ? `${f.conditionsOn} on` : "None on", done: f.configured },
    { name: "Check", note: !f.configured ? "Not yet" : !f.check ? "Not checked yet" : checked ? CHECK_WORDS[f.check!.status] : "Out of date", done: checked },
    { name: "Approve", note: f.approved ? `Approved by ${f.approved.by}, ${f.approved.when}` : checked && f.check!.status === "not_ready" ? "Can't be approved yet" : "Not approved", done: !!f.approved },
    { name: "Use it", note: f.validationOn ? "Checks on" : f.approved ? "Checks off" : "Checks off until approved", done: f.validationOn },
  ];
  const first = steps.findIndex(s => !s.done);
  const current = first === -1 ? steps.length - 1 : first;
  return steps.map((s, i) => ({ n: i + 1, ...s, current: i === current }));
}

// ---------------------------------------------------------------- the check, in words
/** Metric keys the check reports ("late_30_plus") as a person would say them, when the Spec's name isn't to hand. */
export function metricLabel(key: string, names?: Map<string, string>): string {
  const n = names?.get(key);
  if (n) return n;
  const s = key.replace(/_/g, " ");
  return s[0].toUpperCase() + s.slice(1);
}

export interface Counts { full: number; partial: number; none: number }
export const coverageCounts = (ps: Pick<CoverageProduct, "status">[]): Counts => ({
  full: ps.filter(p => p.status === "full").length, partial: ps.filter(p => p.status === "partial").length, none: ps.filter(p => p.status === "none").length,
});

/** "11 of 12 products can be checked, 2 of them in part" */
export function coverageHeadline(ps: Pick<CoverageProduct, "status">[]): string {
  const c = coverageCounts(ps);
  const some = c.full + c.partial;
  const base = `${some} of ${ps.length} product${ps.length === 1 ? "" : "s"} can be checked`;
  return c.partial ? `${base}, ${c.partial} of them in part` : some === 0 ? "None of the products can be checked yet" : base;
}

/** The product row's right side: "5 of 6 · Prepayments weekly, not daily" or "No catalog product matches". */
export function productDetail(p: CoverageProduct, names?: Map<string, string>): string {
  if (p.status === "none" && !p.catalog_product_id) return "No catalog product matches";
  const have = p.required.length - p.missing.length;
  const bits = [
    ...p.missing.map(k => `missing “${metricLabel(k, names)}”`),
    ...p.reduced.map(r => `${metricLabel(r.key, names)} ${r.grain_served}, not ${r.grain_spec}`),
  ];
  return [`${have} of ${p.required.length}`, ...bits].join(" · ");
}

export type Tone = "good" | "unusual" | "bad" | "neutral";
/** A conformance check's pill: a failed check is a gap unless the whole check is not ready. */
export function checkPill(s: CheckState, overall: CheckStatus): { tone: Tone; label: string } {
  if (s === "pass") return { tone: "good", label: "Pass" };
  if (s === "fail") return overall === "not_ready" ? { tone: "bad", label: "Fail" } : { tone: "unusual", label: "Gap" };
  return s === "not_applicable" ? { tone: "neutral", label: "N/A" } : { tone: "neutral", label: "Not run" };
}
/** "Conformance · 4 pass, 1 gap" */
export function conformanceLine(checks: Pick<ConformanceCheck, "status">[], overall: CheckStatus): string {
  const pass = checks.filter(c => c.status === "pass").length;
  const fail = checks.filter(c => c.status === "fail").length;
  const parts = [`${pass} pass`];
  if (fail) parts.push(`${fail} ${overall === "not_ready" ? "failed" : fail === 1 ? "gap" : "gaps"}`);
  return `Conformance · ${parts.join(", ")}`;
}
export const statusTone = (s: CheckStatus): Tone => (s === "ready" ? "good" : s === "ready_with_gaps" ? "unusual" : "bad");

/** The line under the approval: why checks can't be switched on, or null when they can. */
export function validationWhy(f: { validation_allowed: boolean; approved: boolean }): string | null {
  if (!f.validation_allowed) return "Switched off on this server.";
  if (!f.approved) return "Approve a ready connection first.";
  return null;
}

/** Why Approve is off, or null when it can be pressed. */
export function approveWhy(f: { check: { status: CheckStatus; current: boolean } | null; approved: boolean }): string | null {
  if (f.approved) return "Already approved.";
  if (!f.check) return "Check the data first.";
  if (!f.check.current) return "The data changed after the last check: check it again.";
  if (f.check.status === "not_ready") return "Data that isn't ready can't be approved. Fix what the check found, change the source, and check again.";
  return null;
}
