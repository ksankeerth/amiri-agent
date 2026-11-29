// The left side of the Data connection page: the five-step strip, the source cards, the sample's conditions, the
// file import (choose, look at it, confirm), the API form, and Disconnect. The check's result is in ResultPanel.tsx.
import { useId, useState, type FormEvent, type ReactNode } from "react";
import { ApiError } from "../../api/client";
import { connectApi, type Connection } from "../../api/connect";
import { useRefusalToast, useToast } from "../../components/ui";
import { Button } from "../../components/v2/Button";
import { Dialog } from "../../components/v2/Dialog";
import { RadioGroup, Switch } from "../../components/v2/Choice";
import { Field, Input } from "../../components/v2/Field";
import { FileDrop } from "../../components/v2/FilePicker";
import { Pill } from "../../components/v2/Pill";
import { plural } from "../../format";
import {
  addressHint, apiRefusal, CONDITIONS_SHOWN, conditionsFor, connectedName, disconnectWords, moreConditions, moreLine, resetWords, sampleOff, scenarioParam, SOURCES, sourceTitle, startWords,
  type ApiRefusal, type Kind, type SourceId, type StripStep,
} from "./dataWords";
import { bulkWords, coverWords, dateWords, fileProblem, peekImport, rangeWords, sizeWords, uploadWords, type Peek, type UploadProblem } from "./importWords";

// ---------------------------------------------------------------- the five steps
/** A list of steps; the current one is marked for assistive technology. The bar is full where a step is done. */
export function Steps({ steps }: { steps: StripStep[] }) {
  return (
    <ol className="v2-ad-steps" aria-label="Steps to connect your data">
      {steps.map(s => (
        <li key={s.n} className={`v2-ad-step${s.done ? " is-done" : ""}${s.current ? " is-current" : ""}`} aria-current={s.current ? "step" : undefined}>
          <span className="v2-ad-step__bar" aria-hidden="true" />
          <span className="v2-ad-step__t">{s.n} · {s.name}{s.done && <span className="v2-sr"> (done)</span>}</span>
          <span className="v2-ad-step__n">{s.note}</span>
        </li>))}
    </ol>
  );
}

// ---------------------------------------------------------------- step 1: the source cards
export function SourceCards({ choice, kind, onPick }: { choice: SourceId | null; kind: Kind; onPick: (s: SourceId) => void }) {
  const head = useId();
  return (
    <section>
      <h2 id={head} className="v2-ad-h2">1 · Source</h2>
      <RadioGroup variant="cards" legend="Source" legendHidden value={choice} onChange={onPick}
        options={SOURCES.map(s => ({ value: s.id, label: sourceTitle(s, kind), description: s.line, disabled: !!sampleOff(s.id, kind), why: sampleOff(s.id, kind) ?? undefined }))} />
    </section>
  );
}

// ---------------------------------------------------------------- step 2: the sample's conditions
function CondRow({ label, note, startDaysAgo, on, onChange }: { label: string; note: string; startDaysAgo: number; on: boolean; onChange: (on: boolean) => void }) {
  const t = useId();
  return (
    <div className="v2-ad-cond">
      <Switch checked={on} onChange={e => onChange(e.target.checked)} aria-labelledby={`${t}-t`} aria-describedby={`${t}-n`}
        label={<span className="v2-ad-cond__main">
          <span id={`${t}-t`} className="v2-ad-cond__t">{label}</span>
          <span id={`${t}-n`} className="v2-ad-cond__n">{note} {startWords(startDaysAgo)}.</span>
        </span>} />
      <Pill>Data effect</Pill>
    </div>
  );
}

/** What the sample shows. Two conditions in view; the rest under "N more conditions". */
export function Conditions({ kind, on, onToggle, children }: { kind: Kind; on: string[]; onToggle: (id: string, on: boolean) => void; children?: ReactNode }) {
  const [open, setOpen] = useState(false);
  const list = conditionsFor(kind);
  const more = moreConditions(kind, on);
  const rowOf = (c: (typeof list)[number]) => <CondRow key={c.id} label={c.label} note={c.note} startDaysAgo={c.startDaysAgo} on={on.includes(c.id)} onChange={v => onToggle(c.id, v)} />;
  const listId = useId();
  return (
    <section>
      <div className="v2-ad-h2row"><h2 className="v2-ad-h2">2 · Conditions</h2><span className="v2-ad-opt">optional</span></div>
      <div className="v2-ad-conds">
        {list.slice(0, CONDITIONS_SHOWN).map(rowOf)}
        {open && <div id={listId}>{list.slice(CONDITIONS_SHOWN).map(rowOf)}</div>}
      </div>
      {more.count > 0 && <button type="button" className="v2-ad-more" aria-expanded={open} aria-controls={open ? listId : undefined} onClick={() => setOpen(o => !o)}>
        <span aria-hidden="true">{open ? "▾" : "▸"} </span>{open ? "Fewer conditions" : moreLine(more)}</button>}
      {children}
    </section>
  );
}

