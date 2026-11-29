// The run watcher (plain logic and words in runWatchMath.ts). A button that starts work calls `watchRun(...)`; the
// watcher, mounted once in the shell, keeps asking about it while the person moves between pages, and says what came back
// in a toast with a View button wherever they are. A monitor's or Radar's findings are then followed into the
// investigation, so the last toast names the event they were traced to. The list is kept in the browser, so a reload
// picks it up again. <RunningLine> is the quiet line in the sidebar while something runs.
import { useEffect, useRef, useSyncExternalStore } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError } from "../../api/client";
import { investigationApi } from "../../api/investigation";
import { monitorsApi } from "../../api/monitors";
import { radarApi } from "../../api/radar";
import { landed } from "../../pages/findings/words";
import { eventTitle } from "../../plain";
import { waitingOn } from "../../pages/monitors/words";
import { toWatch } from "../../pages/radar/storyWords";
import { useToast } from "../ui";
import {
  findingsDoneText, givenUp, investigationDoneText, jobKey, jobPage, monitorDoneText, nextDelay, parseJobs, radarDoneText,
  runningText, timeoutText, STORE_KEY, type NewWatchJob, type WatchJob,
} from "./runWatchMath";
import "../../styles/v2/run-watch.css";

// ---------------------------------------------------------------- the list: one per browser tab, saved across reloads
let jobs: WatchJob[] = (() => { try { return parseJobs(localStorage.getItem(STORE_KEY), Date.now()); } catch { return []; } })();
const listeners = new Set<() => void>();
function set(next: WatchJob[]) {
  jobs = next;
  try { localStorage.setItem(STORE_KEY, JSON.stringify(jobs)); } catch { /* private window: it still works until a reload */ }
  listeners.forEach(f => f());
}
const subscribe = (f: () => void) => { listeners.add(f); return () => { listeners.delete(f); }; };

/** Watch this run until it ends, then say so in a toast. Watching the same run twice does nothing. */
export function watchRun(job: NewWatchJob) {
  const key = jobKey(job);
  if (jobs.some(j => j.key === key)) return;
  set([...jobs, { ...job, key, since: Date.now() } as WatchJob]);
}
const drop = (key: string) => set(jobs.filter(j => j.key !== key));

export function useWatchedRuns(): WatchJob[] {
  return useSyncExternalStore(subscribe, () => jobs, () => jobs);
}

// ---------------------------------------------------------------- asking
type Say = (message: string, to: string) => void;
/** Ask once. True: it ended (said, dropped, and any follow-up handed on). False: ask again later. */
async function askOnce(j: WatchJob, say: Say): Promise<boolean> {
  switch (j.kind) {
    case "monitor": {
      const r = await monitorsApi.check(j.run_id);
      if (r.status === "running") return false;
      say(monitorDoneText(j.label, r, j.test), jobPage(j));
      if (!j.test && r.status !== "failed" && (r.findings ?? 0) > 0) {
        const ids = waitingOn(await monitorsApi.findings(j.monitor_id).catch(() => []), j.run_id);
        if (ids.length) watchRun({ kind: "findings", finding_ids: ids, label: j.label, to: jobPage(j) });
      }
      return true;
    }
    case "radar": {
      const r = await radarApi.getRun(j.run_id);
      if (r.status === "running") return false;
      say(radarDoneText(r), "/radar");
      if (r.status !== "failed" && (r.sent ?? 0) > 0) {
        const ids = toWatch(await radarApi.stories().catch(() => []), r.created_at);
        if (ids.length) watchRun({ kind: "findings", finding_ids: ids, label: "Radar", to: "/radar" });
      }
      return true;
    }
    case "investigation": {
      const runs = await Promise.all(j.run_ids.map(id => investigationApi.run(id)));
      if (runs.some(r => r.status === "running")) return false;
      say(investigationDoneText(runs), "/events");
      return true;
    }
    case "findings": {
      const rows = await Promise.all(j.finding_ids.map(id => investigationApi.finding(id)));
      if (rows.some(f => !landed(f.status))) return false;
      const events = [...new Set(rows.map(f => f.outcome?.event_id).filter((x): x is string => !!x))];
      const linked = rows.filter(f => f.status === "linked").length;
      const title = events.length === 1 ? await investigationApi.event(events[0]).then(e => eventTitle(e)).catch(() => null) : null;
      say(findingsDoneText(j.label, linked, title, events.length), events.length === 1 ? `/events/${encodeURIComponent(events[0])}` : events.length ? "/events" : j.to);
      return true;
    }
  }
}

/** Mounted once, in the shell: asks about every watched run on its own clock, from any page. */
export function RunWatcher() {
  const list = useWatchedRuns();
  const push = useToast(), nav = useNavigate();
  const say = useRef<Say>(() => {});
  say.current = (message, to) => push(message, { label: "View", title: "Open it", onClick: () => nav(to) });
  const asking = useRef(new Set<string>());     // being asked right now
  const due = useRef(new Map<string, number>());  // when each is asked next

  // one steady clock: every second, ask whichever runs are due (a new one at once). Nothing restarts when the list
  // changes, so a run is never asked twice at the same time, and a page change doesn't interrupt anything.
  useEffect(() => {
    let alive = true;
    const tick = () => {
      const now = Date.now();
      for (const j of jobs) {
        if (asking.current.has(j.key)) continue;
        if (givenUp(now - j.since)) { drop(j.key); due.current.delete(j.key); say.current(timeoutText(j), jobPage(j)); continue; }
        if (now < (due.current.get(j.key) ?? 0)) continue;
        asking.current.add(j.key);
        askOnce(j, (m, to) => { if (alive) say.current(m, to); })
          .then(ended => { if (ended) drop(j.key); return ended; })
          .catch(e => { if (e instanceof ApiError && e.status === 404) { drop(j.key); return true; } return false; })  // gone: stop quietly; else ask again
          .then(ended => {
            asking.current.delete(j.key);
            if (ended) due.current.delete(j.key);
            else due.current.set(j.key, Date.now() + nextDelay(Date.now() - j.since));
          });
      }
    };
    const t = setInterval(() => { if (alive) tick(); }, 1000);
    tick();
    return () => { alive = false; clearInterval(t); };
  }, []);

  // the tab says something is running ("(1) AMIRI Agent"), so a person in another tab sees it
  // (each page sets its own title, so the count is put back whenever the title changes)
  useEffect(() => {
    const n = list.length;
    const apply = () => {
      const base = document.title.replace(/^\(\d+\) /, ""), want = n ? `(${n}) ${base}` : base;
      if (document.title !== want) document.title = want;
    };
    apply();
    const el = document.querySelector("title");
    if (!el) return;
    const mo = new MutationObserver(apply);
    mo.observe(el, { childList: true, characterData: true, subtree: true });
    return () => mo.disconnect();
  }, [list.length]);
  return null;
}

/** The quiet line under the Live pill while something runs: what it is, and a link to it. */
export function RunningLine() {
  const list = useWatchedRuns();
  if (!list.length) return null;
  return (
    <Link className="v2-runline" to={jobPage(list[0])} role="status" title={runningText(list)}>
      <span className="v2-dots" aria-hidden="true"><span /><span /><span /></span>
      <span className="v2-runline__t">{runningText(list)}</span>
    </Link>
  );
}
