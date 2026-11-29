// The schedules in the top bar. Wide bar: the full line (Monitors · Radar · Series) stays open, centred between the
// breadcrumbs and Go to, whenever it fits with at least GAP px clear on each side. Otherwise three icons sit just left of
// Go to; a dot marks one that wants attention (amber: late or unusual; green: waiting for approval), and hovering with a
// mouse, focusing or tapping opens the line as a panel under the bar. On a phone (`phone`) it sits in the phone bar and
// opens as a full-width panel under it.
import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { Link } from "react-router-dom";
import { quietly } from "../../api/client";
import { monitorsApi, type MonitorsStatus } from "../../api/monitors";
import type { Overview } from "../../api/overview";
import { ago, due, plural } from "../../format";
import { Icon } from "../Icon";
import "../../styles/v2/schedules.css";

type Tone = "warn" | "wait" | null;  // a dot only when something wants attention
const EDGE = 8;  // the panel keeps this far inside the top bar
const GAP = 40;  // the open line keeps at least this much clear space to the breadcrumbs and to Go to

/** "US dollar to UAE dirham" -> "USD/AED"; short names stay as they are. */
function shortName(m: { series_id: string; name: string }): string {
  if (m.name.length <= 12) return m.name;
  if (/^[a-z]{3}_[a-z]{3}$/i.test(m.series_id)) return m.series_id.toUpperCase().replace("_", "/");
  return `${m.name.slice(0, 12).trim()}…`;
}

function useMonitorsStatus() {
  const [st, setSt] = useState<MonitorsStatus | null>(null);
  useEffect(() => {
    const load = () => quietly(() => monitorsApi.status()).then(setSt).catch(() => {});
    load();
    const t = setInterval(() => { if (!document.hidden) load(); }, 60_000);  // not while the tab is hidden
    return () => clearInterval(t);
  }, []);
  return st;
}