// ---------------------------------------------------------------- using a sample
/** "Use the sample bank": fetches the sample with the chosen conditions and imports it, as the file import does. */
export function UseSample({ kind, on, conn, locked, onImported }: { kind: Kind; on: string[]; conn: Connection; locked: boolean; onImported: (c: Connection) => void }) {
  const toast = useToast(), refuse = useRefusalToast();
  const [busy, setBusy] = useState<"get" | "send" | null>(null);
  const scenario = scenarioParam(kind, on);
  const what = kind === "bank" ? "the sample bank" : "the sample insurer";
  const go = async () => {
    setBusy("get");
    try {
      const { blob, name } = await connectApi.example(scenario);
      setBusy("send");
      const c = await connectApi.importFile(blob, name);
      onImported(c); toast(`Using ${what}: check it next.`);
    } catch (e) { refuse(e, `Couldn't use ${what}`); }
    finally { setBusy(null); }
  };
  return (
    <div className="v2-ad-use">
      <div className="v2-ad-use__row">
        <Button variant="primary" locked={locked} disabled={!!busy} busy={!!busy} aria-describedby="ad-use-note" onClick={go}>{`Use ${what}`}</Button>
        <a className="v2-ad-link" href={connectApi.exampleHref(scenario)} download>Download as JSON</a>
      </div>
      <p id="ad-use-note" className="v2-ad-fine" role={busy ? "status" : undefined}>
        {busy === "get" ? "Preparing the sample: about 15 MB, a few seconds…" : busy === "send" ? "Sending it and checking every row…"
          : resetWords(conn.source === "url" ? "api" : conn.configured ? "imported" : null, "imported") ?? "Nothing is changed until you press the button."}</p>
    </div>
  );
}

// ---------------------------------------------------------------- an upload's refusal
function UploadError({ id, problem }: { id: string; problem: UploadProblem }) {
  return (
    <div id={id} className="v2-ad-err" role="alert">
      <p><span aria-hidden="true">◆ </span><b>{problem.headline}</b></p>
      {problem.items.length > 0 && <ul>{problem.items.map((x, i) => <li key={i} className="v2-mono">{x}</li>)}
        {problem.more > 0 && <li>and {plural(problem.more, "more problem")}</li>}</ul>}
    </div>
  );
}

// ---------------------------------------------------------------- Import a JSON file
interface Picked { file: File; peek: Peek }

/** Choose a file (or drop it), look at it, see what it brings, then confirm. The server checks every row; a refusal says
 *  where (line for a syntax error, field for a value) and nothing is stored. */
