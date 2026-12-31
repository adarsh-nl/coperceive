// SPDX-License-Identifier: Apache-2.0
import { useEffect, useId, useState, type FormEvent } from "react";
import { apiBase, authHeaders, errorDetail } from "../api/client";
import {
  BINS,
  CAUSES,
  CAUSE_LABELS,
  SCENE_CAUSES,
  TAGS,
  cleanRequest,
  defaultRequest,
  failuresFailure,
  failuresPath,
  isFailureMinerView,
  listRows,
  rowPlace,
  type BinWord,
  type Cause,
  type FailureMinerView,
  type FailuresRequest,
  type ListChoice,
} from "./failures";
import FailuresExport, { type Saving } from "./FailuresExport";
import type { RunInfo } from "./predictionTypes";
import { goToViewLocation } from "./viewLocation";
import "./failuresPanel.css";

type Props = {
  /** The run the viewer shows, null for none, undefined while the scene's run list loads. */
  run: string | null | undefined;
  /** The runs of the scene shown: the choices of the run a list compares with. */
  runs: readonly RunInfo[];
  token: string;
};

/** Request `n` (each Show list or bucket choice is a new one, also when unchanged) and its answer; any other answer is still on its way. */
type Asked = { request: FailuresRequest; n: number };
type Load = { n: number } & ({ state: "error"; message: string } | { state: "ready"; view: FailureMinerView });

const LIST_KINDS: { value: ListChoice["kind"]; label: string }[] = [
  { value: "ranking", label: "Worst frames" },
  { value: "tag", label: "Frames with a tag" },
  { value: "bucket", label: "Frames in a bucket" },
  { value: "fusion-worse", label: "Fusion made it worse" },
  { value: "run-delta", label: "Worse than another run" },
];

const number = (value: number): string => (Number.isInteger(value) ? String(value) : value.toFixed(3));

