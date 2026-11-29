import { test } from "node:test";
import assert from "node:assert/strict";
import {
  findingsDoneText, givenUp, investigationDoneText, jobKey, jobPage, monitorDoneText, nextDelay, parseJobs, radarDoneText,
  runningText, timeoutText, FAST_MS, SLOW_MS, STALE_MS, type WatchJob,
} from "./runWatchMath.ts";

const mon: WatchJob = { kind: "monitor", key: "monitor:r1", since: 0, run_id: "r1", monitor_id: "mon a", label: "Austin housing", test: false };

test("asks every 3 s for two minutes, then every 10 s, and gives up after ten", () => {
  assert.equal(nextDelay(0), FAST_MS);
  assert.equal(nextDelay(119_999), FAST_MS);
  assert.equal(nextDelay(120_000), SLOW_MS);
  assert.equal(givenUp(599_999), false);
  assert.equal(givenUp(600_000), true);
});

test("one key per run, whatever order the ids come in", () => {
  assert.equal(jobKey({ kind: "monitor", run_id: "r1", monitor_id: "m", label: "x", test: false }), "monitor:r1");
  assert.equal(jobKey({ kind: "investigation", run_ids: ["b", "a"] }), jobKey({ kind: "investigation", run_ids: ["a", "b"] }));
  assert.equal(jobKey({ kind: "findings", finding_ids: ["f2", "f1"], label: "x", to: "/" }), "findings:f1,f2");
});

test("View goes to the page the run belongs to", () => {
  assert.equal(jobPage(mon), "/monitors/mon%20a");
  assert.equal(jobPage({ kind: "radar", key: "k", since: 0, run_id: "r" }), "/radar");
  assert.equal(jobPage({ kind: "investigation", key: "k", since: 0, run_ids: ["r"] }), "/events");
  assert.equal(jobPage({ kind: "findings", key: "k", since: 0, finding_ids: ["f"], label: "Radar", to: "/radar" }), "/radar");
});

test("the sidebar line names one run, or counts several", () => {
  assert.equal(runningText([]), "");
  assert.equal(runningText([mon]), "Checking Austin housing…");
  assert.equal(runningText([{ ...mon, test: true }]), "Testing Austin housing…");
  assert.equal(runningText([mon, { kind: "radar", key: "k", since: 0, run_id: "r" }]), "2 checks running");
});

test("a monitor's check says what it found, and that it's being traced", () => {
  assert.equal(monitorDoneText("Austin housing", { status: "completed", findings: 2 }, false), "Austin housing: found 2. Tracing them to your products…");
  assert.equal(monitorDoneText("Austin housing", { status: "completed", findings: 1 }, false), "Austin housing: found 1. Tracing it to your products…");
  assert.equal(monitorDoneText("Austin housing", { status: "completed", findings: 0 }, false), "Austin housing: nothing new.");
  assert.equal(monitorDoneText("Austin housing", { status: "failed", findings: null }, false), "Austin housing: the check failed.");
  assert.match(monitorDoneText("X", { status: "completed", findings: 3 }, true), /kept apart/);
});

test("Radar and Investigate now say what came back", () => {
  assert.equal(radarDoneText({ status: "completed", stories: 4, sent: 2 }), "Radar found 4 stories and sent 2 to investigate…");
  assert.equal(radarDoneText({ status: "completed", stories: 0, sent: 0 }), "Radar read the news and found nothing for you.");
  assert.equal(investigationDoneText([{ status: "completed", events: 1 }]), "The investigation finished: 1 event traced to your products.");
  assert.equal(investigationDoneText([{ status: "completed", events: 0 }]), "The investigation finished. No new event.");
  assert.equal(investigationDoneText([{ status: "failed" }]), "The investigation couldn't finish.");
});

test("findings that landed name their event", () => {
  assert.equal(findingsDoneText("Radar", 1, "Interest rates up", 1), "Radar: traced to your products · Interest rates up");
  assert.equal(findingsDoneText("Radar", 3, null, 2), "Radar: traced to your products in 2 events.");
  assert.equal(findingsDoneText("Radar", 0, null, 0), "Radar: investigated. No effect on your products.");
  assert.equal(timeoutText(mon), "Austin housing: still working. It will appear on its page.");
});

test("after a reload: well-formed jobs come back, old or broken ones don't", () => {
  const now = 1_000_000;
  const keep = { ...mon, since: now - 1000 };
  const old = { ...mon, key: "monitor:r2", since: now - STALE_MS - 1 };
  assert.deepEqual(parseJobs(JSON.stringify([keep, old, { kind: "nope" }, null]), now), [keep]);
  assert.deepEqual(parseJobs("not json", now), []);
  assert.deepEqual(parseJobs(null, now), []);
});