export function FileImport({ conn, locked, onImported }: { conn: Connection; locked: boolean; onImported: (c: Connection) => void }) {
  const toast = useToast(), refuse = useRefusalToast();
  const [picked, setPicked] = useState<Picked | null>(null);
  const [problem, setProblem] = useState<UploadProblem | null>(null);
  const [reading, setReading] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const errId = useId();

  const refuse1 = (why: string) => { setPicked(null); setProblem({ headline: "Nothing was imported.", items: [why], more: 0 }); };
  const take = async (file: File) => {
    setProblem(null); setPicked(null);
    setReading(file.name);
    try {
      const r = peekImport(await file.text());
      if (r.ok) setPicked({ file, peek: r.peek }); else setProblem(r.problem);
    } catch { setProblem({ headline: "The file couldn't be read.", items: [], more: 0 }); }
    finally { setReading(null); }
  };
  const send = async () => {
    if (!picked) return;
    setSending(true); setProblem(null);
    try {
      const c = await connectApi.importFile(picked.file, picked.file.name);
      onImported(c); toast(`Imported ${picked.file.name}: check it next.`); setPicked(null);
    } catch (e) {
      const p = e instanceof ApiError ? e.problem : null;
      if (p && ["invalid_import", "invalid_json", "too_large"].includes(p.code)) setProblem(uploadWords(p));
      else refuse(e, "Couldn't import the file");
    } finally { setSending(false); }
  };

  const p = picked?.peek;
  return (
    <div className="v2-ad-file">
      {!picked && (
        <FileDrop variant="zone" accept="application/json,.json" validate={f => fileProblem(f, conn.max_import_mb)} onFile={take} onReject={refuse1}
          label={reading ? `Reading ${reading}…` : sending ? "Sending…" : "Drop a JSON file here"}
          hint={`One file in the Metrics Spec format, up to ${conn.max_import_mb} MB.`}
          pickLabel="Choose a file" size="md" locked={locked} disabled={!!reading || sending}
          aria-describedby={problem ? errId : undefined} aria-invalid={problem ? true : undefined}>
          <a className="v2-ad-link" href={connectApi.exampleUrl} download>Download an example file</a>
        </FileDrop>)}
      {problem && <UploadError id={errId} problem={problem} />}
      {picked && p && (
        <div className="v2-ad-peek" role="group" aria-label="What will be imported">
          <b className="v2-ad-peek__h">What will be imported</b>
          <dl className="v2-ad-kv">
            <dt>File</dt><dd><span className="v2-mono">{picked.file.name}</span> · {sizeWords(picked.file.size)}</dd>
            <dt>Covers</dt><dd>{coverWords(p)} · {bulkWords(p)}</dd>
            {p.from && p.until && <><dt>Period</dt><dd>{rangeWords(p)}</dd></>}
            <dt>As of</dt><dd>{dateWords(p.as_of)}</dd>
            {p.about && <><dt>About</dt><dd>{p.about}</dd></>}
          </dl>
          <p className="v2-ad-fine">The server checks every row when you import. {resetWords(conn.source === "url" ? "api" : conn.configured ? "imported" : null, "imported") ?? "Nothing is saved unless all of it is valid."}</p>
          <div className="v2-ad-drop__row">
            <Button variant="primary" locked={locked} disabled={sending} busy={sending} busyLabel="Importing…" onClick={send}>Import this file</Button>
            <Button variant="quiet" disabled={sending} onClick={() => { setPicked(null); setProblem(null); }}>Choose another file</Button>
          </div>
        </div>)}
    </div>
  );
}

// ---------------------------------------------------------------- Your bank's API
/** The institution's own Metrics Spec API at an address: the address, its OpenAPI document, and a key. Save connects it (the
 *  source before goes, with its approval); Check, Approve and Use it come next, as for a file. The server's own refusal is shown
 *  by the field it names. The key is write only: it is never shown again, so an empty key field with the same header keeps it.
 *  Mount it with `key={conn.version}`: a saved connection starts the fields again from what the server now holds. */