function Results({ view, onBucket }: { view: FailureMinerView; onBucket: (cause: Cause, bucket: string) => void }) {
  const doc = view.failures;
  const rows = listRows(doc);
  const list = doc.list;
  const total = list ? list.total : doc.totals?.frames;
  // Whose badness a row's reference is: the single output's, or the other run's.
  const other = list?.name === "run-delta" ? `run ${list.against ?? ""}` : "single output";
  return (
    <>
      {doc.totals ? (
        <p className="failures-totals">
          {doc.totals.frames} frames ranked, {doc.totals.failing_frames} with a failure: {doc.totals.misses} misses and{" "}
          {doc.totals.false_positives} false positives, badness {number(doc.totals.badness)}.
        </p>
      ) : null}
      {Object.entries(doc.groups?.causes ?? {}).map(([cause, block]) => (
        <table className="failures-groups" key={cause}>
          <caption>
            {CAUSE_LABELS[cause as Cause] ?? cause}
            {block.unit ? ` (${block.unit}${block.edges ? `, edges ${block.edges.join(", ")}` : ""})` : ""}
          </caption>
          <thead>
            <tr>
              <th scope="col">Bucket</th>
              <th scope="col">Misses</th>
              <th scope="col">False pos.</th>
              <th scope="col">Badness</th>
              <th scope="col">Frames</th>
            </tr>
          </thead>
          <tbody>
            {block.buckets.map((item) => (
              <tr key={item.bucket}>
                <th scope="row">
                  <button
                    type="button"
                    className="link"
                    aria-label={`List the frames in the ${CAUSE_LABELS[cause as Cause] ?? cause} bucket ${item.bucket}`}
                    onClick={() => onBucket(cause as Cause, item.bucket)}
                  >
                    {item.bucket}
                  </button>
                </th>
                <td>{item.misses}</td>
                <td>{item.false_positives}</td>
                <td>{number(item.badness)}</td>
                <td>{item.frames}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ))}
      <p className="failures-list-head">{list ? list.description : "Worst frames of the run, by frame badness."}</p>
      {view.against_without_agent !== null && list ? (
        <p className="failures-list-head">
          Run {list.against} leaves agent {view.against_without_agent} out and run {doc.run_id} applied no fault, so these are the
          frames where adding agent {view.against_without_agent} made the result worse, if both runs used one model, checkpoint and
          options (<code>coperceive eval contribution report</code> checks that).
        </p>
      ) : null}
      {list?.summary ? (
        <p className="muted">
          Compared {list.summary.compared_frames} frames: {list.summary.worse} worse, {list.summary.better} better,{" "}
          {list.summary.unchanged} unchanged.
        </p>
      ) : null}
      <p className="muted">
        {total === undefined ? `${rows.length} rows shown.` : `${rows.length} of ${total} rows shown.`} Choose a row to open its
        frame.
      </p>
      {rows.length > 0 ? (
        <ol className="failures-rows" aria-label="Failure list">
          {rows.map((row) => (
            <li key={row.frame_id}>
              <button
                type="button"
                className="ghost"
                data-scene={row.scene_id}
                data-time-us={row.time_us}
                data-output={`${row.agent_id}|${row.source}`}
                onClick={() => goToViewLocation(rowPlace(doc, row))}
              >
                <span className="num">{row.rank}.</span> {row.scene_id} at {row.time_us} µs, {row.agent_id} · {row.source}:{" "}
                {list ? `value ${number(row.value)}, ` : ""}badness {number(row.badness)}
                {row.reference !== null ? ` (${other}: ${number(row.reference)})` : ""}
                {row.tags.length > 0 ? ` · ${row.tags.join(", ")}` : ""}
              </button>
            </li>
          ))}
        </ol>
      ) : null}
    </>
  );
}

function FailuresBody({ run, runs, token, saving, onSaving }: Props & { run: string; saving: Saving; onSaving: (next: Saving) => void }) {
  const uid = useId();
  const [form, setForm] = useState<FailuresRequest>(() => defaultRequest(run));
  const [asked, setAsked] = useState<Asked>(() => ({ request: form, n: 0 }));
  const [answer, setAnswer] = useState<Load | null>(null);
  const path = failuresPath(asked.request);
  const n = asked.n;
  useEffect(() => {
    const controller = new AbortController();
    const settle = (next: Load) => {
      if (!controller.signal.aborted) setAnswer(next);
    };
    const fail = (detail: string) => settle({ n, state: "error", message: failuresFailure(run, detail) });
    void (async () => {
      const response = await fetch(`${apiBase()}${path}`, { headers: authHeaders(token), signal: controller.signal });
      if (!response.ok) {
        fail(await errorDetail(response));
        return;
      }
      const body: unknown = await response.json();
      if (isFailureMinerView(body) && body.failures.run_id === run) {
        settle({ n, state: "ready", view: body });
      } else {
        fail("the server's answer was incomplete");
      }
    })().catch((error: unknown) => fail(error instanceof Error ? error.message : ""));
    return () => controller.abort();
  }, [path, n, run, token]);
  const load = answer !== null && answer.n === n ? answer : null;

  const ask = (next: FailuresRequest) => {
    const clean = cleanRequest(next);
    setForm(clean);
    setAsked((current) => ({ request: clean, n: current.n + 1 }));
    if (!saving.busy) onSaving({ busy: false, note: "" });
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    ask(form);
  };
  const others = runs.filter((item) => item.evaluated && item.run_id !== run).map((item) => item.run_id);
  // The run compared with is chosen for the whole run, so it stays a choice in a scene it did not evaluate.
  if (form.list.kind === "run-delta" && form.list.against !== "" && !others.includes(form.list.against)) others.push(form.list.against);
  const chooseList = (kind: ListChoice["kind"]) => {
    const list: ListChoice =
      kind === "tag"
        ? { kind, tag: TAGS[0] }
        : kind === "bucket"
          ? form.list.kind === "bucket"
            ? form.list
            : { kind: "ranking" }
          : kind === "run-delta"
            ? { kind, against: others[0] ?? "" }
            : { kind };
    setForm({ ...form, list });
  };
  const toggleCause = (cause: Cause) =>
    setForm({ ...form, causes: form.causes.includes(cause) ? form.causes.filter((item) => item !== cause) : [...form.causes, cause] });
  const setBin = (word: BinWord, value: string) => setForm({ ...form, bins: { ...form.bins, [word]: value } });
  const kinds = LIST_KINDS.filter((item) => item.value !== "bucket" || form.list.kind === "bucket");
  return (
    <div className="failures-body">
      <form onSubmit={submit} aria-label="Failure request">
        <fieldset>
          <legend>Group failures by</legend>
          {CAUSES.map((cause) => (
            <label key={cause} className="failures-check">
              <input type="checkbox" checked={form.causes.includes(cause)} onChange={() => toggleCause(cause)} />
              {CAUSE_LABELS[cause]}
              {SCENE_CAUSES.includes(cause) ? <span className="muted"> (reads each scene's pose and box tables)</span> : null}
            </label>
          ))}
        </fieldset>
        <label htmlFor={`${uid}-list`}>List</label>
        <select id={`${uid}-list`} value={form.list.kind} onChange={(event) => chooseList(event.target.value as ListChoice["kind"])}>
          {kinds.map((item) => (
            <option key={item.value} value={item.value}>
              {item.value === "bucket" && form.list.kind === "bucket" ? `Frames in ${form.list.cause} = ${form.list.bucket}` : item.label}
            </option>
          ))}
        </select>
        {form.list.kind === "tag" ? (
          <>
            <label htmlFor={`${uid}-tag`}>Tag</label>
            <select id={`${uid}-tag`} value={form.list.tag} onChange={(event) => setForm({ ...form, list: { kind: "tag", tag: event.target.value } })}>
              {TAGS.map((tag) => (
                <option key={tag} value={tag}>
                  {tag}
                </option>
              ))}
            </select>
          </>
        ) : null}
        {form.list.kind === "run-delta" ? (
          others.length === 0 ? (
            <p className="muted">No other evaluated run of this scene to compare with.</p>
          ) : (
            <>
              <label htmlFor={`${uid}-against`}>Compared with run</label>
              <select
                id={`${uid}-against`}
                value={form.list.against}
                onChange={(event) => setForm({ ...form, list: { kind: "run-delta", against: event.target.value } })}
              >
                {others.map((item) => (
                  <option key={item} value={item}>
                    {item}
                  </option>
                ))}
              </select>
              <p className="muted">To see where adding an agent made it worse, choose the run made without that agent.</p>
            </>
          )
        ) : null}
        <label htmlFor={`${uid}-top`}>Rows</label>
        <input
          id={`${uid}-top`}
          type="number"
          min={1}
          max={10000}
          step={1}
          value={form.top}
          onChange={(event) => setForm({ ...form, top: Math.max(1, Math.floor(Number(event.target.value) || 1)) })}
        />
        <details className="failures-bins">
          <summary>Bins and weights</summary>
          {(Object.keys(BINS) as BinWord[]).map((word) => (
            <div key={word}>
              <label htmlFor={`${uid}-${word}`}>
                {CAUSE_LABELS[BINS[word].cause]} edges ({BINS[word].unit})
              </label>
              <input
                id={`${uid}-${word}`}
                type="text"
                spellCheck={false}
                autoCapitalize="off"
                autoCorrect="off"
                placeholder={BINS[word].defaults}
                value={form.bins[word] ?? ""}
                onChange={(event) => setBin(word, event.target.value)}
              />
            </div>
          ))}
          <p className="muted">Edges apply to a grouped cause only. Blank: the default.</p>
          <label htmlFor={`${uid}-weights`}>Weights (JSON, as in a weights file; blank: the defaults)</label>
          <textarea
            id={`${uid}-weights`}
            rows={3}
            spellCheck={false}
            autoCapitalize="off"
            autoCorrect="off"
            value={form.weights}
            onChange={(event) => setForm({ ...form, weights: event.target.value })}
          />
        </details>
        <button type="submit" disabled={form.list.kind === "run-delta" && form.list.against === ""}>
          Show list
        </button>
      </form>
      {load === null ? (
        <p className="muted" role="status">
          Reading the failures of run {run}…
        </p>
      ) : null}
      {load?.state === "error" ? (
        <p className="failures-error" role="alert">
          {load.message}
        </p>
      ) : null}
      {load?.state === "ready" ? (
        <>
          {load.view.notes.map((note, index) => (
            <p key={index} className="failures-note" role="status">
              {note}
            </p>
          ))}
          <Results view={load.view} onBucket={(cause, bucket) => ask({ ...form, list: { kind: "bucket", cause, bucket } })} />
        </>
      ) : null}
      <FailuresExport view={load?.state === "ready" ? load.view : null} request={asked.request} saving={saving} onSaving={onSaving} />
    </div>
  );
}

/**
 * The side-panel section "Failures": the failure groups and named lists of the run shown,
 * over every scene that run evaluated, from its stored scores. Closed until asked for, and
 * it does no work while closed.
 */
export default function FailuresPanel({ run, runs, token }: Props) {
  const [open, setOpen] = useState(false);
  // The run last named and its scene's runs, kept while another scene's run list loads (a row opens that scene), so the
  // request, its answer and the rows stay when the run is shown there; a scene without the run starts the section afresh.
  const [last, setLast] = useState<{ run: string; runs: readonly RunInfo[] } | null>(null);
  const named = typeof run === "string" ? { run, runs } : null;
  // Kept here, so hiding the section, a new request or another run neither offers a second save during one nor drops its result.
  const [saving, setSaving] = useState<Saving>({ busy: false, note: "" });
  if (run !== undefined && last?.run !== named?.run && saving.note !== "") setSaving({ busy: false, note: "" });
  if (run !== undefined && (last?.run !== named?.run || last?.runs !== named?.runs)) setLast(named);
  const shown = run === undefined ? last : named;
  return (
    <section className="side-card failures-card" aria-label="Failures">
      <h3>
        Failures
        <button type="button" className="link side-card-action" aria-expanded={open} onClick={() => setOpen((current) => !current)}>
          {open ? "Hide" : "Show"}
        </button>
      </h3>
      {!open ? null : shown !== null ? (
        <FailuresBody key={shown.run} run={shown.run} runs={shown.runs} token={token} saving={saving} onSaving={setSaving} />
      ) : run === undefined ? (
        <p className="muted">Waiting for the scene's prediction runs…</p>
      ) : (
        <p className="muted">This scene has no prediction run. Choose a scene with an evaluated run to list its failures.</p>
      )}
    </section>
  );
}