export function SchedulePill({ ov, now, phone }: { ov: Overview | null; now: Date; phone?: boolean }) {
  const mon = useMonitorsStatus();
  const [open, setOpen] = useState(false);   // the panel (icons mode only)
  const [wide, setWide] = useState(false);   // the line fits the bar: show it, no icons
  const [shift, setShift] = useState(0);     // px the panel moves sideways to stay inside the bar
  const btn = useRef<HTMLButtonElement>(null), box = useRef<HTMLDivElement>(null), line = useRef<HTMLDivElement>(null);
  const probe = useRef<HTMLDivElement>(null);  // a hidden copy of the line, always laid out, to measure it
  const back = useRef(false);  // focus coming back after Escape: don't open again
  const ready = !!ov && !ov.first_run;

  const show = () => { if (!open) { setShift(0); setOpen(true); } };

  // does the line fit between the breadcrumbs and Go to with GAP clear on both sides? Checked whenever the bar, the
  // breadcrumbs, Go to or the line itself change size. The line is out of flow, so showing it moves nothing.
  useLayoutEffect(() => {
    const el = box.current;
    if (phone || !ready || !el) return;
    const crumbs = el.previousElementSibling, end = el.nextElementSibling, bar = el.parentElement;
    if (!crumbs || !end || !bar || !probe.current) return;
    const check = () => {
      const room = end.getBoundingClientRect().left - crumbs.getBoundingClientRect().right;
      setWide(probe.current!.offsetWidth + 2 * GAP <= room);
    };
    check();
    const ro = new ResizeObserver(check);
    [bar, crumbs, end, probe.current].forEach(n => ro.observe(n));
    return () => ro.disconnect();
  }, [phone, ready]);

  useEffect(() => { if (wide) setOpen(false); }, [wide]);

  // before it is painted: keep the panel inside the bar
  useLayoutEffect(() => {
    if (!open || phone || !box.current || !line.current) return;
    const bar = box.current.closest(".v2-top")?.getBoundingClientRect(), r = line.current.getBoundingClientRect();
    if (!bar) return;
    const left = r.left - shift, right = r.right - shift;
    setShift(left < bar.left + EDGE ? bar.left + EDGE - left : right > bar.right - EDGE ? bar.right - EDGE - right : 0);
  }, [open, phone]);  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {  // a tap or click elsewhere closes it (a touch screen has no "leave"); so does a resize
    if (!open) return;
    const away = (e: Event) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    const shut = () => setOpen(false);
    document.addEventListener("pointerdown", away);
    window.addEventListener("resize", shut);
    return () => { document.removeEventListener("pointerdown", away); window.removeEventListener("resize", shut); };
  }, [open]);

  if (!ready) return <span className="v2-top__mid" aria-hidden="true" />;

  const c = ov.counts, r = ov.radar;
  const moved = (ov.markets ?? []).filter(m => m.state === "moved");
  const stale = (ov.markets ?? []).filter(m => m.state === "stale");

  const monTone: Tone = c.monitors_waiting_approval > 0 ? "wait" : null;
  const seriesTone: Tone = moved.length + stale.length > 0 ? "warn" : null;
  const seriesNote = moved.length > 0
    ? `${shortName(moved[0])}${moved.length > 1 ? ` +${moved.length - 1}` : ""} unusual`
    : stale.length > 0 ? `${stale.length} late` : null;

  const said = [
    `Monitors ${c.monitors_live}${c.monitors_waiting_approval ? `, ${plural(c.monitors_waiting_approval, "approval")} waiting` : ""}`,
    `Radar${r.last_run_at ? `, last read ${ago(r.last_run_at, now)}` : ""}`,  // no dot: a stalled schedule is the Live pill's to say
    `Series ${c.series_watched}${seriesNote ? `, ${seriesNote}` : ""}`,
  ].join("; ");

  const hover = (on: boolean) => (e: PointerEvent) => { if (e.pointerType === "mouse") { if (on) show(); else setOpen(false); } };
  const key = (e: KeyboardEvent) => { if (e.key === "Escape" && open) { e.stopPropagation(); setOpen(false); back.current = true; btn.current?.focus(); back.current = false; } };
  const done = () => setOpen(false);

  const segs = (
    <>
      <Link className="v2-sched__seg" to="/monitors" onClick={done}>
        <Icon name="monitor" /><b>Monitors ({c.monitors_live})</b>
        {mon?.next_check_at && <span className="v2-sched__sub">· next <span className="v2-sched__t">{due(mon.next_check_at, now)}</span></span>}
        {c.monitors_waiting_approval > 0 && <span className="v2-sched__wait">· {plural(c.monitors_waiting_approval, "approval")}</span>}
      </Link>
      <span className="v2-sched__sep" aria-hidden="true" />
      <Link className="v2-sched__seg" to="/radar" onClick={done}>
        <Icon name="radar" /><b>Radar</b>
        {r.last_run_at && <span className="v2-sched__sub">· last {ago(r.last_run_at, now)}</span>}
        {r.next_run_at && <span className="v2-sched__sub">· next <span className="v2-sched__t">{due(r.next_run_at, now)}</span></span>}
      </Link>
      <span className="v2-sched__sep" aria-hidden="true" />
      <Link className="v2-sched__seg" to="/series" onClick={done}>
        <Icon name="series" /><b>Series ({c.series_watched})</b>
        {seriesNote && <span className="v2-sched__warn">· {seriesNote}</span>}
      </Link>
    </>
  );

  if (wide && !phone) return (
    <div ref={box} className="v2-sched v2-top__mid is-wide">
      <div ref={probe} className="v2-sched__line is-line is-probe" aria-hidden="true" inert>{segs}</div>
      <nav className="v2-sched__line is-line" aria-label="Schedules">{segs}</nav>
    </div>
  );

  return (
    <div ref={box} className={`v2-sched v2-top__mid${phone ? " is-phone" : ""}`}>
      {!phone && <div ref={probe} className="v2-sched__line is-line is-probe" aria-hidden="true" inert>{segs}</div>}
      <div className="v2-sched__anchor" onPointerEnter={hover(true)} onPointerLeave={hover(false)} onKeyDown={key}
        onFocus={e => { if (!back.current && e.target.matches(":focus-visible")) show(); }}
        onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOpen(false); }}>
        <button ref={btn} type="button" className="v2-sched__pill" aria-expanded={open} aria-controls="v2-sched-line"
          aria-label={`Schedules: ${said}`} onClick={() => (open ? setOpen(false) : show())}>
          {([["monitor", monTone], ["radar", null], ["series", seriesTone]] as const).map(([icon, tone]) => (
            <span key={icon} className="v2-sched__ic"><Icon name={icon} />{tone && <span className={`v2-sched__dot is-${tone}`} />}</span>
          ))}
        </button>
        {open && (
          <div ref={line} className="v2-sched__line is-panel" id="v2-sched-line" role="region" aria-label="Schedules"
            style={shift ? { ["--v2-sched-shift" as string]: `${Math.round(shift)}px` } : undefined}>
            {segs}
          </div>
        )}
      </div>
    </div>
  );
}

