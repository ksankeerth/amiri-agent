// The Ticker feed on the Overview: a bar pinned to the bottom of the page column that scrolls the open events, an
// unusual market move and the latest findings past continuously. It pauses while hovered or focused; with reduced
// motion it stands still and scrolls by hand. It renders into the shell's foot slot (#v2-foot, under the main area), so
// it never covers the page and only the Overview has it.
import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";
import type { Overview } from "../../api/overview";
import { ago } from "../../format";
import { eventTitle } from "../../plain";
import "../../styles/v2/ticker-feed.css";

interface Entry { key: string; to: string; tag: string; tone: "ok" | "crit" | "warn" | "info"; text: string; meta?: string }

/** "Ships held at Hormuz (Nov 24, 2026)" -> "Ships held at Hormuz": a trailing date reads as noise in a one-line strip. */
const undated = (t: string) =>
  t.replace(/\s*[([]?\s*[-–—|,]?\s*(?:\w{3,9}\.?\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+\w{3,9}\.?,?\s+\d{4}|\d{4}-\d{2}-\d{2})\s*[)\]]?\s*$/, "") || t;

export function TickerFeed({ ov, now }: { ov: Overview; now: Date }) {
  const entries = useMemo<Entry[]>(() => {
    const list: Entry[] = [];
    const moved = (ov.markets ?? []).filter(m => m.state === "moved");
    (ov.events ?? []).slice(0, 3).forEach(ev => list.push({
      key: `ev-${ev.event_id}`, to: `/events/${ev.event_id}`,
      tag: ev.tone === "bad" ? "ADVERSE" : ev.tone === "good" ? "POSITIVE" : "EVENT",
      tone: ev.tone === "bad" ? "crit" : ev.tone === "good" ? "ok" : "info",
      text: eventTitle(ev), meta: ev.effects ? `${ev.effects} ${ev.effects === 1 ? "line" : "lines"}` : undefined,
    }));
    if (moved.length > 0) list.push({
      key: `mk-${moved[0].series_id}`, to: `/series/${moved[0].series_id}`, tag: "MARKET", tone: "warn",
      text: `${moved[0].name} unusual move`, meta: `${ov.counts.series_watched} watched`,
    });
    (ov.findings ?? []).slice(0, 4).forEach(f => list.push({
      key: `fd-${f.finding_id}`, to: f.event_id ? `/events/${f.event_id}` : `/findings#f-${f.finding_id}`,
      tag: f.source === "radar" ? "RADAR" : f.source === "monitor" ? "MONITOR" : "SIGNAL", tone: "info",
      text: undated(f.title), meta: ago(f.created_at, now),
    }));
    return list;
  }, [ov, now]);

  const [slot, setSlot] = useState<HTMLElement | null>(null);
  useEffect(() => setSlot(document.getElementById("v2-foot")), []);

  if (entries.length === 0 || !slot) return null;
  const tone = ov.services?.tick?.ok ? "ok" : "warn";
  const group = (copy: boolean) => entries.map(item => (
    <Link key={item.key} className="v2-feed__item" to={item.to} title={item.text} tabIndex={copy ? -1 : undefined}>
      <span className={`v2-feed__tag is-${item.tone}`}>{item.tag}</span>
      <span className="v2-feed__txt">{item.text}</span>
      {item.meta && <span className="v2-feed__meta">· {item.meta}</span>}
    </Link>
  ));

  return createPortal(
    <div className="v2-feed" role="region" aria-label="Ticker feed: latest events, market moves and findings">
      <Link to="/findings" className="v2-feed__badge" title={tone === "ok" ? "View all findings" : "Updates are behind. View all findings"}>
        <span className={`v2-feed__dot is-${tone}`} aria-hidden="true" />
        <span>TICKER FEED</span>
      </Link>
      <div className="v2-feed__view">
        {/* two copies side by side; the track moves left by one copy and starts over, so the loop has no seam */}
        <div className="v2-feed__track" style={{ ["--v2-feed-dur" as string]: `${entries.length * 7}s` }}>
          <div className="v2-feed__group">{group(false)}</div>
          <div className="v2-feed__group" aria-hidden="true" inert>{group(true)}</div>
        </div>
      </div>
    </div>,
    slot,
  );
}