export function ApiForm({ conn, kind, locked, onSaved }: { conn: Connection; kind: Kind; locked: boolean; onSaved: (c: Connection) => void }) {
  const toast = useToast(), refuse = useRefusalToast();
  const isApi = conn.source === "url";
  const [base, setBase] = useState(isApi ? conn.base_url ?? "" : "");
  const [openapi, setOpenapi] = useState(isApi ? conn.openapi_url ?? "" : "");
  const [header, setHeader] = useState(isApi ? conn.auth_header ?? "" : "");
  const [secret, setSecret] = useState("");
  const [refusal, setRefusal] = useState<ApiRefusal | null>(null);
  const [busy, setBusy] = useState(false);
  const errId = useId();
  const keys = conn.auth_allowed !== false;
  const keptKey = isApi && !!conn.auth_set && header.trim().toLowerCase() === (conn.auth_header ?? "").toLowerCase();
  const shape = addressHint(base, !!conn.local_allowed);
  const reset = resetWords(isApi ? "api" : conn.configured ? "imported" : null, "api");
  const what = kind === "bank" ? "bank" : "insurer";
  const at = (f: ApiRefusal["field"]) => (refusal?.field === f ? refusal.message : undefined);
  const edit = (f: (v: string) => void) => (e: { target: { value: string } }) => { f(e.target.value); setRefusal(null); };

  const save = async () => {
    if (locked || busy || !base.trim()) return;
    setBusy(true); setRefusal(null);
    try {
      const c = await connectApi.save({
        source: "url", base_url: base.trim(),
        ...(openapi.trim() ? { openapi_url: openapi.trim() } : {}),
        ...(keys && header.trim() ? { auth_header: header.trim() } : {}),
        ...(keys && secret ? { auth_value: secret } : {}),
      });
      setSecret(""); onSaved(c); toast("Saved the address: check it next.");
    } catch (e) {
      if (e instanceof ApiError && ["unsafe_url", "validation_error", "auth_off"].includes(e.problem.code)) setRefusal(apiRefusal(e.problem));
      else refuse(e, "Couldn't save the address");
    } finally { setBusy(false); }
  };
  const submit = (e: FormEvent) => { e.preventDefault(); save(); };
  const general = refusal && !refusal.field ? refusal.message : null;

  return (
    <form className="v2-ad-api" onSubmit={submit} noValidate aria-label={`Your ${what}'s API`}>
      <Field label="Address" req error={at("base_url")}
        hint={(at("base_url") ? null : shape) ?? <>Where its Metrics Spec API starts, ending <span className="v2-mono">/metrics/v1</span>.</>}>
        <Input mono type="url" name="base_url" value={base} onChange={edit(setBase)} locked={locked} placeholder="https://data.bank.example/metrics/v1"
          autoComplete="off" spellCheck={false} />
      </Field>
      <Field label="OpenAPI URL" optional hint="Where its OpenAPI document is. Left out, it is read from beside the address." error={at("openapi_url")}>
        <Input mono type="url" name="openapi_url" value={openapi} onChange={edit(setOpenapi)} locked={locked} placeholder="https://data.bank.example/openapi.json"
          autoComplete="off" spellCheck={false} />
      </Field>
      {keys ? <>
        <Field label="Key header" optional hint="The header the key goes in." error={at("auth_header")}>
          <Input mono name="auth_header" value={header} onChange={edit(setHeader)} locked={locked} placeholder="Authorization" autoComplete="off" spellCheck={false} />
        </Field>
        <Field label="Key" optional error={at("auth_value")}
          hint={keptKey ? "A key is stored. Leave this empty to keep it; clear the header above to send no key." : "Stored encrypted, never shown again."}>
          <Input type="password" name="auth_value" value={secret} onChange={edit(setSecret)} locked={locked} autoComplete="new-password"
            placeholder={keptKey ? "Key stored: type a new one to replace it" : "Bearer …"} />
        </Field>
      </> : <p className="v2-ad-fine v2-ad-api__note" role="note"><b>Prototype: no authorization.</b> This server connects without a key (DATA_SECRET_KEY isn't set), so no key can be stored: use only a test API with no real data.</p>}
      {conn.local_allowed && <p className="v2-ad-fine">Local testing: this server can call http://localhost</p>}
      {general && <div id={errId} className="v2-ad-err" role="alert"><p><span aria-hidden="true">◆ </span><b>{general}</b></p></div>}
      <div className="v2-ad-use">
        <div className="v2-ad-use__row">
          <Button variant="primary" type="submit" locked={locked} disabled={!base.trim() || busy} busy={busy} busyLabel="Saving…">{isApi ? "Save the address" : "Connect this API"}</Button>
        </div>
        <p className="v2-ad-fine">{reset ?? "Nothing is called until you press Check. Then you approve it."}</p>
      </div>
    </form>
  );
}

// ---------------------------------------------------------------- disconnect
/** What is connected now, and a quiet way to remove it (asked first). Shown only while something is connected. */
export function Disconnect({ conn, locked, onDone }: { conn: Connection; locked: boolean; onDone: (c: Connection) => void }) {
  const toast = useToast(), refuse = useRefusalToast();
  const [asking, setAsking] = useState(false), [busy, setBusy] = useState(false);
  const name = connectedName(conn);
  if (!name) return null;
  const go = async () => {
    setBusy(true);
    try { const c = await connectApi.disconnect(); setAsking(false); toast(`Disconnected ${name}. Checks no longer use its data.`); onDone(c); }
    catch (e) { refuse(e, "Couldn't disconnect"); }
    finally { setBusy(false); }
  };
  return (
    <section className="v2-ad-disc" aria-label="Connected now">
      <p className="v2-ad-fine">Connected now: <b>{name}</b></p>
      <Button variant="quiet" size="sm" locked={locked} onClick={() => setAsking(true)}>Disconnect</Button>
      {asking && (
        <Dialog tone="danger" title={`Disconnect ${name}?`} onClose={() => { if (!busy) setAsking(false); }}
          actions={<><Button onClick={() => setAsking(false)} disabled={busy}>Cancel</Button>
            <Button variant="primary" locked={locked} busy={busy} busyLabel="Disconnecting…" onClick={go}>Disconnect</Button></>}>
          <p>{disconnectWords(conn)}</p>
        </Dialog>)}
    </section>
  );
}
