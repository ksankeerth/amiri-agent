// The Latest line on the Overview: a calm bar pinned to the bottom of the page column with the newest open events, an
// unusual market move and the latest findings, side by side, standing still (nothing scrolls, so it never competes
// with the page or with whoever is presenting it). Items that don't fit are left out whole, never cut; "All findings"
// is always at the end. It renders into the shell's foot slot (#v2-foot, under the main area), so it never covers the
// page and only the Overview has it.
import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";
import type { Overview } from "../../api/overview";
import { ago } from "../../format";
import { eventTitle } from "../../plain";
import { DirectionMark } from "./Direction";
import "../../styles/v2/ticker-feed.css";

interface Entry { key: string; to: string; tag: string; tone: string | null; text: string; meta?: string }

/** "Ships held at Hormuz (Nov 24, 2026)" -> "Ships held at Hormuz": a trailing date reads as noise in a one-line strip. */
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

  if (entries.length === 0 || !slot) return null;
  return createPortal(
    <div className="v2-feed" role="region" aria-label="Latest: open events, market moves and findings">
      <span className="v2-feed__badge">Latest</span>
      <ul className="v2-feed__view">
        {entries.map(item => (
          <li key={item.key}>
            <Link className="v2-feed__item" to={item.to} title={item.text}>
              {item.tag ? <span className="v2-feed__tag">{item.tag}</span> : <DirectionMark tone={item.tone} size={11} />}
              <span className="v2-feed__txt">{item.text}</span>
              {item.meta && <span className="v2-feed__meta">{item.meta}</span>}
            </Link>
          </li>
        ))}
      </ul>
      <Link className="v2-feed__all" to="/findings">All findings <span aria-hidden="true">→</span></Link>
    </div>,
    slot,
  );
}