/** The schedules in the sidebar, under the Live pill: one quiet line saying what runs next ("Next · Radar 22:44 ·
 *  Monitors soon"), which opens the three schedules as rows. It sits with the Live pill because both answer "is it
 *  working, and when does it run next?", so the top bar stays free and nothing covers the page. */
export function StatusSchedules({ ov, now }: { ov: Overview | null; now: Date }) {
  const mon = useMonitorsStatus();
  const KEY = "amiri.v2.schedules";
  const [open, setOpen] = useState(() => { try { return localStorage.getItem(KEY) === "open"; } catch { return false; } });
  const toggle = () => setOpen(o => { try { localStorage.setItem(KEY, o ? "closed" : "open"); } catch { /* private window */ } return !o; });
  if (!ov || ov.first_run) return null;

  const c = ov.counts, r = ov.radar;
  const moved = (ov.markets ?? []).filter(m => m.state === "moved");
  const stale = (ov.markets ?? []).filter(m => m.state === "stale");
  const pricesNote = moved.length > 0 ? `${shortName(moved[0])}${moved.length > 1 ? ` +${moved.length - 1}` : ""} unusual`
    : stale.length > 0 ? `${stale.length} late` : null;
  // the one that runs first (a schedule that's behind runs "soon", so it comes first); the rest are in the list
  const runs: [string, string | null | undefined][] = [["Radar", r.next_run_at], ["Monitors", mon?.next_check_at]];
  const next = runs.filter((x): x is [string, string] => !!x[1]).sort((a, b) => a[1].localeCompare(b[1]))[0];

  return (
    <div className={`v2-ssched${open ? " is-open" : ""}`}>
      <button type="button" className="v2-ssched__sum" aria-expanded={open} aria-controls="v2-ssched-list" onClick={toggle}>
        <span className="v2-ssched__t">{next ? <><span className="v2-ssched__lead">Next run</span> · {next[0]} {due(next[1], now)}</> : "Schedules"}</span>
        <Icon name="chevron" />
      </button>
      <ul id="v2-ssched-list" className="v2-ssched__list" hidden={!open}>
        <li><Link to="/monitors"><Icon name="monitor" /><b>Monitors</b>
          <span>{c.monitors_live} live{mon?.next_check_at ? ` · next ${due(mon.next_check_at, now)}` : ""}
            {c.monitors_waiting_approval > 0 && <em className="is-wait"> · {plural(c.monitors_waiting_approval, "approval")}</em>}</span></Link></li>
        <li><Link to="/radar"><Icon name="radar" /><b>Radar</b>
          <span>{r.last_run_at ? `read ${ago(r.last_run_at, now)}` : "not run yet"}{r.next_run_at ? ` · next ${due(r.next_run_at, now)}` : ""}</span></Link></li>
        <li><Link to="/series"><Icon name="series" /><b>Prices</b>
          <span>{c.series_watched} watched{pricesNote && <em className="is-warn"> · {pricesNote}</em>}</span></Link></li>
      </ul>
    </div>
  );
}
