// The run watcher's plain logic (components/v2/RunWatcher.tsx): what is being watched, how often to ask, when to stop,
// and the words of the toasts. No React and no calls, so `npm test` covers it.
//
// A button that starts work (a monitor's Check now, Radar's Run now, Investigate now, Investigate on a Radar story) hands
// the run to the watcher. The watcher lives in the app shell, so it keeps asking while the person moves between pages, and
// says what came back in a toast with a View button, wherever they are. Each ask also makes the server collect the
// agent's answer at once (server: collect on read), so nobody waits for the 15-minute tick.

export type WatchJob =
  | { kind: "monitor"; key: string; since: number; run_id: string; monitor_id: string; label: string; test: boolean }
  | { kind: "radar"; key: string; since: number; run_id: string }
  | { kind: "investigation"; key: string; since: number; run_ids: string[] }
  | { kind: "findings"; key: string; since: number; finding_ids: string[]; label: string; to: string };

/** A job as a page hands it over: the watcher adds the key and the start time. */
type DistOmit<T, K extends PropertyKey> = T extends unknown ? Omit<T, K> : never;
export type NewWatchJob = DistOmit<WatchJob, "key" | "since">;

/** Ask every 3 s for the first 2 minutes, then every 10 s; give up after 10 minutes (the tick still collects it). */
export const FAST_MS = 3_000, SLOW_MS = 10_000, FAST_FOR_MS = 120_000, GIVE_UP_MS = 600_000;
/** A saved job older than this is not picked up again after a reload. */
export const STALE_MS = 15 * 60_000;
export const STORE_KEY = "amiri.v2.watch";

export const nextDelay = (age: number) => (age < FAST_FOR_MS ? FAST_MS : SLOW_MS);
export const givenUp = (age: number) => age >= GIVE_UP_MS;

/** The key that stops one run being watched twice (a second click, or a page and its follow-up asking for the same). */
export function jobKey(j: NewWatchJob): string {
  switch (j.kind) {
    case "monitor": return `monitor:${j.run_id}`;
    case "radar": return `radar:${j.run_id}`;
    case "investigation": return `investigation:${[...j.run_ids].sort().join(",")}`;
    case "findings": return `findings:${[...j.finding_ids].sort().join(",")}`;
  }
}

/** Where its View button goes. */
export function jobPage(j: WatchJob): string {
  switch (j.kind) {
    case "monitor": return `/monitors/${encodeURIComponent(j.monitor_id)}`;
    case "radar": return "/radar";
    case "investigation": return "/events";
    case "findings": return j.to;
  }
}

/** The line in the sidebar while it runs. */
export function runningText(jobs: WatchJob[]): string {
  if (jobs.length === 0) return "";
  if (jobs.length > 1) return `${jobs.length} checks running`;
  const j = jobs[0];
  switch (j.kind) {
    case "monitor": return `${j.test ? "Testing" : "Checking"} ${j.label}…`;
    case "radar": return "Radar is reading the news…";
    case "investigation": return "Investigating…";
    case "findings": return `Tracing what ${j.label} found…`;
  }
}

const n = (k: number, one: string, many = `${one}s`) => `${k} ${k === 1 ? one : many}`;

/** A monitor's check ended. */
export function monitorDoneText(label: string, r: { status: string; findings: number | null }, test: boolean): string {
  if (r.status === "failed") return `${label}: the check failed.`;
  const k = r.findings ?? 0;
  if (test) return k ? `${label}: the test found ${k}. They're kept apart from your real findings.` : `${label}: the test found nothing new.`;
  return k ? `${label}: found ${k}. Tracing ${k === 1 ? "it" : "them"} to your products…` : `${label}: nothing new.`;
}

/** Radar's read ended. */
export function radarDoneText(r: { status: string; stories: number | null; sent: number | null }): string {
  if (r.status === "failed") return "Radar's read failed.";
  const k = r.stories ?? 0, sent = r.sent ?? 0;
  if (k === 0) return "Radar read the news and found nothing for you.";
  return sent > 0 ? `Radar found ${n(k, "story", "stories")} and sent ${sent} to investigate…` : `Radar found ${n(k, "story", "stories")}; none needed an investigation.`;
}

/** Investigate now's runs ended. */
export function investigationDoneText(runs: { status: string; events?: number }[]): string {
  if (runs.length && runs.every(r => r.status === "failed")) return "The investigation couldn't finish.";
  const found = runs.reduce((s, r) => s + (r.events ?? 0), 0);
  return found > 0 ? `The investigation finished: ${n(found, "event")} traced to your products.` : "The investigation finished. No new event.";
}

/** Findings landed: joined an event (named when there is one), or were set aside. */
export function findingsDoneText(label: string, linked: number, eventTitle: string | null, events: number): string {
  if (linked === 0) return `${label}: investigated. No effect on your products.`;
  if (events > 1) return `${label}: traced to your products in ${events} events.`;
  return eventTitle ? `${label}: traced to your products · ${eventTitle}` : `${label}: traced to your products.`;
}

export const timeoutText = (j: WatchJob) =>
  `${j.kind === "monitor" || j.kind === "findings" ? j.label : j.kind === "radar" ? "Radar" : "The investigation"}: still working. It will appear on its page.`;

/** The saved list, read back after a reload: only well-formed jobs, not too old. */
export function parseJobs(raw: string | null, now: number): WatchJob[] {
  if (!raw) return [];
  try {
    const xs = JSON.parse(raw);
    if (!Array.isArray(xs)) return [];
    return xs.filter((j): j is WatchJob => !!j && typeof j === "object" && typeof j.key === "string" && typeof j.since === "number"
      && ["monitor", "radar", "investigation", "findings"].includes(j.kind) && now - j.since < STALE_MS);
  } catch { return []; }
}
