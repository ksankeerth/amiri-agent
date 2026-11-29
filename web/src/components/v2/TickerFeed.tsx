// The Latest line on the Overview: a calm bar pinned to the bottom of the page column with the newest open events, an
// unusual market move and the latest findings, side by side. When they all fit it stands still. When they don't, it
// drifts very slowly (a few seconds after the page opens, about 16 px a second, the edges fading rather than cutting) so
// the rest comes past without anyone having to scroll; it stops while hovered or focused. With reduced motion it never
// moves: items that don't fit are left out whole, never cut. "All findings" is always at the end. It renders into the
// shell's foot slot (#v2-foot, under the main area), so it never covers the page and only the Overview has it.
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";
import type { Overview } from "../../api/overview";
import { ago } from "../../format";
import { eventTitle } from "../../plain";
import { DirectionMark } from "./Direction";
import "../../styles/v2/ticker-feed.css";

interface Entry { key: string; to: string; tag: string; tone: string | null; text: string; meta?: string }

/** "Ships held at Hormuz (Nov 24, 2026)" -> "Ships held at Hormuz": a trailing date reads as noise in a one-line strip. */
/** How fast it drifts: slow enough to read, and to not draw the eye from the page. */
const DRIFT_PX_PER_S = 16;

const reducedMotion = () => typeof window !== "undefined" && !!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

const undated = (t: string) =>
  t.replace(/\s*[([]?\s*[-–—|,]?\s*(?:\w{3,9}\.?\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+\w{3,9}\.?,?\s+\d{4}|\d{4}-\d{2}-\d{2})\s*[)\]]?\s*$/, "") || t;

export function TickerFeed({ ov, now }: { ov: Overview; now: Date }) {
  const entries = useMemo<Entry[]>(() => {
    const list: Entry[] = [];
    const moved = (ov.markets ?? []).filter(m => m.state === "moved");
    (ov.events ?? []).slice(0, 3).forEach(ev => list.push({
      key: `ev-${ev.event_id}`, to: `/events/${ev.event_id}`,
      tag: "", tone: ev.tone,  // an event says its tone with its shape (▲ ◆ ▼ ■), not a tag
      text: eventTitle(ev), meta: ev.effects ? `${ev.effects} ${ev.effects === 1 ? "effect" : "effects"}` : undefined,
    }));
    if (moved.length > 0) list.push({
      key: `mk-${moved[0].series_id}`, to: `/series/${moved[0].series_id}`, tag: "Price", tone: null,
      text: `${moved[0].name} unusual move`, meta: `${ov.counts.series_watched} watched`,
    });
    (ov.findings ?? []).slice(0, 4).forEach(f => list.push({
      key: `fd-${f.finding_id}`, to: f.event_id ? `/events/${f.event_id}` : `/findings#f-${f.finding_id}`,
      tag: f.source === "radar" ? "Radar" : f.source === "monitor" ? "Monitor" : "Price", tone: null,
      text: undated(f.title), meta: ago(f.created_at, now),
    }));
    return list;
  }, [ov, now]);

  const [slot, setSlot] = useState<HTMLElement | null>(null);
  useEffect(() => setSlot(document.getElementById("v2-foot")), []);

  // drift only when the items are wider than the bar (and motion is welcome); measured whenever either changes
  const view = useRef<HTMLDivElement>(null), group = useRef<HTMLUListElement>(null);
  const [width, setWidth] = useState(0);  // one copy's natural width when it overflows; 0 when it fits
  useLayoutEffect(() => {
    const v = view.current, g = group.current;
    if (!v || !g) return;
    const measure = () => {
      const items = [...g.children] as HTMLElement[];
      const gap = parseFloat(getComputedStyle(g).columnGap) || 0;
      const natural = items.reduce((sum, li) => sum + li.getBoundingClientRect().width, 0) + gap * items.length;
      setWidth(!reducedMotion() && natural > v.clientWidth + 1 ? Math.round(natural) : 0);
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(v);
    return () => ro.disconnect();
  }, [entries, slot]);

  if (entries.length === 0 || !slot) return null;
  const moving = width > 0;
  const items = (copy: boolean) => entries.map(item => (
    <li key={item.key}>
      <Link className="v2-feed__item" to={item.to} title={item.text} tabIndex={copy ? -1 : undefined}>
        {item.tag ? <span className="v2-feed__tag">{item.tag}</span> : <DirectionMark tone={item.tone} size={11} />}
        <span className="v2-feed__txt">{item.text}</span>
        {item.meta && <span className="v2-feed__meta">{item.meta}</span>}
      </Link>
    </li>
  ));
  return createPortal(
    <div className="v2-feed" role="region" aria-label="Latest: open events, market moves and findings">
      <span className="v2-feed__badge">Latest</span>
      <div ref={view} className={`v2-feed__view ${moving ? "is-moving" : "is-still"}`}>
        {/* moving: two copies side by side; the track moves left by one copy and starts over, so the loop has no seam */}
        <div className="v2-feed__track" style={moving ? { ["--v2-feed-dur" as string]: `${Math.round(width / DRIFT_PX_PER_S)}s` } : undefined}>
          <ul ref={group} className="v2-feed__group">{items(false)}</ul>
          {moving && <ul className="v2-feed__group" aria-hidden="true" inert>{items(true)}</ul>}
        </div>
      </div>
      <Link className="v2-feed__all" to="/findings">All findings <span aria-hidden="true">→</span></Link>
    </div>,
    slot,
  );
}
